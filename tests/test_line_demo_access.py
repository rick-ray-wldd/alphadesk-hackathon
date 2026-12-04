from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import re

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.advisor_tasks import HANDOFF_LIFETIME
from line_advisor.api import LIVE_ORIGIN, OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.combo_review import ReviewedLedger
from line_advisor.demo import post_event, visit
from line_advisor.links import VisitLinks
from line_advisor.open_research import OpenResearch
from line_advisor.research_model import RecordedResearchModel
from line_advisor.segment_focus import demo_focus
from line_advisor.transport import GatewayError, RecordedGateway
from line_advisor.webhook import Webhook
from line_advisor.workflow import HandoffSnapshot

FRIEND_ONE = "U" + "1" * 32
FRIEND_TWO = "U" + "2" * 32


def actions(card):
    return {item["action"]["label"]: item["action"]
            for item in card.get("contents", card).get("footer", {}).get("contents", [])}


class LineDemoAccessTest(unittest.TestCase):
    def setUp(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "live.sqlite3"
        self.store = SQLiteDemoStore(database, ReviewedLedger)
        self.links = VisitLinks(LIVE_ORIGIN, OFFLINE_SIGNER)
        self.gateway = RecordedGateway(push_enabled=True)
        self.model = RecordedResearchModel()
        self.now = datetime(2026, 12, 4, 15, 59, tzinfo=timezone.utc)
        app = create_app(database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=False, clock=lambda: self.now, open_research=OpenResearch(self.model, None),
                         demo_2330=True, segment_lookup=demo_focus, customer_sharing=True)
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8790"))

    def send(self, kind, value="", *, actor=FRIEND_ONE, **options):
        post_event(self.client, kind, value, user_id=actor, **options).raise_for_status()
        return self.gateway.replies[-1]

    def press(self, card, label, *, actor=FRIEND_ONE):
        return self.send("postback", actions(card)[label]["data"], actor=actor)

    def approve_research(self, actor, question="AVGO 最近一季營收多少？"):
        card = self.send("question", question, actor=actor)
        confirmation = actions(card)["確認提供摘要"]["data"]
        case_id = parse_qs(confirmation)["case"][0]
        start = len(self.gateway.replies)
        self.send("postback", confirmation, actor=actor)
        return case_id, self.gateway.replies[start]

    def open_answers(self, actor=FRIEND_ONE):
        brief = self.send("question", "2330", actor=actor)
        factors = self.press(brief, "三題都是", actor=actor)
        return self.press(factors, "填理專的回答", actor=actor)

    def test_friend_can_apply_the_four_local_suggestions_to_an_existing_answer_card(self):
        with patch.object(self.model, "complete", side_effect=AssertionError("demo used a model")) as model:
            self.open_answers()
            with self.store.change() as change:
                key = next(iter(change.ledger.demo_2330))
                session = change.ledger.demo_2330[key]
                analysis = session.content.analysis
                session.content = session.content.model_copy(update={"analysis": analysis.model_copy(update={"suggested_answers": None})})
            # A prompt from the previously issued card still binds this friend's case after restart.
            self.send("postback", f"op=demo_answer_prompt&flow={key}&v=2")
            shown = self.send("question", "我先留這一欄")
            apply = next(part for part in shown["contents"]["footer"]["contents"] if part["style"] == "primary")
            self.assertEqual(apply["action"]["label"], "套用建議答案（示範）")
            other = self.send("postback", apply["action"]["data"], actor=FRIEND_TWO)
            self.assertIn("找不到這筆 2330 示範", str(other))
            result = self.send("postback", apply["action"]["data"], event_id="apply-four")
            self.assertEqual(result["altText"], "理專要判斷")
            self.assertEqual(self.send("postback", apply["action"]["data"], event_id="apply-four"), result)
            fresh = self.open_answers(FRIEND_TWO)
            fresh_key = parse_qs(actions(fresh)["套用建議答案（示範）"]["data"])["flow"][0]
            self.assertEqual(self.press(fresh, "套用建議答案（示範）", actor=FRIEND_TWO)["altText"], "理專要判斷")
            model.assert_not_called()
        ledger, receipts = self.store.read()
        values = ledger.demo_2330[key].advisor_answers
        self.assertEqual(set(values), {"1", "2", "3", "4"})
        self.assertIn("1.07～1.25", values["1"])
        self.assertEqual(values["2"], "我先留這一欄")
        self.assertIn("+35.5%", values["3"])
        self.assertIn("Amkor", values["4"])
        fresh_session = ledger.demo_2330[fresh_key]
        self.assertEqual(tuple(fresh_session.advisor_answers.values()), fresh_session.content.analysis.suggested_answers)
        self.assertEqual(sum(row.kind == "demo_2330_advisor_answer" and row.case_id == key for row in receipts), 4)

    def test_friend_can_type_the_next_blank_or_a_selected_field_without_a_prefix(self):
        with patch.object(self.model, "complete", side_effect=AssertionError("demo used a model")) as model:
            answers = self.open_answers()
            self.open_answers(FRIEND_TWO)
            first = self.send("question", "有", event_id="direct-first")
            self.assertEqual(self.send("question", "有", event_id="direct-first"), first)
            prompt = self.press(answers, "填第 4 欄")
            self.assertEqual(prompt, {"type": "text", "text": "請直接輸入第 4 欄的內容"})
            self.send("question", "待補供給資料")
            self.send("question", "+30.5%")
            filled = self.send("question", "約高 5 個百分點")
            self.assertEqual(self.press(filled, "確認")["altText"], "理專要判斷")
            model.assert_not_called()
        ledger, receipts = self.store.read()
        submitted = next(session for session in ledger.demo_2330.values() if session.phase == "judgment")
        self.assertEqual(submitted.advisor_answers,
                         {"1": "有", "2": "+30.5%", "3": "約高 5 個百分點", "4": "待補供給資料"})
        self.assertTrue(all(not session.advisor_answers for session in ledger.demo_2330.values() if session.phase == "answers"))
        self.assertEqual(sum(row.kind == "demo_2330_advisor_answer" for row in receipts), 4)

    def test_commands_take_priority_over_an_open_answer_card(self):
        with patch.object(self.model, "complete", side_effect=AssertionError("demo used a model")):
            self.open_answers()
            menu = self.send("question", "選單")
            self.assertEqual(menu["contents"]["type"], "carousel")
            self.assertIn("客戶晨報", self.send("question", "晨報")["altText"])
            self.assertIn("交接", self.send("question", "交接 AVGO")["text"])
            self.assertIn("案件代號", self.send("question", "留存")["text"])
            self.assertIn("快速模式", self.send("question", "快速")["text"])
            self.assertIn("試算損益表", self.send("question", "試算")["text"])
            self.assertIn("四個因子", self.send("question", "返回上一步")["altText"])
        ledger, _ = self.store.read()
        self.assertEqual(next(iter(ledger.demo_2330.values())).advisor_answers, {})

    def test_replayed_text_answers_stay_bound_to_the_original_case(self):
        with patch.object(self.model, "complete", side_effect=AssertionError("demo used a model")):
            first = self.open_answers()
            first_key = parse_qs(actions(first)["套用建議答案（示範）"]["data"])["flow"][0]
            old = self.send("question", "舊案的回答", event_id="old-answer")
            self.send("question", "2330 回答 2 舊前綴的回答", event_id="legacy-answer")
            second = self.open_answers()
            second_key = parse_qs(actions(second)["套用建議答案（示範）"]["data"])["flow"][0]
            with self.store.change() as change:
                # One delivery was first accepted before the persistent index existed.
                indexed = change.ledger.demo_2330_text_cases
                self.assertEqual(indexed.pop(next(reversed(indexed))), first_key)
            for event, question in (("old-answer", "舊案的回答"), ("legacy-answer", "2330 回答 2 舊前綴的回答")):
                replay = self.send("question", question, event_id=event)
                self.assertEqual(actions(replay)["套用建議答案（示範）"]["data"], actions(old)["套用建議答案（示範）"]["data"])
            self.send("question", "新案自己的回答", event_id="new-answer")
        ledger, receipts = self.store.read()
        self.assertEqual(ledger.demo_2330[first_key].advisor_answers, {"1": "舊案的回答", "2": "舊前綴的回答"})
        self.assertEqual(ledger.demo_2330[second_key].advisor_answers, {"1": "新案自己的回答"})
        self.assertIn(second_key, ledger.active_demo_2330_by_requester.values())
        self.assertEqual(sum(row.kind == "demo_2330_advisor_answer" for row in receipts), 3)

    def test_webhook_failures_log_once_without_the_original_user_id(self):
        with patch.object(Webhook, "handle", side_effect=RuntimeError(FRIEND_ONE)), self.assertLogs("line_advisor.api", "ERROR") as log:
            response = post_event(self.client, "question", "2330", user_id=FRIEND_ONE)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(len(log.output), 1)
        self.assertNotIn(FRIEND_ONE, log.output[0])
        with patch.object(self.gateway, "reply", side_effect=GatewayError(FRIEND_ONE, status_code=400)), \
             self.assertLogs("line_advisor.webhook", "WARNING") as log:
            post_event(self.client, "question", "選單", user_id=FRIEND_ONE).raise_for_status()
        self.assertEqual(len(log.output), 1)
        self.assertIn("status=400", log.output[0])
        self.assertNotIn(FRIEND_ONE, log.output[0])

    def test_friend_can_run_2330_and_only_operate_their_own_session(self):
        with patch.object(self.model, "complete", side_effect=AssertionError("demo used a model")) as complete:
            menu = self.send("follow")
            self.assertEqual(menu, self.send("question", "選單"))
            demo_button = actions(menu["contents"]["contents"][2])["研究 2330"]
            brief = self.send("postback", demo_button["data"])
            other = self.send("question", "2330", actor=FRIEND_TWO)
            self.assertIn("找不到這筆 2330 示範", str(self.press(brief, "三題都是", actor=FRIEND_TWO)))
            self.assertIn("找不到這筆 2330 示範", str(self.press(other, "三題都是")))
            self.assertIn("找不到這筆 2330 示範", str(self.press(brief, "三題都是", actor=OFFLINE_ACTOR)))

            factors = self.press(brief, "三題都是")
            self.press(factors, "填理專的回答")
            self.send("question", "2330 回答 1 只屬於這位發問者", actor=FRIEND_TWO)
            for number in range(1, 5):
                answers = self.send("question", f"2330 回答 {number} 儲存示範回答")
            judgment = self.press(answers, "確認")
            self.assertIn("找不到這筆 2330 示範", str(self.press(judgment, "全部新增", actor=FRIEND_TWO)))
            result = self.press(judgment, "全部新增")
            report = visit(self.client, actions(result)["開啟研究報告"]["uri"]).raise_for_status().text
            self.assertIn("簡明損益表", report)
            approval = self.press(result, "分享給客戶")
            self.assertIn("找不到這筆 2330 示範", str(self.press(approval, "確認提供摘要", actor=FRIEND_TWO)))
            shared = self.press(approval, "確認提供摘要")
            public = visit(self.client, actions(shared)["開啟客戶簡版"]["uri"]).raise_for_status().text
            self.assertIn("0～66.7 億美元", public)
            self.assertNotIn("簡明損益表</strong>", public)
            complete.assert_not_called()

        ledger, receipts = self.store.read()
        self.assertEqual(len(ledger.active_demo_2330_by_requester), 2)
        self.assertEqual(sorted(session.phase for session in ledger.demo_2330.values()), ["brief", "result"])
        for case in ledger.cases.values():
            self.assertRegex(case.requester_alias, r"^[0-9a-f]{16}$")
            opened = next(row for row in receipts if row.case_id == case.id and row.kind == "demo_2330_opened")
            self.assertIn(case.requester_alias, opened.detail)
        self.assertFalse(any(user in row.model_dump_json() for row in receipts for user in (FRIEND_ONE, FRIEND_TWO)))
        self.assertFalse(self.gateway.pushes)

    def test_old_single_active_case_still_resumes_only_for_its_owner(self):
        brief = self.send("question", "2330")
        factors = self.press(brief, "三題都是")
        self.press(factors, "填理專的回答")
        with self.store.change() as change:
            _, key = change.ledger.active_demo_2330_by_requester.popitem()
            change.ledger.active_demo_2330 = key
        unrelated = self.send("question", "2330 回答 1 嘗試操作其他人的案件", actor=FRIEND_TWO)
        self.assertIn("請先輸入 2330", str(unrelated))
        answer = self.send("question", "2330 回答 1 原發問者仍可繼續填寫")
        self.assertIn("原發問者仍可繼續填寫", str(answer))

    def test_private_focus_and_factor_inputs_remain_separate_when_interleaved(self):
        opening_one = self.send("question", "研究流程 NVDA")
        opening_two = self.send("question", "研究流程 AVGO", actor=FRIEND_TWO)
        blocked = self.press(opening_one, "下一步", actor=FRIEND_TWO)
        self.assertIn("找不到這件研究", blocked["text"])
        self.press(opening_one, "下一步")
        self.press(opening_two, "下一步", actor=FRIEND_TWO)
        first = self.send("question", "資料中心新增訂單如何影響營收？")
        second = self.send("question", "網通晶片新增訂單如何影響營收？", actor=FRIEND_TWO)
        self.assertIn("設定區間", first["altText"])
        self.assertIn("設定區間", second["altText"])
        result_one = self.send("question", "區間 10 20")
        result_two = self.send("question", "區間 30 40", actor=FRIEND_TWO)
        self.assertIn("設定區間", result_one["altText"])
        self.assertIn("設定區間", result_two["altText"])
        ledger, _ = self.store.read()
        self.assertEqual(len(ledger.income_drafts_by_owner), 2)
        stored = {ledger.cases[draft.case_id].segment_focus.ticker: draft.factors[0].low
                  for draft in ledger.income_drafts_by_owner.values()}
        self.assertEqual(stored, {"NVDA": 10, "AVGO": 30})

    def test_live_research_limit_is_per_friend_idempotent_and_resets_at_taipei_midnight(self):
        with patch.object(self.model, "complete", wraps=self.model.complete) as complete:
            for index in range(15):
                answer = self.send("question", "AVGO 最近一季營收多少？", event_id=f"live-research-{index}")
                self.assertNotEqual(answer.get("text"), "今日示範額度已用完")
            used = complete.call_count
            self.assertGreater(used, 0)
            self.send("question", "AVGO 最近一季營收多少？", event_id="live-research-14")
            self.assertEqual(complete.call_count, used)
            denied = self.send("question", "AVGO 最近一季營收多少？", event_id="live-research-15")
            self.assertEqual(denied["text"], "今日示範額度已用完")
            self.assertEqual(complete.call_count, used)
            group = self.send("question", "AVGO 最近一季營收多少？", event_id="group-research",
                              source_type="group", mentionees=[{"isSelf": True}])
            self.assertEqual(group["text"], "今日示範額度已用完")
            self.send("question", "AVGO 最近一季營收多少？", actor=FRIEND_TWO)
            self.assertGreater(complete.call_count, used)
            used = complete.call_count
            self.now += timedelta(minutes=1)
            self.send("question", "AVGO 最近一季營收多少？")
            self.assertGreater(complete.call_count, used)

    def test_global_limit_blocks_request_61_before_the_model_even_for_ray(self):
        with patch.object(self.model, "complete", wraps=self.model.complete) as complete:
            for actor in (FRIEND_ONE, FRIEND_TWO, "U" + "3" * 32, "U" + "4" * 32):
                for _ in range(15):
                    reply = self.send("question", "AVGO 最近一季營收多少？", actor=actor)
                    self.assertNotEqual(reply.get("text"), "今日示範額度已用完")
            used = complete.call_count
            self.assertGreater(used, 0)
            for actor in ("U" + "5" * 32, OFFLINE_ACTOR):
                denied = self.send("question", "AVGO 最近一季營收多少？", actor=actor)
                self.assertEqual(denied["text"], "今日示範額度已用完")
            self.assertEqual(complete.call_count, used)

    def test_friend_approvals_and_line_summaries_exclude_other_friends_and_ray(self):
        actor_ids = (FRIEND_ONE, FRIEND_TWO, OFFLINE_ACTOR)
        case_ids = {}
        with patch.object(self.gateway, "push_to_ray", side_effect=AssertionError("live push")) as push:
            for index, actor in enumerate(actor_ids, 1):
                card = self.send("question", f"AVGO 最近一季營收多少？核對紀錄 {index}", actor=actor)
                confirmation = actions(card)["確認提供摘要"]["data"]
                case_ids[actor] = parse_qs(confirmation)["case"][0]
                guest = FRIEND_ONE if actor != FRIEND_ONE else FRIEND_TWO
                stolen = self.send("postback", confirmation, actor=guest)
                self.assertEqual(stolen["text"], "找不到這張確認卡。")
                self.send("postback", confirmation, actor=actor)
            for index, actor in enumerate(actor_ids, 1):
                own_case = case_ids[actor]
                for other, other_case in case_ids.items():
                    if other != actor:
                        blocked = self.send("question", f"留存 {other_case}", actor=actor)
                        self.assertEqual(blocked["text"], "找不到這件研究。")
                audit_card = self.send("question", f"留存 {own_case}", actor=actor)
                handoff = self.send("question", "交接 AVGO", actor=actor)
                if actor == OFFLINE_ACTOR:
                    audit_url = actions(audit_card)["開啟稽核時間軸"]["uri"]
                    audit_page = visit(self.client, audit_url).raise_for_status().text
                    proof = re.search(r'href="([^"]+/retention/[^"]+)"', audit_page)[1].replace("&amp;", "&")
                    export = visit(self.client, proof).raise_for_status().json()
                    self.assertEqual(export["case_id"], own_case)
                    self.assertIn(f"核對紀錄 {index}", export["question"])
                    self.assertTrue(all(receipt["case_id"] == own_case for receipt in export["receipts"]))
                    handoff_text = visit(self.client, actions(handoff)["開啟交接頁"]["uri"]).raise_for_status().text
                else:
                    self.assertEqual(audit_card["altText"], "研究留存摘要")
                    self.assertIn(own_case, str(audit_card))
                    self.assertFalse(actions(audit_card))
                    self.assertFalse(actions(handoff))
                    handoff_text = str(handoff)
                self.assertIn(own_case[:12], handoff_text)
                for other, other_case in case_ids.items():
                    if other != actor:
                        self.assertNotIn(other_case[:12], handoff_text)
                self.assertIn("客戶晨報", self.send("question", "晨報", actor=actor)["altText"])
            push.assert_not_called()

    def test_existing_friend_web_links_cannot_open_or_submit_sensitive_pages(self):
        case_id, result = self.approve_research(FRIEND_ONE)
        state, _ = self.store.read()
        handoff_id = "a" * 32
        snapshot = HandoffSnapshot(title="未公開交接文字", created_at=self.now, simulated=False, entries=(),
                                   followups=("內部追蹤",), owner_alias=state.cases[case_id].requester_alias)
        with self.store.change() as change:
            change.ledger.handoffs[handoff_id] = snapshot
        before = self.store.read()
        deep = self.links.issue("deep-research", case_id)
        request = urlsplit(deep)
        data = {"step": "1", "ticker": "AVGO", "question": "最近一季營收如何？", "metric": "營收", "unit": "USD"}
        with patch("line_advisor.combo_routes.DeepResearch", side_effect=AssertionError("guest editor was invoked")):
            get = visit(self.client, deep)
            post = self.client.post(f"{request.path}?{request.query}", data=data, headers={"Origin": LIVE_ORIGIN})
            for response in (get, post):
                self.assertEqual(response.status_code, 403)
                self.assertIn("示範版：深度研究請在 LINE 對話中完成", response.text)
                self.assertIn("回到 LINE", response.text)
                self.assertNotIn("<form", response.text)

        for scope in ("audit", "audit-retention", "retention", "compliance"):
            with self.subTest(scope=scope):
                response = visit(self.client, self.links.issue(scope, case_id))
                self.assertEqual(response.status_code, 403)
                self.assertIn("留存摘要請在 LINE 對話中查看", response.text)
                self.assertNotIn(case_id, response.text)
        downloadable = self.links.issue("retention", case_id) + "&format=html"
        self.assertNotIn("content-disposition", visit(self.client, downloadable).headers)
        handoff = visit(self.client, self.links.issue("handoff", handoff_id, expires_at=self.now + HANDOFF_LIFETIME))
        self.assertEqual(handoff.status_code, 403)
        self.assertIn("交接摘要請在 LINE 對話中查看", handoff.text)
        self.assertNotIn(snapshot.title, handoff.text)
        report = visit(self.client, actions(result)["開啟研究報告"]["uri"])
        self.assertEqual(report.status_code, 200)
        self.assertNotIn("<form", report.text)
        self.assertEqual(self.store.read(), before)

        audit = actions(result)["查看留存摘要"]
        self.assertEqual(audit["type"], "postback")
        borrowed = self.send("postback", audit["data"], actor=FRIEND_TWO)
        self.assertEqual(borrowed["text"], "找不到這件研究。")
        self.assertEqual(self.send("postback", audit["data"])["altText"], "研究留存摘要")

    def test_ray_can_still_read_the_editor_and_submit_the_first_step(self):
        case_id, result = self.approve_research(OFFLINE_ACTOR)
        deep = actions(result)["深度研究"]["uri"]
        self.assertIn("<form", visit(self.client, deep).raise_for_status().text)
        target = urlsplit(deep)
        response = self.client.post(f"{target.path}?{target.query}", follow_redirects=False,
                                    headers={"Origin": LIVE_ORIGIN, "Host": "127.0.0.1:8790"},
                                    data={"step": "1", "ticker": "AVGO", "question": "最近一季營收如何？",
                                          "metric": "營收", "unit": "USD"})
        self.assertEqual(response.status_code, 303, response.text)
        self.assertIn("最近一季營收如何？", visit(self.client, deep).raise_for_status().text)
        self.assertEqual(visit(self.client, self.links.issue("retention", case_id)).status_code, 200)

