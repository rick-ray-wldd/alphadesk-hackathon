from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.combo_review import ReviewedLedger
from line_advisor.demo import action, post_event, visit
from line_advisor.number_display import show_money, show_money_in_text
from line_advisor.open_research import OpenResearch
from line_advisor.research_model import RecordedResearchModel
from line_advisor.transport import RecordedGateway


class DisplayNumberTest(unittest.TestCase):
    def test_money_adds_exact_grouping_and_chinese_scale_without_rounding_eps(self):
        self.assertEqual(show_money("1494243284000", "TWD"), "1.49 兆 TWD（1,494,243,284,000）")
        self.assertEqual(show_money("-12345678.50", "USD"), "-1,234.57 萬 USD（-12,345,678.50）")
        self.assertEqual(show_money("+9999.01", "USD"), "+9,999.01 USD")
        self.assertEqual(show_money("12.1000", "USD/股"), "12.1000 USD/股")
        self.assertEqual(show_money_in_text("2330 2026-11-04 EPS 12.1000 TWD/股"), "2330 2026-11-04 EPS 12.1000 TWD/股")

    def test_line_and_customer_visuals_keep_the_persisted_source_raw_amount_and_draft(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        database = folder / "numbers.sqlite"
        gateway = RecordedGateway(push_enabled=False)
        app = create_app(database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=True, open_research=OpenResearch(RecordedResearchModel(), None), customer_sharing=True)
        client = self.enterContext(TestClient(app))
        post_event(client, "question", "AVGO 最近兩季營收怎麼變化？").raise_for_status()
        post_event(client, "postback", action(gateway.replies[-1], "postback")["data"]).raise_for_status()
        result, draft = gateway.replies[-2:]
        shown = "295.91 億 USD（29,591,000,000）"
        self.assertIn(shown, str(result))
        self.assertIn("29591000000 USD〔R01〕", draft["text"])
        url = next(line for line in draft["text"].splitlines() if "/customer/" in line)
        page = visit(client, url).raise_for_status().text
        self.assertIn(shown, page)
        ledger, receipts = SQLiteDemoStore(database, ReviewedLedger).read()
        case = next(iter(ledger.cases.values()))
        row = case.vetted.evidence["R01"]
        self.assertEqual(row.fact.value, "29591000000")
        self.assertIn(row.fact.url, page)
        self.assertEqual(case.published.facts[0].value, "29591000000 USD")
        digest = sha256(draft["text"].encode()).hexdigest()
        self.assertEqual(case.retained_drafts[digest].text, draft["text"])
        self.assertTrue(any(digest in item.detail for item in receipts))
