from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.demo import action, post_event, visit
from line_advisor.links import VisitLinks
from line_advisor.open_research import OpenResearch
from line_advisor.organism import OrganismReports, REPORTS_URL
from line_advisor.research import DISCLAIMER
from line_advisor.research_model import RecordedResearchModel
from line_advisor.transport import GatewayError, LineGateway, RecordedGateway
from line_advisor.workflow import AdvisorLedger

QUESTION = "AVGO 最近兩季營收怎麼變化？也想知道客製 ASIC 的產業背景。"


class CustomerSharingTest(unittest.TestCase):
    def setUp(self):
        self.approved_at = datetime.now(timezone.utc).replace(microsecond=0)
        self.gateway = RecordedGateway(push_enabled=False)
        self.database = Path(self.enterContext(TemporaryDirectory())) / "line.sqlite3"
        research = OpenResearch(RecordedResearchModel(), None, reports=OrganismReports())
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=True, open_research=research, clock=lambda: self.approved_at, customer_sharing=True)
        self.client = self.enterContext(TestClient(app))

    def start(self, **event):
        post_event(self.client, "question", QUESTION, **event).raise_for_status()
        return action(self.gateway.replies[-1], "postback")["data"]

    def approve(self, confirm, **event):
        post_event(self.client, "postback", confirm, **event).raise_for_status()
        card, message = self.gateway.replies[-2:]
        url = next(line for line in message["text"].splitlines() if "/customer/" in line)
        return card, message, url

    def test_ray_approval_replies_with_forwardable_draft_and_native_share_once(self):
        confirm = self.start(source_type="group", user_id="qa-group-member", mentionees=[{"isSelf": True}])
        self.assertEqual(len(self.gateway.replies), 1)
        post_event(self.client, "postback", confirm, source_type="group", user_id="qa-group-member").raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["text"], "只有理專本人能核准")
        with patch.object(self.gateway, "reply", wraps=self.gateway.reply) as reply:
            card, draft, url = self.approve(confirm, source_type="group")
            reply.assert_called_once()
            self.assertEqual(reply.call_args.args[1:], (card, draft))

        buttons = [node["action"] for node in card["contents"]["footer"]["contents"]]
        share = next(button for button in buttons if button["label"] == "分享給客戶")
        parsed = urlsplit(share["uri"])
        self.assertEqual((parsed.scheme, parsed.netloc, parsed.path), ("https", "line.me", "/R/share"))
        self.assertLessEqual(len(share["uri"]), 1000)
        self.assertEqual(parse_qs(parsed.query)["text"], [draft["text"]])
        self.assertIn(url, draft["text"])
        self.assertIn("29591000000 USD〔R01〕", draft["text"])
        self.assertIn(DISCLAIMER, draft["text"])
        self.assertNotIn("/report/", draft["text"])

        total_replies = len(self.gateway.replies)
        post_event(self.client, "postback", confirm, source_type="group").raise_for_status()
        self.assertEqual(len(self.gateway.replies), total_replies + 1)
        repeated = self.gateway.replies[-1]["contents"]["footer"]["contents"]
        self.assertIn(share, [node["action"] for node in repeated])
        self.assertFalse(self.gateway.pushes)

    def test_customer_page_has_verified_sources_and_no_internal_links(self):
        _, _, url = self.approve(self.start())
        response = visit(self.client, url).raise_for_status()
        for text in ("客戶研究摘要", "295.91 億 USD（29,591,000,000）", "https://data.sec.gov/api/xbrl/", REPORTS_URL, DISCLAIMER):
            self.assertIn(text, response.text)
        for text in ("/audit/", "/report/", "/compliance/", "/deep-research/", "原稿", "發問者", "稽核", "覆核", "目標價"):
            self.assertNotIn(text, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")

    def test_same_approval_event_can_retry_a_failed_reply(self):
        confirm = self.start()
        with patch.object(self.gateway, "reply", side_effect=GatewayError) as failed:
            post_event(self.client, "postback", confirm, event_id="approval-delivery").raise_for_status()
        with patch.object(self.gateway, "reply", wraps=self.gateway.reply) as retried:
            self.approve(confirm, event_id="approval-delivery")
        self.assertEqual(failed.call_args, retried.call_args)
        _, receipts = SQLiteDemoStore(self.database, AdvisorLedger).read()
        self.assertEqual(sum(item.kind == "report_published" for item in receipts), 1)

    def test_customer_link_expiry_and_route_scope_are_enforced(self):
        _, _, url = self.approve(self.start())
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        cutoff = self.approved_at + timedelta(days=7)
        self.assertEqual(query["until"], [str(int(cutoff.timestamp()))])
        with patch("line_advisor.links.time.time", return_value=cutoff.timestamp() - 1):
            self.assertEqual(visit(self.client, url).status_code, 200)
        with patch("line_advisor.links.time.time", return_value=cutoff.timestamp()):
            self.assertEqual(visit(self.client, url).status_code, 403)
        for route in ("audit", "report", "compliance", "deep-research"):
            response = visit(self.client, url.replace("/customer/", f"/{route}/"))
            self.assertIn(response.status_code, {403, 404})
        links = VisitLinks(f"{parsed.scheme}://{parsed.netloc}", OFFLINE_SIGNER)
        case_id = parsed.path.rsplit("/", 1)[-1]
        longer = links.issue("customer", case_id, expires_at=cutoff + timedelta(seconds=1))
        self.assertEqual(visit(self.client, longer).status_code, 403)

    def test_customer_page_rejects_a_changed_published_summary(self):
        _, _, url = self.approve(self.start())
        store = SQLiteDemoStore(self.database, AdvisorLedger)
        with store.change() as change:
            case = next(iter(change.ledger.cases.values()))
            case.published = case.published.model_copy(update={"narrative": "保證獲利 99999999"})
        response = visit(self.client, url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("99999999", response.text)

    def test_line_transport_sends_both_messages_with_one_reply_request(self):
        card = {"type": "flex"}
        draft = {"type": "text", "text": "客戶訊息稿"}
        with patch("line_advisor.transport.send_line_request") as send:
            LineGateway(b"mock-token", "local-test-user", push_enabled=False).reply("mock-reply", card, draft)
        send.assert_called_once()
        endpoint, _, body = send.call_args.args
        self.assertTrue(endpoint.endswith("/message/reply"))
        self.assertEqual(json.loads(body), {"replyToken": "mock-reply", "messages": [card, draft]})
