import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.combo_review import ReviewedLedger
from line_advisor.demo import post_event, visit
from line_advisor.feature_menu import FEATURES
from line_advisor.local_whisper import LocalWhisper
from line_advisor.open_research import OpenResearch
from line_advisor.research_model import RecordedResearchModel
from line_advisor.segment_focus import demo_focus
from line_advisor.transport import RecordedGateway
from line_advisor.tsmc_demo_data import FIXTURE, MEETING_ID, VOICE_ID, DemoContent
from line_advisor.voice_research import VoiceResearch, demo_download


def buttons(message):
    return {node["action"]["label"]: node["action"] for node in message["contents"].get("footer", {}).get("contents", [])}


class TsmcDemoTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.gateway = RecordedGateway(push_enabled=False)
        db = work / "tsmc.sqlite"
        self.store = SQLiteDemoStore(db, ReviewedLedger)
        self.client = self.enterContext(TestClient(create_app(
            db, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR, offline=True,
            open_research=OpenResearch(RecordedResearchModel(), None), segment_lookup=demo_focus,
            voice_download=demo_download, demo_2330=True,
        )))

    def send(self, operation, value="", **options):
        post_event(self.client, operation, value, **options).raise_for_status()
        return self.gateway.replies[-1]

    def press(self, message, label):
        return self.send("postback", buttons(message)[label]["data"])

    def test_2330_flow_fills_four_answers_and_uses_teammate_analysis_and_signed_customer_copy(self):
        brief = self.send("question", "2330")
        self.assertIn("三題都是", buttons(brief))
        self.assertTrue(all(f"Q{index} 我有自己的選項" in buttons(brief) for index in range(1, 4)))
        self.assertIn("你要決定的三件事", str(brief))
        report_url = buttons(brief)["開啟研究報告"]["uri"]
        factors = self.press(brief, "三題都是")
        self.assertIn("原文未列模型上緣", str(factors))
        self.press(factors, "填理專的回答")
        for slot, answer in enumerate(("缺口仍在", "採用 30.5%", "差距在非 AI HPC", "確認前再核對交付時程"), 1):
            review = self.send("question", f"2330 回答 {slot} {answer}")
        self.assertEqual(review["altText"], "我的回答（理專填）")
        result = self.press(review, "確認")
        marked = [row for row in result["contents"]["body"]["contents"] if row.get("color") == "#9B2525"]
        self.assertEqual(len(marked), 1)
        self.assertIn("情報量化", marked[0]["text"])
        state, _ = self.store.read()
        session = next(iter(state.demo_2330.values()))
        self.assertEqual(session.phase, "result")
        self.assertEqual(len(session.advisor_answers), 4)
        report = visit(self.client, report_url).raise_for_status().text
        for expected in ("+21%", "+42%", "+30.5%", "2,298", "7.31", "1.07", "1.25", "+35.5%", "+24%～+42%", "示範資料"):
            self.assertIn(expected, report)
        for excluded in ("136.69", "145.69", "149.95", "EPS", "花旗", "目標價"):
            self.assertNotIn(excluded, report)
        confirm = self.press(result, "分享給客戶")
        self.assertEqual(confirm["altText"], "客戶簡版待確認")
        customer = self.press(confirm, "確認提供摘要")
        public_url = buttons(customer)["開啟客戶簡版"]["uri"]
        public = visit(self.client, public_url).raise_for_status().text
        self.assertEqual(public.count('<figure class="metric">'), 1)
        self.assertIn("情報若屬實，2027 年營收影響區間", public)
        self.assertIn("本摘要不構成投資建議", public)
        for excluded in ("你要決定的三件事", "同業倍數", "確認前再核對交付時程", "35.5", "股價", "EPS"):
            self.assertNotIn(excluded, public)
        self.assertEqual(visit(self.client, public_url.replace("/tsmc-customer/", "/tsmc-brief/")).status_code, 403)
        self.assertFalse(self.gateway.pushes)

    def test_each_advisor_answer_is_required_and_duplicate_replies_keep_one_receipt(self):
        case = self.send("question", "2330")
        factors = self.press(case, "三題都是")
        answers = self.press(factors, "填理專的回答")
        self.assertNotIn("確認", buttons(answers))
        prompt = self.press(answers, "填第 1 欄")
        self.assertIn("2330 回答 1", str(prompt))
        for _ in range(2):
            partial = self.send("question", "2330 回答 1 2027 年仍有缺口", event_id="answer-one")
        self.assertNotIn("確認", buttons(partial))
        ledger, receipts = self.store.read()
        session = next(iter(ledger.demo_2330.values()))
        self.assertEqual(session.phase, "answers")
        self.assertEqual(session.advisor_answers, {"1": "2027 年仍有缺口"})
        self.assertEqual(sum(event.kind == "demo_2330_advisor_answer" for event in receipts), 1)

    def test_team_fixture_rejects_reversed_ranges_and_has_no_old_comparisons_or_person_names(self):
        raw = FIXTURE.read_text()
        doc = DemoContent.model_validate_json(raw)
        self.assertEqual(len(doc.analysis.factors), 4)
        self.assertEqual(len(doc.analysis.answer_fields), 4)
        for excluded in ("EPS", "Eric", "魏哲家", "黃仁昭", "![["):
            self.assertNotIn(excluded, raw)
        broken = json.loads(raw)
        broken["analysis"]["growth_high"] = "20"
        with self.assertRaisesRegex(ValidationError, "ranges are out of order"):
            DemoContent.model_validate(broken)

    def test_other_tickers_keep_the_existing_behavior_and_demo_is_private(self):
        before = self.send("question", "NVDA")
        self.assertIn("勾選重點業務", before["altText"])
        post_event(self.client, "question", "2330", source_type="group", user_id="group-user").raise_for_status()
        state, _ = self.store.read()
        self.assertFalse(state.demo_2330)

    @unittest.skipUnless(LocalWhisper.configured().available(), "requires local Whisper large-v3-turbo")
    def test_short_and_meeting_fixtures_run_through_real_local_whisper(self):
        with patch("line_advisor.research_model.request_json", side_effect=AssertionError("network model")):
            initial = self.send("postback", "op=research")
            self.assertIn("🎙 語音", str(initial.get("quickReply")))
            voice_hint = self.send("postback", "op=demo_voice")
            self.assertIn("請直接傳語音，我會在本機轉成文字", str(voice_hint))
            short = self.send("audio", VOICE_ID)
            transcript = self.gateway.replies[-2]
            self.assertIn("我聽到的是", transcript["altText"])
            self.assertIn("大單", str(transcript))
            self.assertIn("2330", short["altText"])
            self.assertIn("三題都是", buttons(short))
            meeting = self.send("audio", MEETING_ID)
            self.assertIn("候選題", meeting["altText"])
            choices = buttons(meeting)
            self.assertGreaterEqual(len(choices), 2)
            self.assertLessEqual(len(choices), 3)
            selected = self.press(meeting, next(iter(choices)))
            self.assertIn("理專選定", str(selected))
        ledger, receipts = self.store.read()
        self.assertEqual(len(ledger.demo_2330), 2)
        self.assertTrue(all(job.message_id is None for job in ledger.voice_jobs.values()))
        self.assertTrue(any("本機逐字稿 SHA-256" in item.detail for item in receipts))
        self.assertFalse(self.gateway.pushes)

    def test_audio_wait_is_bounded_and_returns_processing_card_if_not_ready(self):
        observed = []

        def fast_timeout(voice, key, timeout):
            observed.append(timeout)
            return voice.get(key)

        with patch.object(VoiceResearch, "await_local", fast_timeout):
            answer = self.send("audio", VOICE_ID)
        self.assertEqual(observed, [18])
        self.assertEqual(answer["altText"], "轉寫中")
        self.assertIn("查看錄音摘要", buttons(answer))

    def test_feature_menu_and_rich_menu_fixture_share_four_existing_actions(self):
        menu = self.send("question", "選單")
        self.assertEqual(menu, self.send("follow"))
        bubbles = menu["contents"]["contents"]
        actions_in_menu = [bubble["footer"]["contents"][0]["action"]["data"] for bubble in bubbles]
        expected = [f"op={feature[3]}" for feature in FEATURES]
        self.assertEqual(actions_in_menu, expected)
        saved = Path(__file__).resolve().parents[1] / "line_advisor/fixtures/rich-menu-v2.json"
        self.assertEqual([area["action"]["data"] for area in json.loads(saved.read_text())["areas"]], expected)
        outputs = [self.send("postback", data) for data in actions_in_menu]
        for output, check in zip(outputs, ("請直接傳語音", "2330 情報", "研究報告卡", "交接 2454"), strict=True):
            self.assertIn(check, str(output))
