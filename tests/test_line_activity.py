from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app, fixture_packet
from line_advisor.combo_review import ReviewedLedger
from line_advisor.demo import action, post_event, visit
from line_advisor.forecast_ledger import Accuracy, DEMO_FIXTURE, ForecastLedger, LedgerScore, Observation, Settlement
from line_advisor.organism import OrganismReports
from line_advisor.simulation import ReconciliationSimulation, fixture_research
from line_advisor.transport import RecordedGateway, signature


FIXTURE = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
QUESTION = FIXTURE["question"]


def body_nodes(card: dict, label: str) -> list[dict]:
    return [node for node in card["contents"]["body"]["contents"] if node.get("action", {}).get("label") == label]


class ResearchActivityTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.database = root / "live.sqlite3"
        self.sim_database = root / "simulation.sqlite3"
        self.now = datetime.fromisoformat(FIXTURE["clock"])
        self.gateway = RecordedGateway(push_enabled=False)
        self.store = SQLiteDemoStore(self.database, ReviewedLedger)
        self.research = fixture_research(FIXTURE, reports=OrganismReports())
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=True, clock=lambda: self.now, customer_sharing=True,
                         open_research=self.research,
                         forecasting=ForecastLedger(root), simulation=ReconciliationSimulation(self.sim_database))
        self.client = self.enterContext(TestClient(app))

    def ask(self, question=QUESTION, *, chat=None, member=OFFLINE_ACTOR, display_name=None, source_type="group"):
        source = {"source_type": source_type, "chat_id": chat, "mentionees": [{"isSelf": True}]} if chat else {}
        if display_name:
            body, _ = fixture_packet("question", question, user_id=member, **source)
            payload = json.loads(body)
            payload["events"][0]["source"]["displayName"] = display_name
            body = json.dumps(payload).encode()
            self.client.post("/line/webhook", content=body, headers={"X-Line-Signature": signature(body, OFFLINE_SIGNER)}).raise_for_status()
        else:
            post_event(self.client, "question", question, user_id=member, **source).raise_for_status()
        return self.gateway.replies[-1]

    def approve(self, pending, *, chat=None, source_type="group"):
        before = len(self.gateway.replies)
        source = {"source_type": source_type, "chat_id": chat} if chat else {}
        post_event(self.client, "postback", action(pending, "postback")["data"], **source).raise_for_status()
        return self.gateway.replies[before]

    def url(self, card: dict, label: str) -> str:
        return body_nodes(card, label)[0]["action"]["uri"]

    def register_settlements(self, case_id: str, samples):
        with self.store.change() as change:
            case = change.ledger.cases[case_id]
            template, = case.forecasts
            forecasts = []
            for index, (period, predicted, actual, simulated) in enumerate(samples):
                fact = template.fact.model_copy(update={"period": period, "value": predicted})
                # Saved MAPE is deliberately distinct from the values for the median.
                observed = Observation(actual=Decimal(actual), reported_on=date(2027, 3, 4),
                                       checked_at=self.now + timedelta(days=90 + index), entry={})
                settlement = Settlement(observation=observed, ledger_score=LedgerScore(samples=12, mape=66, enough_samples=True),
                                        revenue_backtest=Accuracy(samples=8, mdape=88.09))
                forecasts.append(template.model_copy(update={"fact": fact, "settlement": settlement, "simulated": simulated,
                                                             "locked_at": template.locked_at + timedelta(hours=index)}))
            case.forecasts = tuple(forecasts)

    def test_zero_or_two_valid_samples_show_insufficient_on_card_and_page(self):
        pending = self.ask()
        result = self.approve(pending)
        badge, = body_nodes(result, "預估成績單")
        self.assertEqual(badge["align"], "end")
        self.assertIn("0 次已對帳，誤差中位數 — · 樣本不足", badge["text"])
        url = badge["action"]["uri"]
        self.assertIn("目前沒有已對帳的預估", visit(self.client, url).text)
        case_id = urlsplit(url).path.rsplit("/", 1)[-1]
        self.register_settlements(case_id, [("2027-01", "2", "4", False), ("2027-02", "9", "0", False),
                                            ("2027-03", "4", "4", False)])
        result = self.approve(pending)
        badge, = body_nodes(result, "預估成績單")
        for rendered in (badge["text"], visit(self.client, url).text):
            self.assertIn("3 次已對帳，誤差中位數 25.00% · 樣本不足", rendered)
        self.assertIn("不適用（實際值為零）", visit(self.client, url).text)

    def test_scorecard_lists_missed_and_duplicate_forecasts_and_separates_backtest(self):
        result = self.approve(self.ask(chat="source-chat"), chat="source-chat")
        url = self.url(result, "預估成績單")
        case_id = urlsplit(url).path.rsplit("/", 1)[-1]
        self.register_settlements(case_id, [("2027-01", "1", "4", False), ("2027-02", "3", "4", False),
                                            ("2027-03", "4", "4", False), ("2027-01", "55", "4", False),
                                            ("2027-04", "77", "4", True)])
        other = self.approve(self.ask(chat="unrelated-room"), chat="unrelated-room")
        other_id = urlsplit(self.url(other, "預估成績單")).path.rsplit("/", 1)[-1]
        self.register_settlements(other_id, [("2027-06", "99", "4", False)])
        response = visit(self.client, url).raise_for_status()
        for value in ("3 次已對帳，誤差中位數 25.00%", "鎖定 1 USD/股", "實際 4 USD/股", "75.00%", "鎖定 55 USD/股",
                      "這筆不計入中位數", "2027-03-04", "Nasdaq／Zacks 分析師共識", "Nasdaq／Zacks 財報公布",
                      "營收歷史回測 MdAPE 88.09%", "accuracyReport"):
            self.assertIn(value, response.text)
        for absent in ("樣本不足", "66.00%", "77 USD/股", "99 USD/股", "模擬"):
            self.assertNotIn(absent, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")

    def test_actual_webhook_simulation_badge_is_separate_and_replay_counts_once(self):
        direct = self.approve(self.ask())
        real_url = self.url(direct, "預估成績單")
        case_id = urlsplit(real_url).path.rsplit("/", 1)[-1]
        self.register_settlements(case_id, [("2027-01", "3.5", "5", False)])
        for _ in range(2):
            simulated = self.ask("模擬公布 AVGO")
            badge, = body_nodes(simulated, "預估成績單")
            self.assertIn("預估紀錄（模擬）：1 次已對帳，誤差中位數 8.50% · 樣本不足", badge["text"])
        sim_page = visit(self.client, badge["action"]["uri"]).raise_for_status().text
        self.assertIn("AlphaDesk 預估成績單 · 模擬", sim_page)
        self.assertIn("鎖定 3.66 USD/股", sim_page)
        self.assertIn("實際 4 USD/股", sim_page)
        self.assertIn("本機模擬財報 fixture", sim_page)
        self.assertNotIn("3.5 USD/股", sim_page)
        confirm = self.ask("模擬預測 AVGO")
        sim_result = self.approve(confirm)
        sim_history = visit(self.client, self.url(sim_result, "我的研究清單")).raise_for_status().text
        self.assertIn("我的研究清單 · 模擬", sim_history)
        self.assertEqual(sim_history.count("鎖定預估"), 1)

        real_page = visit(self.client, real_url).raise_for_status().text
        self.assertIn("1 次已對帳，誤差中位數 30.00%", real_page)
        self.assertNotIn("模擬", real_page)
        self.assertNotIn("實際 4 USD/股", real_page)
        self.assertEqual(self.gateway.pushes, [])

    def test_group_repeat_mentions_only_its_previous_same_company_and_reuses_alias(self):
        group = "team-alpha-room"
        previous = self.approve(self.ask(chat=group, member="member-alpha", display_name="林測試"), chat=group)
        url = self.url(previous, "團隊研究清單")
        with self.store.change() as change:
            earlier = next(iter(change.ledger.cases.values()))
            alias = earlier.requester_alias
            # Existing cases can recover their tickers from the reviewed evidence.
            earlier.researched_tickers = ()
        self.now += timedelta(days=2)
        unrelated = self.ask("NVDA 最近的營收是多少？", chat=group, member="different-company")
        self.approve(unrelated, chat=group)
        self.now += timedelta(days=1)
        self.approve(self.ask(chat="team-beta-room", member="member-beta"), chat="team-beta-room")
        repeat = self.approve(self.ask(chat=group, member="member-gamma"), chat=group)
        teaser, = body_nodes(repeat, "團隊研究清單")
        self.assertIn(f"AVGO 這檔 3 天前也研究過（發問者代號 {alias[:8]}）", teaser["text"])
        self.assertIn("當時鎖定的預估是 2027-01 EPS 3.66 USD/股", teaser["text"])
        page = visit(self.client, url).raise_for_status().text
        self.assertIn("團隊研究清單", page)
        self.assertEqual(page.count("發問者代號"), 3)
        self.assertIn("NVDA", page)
        self.assertIn(alias[:8], page)
        for private in ("林測試", "member-alpha", "member-beta", "member-gamma", group, alias):
            self.assertNotIn(private, page + teaser["text"])
        decoded = self.store.read()[0].model_dump_json()
        self.assertNotIn("林測試", decoded)
        self.assertNotIn("member-alpha", decoded)

    def test_group_history_can_find_a_company_previously_covered_only_as_background(self):
        prompt = "博通的客製 ASIC 產業背景是什麼？"
        references, _ = self.research.reports.relevant(prompt, ("AVGO",))
        self.research.model.responses[prompt] = {"plan": {"tickers": ["AVGO"]}, "draft": {
            "coverage": "supported", "claims": [], "comparisons": [], "background": [next(iter(references))],
        }}
        self.approve(self.ask(prompt, chat="background-chat"), chat="background-chat")
        earlier = next(iter(self.store.read()[0].cases.values()))
        self.assertEqual(earlier.researched_tickers, ("AVGO",))
        self.assertFalse(earlier.vetted.evidence)
        result = self.approve(self.ask(chat="background-chat"), chat="background-chat")
        hint, = body_nodes(result, "團隊研究清單")
        self.assertIn("AVGO 這檔 今天稍早也研究過", hint["text"])
        self.assertIn("當時未鎖定預估", hint["text"])

    def test_signed_links_never_change_room_or_work_in_a_customer_scope(self):
        first = self.approve(self.ask(chat="shared-chat"), chat="shared-chat")
        room = self.approve(self.ask(chat="shared-chat", source_type="room"), chat="shared-chat", source_type="room")
        private = self.approve(self.ask())
        group_url = self.url(first, "團隊研究清單")
        room_url = self.url(room, "團隊研究清單")
        private_url = self.url(private, "我的研究清單")
        for url, title in ((group_url, "團隊研究清單"), (room_url, "團隊研究清單"), (private_url, "我的研究清單")):
            response = visit(self.client, url).raise_for_status()
            self.assertIn(title, response.text)
            self.assertEqual(response.text.count("發問者代號"), 1)
            self.assertEqual(visit(self.client, url.replace("/research-history/", "/scorecard/")).status_code, 403)
            self.assertEqual(visit(self.client, url.replace("/research-history/", "/customer/")).status_code, 403)
        self.assertEqual(visit(self.client, group_url.replace(urlsplit(group_url).path, urlsplit(private_url).path)).status_code, 403)
        customer = next(line for line in self.gateway.replies[-1]["text"].splitlines() if "/customer/" in line)
        self.assertEqual(visit(self.client, customer.replace("/customer/", "/research-history/")).status_code, 403)
        self.assertNotIn("發問者代號", visit(self.client, customer).raise_for_status().text)
