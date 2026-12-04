from copy import deepcopy
from io import BytesIO
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.request import ProxyHandler

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app, fixture_packet, live_research
from line_advisor.demo import action, post_event, visit
from line_advisor.domain_alpha import DomainAlpha, MarketTool, SNAPSHOT_TICKERS, ToolUnavailable, load_snapshot
from line_advisor.links import display_time
from line_advisor.open_research import OpenResearch, ResearchPlan
from line_advisor.organism import OrganismReports, REPORTS_URL
from line_advisor.research import DISCLAIMER
from line_advisor.research_model import AnthropicResearchModel, HAIKU, ModelUnavailable, OpenAIResearchModel, RecordedResearchModel, SONNET
from line_advisor.transport import GatewayError, NoRedirect, RecordedGateway
from line_advisor.workflow import AdvisorLedger

AVGO_PROMPT = "AVGO 最近兩季營收怎麼變化？也想知道客製 ASIC 的產業背景。"
CPO_PROMPT = "可插拔光模組和 CPO 在供應鏈上有什麼差別？"


class OpenResearchTest(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(TemporaryDirectory()))
        self.database = scratch / "line.sqlite3"
        self.gateway = RecordedGateway()
        self.model = RecordedResearchModel()
        self.reports = OrganismReports()
        self.tool = Mock(spec=MarketTool)
        self.tool.fetch.side_effect = ToolUnavailable
        self.store = SQLiteDemoStore(self.database, AdvisorLedger)
        self.second_reviewer = None

    def client(self):
        research = OpenResearch(self.model, self.tool, reports=self.reports, second_reviewer=self.second_reviewer)
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER,
                         ray_user_id=OFFLINE_ACTOR, offline=True, open_research=research)
        return self.enterContext(TestClient(app))

    def test_private_question_uses_snapshot_and_keeps_push_behind_ray_confirmation(self):
        client = self.client()
        post_event(client, "question", AVGO_PROMPT).raise_for_status()
        self.tool.fetch.assert_called_once_with("AVGO")
        self.assertEqual(self.gateway.pushes, [])
        case = next(iter(self.store.read()[0].cases.values()))
        self.assertIsNone(case.published)
        card = self.gateway.replies[-1]
        notice = f"AVGO 快照 {display_time(load_snapshot('AVGO').fetched_at)}"
        self.assertIn(notice, json.dumps(card, ensure_ascii=False))
        confirm = action(card, "postback")["data"]
        post_event(client, "postback", confirm, user_id="demo-other-user").raise_for_status()
        self.assertEqual(self.gateway.pushes, [])
        post_event(client, "postback", confirm).raise_for_status()
        result = self.gateway.replies[-1]
        display = json.dumps(result, ensure_ascii=False)
        self.assertIn("295.91 億 USD（29,591,000,000）〔R01〕", display)
        self.assertIn("〔R01〕高於〔R06〕", display)
        self.assertIn(notice, display)
        self.assertIn(DISCLAIMER, display)
        citation = "有機體研究報告集（zyaoceng，AVGO 博通個股研究，2026-08-22）"
        self.assertIn(citation, display)
        self.assertIn(REPORTS_URL, display)
        report = visit(client, action(result, "uri")["uri"]).raise_for_status().text
        self.assertIn(f'<a href="{REPORTS_URL}">{citation}</a>', report)
        self.assertIn(DISCLAIMER, report)
        self.assertIn("295.91 億 USD（29,591,000,000）", report)
        self.assertIn("https://data.sec.gov/api/xbrl/companyfacts/CIK0001730168.json", report)
        self.assertEqual(len(self.gateway.pushes), 1)

    def test_group_industry_question_checks_signature_and_replies_without_push(self):
        self.gateway.push_enabled = False
        client = self.client()
        question = f"@理專 {CPO_PROMPT}"
        body, signed = fixture_packet("question", question, source_type="group", user_id="offline-group-user",
                                      mentionees=[{"index": 0, "length": 3, "isSelf": True}])
        self.assertEqual(client.post("/line/webhook", content=body, headers={"X-Line-Signature": "invalid"}).status_code, 401)
        self.assertEqual(self.store.read()[1], [])
        client.post("/line/webhook", content=body, headers={"X-Line-Signature": signed}).raise_for_status()
        self.tool.fetch.assert_not_called()
        card = self.gateway.replies[-1]
        confirm = action(card, "postback")["data"]
        post_event(client, "postback", confirm, source_type="group", user_id="offline-group-user").raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["text"], "只有理專本人能核准")
        self.assertEqual(self.gateway.pushes, [])
        post_event(client, "postback", confirm, source_type="group").raise_for_status()
        result = self.gateway.replies[-1]
        self.assertIn("有機體研究報告集（zyaoceng，光通訊，2026-07-26）", json.dumps(result, ensure_ascii=False))
        report = visit(client, action(result, "uri")["uri"]).raise_for_status().text
        self.assertIn("產業背景", report)
        self.assertNotIn("數字出處", report)
        self.assertEqual(self.gateway.pushes, [])

    def test_numeric_hallucinations_missing_sources_and_promotional_output_are_blocked(self):
        client = self.client()
        template = deepcopy(self.model.responses[AVGO_PROMPT]["draft"])
        invalid = {
            "fabricated": {"claims": [{**template["claims"][0], "value": "99999999"}]},
            "report-as-financial-source": {"claims": [{**template["claims"][0], "source": REPORTS_URL}]},
            "missing-source": {"claims": [{"ref": "R01", "value": "29591000000"}]},
            "recommendation": {"extra": "建議買進，保證獲利"},
            "false-comparison": {"comparisons": [{"left": "R01", "right": "R06", "relation": "below"}]},
        }
        for event_id, edit in invalid.items():
            with self.subTest(event_id=event_id):
                self.model.responses[AVGO_PROMPT]["draft"] = {**template, **edit}
                post_event(client, "question", AVGO_PROMPT, event_id=event_id).raise_for_status()
                self.assertIn("無法產出通過覆核", self.gateway.replies[-1]["text"])
        ledger, receipts = self.store.read()
        for case in ledger.cases.values():
            self.assertIsNone(case.confirmation)
            self.assertIsNone(case.published)
        self.assertEqual(sum(receipt.kind == "review_returned" for receipt in receipts), 2 * len(invalid))
        self.assertNotIn("建議買進", ledger.model_dump_json())
        self.assertEqual(self.gateway.pushes, [])

    def test_fresh_tool_data_supports_more_tickers_than_the_snapshot_set(self):
        prompt = "AAPL 最近一季營收？"
        payload = load_snapshot("AVGO")
        fact = payload.facts[0].model_copy(update={"url": "https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json"})
        self.tool.fetch.side_effect = None
        self.tool.fetch.return_value = payload.model_copy(update={"ticker": "AAPL", "facts": (fact,)})
        self.model.responses[prompt] = {"plan": {"tickers": ["AAPL"]}, "draft": {
            "coverage": "supported", "claims": [{"ref": "R01", "value": fact.value, "source": fact.url}],
            "comparisons": [], "background": [],
        }}
        client = self.client()
        post_event(client, "question", prompt, event_id="apple").raise_for_status()
        self.tool.fetch.assert_called_once_with("AAPL")
        card = self.gateway.replies[-1]
        self.assertNotIn("快照", json.dumps(card, ensure_ascii=False))
        self.assertIn("AAPL", json.dumps(card, ensure_ascii=False))
        post_event(client, "question", prompt, event_id="apple").raise_for_status()
        self.tool.fetch.assert_called_once_with("AAPL")

    def test_confirm_rechecks_prepared_values_against_stored_evidence(self):
        client = self.client()
        post_event(client, "question", AVGO_PROMPT).raise_for_status()
        confirm = action(self.gateway.replies[-1], "postback")["data"]
        with self.store.change() as change:
            case = next(iter(change.ledger.cases.values()))
            original = case.prepared.facts[0]
            case.prepared = case.prepared.model_copy(update={"facts": (original.model_copy(update={"value": "0 USD"}),)})
        post_event(client, "postback", confirm).raise_for_status()
        self.assertEqual(self.gateway.replies[-1]["text"], "研究資料需重新覆核。")
        self.assertEqual(self.gateway.pushes, [])

    def test_anthropic_secondary_review_is_labeled_same_provider_and_rejects(self):
        self.second_reviewer = Mock()
        self.second_reviewer.complete.return_value = {"approved": True}
        client = self.client()
        post_event(client, "question", AVGO_PROMPT).raise_for_status()
        card = self.gateway.replies[-1]
        self.assertIn("同一家 Anthropic", json.dumps(card, ensure_ascii=False))
        post_event(client, "postback", action(card, "postback")["data"]).raise_for_status()
        result = self.gateway.replies[-1]
        self.assertIn("同一家 Anthropic", visit(client, action(result, "uri")["uri"]).text)
        self.assertEqual(len(self.gateway.pushes), 1)

        self.second_reviewer.complete.return_value = {"approved": False}
        post_event(client, "question", AVGO_PROMPT).raise_for_status()
        self.assertIn("無法產出通過覆核", self.gateway.replies[-1]["text"])
        self.assertEqual(len(self.gateway.pushes), 1)

    def test_model_failure_uses_only_snapshots_and_marks_the_review_route(self):
        self.model = Mock()
        self.model.complete.side_effect = ModelUnavailable
        client = self.client()
        post_event(client, "question", "聯發科最近的營收是多少？").raise_for_status()
        self.tool.fetch.assert_not_called()
        card = self.gateway.replies[-1]
        display = json.dumps(card, ensure_ascii=False)
        self.assertIn("2454 快照", display)
        self.assertIn("僅規則覆核", display)
        self.assertEqual(self.gateway.pushes, [])

    def test_secondary_provider_timeout_falls_back_even_with_fresh_tool_data(self):
        self.tool.fetch.side_effect = None
        self.tool.fetch.return_value = load_snapshot("AVGO")
        self.second_reviewer = Mock()
        self.second_reviewer.complete.side_effect = ModelUnavailable
        client = self.client()
        post_event(client, "question", AVGO_PROMPT).raise_for_status()
        card = self.gateway.replies[-1]
        display = json.dumps(card, ensure_ascii=False)
        self.assertIn("AVGO 快照", display)
        self.assertIn("同一家 Anthropic）未完成", display)
        self.assertEqual(len(self.gateway.pushes), 0)

    def test_all_five_snapshots_have_timestamp_and_cited_facts(self):
        for ticker in SNAPSHOT_TICKERS:
            with self.subTest(ticker=ticker):
                data = load_snapshot(ticker)
                self.assertIsNotNone(data.fetched_at.utcoffset())
                self.assertTrue(data.facts)
                self.assertTrue(all(fact.source and fact.url for fact in data.facts))


class ResearchTransportTest(unittest.TestCase):
    def test_sonnet_request_limits_output_and_only_returns_usage_metadata(self):
        model = AnthropicResearchModel(b"mock-credential", SONNET, max_tokens=80, timeout=7)
        data = {"stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 9},
                "content": [{"type": "text", "text": '{"tickers":["2330"]}'}]}
        with patch("line_advisor.research_model.build_opener") as build:
            send = build.return_value.open
            send.return_value = BytesIO(json.dumps(data).encode())
            result, usage = model.complete_with_usage(ResearchPlan, "Select ticker.", {"question": "台積電"})
        self.assertEqual(result, {"tickers": ["2330"]})
        self.assertEqual(usage.tokens, 19)
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(send.call_args.kwargs["timeout"], 7)
        body = json.loads(request.data)
        self.assertEqual(body["max_tokens"], 80)
        self.assertEqual(body["model"], SONNET)
        self.assertNotIn("tools", body)

    def test_keychain_prefers_openai_for_second_review_or_uses_haiku(self):
        with patch("line_advisor.api.read_keychain", side_effect=[b"mock-anthropic", b"mock-openai"]) as read:
            research = live_research()
        self.assertEqual([entry.args[0] for entry in read.call_args_list], ["fintech-llm-key", "fintech-openai-key"])
        self.assertEqual(research.model.model, SONNET)
        self.assertIsInstance(research.second_reviewer, OpenAIResearchModel)
        self.assertEqual(research.second_provider, "openai")
        with patch("line_advisor.api.read_keychain", side_effect=[b"mock-anthropic", GatewayError()]):
            research = live_research()
        self.assertEqual(research.second_reviewer.model, HAIKU)
        self.assertEqual(research.second_provider, "haiku")

    def test_model_endpoint_is_fixed_and_response_is_not_saved(self):
        model = OpenAIResearchModel(b"mock-credential")
        output = {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps({"tickers": ["2330"]})},
        ]}]}
        with patch("line_advisor.research_model.build_opener") as build:
            send = build.return_value.open
            send.return_value = BytesIO(json.dumps(output).encode())
            self.assertEqual(model.complete(ResearchPlan, "Select ticker.", {"question": "台積電"}), {"tickers": ["2330"]})
        proxy, redirect = build.call_args.args
        self.assertIsInstance(proxy, ProxyHandler)
        self.assertEqual(proxy.proxies, {})
        self.assertIsInstance(redirect, NoRedirect)
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
        body = json.loads(request.data)
        self.assertFalse(body["store"])
        self.assertNotIn("tools", body)
        self.assertTrue(body["text"]["format"]["strict"])

    def test_domain_alpha_cli_receives_no_ambient_model_credential(self):
        data = load_snapshot("2330")
        tool = DomainAlpha(Path("unused"))
        with (patch.dict(environ, {"OPENAI_API_KEY": "mock-ignore"}),
              patch("line_advisor.domain_alpha.subprocess.run") as run):
            run.return_value.stdout = data.model_dump_json().encode()
            self.assertEqual(tool.fetch("2330"), data)
            self.assertNotIn("OPENAI_API_KEY", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.args[0][2], "2330")
            run.reset_mock()
            with self.assertRaises(ToolUnavailable):
                tool.fetch("--invalid")
            run.assert_not_called()
