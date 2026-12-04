import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.combo_review import ReviewedLedger
from line_advisor.deep_research import DeepResearch
from line_advisor.demo import post_event, visit
from line_advisor.income_cards import CHANGED_COLOR, consensus_line
from line_advisor.income_data import matching_consensus, native_consensus
from line_advisor.open_research import OpenResearch
from line_advisor.research_model import RecordedResearchModel
from line_advisor.segment_focus import ATTRIBUTION, demo_focus, native_focus
from line_advisor.transport import RecordedGateway


def actions(card: dict) -> dict:
    contents = card["contents"]
    return {item["action"]["label"]: item["action"] for region in ("body", "footer")
            for item in contents.get(region, {}).get("contents", []) if item.get("action")}


class ResearchFlowTest(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(self.enterContext(TemporaryDirectory()))
        self.gateway = RecordedGateway(push_enabled=False)
        self.database = self.scratch / "qa.sqlite3"
        self.model = RecordedResearchModel()
        self.client = self.enterContext(TestClient(create_app(
            self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
            offline=True, open_research=OpenResearch(self.model, None), segment_lookup=demo_focus,
        )))
        self.store = SQLiteDemoStore(self.database, ReviewedLedger)

    def send(self, operation, data, **kwargs):
        post_event(self.client, operation, data, **kwargs).raise_for_status()
        return self.gateway.replies[-1]

    def choose_topic(self, text="研究流程 NVDA"):
        focus = self.send("question", text)
        return self.send("postback", actions(focus)["下一步"]["data"])

    def press(self, card, label, **options):
        return self.send("postback", actions(card)[label]["data"], **options)

    def finish_factors(self):
        for values in ("1.5億 2.5億", "50% 80%", "40% 60%"):
            self.send("question", f"區間 {values}")
        return self.send("question", "區間 25% 35%")

    def test_required_greater_than_twenty_cannot_be_unchecked_and_exact_twenty_is_optional(self):
        card = self.send("question", "研究流程 NVDA")
        self.assertIn("占比超過 20%，必看", str(card))
        self.assertIn("20.0%", str(card))
        self.assertIn(ATTRIBUTION, str(card))
        self.assertNotIn("勾選第 1 項", actions(card))
        key = parse_qs(actions(card)["下一步"]["data"])["flow"][0]
        forced = self.send("postback", urlencode({"op": "focus_pick", "flow": key, "v": "0:0"}))
        self.assertIn("已勾選 資料中心", str(forced))
        picked = self.send("postback", actions(card)["勾選第 2 項"]["data"])
        self.assertIn("已勾選 遊戲", str(picked))
        self.send("postback", actions(picked)["取消第 2 項"]["data"])
        ledger, _ = self.store.read()
        self.assertEqual(ledger.research_focus[key].focus.names, ("資料中心",))

    def test_selected_segment_reaches_the_signed_deep_research_and_audit(self):
        card = self.send("question", "研究流程 NVDA 最近一季營收和毛利率？")
        picked = self.send("postback", actions(card)["勾選第 3 項"]["data"])
        topic = self.press(picked, "下一步")
        self.assertIn("資料中心、專業視覺", str(topic))
        self.press(topic, "營收與成長")
        result = self.press(self.finish_factors(), "確認")
        confirmation = self.press(result, "分享給客戶")
        ledger, receipts = self.store.read()
        case = next(iter(ledger.cases.values()))
        self.assertEqual(case.segment_focus.names, ("資料中心", "專業視覺"))
        self.assertTrue(any(row.kind == "segment_focus_selected" for row in receipts))
        audit = next(button["uri"] for button in actions(confirmation).values() if button["type"] == "uri")
        self.assertIn(ATTRIBUTION, visit(self.client, audit).raise_for_status().text)
        confirm = next(button["data"] for button in actions(confirmation).values() if button["type"] == "postback")
        result = self.send("postback", confirm)
        page = visit(self.client, actions(result)["深度研究"]["uri"]).raise_for_status().text
        self.assertIn("資料中心、專業視覺", page)

    def test_missing_segment_book_is_explicit_and_native_file_is_read_only(self):
        card = self.send("question", "研究流程 AVGO")
        self.assertIn("Domain Alpha 分部資料不足", str(card))
        self.assertNotIn("年增", str(card))
        fixture = Path(__file__).parents[1] / "line_advisor/fixtures/research-flow/segments.json"
        file = self.scratch / "NVDA" / "case.json"
        file.parent.mkdir()
        file.write_text(json.dumps({"ticker": "NVDA", "evidence": [], "segments": json.loads(fixture.read_text())["NVDA"]}))
        before = file.read_bytes()
        self.assertEqual(native_focus("NVDA", self.scratch), demo_focus("NVDA"))
        self.assertEqual(file.read_bytes(), before)

    def test_one_news_sentence_in_line_becomes_an_unverified_core_question(self):
        topic = self.choose_topic()
        self.assertIn("新消息／預期差", str(topic))
        news = "剛接到 2 億大單，對明年營收／毛利的影響？"
        factor = self.send("question", news, event_id="news")
        self.assertIn("③", str(factor))
        self.assertIn(news, str(factor))
        self.send("question", news, event_id="news")
        ledger, receipts = self.store.read()
        self.assertEqual(len(ledger.cases), 1)
        case = next(iter(ledger.cases.values()))
        self.assertEqual(case.question, news)
        self.assertEqual(case.question_kind, "news")
        self.assertEqual(sum(row.kind == "core_news_question" for row in receipts), 1)
        self.assertIsNone(case.prepared)

    def test_signed_deep_page_can_save_a_news_topic_without_metric_or_unit(self):
        self.choose_topic()
        news = "資料中心新接大單，明年營收與毛利會怎麼變？"
        self.send("question", news)
        confirmation = self.press(self.press(self.finish_factors(), "確認"), "分享給客戶")
        confirm = next(button["data"] for button in actions(confirmation).values() if button["type"] == "postback")
        result = self.send("postback", confirm)
        link = actions(result)["深度研究"]["uri"]
        page = visit(self.client, link).raise_for_status().text
        self.assertIn('value="news" selected', page)
        self.assertIn(news, page)
        parts = urlsplit(link)
        response = self.client.post(f"{parts.path}?{parts.query}", data={
            "step": "1", "ticker": "NVDA", "question_kind": "news", "question": news,
        })
        self.assertEqual(response.status_code, 200)
        ledger, _ = self.store.read()
        step = DeepResearch(self.database, next(iter(ledger.cases.values()))).progress()
        self.assertEqual(step.step, 2)
        self.assertEqual(step.question["question"], news)
        self.assertIn("新消息／預期差", step.question["definition"])

    def test_income_table_marks_only_the_changed_business_and_records_exact_deltas(self):
        self.choose_topic()
        prompt = self.send("question", "剛接到 2 億大單，對明年營收和毛利的影響？")
        self.assertIn("訂單金額", str(prompt))
        self.assertIn("接受建議區間", actions(prompt))
        self.assertIn("理專提交的待驗證消息", str(prompt))
        self.assertIn("本公司可認列比例", str(self.send("question", "區間 1.5億 2.5億")))
        self.assertIn("明年認列比重", str(self.send("question", "區間 50% 80%")))
        self.assertIn("增量毛利率", str(self.send("question", "區間 40% 60%")))
        review = self.send("question", "區間 25% 35%", event_id="factor-four")
        self.assertEqual(review["altText"], "④ 假設確認")
        before, _ = self.store.read()
        self.assertFalse(next(iter(before.cases.values())).income_scenarios)
        result = self.press(review, "確認", event_id="income")
        self.assertTrue(result["altText"].startswith("研究情境：情報若屬實，"))
        body = result["contents"]["body"]["contents"]
        marked = [part for part in body if part.get("color") == CHANGED_COLOR]
        self.assertEqual(len(marked), 1)
        self.assertIn("資料中心營收\n情報量化：+3,000.00 萬 USD（+30,000,000）～+1.20 億 USD（+120,000,000）", marked[0]["text"])
        self.assertIn("（+7,500,000）～+4,200.00 萬 USD（+42,000,000）", str(result))
        self.assertIn("還查不到的數字", str(result))
        self.assertIn("無共識", str(result))
        for disallowed in ("目標價", "股價", "買進"):
            self.assertNotIn(disallowed, str(result))
        self.press(review, "確認", event_id="income")
        ledger, receipts = self.store.read()
        saved = next(iter(next(iter(ledger.cases.values())).income_scenarios.values()))
        self.assertEqual(saved.affected_line, "資料中心營收")
        self.assertEqual((saved.delta_low, saved.delta_high), (Decimal(30_000_000), Decimal(120_000_000)))
        self.assertEqual((saved.gross_delta_low, saved.gross_delta_high), (Decimal(7_500_000), Decimal(42_000_000)))
        self.assertEqual(set(saved.factors[0].model_dump()), {"name", "unit", "low", "high", "suggested_low", "suggested_high", "source"})
        self.assertEqual(sum(row.kind == "income_scenario_checked" for row in receipts), 1)
        self.assertEqual(sum(row.kind == "income_factor_checked" for row in receipts), 4)

    def test_consensus_requires_nasdaq_zacks_matching_date_metric_and_currency(self):
        quote = {"metric": "revenue", "period": "2027-10", "value": 100, "unit": "USD", "date": "2026-12-04",
                 "sourceType": "sellside", "sourceName": "Nasdaq／Zacks", "url": "https://www.nasdaq.com/test"}
        candidates = [{**quote, "period": "2027-09", "metric": "grossProfit"}, {**quote, "unit": "TWD"},
                      {**quote, "metric": "eps"}, {**quote, "url": "https://www.nasdaq.com.example.org/"}, quote]
        found = matching_consensus(candidates, "2027-10", "USD")
        self.assertEqual(list(found), ["revenue"])
        self.assertNotIn("差距超過", consensus_line(Decimal(90), Decimal(110), found["revenue"]))
        self.assertIn("整段差距超過 10%", consensus_line(Decimal(85), Decimal(89), found["revenue"]))
        self.assertIn("部分區間差距超過 10%", consensus_line(Decimal(99), Decimal(111), found["revenue"]))
        self.assertIn("無共識", consensus_line(Decimal(100), Decimal(110), found.get("grossProfit")))
        path = self.scratch / "NVDA" / "case.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"ticker": "NVDA", "evidence": candidates}))
        self.assertEqual(native_consensus("NVDA", "2027-10", "USD", self.scratch), found)

    def test_income_input_rejects_invalid_margin_and_ordinary_group_cannot_open_it(self):
        topic = self.choose_topic()
        order = self.press(topic, "營收與成長")
        operation = actions(order)["改選業務"]["data"]
        denied = self.send("postback", operation, source_type="group")
        self.assertIn("請由理專在官方帳號私訊試算", denied["text"])
        choices = self.send("postback", operation)
        order = self.send("postback", actions(choices)["資料中心"]["data"])
        self.assertIn("目前無可採用的建議區間", str(order))
        self.assertNotIn("接受建議區間", actions(order))
        share = self.send("question", "區間 1億 2億")
        invalid = self.send("question", "區間 45% 101%")
        self.assertIn("0% 和 100%", invalid["text"])
        accept = actions(share)["接受建議區間"]["data"]
        advanced = self.send("postback", accept, event_id="accept-range")
        repeated = self.send("postback", accept, event_id="accept-range")
        self.assertEqual(advanced, repeated)
        self.assertIn("明年認列比重", str(advanced))
        ledger, _ = self.store.read()
        self.assertFalse(next(iter(ledger.cases.values())).income_scenarios)
        self.assertEqual(ledger.income_draft.stage, 2)

    def test_default_flow_waits_for_each_gate_and_back_edit_and_lock_are_explicit(self):
        focus = self.send("question", "NVDA")
        self.assertTrue(focus["altText"].startswith("①"))
        ledger, receipts = self.store.read()
        case = next(iter(ledger.cases.values()))
        self.assertIsNone(case.prepared)
        self.assertEqual([row.kind for row in receipts], ["research_flow_opened"])
        topic = self.press(focus, "下一步")
        self.assertEqual(set(actions(topic)), {"營收與成長", "交付與認列", "業務組合與毛利", "用我的情報", "返回上一步"})
        self.assertTrue(self.press(topic, "返回上一步")["altText"].startswith("①"))
        self.press(self.press(focus, "下一步"), "業務組合與毛利")
        review = self.finish_factors()
        edit = self.press(review, "改第 3 項")
        self.assertIn("明年認列比重", edit["altText"])
        revised = self.send("question", "區間 45% 55%")
        result = self.press(revised, "確認")
        locked = self.press(result, "鎖定預估")
        self.assertIn("已鎖定", str(locked))
        self.assertEqual(self.press(locked, "返回上一步")["altText"], "④ 假設確認")
        ledger, receipts = self.store.read()
        active = ledger.cases[case.id]
        self.assertEqual(len(active.locked_income), 1)
        self.assertIsNone(active.published)
        self.assertTrue(any(row.kind == "income_assumptions_confirmed" for row in receipts))
        self.assertTrue(any(row.kind == "income_scenario_locked" for row in receipts))

    def test_quick_mode_still_opens_the_ordinary_approval_card(self):
        card = self.send("question", "快速 NVDA")
        self.assertEqual(card["altText"], "研究摘要待確認")
        self.assertNotIn("營收與成長", actions(card))
