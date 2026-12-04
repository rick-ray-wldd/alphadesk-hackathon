from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.company_directory import company_directory, normalize_ticker
from line_advisor.demo import post_event
from line_advisor.open_research import OpenResearch, ResearchPlan
from line_advisor.organism import OrganismReports
from line_advisor.transport import RecordedGateway


class Model:
    def __init__(self, planning=()):
        self.planning = planning
        self.drafts = []

    def complete(self, schema, instructions, inputs):
        if schema is ResearchPlan:
            return {"tickers": list(self.planning)}
        self.drafts.append((inputs["question"], inputs["requested_tickers"]))
        first_fact = {}
        for ref, row in inputs["evidence"].items():
            first_fact.setdefault(row["ticker"], {"ref": ref, "value": row["fact"]["value"], "source": row["fact"]["url"]})
        return {"coverage": "supported", "claims": list(first_fact.values()),
                "comparisons": [], "background": list(inputs["background"])[:1]}


class CompanyNameTest(unittest.TestCase):
    def test_explicit_aliases_override_even_a_wrong_model_plan(self):
        for label, ticker in (("聯發科", "2454"), ("發哥", "2454"), ("2454.TW", "2454"), ("台積", "2330"), ("輝達", "NVDA")):
            with self.subTest(label=label):
                model = Model(planning=("INVALID-NAME",))
                result = OpenResearch(model, None).prepare(label)
                self.assertEqual(model.drafts, [(label, (ticker,))])
                self.assertIn(ticker, result.vetted.summary().topic)

    def test_post_model_normalizes_spaces_suffix_case_and_company_names(self):
        for value, expected in ((" 2454 . tWo ", "2454"), (" nvda ", "NVDA"), (" 聯發科 ", "2454")):
            with self.subTest(value=value):
                model = Model(planning=(value,))
                result = OpenResearch(model, None).prepare("請整理這間公司的財報")
                self.assertIsNotNone(result.vetted)
                self.assertEqual(model.drafts[0][1], (expected,))
        self.assertEqual(normalize_ticker(" ２４５４.Tw "), "2454")

    def test_exact_pair_resolves_both_and_three_known_companies_offer_a_bounded_choice(self):
        model = Model()
        research = OpenResearch(model, None)
        result = research.prepare("鴻海和發哥的營收")
        self.assertEqual(model.drafts[-1][1], ("2317", "2454"))
        self.assertEqual(len(result.vetted.evidence), 2)
        result = research.prepare("台積電、聯發科、鴻海和輝達")
        self.assertEqual(result.company_choices, ("2330", "2454", "2317"))
        self.assertIsNone(result.vetted)

    def test_industry_or_noncompany_queries_are_not_assigned_to_an_invented_ticker(self):
        model = Model()
        research = OpenResearch(model, None, reports=OrganismReports())
        result = research.prepare("可插拔光模組和 CPO 在供應鏈上有什麼差別？")
        self.assertEqual(model.drafts[-1][1], ())
        self.assertIn("光通訊", result.vetted.summary().topic)
        self.assertFalse(research.prepare("目前有哪些風險？").company_choices)

    def test_mistyped_company_quick_reply_researches_selected_ticker_in_original_chat(self):
        gateway = RecordedGateway()
        temp = Path(self.enterContext(TemporaryDirectory()))
        model = Model()
        app = create_app(temp / "line.sqlite3", gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=True, open_research=OpenResearch(model, None))
        client = self.enterContext(TestClient(app))
        group = {"source_type": "group", "chat_id": "mock-company-group"}
        query = "聯發柯最近營收"
        post_event(client, "question", query, **group, mentionees=[{"isSelf": True}]).raise_for_status()
        reply = gateway.replies[-1]
        items = reply["quickReply"]["items"]
        self.assertLessEqual(len(items), 3)
        self.assertEqual(items[0]["action"]["label"], "聯發科 2454")
        selected = items[0]["action"]["data"]
        self.assertNotIn(query, selected)
        self.assertEqual(model.drafts, [])
        post_event(client, "postback", selected).raise_for_status()
        self.assertIn("找不到這個公司選項", gateway.replies[-1]["text"])
        post_event(client, "postback", selected, **group).raise_for_status()
        self.assertEqual(gateway.replies[-1]["altText"], "研究摘要待確認")
        self.assertEqual(model.drafts, [(query, ("2454",))])

    def test_official_directory_contains_a_tpex_company_and_rejects_unknown_series(self):
        directory = company_directory()
        self.assertEqual(directory.exact("世界先進"), ("5347",))
        self.assertIsNone(directory.resolve_model("999999.TW"))
