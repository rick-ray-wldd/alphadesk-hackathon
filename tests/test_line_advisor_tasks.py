from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.activity import TAIPEI
from line_advisor.advisor_tasks import HANDOFF_LIFETIME, morning_fixture
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app, fixture_packet, reconciliation_demo
from line_advisor.combo_policy import flagged
from line_advisor.combo_review import ReviewedLedger
from line_advisor.demo import action, post_event, visit
from line_advisor.forecast_ledger import DEMO_FIXTURE, ForecastLedger, LedgerScore, Observation, Settlement
from line_advisor.links import VisitLinks
from line_advisor.organism import OrganismReports
from line_advisor.research import DISCLAIMER
from line_advisor.simulation import fixture_research
from line_advisor.transport import RecordedGateway, signature

FIXTURE = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
STOCK = "2454 最近一季營收是多少？"
FORECAST = FIXTURE["question"]


def card_body(card: dict) -> str:
    return "\n".join(node["text"] for node in card["contents"]["body"]["contents"])


class AdvisorTasksTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.database = directory / "advisor.sqlite3"
        self.now = datetime.fromisoformat("2026-12-04T05:30:00+08:00")
        self.gateway = RecordedGateway(push_enabled=False)
        self.research = fixture_research(FIXTURE, reports=OrganismReports())
        self.store = SQLiteDemoStore(self.database, ReviewedLedger)
        self.enterContext(patch("line_advisor.links.time.time", side_effect=lambda: self.now.timestamp()))
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=True, open_research=self.research, forecasting=ForecastLedger(directory),
                         clock=lambda: self.now, customer_sharing=True)
        self.client = self.enterContext(TestClient(app))

    def ask(self, query: str, **sender) -> dict:
        post_event(self.client, "question", query, **sender).raise_for_status()
        return self.gateway.replies[-1]

    def approve_question(self, query: str, *, chat=None, member=OFFLINE_ACTOR, display_name=None) -> dict:
        source = {"source_type": "group", "chat_id": chat} if chat else {}
        mentions = {"mentionees": [{"isSelf": True}]} if source else {}
        if display_name:
            body, _ = fixture_packet("question", query, user_id=member, **source, **mentions)
            payload = json.loads(body)
            payload["events"][0]["source"]["displayName"] = display_name
            body = json.dumps(payload).encode()
            self.client.post("/line/webhook", content=body,
                             headers={"X-Line-Signature": signature(body, OFFLINE_SIGNER)}).raise_for_status()
            pending = self.gateway.replies[-1]
        else:
            pending = self.ask(query, user_id=member, **source, **mentions)
        count = len(self.gateway.replies)
        post_event(self.client, "postback", action(pending, "postback")["data"], **source).raise_for_status()
        return self.gateway.replies[count]

    def settle(self, *, chat=False, ticker="AVGO", days_ago=0, simulated=False):
        with self.store.change() as change:
            case = next(case for case in reversed(change.ledger.cases.values())
                        if bool(case.conversation) == chat and case.forecasts)
            locked, = case.forecasts
            checked = self.now - timedelta(days=days_ago, minutes=20)
            observation = Observation(actual=Decimal("4"), reported_on=checked.astimezone(TAIPEI).date(),
                                      checked_at=checked, entry={})
            settlement = Settlement(observation=observation,
                                    ledger_score=LedgerScore(samples=1, mape=8.5, enough_samples=False),
                                    revenue_backtest=None)
            case.forecasts = (locked.model_copy(update={"settlement": settlement, "simulated": simulated, "ticker": ticker}),)

    def test_both_commands_and_group_selection_are_ray_private_only(self):
        group = {"source_type": "group", "chat_id": "qa-group", "mentionees": [{"isSelf": True}]}
        with patch.object(self.research.model, "complete", side_effect=AssertionError("command used model")):
            for query in ("晨報", "交接 2454", "交接 群組", "已發 123456789abc"):
                with self.subTest(query=query):
                    count = len(self.gateway.replies)
                    post_event(self.client, "question", query, user_id="qa-not-ray").raise_for_status()
                    self.assertEqual(len(self.gateway.replies), count)
                    for member in (OFFLINE_ACTOR, "qa-not-ray"):
                        reply = self.ask(query, user_id=member, **group)
                        self.assertIn("一對一私訊", reply["text"])
            untrusted = "op=handoff_group&code=0000000000000000"
            post_event(self.client, "postback", untrusted, source_type="group", chat_id="qa-group").raise_for_status()
            self.assertIn("一對一私訊", self.gateway.replies[-1]["text"])
            count = len(self.gateway.replies)
            post_event(self.client, "postback", untrusted, user_id="qa-not-ray").raise_for_status()
            self.assertEqual(len(self.gateway.replies), count)
        self.assertFalse(self.store.read()[0].handoffs)
        self.assertFalse(self.gateway.pushes)

    def test_ticker_handoff_and_marked_draft_exclude_other_chats_and_are_frozen(self):
        self.approve_question(STOCK)
        case, = self.store.read()[0].cases.values()
        self.approve_question(FORECAST)
        self.approve_question(STOCK, chat="qa-room-a", member="qa-member-alice", display_name="林測試")
        preview = self.ask("交接 2454")
        initial = action(preview, "uri")["uri"]
        page = visit(self.client, initial).raise_for_status()
        self.assertIn("理專交接 · 2454", page.text)
        self.assertIn("已核准研究 1 筆", card_body(preview))
        self.assertIn("待理專確認是否已發", page.text)
        self.assertNotIn("客戶摘要連結</a>", page.text)
        self.assertNotIn("AVGO", page.text)

        for _ in range(2):
            marked = self.ask(f"已發 {case.id[:12]}")
            self.assertIn("已存下", marked["text"])
        marked_page = visit(self.client, action(self.ask("交接 2454"), "uri")["uri"]).raise_for_status()
        self.assertIn("已確認轉傳的客戶稿", marked_page.text)
        self.assertIn("客戶摘要連結</a>", marked_page.text)
        self.assertIn("/customer/", marked_page.text)
        self.assertNotIn("您好", marked_page.text)
        self.assertNotIn("href", visit(self.client, initial).text.split("已確認轉傳的客戶稿", 1)[1])
        self.assertTrue(all(phrase not in marked_page.text for phrase in ("qa-room-a", "qa-member-alice", "林測試", "/audit/")))
        self.assertIn(DISCLAIMER, card_body(preview))
        self.assertFalse(flagged(card_body(preview)))
        self.assertFalse(flagged(marked_page.text))
        self.assertEqual(sum(receipt.kind == "customer_share_marked" for receipt in self.store.read()[1]), 1)

    def test_group_picker_selects_one_chat_and_includes_open_and_settled_forecasts(self):
        self.approve_question(FORECAST, chat="group-red", member="member-red", display_name="王測試")
        self.approve_question(STOCK, chat="group-blue", member="member-blue", display_name="李測試")
        self.approve_question(FORECAST, chat="group-red", member="member-red")
        self.settle(chat=True)
        picker = self.ask("交接 群組")
        options = [item["action"] for item in picker["quickReply"]["items"]]
        self.assertEqual(len(options), 2)
        self.assertTrue(all(len(item["label"]) <= 20 for item in options))
        red = next(case.conversation[:16] for case in self.store.read()[0].cases.values() if case.forecasts)
        selected = next(item for item in options if item["label"] == f"群組 {red}")
        post_event(self.client, "postback", selected["data"]).raise_for_status()
        card = self.gateway.replies[-1]
        self.assertIn("已核准研究 2 筆", card_body(card))
        page = visit(self.client, action(card, "uri")["uri"]).raise_for_status().text
        for expected in ("發問者代號", "鎖定 3.66 USD/股", "已對帳，實際 4 USD/股", "另有一筆以上的鎖定尚未對帳"):
            self.assertIn(expected, page)
        for private in ("2454", "group-red", "group-blue", "member-red", "member-blue", "王測試", "李測試"):
            self.assertNotIn(private, page + card_body(card))
        self.assertFalse(flagged(card_body(card)))

    def test_handoff_marks_recorded_mode_and_keeps_unknown_release_date_unspecified(self):
        gateway = RecordedGateway(push_enabled=False)
        app = reconciliation_demo(self.database.with_name("demo.sqlite3"), gateway=gateway)
        with TestClient(app) as client:
            post_event(client, "question", FORECAST).raise_for_status()
            post_event(client, "postback", action(gateway.replies[-1], "postback")["data"]).raise_for_status()
            post_event(client, "question", "交接 AVGO").raise_for_status()
            card = gateway.replies[-1]
            page = visit(client, action(card, "uri")["uri"]).raise_for_status().text
        self.assertIn("理專交接 · AVGO（模擬）", card_body(card))
        self.assertIn("理專交接 · AVGO（模擬）", page)
        self.assertIn("AVGO（合成）", page)
        self.assertIn("公布日未確認", page)
        self.assertNotIn("2027-03-04", page)
        self.assertFalse(gateway.pushes)

    def test_handoff_link_has_fixed_seven_day_scope_and_redelivery_reuses_it(self):
        self.approve_question(STOCK)
        issued = self.ask("交接 2454", event_id="handoff-once")
        url = action(issued, "uri")["uri"]
        self.assertEqual(url, action(self.ask("交接 2454", event_id="handoff-once"), "uri")["uri"])
        parsed = urlsplit(url)
        cutoff = self.now + HANDOFF_LIFETIME
        self.assertEqual(parse_qs(parsed.query)["until"], [str(int(cutoff.timestamp()))])
        self.assertEqual(visit(self.client, url.replace("/handoff/", "/report/")).status_code, 403)
        self.assertEqual(visit(self.client, url.replace("proof=", "proof=0")).status_code, 403)
        links = VisitLinks(f"{parsed.scheme}://{parsed.netloc}", OFFLINE_SIGNER)
        extended = links.issue("handoff", parsed.path.rsplit("/", 1)[-1], expires_at=cutoff + timedelta(seconds=1))
        self.assertEqual(visit(self.client, extended).status_code, 403)
        self.now = cutoff - timedelta(seconds=1)
        response = visit(self.client, url).raise_for_status()
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.now = cutoff
        self.assertEqual(visit(self.client, url).status_code, 403)

    def test_morning_brief_has_today_items_and_only_private_current_settlements(self):
        self.approve_question(FORECAST)
        self.settle()
        self.approve_question(FORECAST, chat="qa-group-a")
        self.settle(chat=True, ticker="NVDA")
        card = self.ask("晨報")
        display = card_body(card)
        self.assertEqual(len({customer.code for customer in morning_fixture().customers}), 5)
        for text in ("客戶晨報 · 合成", "2026-12-04 台北", "五位合成客戶", "SYN-01 · 債券到期", "SYN-02 · 基金配息日",
                     "SYN-03 · KYC 到期", "SYN-04 · AVGO 財報公布", "SYN-04 · AVGO 今日新對帳，待回訪", "Domain Alpha 對帳帳本"):
            self.assertIn(text, display)
        for absent in ("SYN-05", "NVDA", "qa-group-a", "userId", "姓名"):
            self.assertNotIn(absent, display)
        self.assertTrue(display.endswith(DISCLAIMER))
        self.assertFalse(flagged(display))
        self.assertFalse(self.gateway.pushes)

    def test_morning_does_not_pass_off_old_or_simulated_matches_as_todays(self):
        self.approve_question(FORECAST)
        self.settle(days_ago=1)
        self.approve_question(FORECAST)
        self.settle(simulated=True)
        display = card_body(self.ask("晨報"))
        self.assertIn("帳本尚無今日已核實的公布", display)
        self.assertIn("今日無新對帳待回訪", display)
        self.assertNotIn("SYN-04", display)
