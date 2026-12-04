from datetime import datetime, timezone
from hashlib import sha256
from html import escape, unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from demo_core.models import Receipt
from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.demo import action, post_event, visit
from line_advisor.links import VisitLinks
from line_advisor.open_research import OpenResearch
from line_advisor.organism import OrganismReports, REPORTS_URL
from line_advisor.research_model import RecordedResearchModel
from line_advisor.transport import GatewayError, RecordedGateway
from line_advisor.workflow import AdvisorLedger, receipt_fingerprint

QUESTION = "AVGO 最近兩季營收怎麼變化？也想知道客製 ASIC 的產業背景。 <script>alert(1)</script>"
GROUP = {"source_type": "group", "chat_id": "retention-test"}


class LineRetentionTest(unittest.TestCase):
    def setUp(self):
        self.at = datetime.now(timezone.utc).replace(microsecond=0)
        self.gateway = RecordedGateway(push_enabled=False)
        self.database = Path(self.enterContext(TemporaryDirectory())) / "line.sqlite3"
        research = OpenResearch(RecordedResearchModel(), None, reports=OrganismReports())
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=True, clock=lambda: self.at, open_research=research, customer_sharing=True)
        self.client = self.enterContext(TestClient(app))

    def start_case(self, question=QUESTION, **event):
        post_event(self.client, "question", question, event_id="question-retention", **event).raise_for_status()
        card = self.gateway.replies[-1]
        return action(card, "postback")["data"], action(card, "uri")["uri"]

    def approve(self, confirm, **event):
        post_event(self.client, "postback", confirm, event_id="approve-retention", **event).raise_for_status()

    def export_url(self, audit):
        page = visit(self.client, audit).raise_for_status().text
        self.assertIn("匯出這個案件的留存紀錄", page)
        return unescape(re.search(r'href="([^"]+)"[^>]*>下載 JSON', page)[1])

    def test_exports_exact_draft_and_complete_case_with_matching_sha(self):
        confirm, audit = self.start_case()
        self.approve(confirm)
        card, draft_message = self.gateway.replies[-2:]
        share = next(button["action"]["uri"] for button in card["contents"]["footer"]["contents"]
                     if button["action"]["label"] == "分享給客戶")
        draft = draft_message["text"]
        self.assertEqual(parse_qs(urlsplit(share).query)["text"], [draft])
        fingerprint = sha256(draft.encode("utf-8")).hexdigest()
        export = self.export_url(audit)
        response = visit(self.client, export).raise_for_status()
        record = response.json()
        self.assertEqual(record["question"], QUESTION)
        self.assertEqual(record["approval"]["at"], self.at.isoformat())
        alias = record["approval"]["approver_alias"]
        self.assertRegex(alias, r"^[0-9a-f]{16}$")
        self.assertNotEqual(alias, record["requester_alias"])
        self.assertNotIn(OFFLINE_ACTOR, response.text)
        self.assertTrue(any(row["url"].startswith("https://data.sec.gov/") and row["period"] for row in record["sources"]))
        self.assertTrue(any(row["url"] == REPORTS_URL and row["report_date"] for row in record["sources"]))
        self.assertTrue(any(event["kind"] == "review_checked" and event["review_mode"] for event in record["review"]))
        self.assertEqual(record["customer_drafts"], [{"text": draft, "sha256": fingerprint,
                         "offered_at": record["receipts"][-2]["at"], "line_reply_accepted_at": record["receipts"][-1]["at"]}])
        previous = None
        for event in record["receipts"]:
            receipt = Receipt.model_validate(event)
            self.assertEqual(receipt.previous_fingerprint, previous)
            self.assertEqual(receipt.fingerprint, receipt_fingerprint(receipt))
            previous = receipt.fingerprint
        approved = next(event for event in record["receipts"] if event["kind"] == "confirmation_approved")
        self.assertIn(alias, approved["detail"])
        self.assertEqual(record["approval"]["receipt_fingerprint"], approved["fingerprint"])
        self.assertIn(fingerprint, record["receipts"][-1]["detail"])
        self.assertIn("客戶是否收到理專轉傳，系統無法確認", record["delivery_note"])

        html = visit(self.client, export + "&format=html").raise_for_status()
        for token in (escape(QUESTION), escape(draft), fingerprint, alias, self.at.isoformat(), "覆核與案件時間軸"):
            self.assertIn(token, html.text)
        self.assertNotIn("<script>", html.text)
        for download, extension in ((response, "json"), (html, "html")):
            self.assertEqual(download.headers["content-disposition"], f'attachment; filename="alphadesk-{record["case_id"]}.{extension}"')
            self.assertEqual(download.headers["cache-control"], "no-store")
            self.assertEqual(download.headers["referrer-policy"], "no-referrer")
            self.assertEqual(download.headers["x-robots-tag"], "noindex, nofollow")

    def test_group_can_see_ordinary_audit_and_only_ray_can_request_private_export(self):
        confirm, group_audit = self.start_case(f"@🤖機器人 {QUESTION}", user_id="group-requester",
                                               mentionees=[{"isSelf": True, "index": 0, "length": 6}], **GROUP)
        self.approve(confirm, **GROUP)
        group_page = visit(self.client, group_audit).raise_for_status().text
        case_id = urlsplit(group_audit).path.rsplit("/", 1)[-1]
        command = f"留存 {case_id}"
        self.assertIn(command, group_page)
        for token in ("匯出這個案件的留存紀錄", "下載 JSON", "/retention/", "核准人代號", "alert(1)"):
            self.assertNotIn(token, group_page)
        self.assertEqual(visit(self.client, group_audit.replace("/audit/", "/retention/")).status_code, 403)
        before = len(self.gateway.replies)
        post_event(self.client, "question", command, user_id="not-ray").raise_for_status()
        self.assertEqual(len(self.gateway.replies), before)
        post_event(self.client, "question", command, mentionees=[{"isSelf": True}], **GROUP).raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["type"], "text")
        post_event(self.client, "question", command).raise_for_status()
        private_audit = action(self.gateway.replies[-1], "uri")["uri"]
        export = self.export_url(private_audit)
        self.assertEqual(visit(self.client, export).raise_for_status().json()["question"], QUESTION)

    def test_export_checks_expiry_case_and_scope_for_both_formats(self):
        confirm, audit = self.start_case()
        self.approve(confirm)
        customer = next(line for line in self.gateway.replies[-1]["text"].splitlines() if "/customer/" in line)
        export = self.export_url(audit)
        parts = urlsplit(export)
        case_id = parts.path.rsplit("/", 1)[-1]
        cutoff = int(parse_qs(parts.query)["until"][0])
        self.assertEqual(parse_qs(parts.query)["until"], parse_qs(urlsplit(audit).query)["until"])
        for wrong in (parts.path, audit.replace("/audit/", "/retention/"), customer.replace("/customer/", "/retention/"),
                      export.replace(case_id, "0" * 32), export + "0"):
            for suffix in ("", ("&" if "?" in wrong else "?") + "format=html"):
                self.assertEqual(visit(self.client, wrong + suffix).status_code, 403)
        self.assertEqual(visit(self.client, export.replace("/retention/", "/audit/")).status_code, 403)
        with patch("line_advisor.links.time.time", return_value=cutoff):
            self.assertEqual(visit(self.client, audit).status_code, 403)
            self.assertEqual(visit(self.client, export).status_code, 403)
            self.assertEqual(visit(self.client, export + "&format=html").status_code, 403)

    def test_pre_feature_case_does_not_invent_original_question_approver_or_draft(self):
        confirm, audit = self.start_case()
        self.approve(confirm)
        store = SQLiteDemoStore(self.database, AdvisorLedger)
        with store.change() as change:
            case = next(iter(change.ledger.cases.values()))
            case.question = None
            case.approver_alias = None
            case.retained_drafts.clear()
        export = self.export_url(audit)
        record = visit(self.client, export).raise_for_status().json()
        self.assertIsNone(record["question"])
        self.assertIsNone(record["approval"]["approver_alias"])
        self.assertEqual(record["approval"]["at"], self.at.isoformat())
        self.assertEqual(record["customer_drafts"], [])
        html = visit(self.client, export + "&format=html").raise_for_status().text
        self.assertIn("無原始發問紀錄", html)
        self.assertIn("無客戶訊息稿留存", html)

    def test_failed_and_duplicated_approval_replies_keep_one_draft_and_receipt_pair(self):
        confirm, audit = self.start_case()
        export = self.export_url(audit)
        with patch.object(self.gateway, "reply", side_effect=GatewayError):
            self.approve(confirm)
        failed = visit(self.client, export).raise_for_status().json()
        self.assertEqual(len(failed["customer_drafts"]), 1)
        self.assertIsNone(failed["customer_drafts"][0]["line_reply_accepted_at"])
        self.approve(confirm)
        self.approve(confirm)
        post_event(self.client, "postback", confirm, event_id="different-approval-event").raise_for_status()
        retried = visit(self.client, export).raise_for_status().json()
        self.assertEqual(len(retried["customer_drafts"]), 1)
        self.assertEqual(retried["customer_drafts"][0]["sha256"], failed["customer_drafts"][0]["sha256"])
        self.assertIsNotNone(retried["customer_drafts"][0]["line_reply_accepted_at"])
        for kind in ("confirmation_approved", "customer_draft_offered", "customer_draft_reply_accepted"):
            self.assertEqual(sum(event["kind"] == kind for event in retried["receipts"]), 1)

    def test_an_unapproved_case_and_a_simulation_have_no_customer_delivery_record(self):
        _, audit = self.start_case()
        export = self.export_url(audit)
        pending = visit(self.client, export).raise_for_status().json()
        self.assertIsNone(pending["approval"])
        self.assertEqual(pending["customer_drafts"], [])

        store = SQLiteDemoStore(self.database, AdvisorLedger)
        with store.change() as change:
            case = next(iter(change.ledger.cases.values()))
            case.simulated = True
        for url in (audit, export):
            self.assertEqual(visit(self.client, url).status_code, 404)
        case_id = pending["case_id"]
        links = VisitLinks("http://testserver", OFFLINE_SIGNER)
        ordinary = visit(self.client, links.issue("audit", case_id)).raise_for_status()
        self.assertNotIn("匯出這個案件的留存紀錄", ordinary.text)
