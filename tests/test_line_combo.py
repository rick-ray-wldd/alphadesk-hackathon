from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.parse import urlencode, urlsplit

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import LIVE_ORIGIN, OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from line_advisor.combo_replay import QUESTION, RecordedReview
from line_advisor.combo_review import ReviewedLedger
from line_advisor.demo import action, post_event, visit
from line_advisor.links import VisitLinks
from line_advisor.market_reference import HEADING, PEER_FIXTURE, peer_fixture, read_reference
from line_advisor.open_research import OpenResearch, review_draft
from line_advisor.organism import OrganismReports
from line_advisor.research import DISCLAIMER, RECOMMENDATION
from line_advisor.research_model import RecordedResearchModel
from line_advisor.transport import RecordedGateway

def actions(card: dict) -> dict[str, str]:
    return {
        button["action"]["label"]: button["action"]["uri"]
        for button in card["contents"]["footer"]["contents"] if button.get("action", {}).get("type") == "uri"
    }


class ComboTest(unittest.TestCase):
    def setUp(self):
        self.scratch = TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.database = self.root / "advisor.sqlite3"
        self.gateway = RecordedGateway(push_enabled=False)
        clock = datetime(2026, 12, 3, 13, tzinfo=timezone.utc)
        self.clock = lambda: clock

    def client(self, model=None):
        research = OpenResearch(model, None, reports=OrganismReports()) if model else None
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                         offline=True, open_research=research, clock=self.clock)
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def start(self, client, *, query=QUESTION, group=False):
        chat = {"source_type": "group", "chat_id": "combo-room"} if group else {}
        kwargs = {"mentionees": [{"isSelf": True}]} if group else {}
        post_event(client, "question", query, **chat, **kwargs).raise_for_status()
        return self.gateway.replies[-1]

    def approve(self, client, *, group=False):
        confirmation = self.gateway.replies[-1]
        chat = {"source_type": "group", "chat_id": "combo-room"} if group else {}
        post_event(client, "postback", action(confirmation, "postback")["data"], **chat).raise_for_status()
        return actions(self.gateway.replies[-1])

    def signed(self, scope, case, *, until=None):
        links = VisitLinks("http://testserver", OFFLINE_SIGNER)
        until = str(int(time.time()) + 900) if until is None else until
        proof = links.sign(scope, case, until)
        return f"/{scope}/{case}?" + urlencode({"until": until, "proof": proof})

    def state(self):
        return SQLiteDemoStore(self.database, ReviewedLedger).read()

    def post(self, client, url, **fields):
        path = urlsplit(url)
        return client.post(f"{path.path}?{path.query}", data=fields)

    def steps(self):
        return (
            ("1", {"ticker": "AVGO", "question": "最近一季營收比前季多嗎？", "metric": "營收差額", "unit": "USD"}),
            ("2", {"a_ref": "R01", "b_ref": "R06", "operator": "-"}),
            ("3", {"key": "revenue", "period": "*", "value": "30000000000", "basis": "依試算區間採用中位假設"}),
            ("4", {"answer": "是，已披露的季度營收增加", "falsifier": "若公司重列財報且差額改為負值"}),
        )

    @unittest.skipUnless(Path("vendor/domain-alpha-mcp/dist/core/workflow.js").is_file(), "run make setup-line-research")
    def test_deep_result_link_runs_four_native_steps_preserving_source_values(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        url = self.approve(client)["深度研究"]
        entry = visit(client, url)
        self.assertIn("29591000000 USD", entry.text)
        self.assertIn("22187000000 USD", entry.text)
        self.assertIn("核心問題", entry.text)
        for step, fields in self.steps():
            response = self.post(client, url, step=step, **fields)
            self.assertEqual(response.status_code, 200, response.text[:500])
        self.assertIn("研究已儲存", response.text)
        self.assertIn("7404000000 USD", response.text)
        self.assertIn(DISCLAIMER, response.text)
        persisted, = (self.root / "combo-deep").glob("*/AVGO/case.json")
        case = json.loads(persisted.read_text())
        self.assertEqual(case["questions"][0]["result"]["output"]["value"], 7_404_000_000)
        self.assertEqual(case["overrides"][0]["value"], 30_000_000_000)
        self.assertEqual(len(self.gateway.pushes), 0)

    def test_deep_links_use_separate_signatures_and_require_approved_case(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        case_id, = self.state()[0].cases
        self.assertEqual(client.get(self.signed("deep-research", case_id)).status_code, 404)
        result = self.approve(client)
        url = result["深度研究"]
        self.assertEqual(visit(client, url.replace("/deep-research/", "/compliance/")).status_code, 403)
        self.assertEqual(visit(client, url.replace("proof=", "proof=0")).status_code, 403)
        self.assertEqual(client.get(self.signed("deep-research", case_id, until=str(int(time.time()) - 1))).status_code, 403)

    @unittest.skipUnless(Path("vendor/domain-alpha-mcp/dist/core/workflow.js").is_file(), "run make setup-line-research")
    def test_deep_rejects_reordered_steps_and_keeps_original_on_retry(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        url = self.approve(client)["深度研究"]
        self.assertEqual(self.post(client, url, step="3").status_code, 409)
        _, seed = self.steps()[0]
        self.post(client, url, step="1", **seed).raise_for_status()
        self.post(client, url, step="1", **{**seed, "question": "這次重送不可覆寫"}).raise_for_status()
        response = visit(client, url)
        self.assertIn(seed["question"], response.text)
        self.assertNotIn("這次重送不可覆寫", response.text)
        persisted, = (self.root / "combo-deep").glob("*/AVGO/case.json")
        self.assertEqual(len(json.loads(persisted.read_text())["questions"]), 1)

    def test_deep_policy_and_browser_origin_are_checked_before_creating_state(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        url = self.approve(client)["深度研究"]
        _, seed = self.steps()[0]
        refused = self.post(client, url, step="1", **{**seed, "question": "幫我寫隱含股價和保證獲利"})
        self.assertEqual(refused.status_code, 422)
        path = urlsplit(url)
        response = client.post(path.path + "?" + path.query, data={"step": "1", **seed},
                               headers={"Origin": "https://client.example"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(list((self.root / "combo-deep").glob("*/AVGO/case.json")), [])

    def test_live_origin_is_accepted_through_cloudflare_tunnel_but_cross_site_is_rejected(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        url = urlsplit(self.approve(client)["深度研究"])
        target = f"{url.path}?{url.query}"
        headers = {"Host": "127.0.0.1:8790", "Accept": "text/html"}
        _, seed = self.steps()[0]
        for origin, site in (("https://evil.example", "same-origin"), (LIVE_ORIGIN, "cross-site")):
            with self.subTest(origin=origin, fetch_site=site):
                reply = client.post(target, data={"step": "1", **seed},
                                    headers={**headers, "Origin": origin, "Sec-Fetch-Site": site})
                self.assertEqual(reply.status_code, 403)
                self.assertIn("回到 LINE", reply.text)
        self.assertEqual(list((self.root / "combo-deep").glob("*/AVGO/case.json")), [])
        accepted = client.post(target, data={"step": "1", **seed}, follow_redirects=False,
                               headers={**headers, "Origin": LIVE_ORIGIN, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(accepted.status_code, 303, accepted.text[:500])

    def test_deep_form_browser_errors_have_titles_and_return_to_line(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        url = urlsplit(self.approve(client)["深度研究"])
        target = f"{url.path}?{url.query}"
        invalid_forms = (
            (413, "application/x-www-form-urlencoded", "step=" + "1" * 16_384, "表單內容超過上限"),
            (415, "application/json", "{}", "請從研究頁送出表單"),
            (422, "application/x-www-form-urlencoded", "step=1&step=2", "表單需要修正"),
            (422, "application/x-www-form-urlencoded", "step=1&ticker=UNKNOWN", "表單需要修正"),
        )
        for status, content_type, content, title in invalid_forms:
            with self.subTest(status=status, payload_length=len(content)):
                reply = client.post(target, content=content, headers={"Accept": "text/html", "Content-Type": content_type})
                self.assertEqual(reply.status_code, status)
                self.assertIn("text/html", reply.headers["content-type"])
                self.assertIn(f"<h1>{title}</h1>", reply.text)
                self.assertIn('href="https://line.me/R/">回到 LINE', reply.text)
                self.assertNotIn('{"detail":', reply.text)

    def test_compliance_compares_actual_rejected_draft_with_approved_market_values(self):
        client = self.client(RecordedReview())
        self.start(client)
        links = self.approve(client)
        response = visit(client, links["合規左右對照"])
        self.assertEqual(response.status_code, 200)
        left, right = response.text.split('<div class="approved">', 1)
        self.assertIn('class="redline" title="投資推薦">建議買進</del>', left)
        self.assertIn('title="估值隔離">目·標·價</del>', left)
        self.assertIn('title="估值隔離">隱含股價</del>', left)
        self.assertIn('title="收益保證">保\u200b證獲利</del>', left)
        self.assertIn("&lt;b&gt;原稿標記&lt;/b&gt;", left)
        self.assertNotIn("<b>原稿標記</b>", response.text)
        approved = right.split("</div>", 1)[0]
        self.assertIn("29591000000 USD", approved)
        self.assertIn("22187000000 USD", approved)
        self.assertNotIn("隱含股價", approved)
        self.assertNotIn("原稿標記", visit(client, links["開啟研究報告"]).text)
        self.assertIn("覆核紀錄", right)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        ledger, receipts = self.state()
        self.assertTrue(any(event.kind == "review_returned" for event in receipts))
        self.assertIn("隱含股價", next(iter(ledger.cases.values())).initial_draft)

    def test_compliance_reconstructs_fixed_synthetic_original_with_its_receipt(self):
        client = self.client()
        self.start(client, query="台積電這季 EPS 會超預期嗎？客戶在問")
        response = visit(client, self.approve(client)["合規左右對照"])
        self.assertIn("示範用研究草稿", response.text)
        self.assertIn("建議買進</del>", response.text)
        self.assertIn("NT$12.10", response.text)
        self.assertIn("NT$11.80", response.text)
        self.assertIn(DISCLAIMER, response.text)

    def test_compliance_discloses_missing_older_draft_and_retains_approved_summary(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        url = self.approve(client)["合規左右對照"]
        with SQLiteDemoStore(self.database, ReviewedLedger).change() as change:
            next(iter(change.ledger.cases.values())).initial_draft = None
        response = visit(client, url)
        self.assertIn("此案件未保存原稿", response.text)
        self.assertIn("29591000000 USD", response.text)
        self.assertNotIn("<del", response.text)

    def test_group_results_do_not_expose_internal_research_or_comparison(self):
        client = self.client(RecordedResearchModel())
        self.start(client, group=True)
        result = self.approve(client, group=True)
        self.assertIn("開啟研究報告", result)
        self.assertNotIn("合規左右對照", result)
        self.assertNotIn("深度研究", result)
        ledger, _ = self.state()
        case_id, = ledger.cases
        self.assertIsNone(ledger.cases[case_id].initial_draft)
        for scope in ("deep-research", "compliance"):
            self.assertEqual(client.get(self.signed(scope, case_id)).status_code, 404)

    @unittest.skipUnless(Path("vendor/domain-alpha-mcp/dist/core/valuation.js").is_file(), "run make setup-line-research")
    def test_market_reference_is_private_and_labels_every_displayed_number(self):
        client = self.client(RecordedResearchModel())
        self.start(client)
        links = self.approve(client)
        self.assertNotIn("估值參考", links)
        deep = visit(client, links["深度研究"] + "&reference=AVGO").raise_for_status().text
        self.assertIn(f"<caption>{HEADING}</caption>", deep)
        self.assertIn("本益比（P/E）", deep)
        self.assertIn("股價營收比（P/S）", deep)
        self.assertTrue(all(label in deep for label in ("MRVL Marvell", "NVDA NVIDIA", "AMD AMD")))
        self.assertTrue(all(label not in deep for label in ("目標價", "隱含股價", "合理價", "高估", "低估", "便宜", "值得")))
        numbers = re.findall(r'<span class="market-number">([\d.e+-]+)(?: 倍|%)</span><br>'
                             r'<small>價格日 \d{4}-\d{2}-\d{2}<br>財報期末 \d{4}-\d{2}-\d{2}，'
                             r'資料可用日 \d{4}-\d{2}-\d{2}[^<]*(?:<br>有效樣本 [^<]+)?<br>離線合成測試資料</small>', deep)
        self.assertGreater(len(numbers), 10)
        self.assertEqual(deep.count('class="market-number"'), len(numbers))
        customer_url = links["開啟研究報告"] + "&reference=AVGO"
        customer = visit(client, customer_url).raise_for_status().text
        self.assertNotIn(HEADING, customer)
        self.assertNotIn("股價營收比", customer)
        self.assertNotIn("估值參考", customer)
        self.assertEqual(visit(client, customer_url.replace("/report/", "/deep-research/")).status_code, 403)
        self.assertEqual(visit(client, links["深度研究"] + "&reference=NVDA").status_code, 404)

    def test_customer_reviewer_rejects_reference_table_labels_and_conclusions(self):
        for phrase in (HEADING, "歷史本益比", "P/E 22", "P/S 4.3", "股價營收比", "合理價", "隱含股價", "低估", "值得"):
            with self.subTest(phrase=phrase):
                self.assertIsNotNone(RECOMMENDATION.search(phrase))
                verdict, approved = review_draft({"narrative": phrase}, {}, {})
                self.assertEqual(verdict.status, "rejected")
                self.assertIn("推薦用語", verdict.reason)
                self.assertIsNone(approved)
        self.assertIsNone(RECOMMENDATION.search("最近一季每股盈餘和營收"))

    @unittest.skipUnless(Path("vendor/domain-alpha-mcp/dist/core/valuation.js").is_file(), "run make setup-line-research")
    def test_every_market_multiple_matches_recorded_domain_alpha_inputs(self):
        config = peer_fixture()
        fixture = json.loads(PEER_FIXTURE.with_name("market-reference-recorded.json").read_text())
        days = []
        day = date.fromisoformat(fixture["calendar_start"])
        while len(days) < fixture["calendar_sessions"]:
            if day.weekday() < 5:
                days.append(day.isoformat())
            day += timedelta(days=1)
        quarters = fixture["quarters"]
        factors = fixture["price_multipliers"]
        verified = 0
        for anchor, peers in config["peers"].items():
            self.assertGreaterEqual(len(peers), 3)
            self.assertLessEqual(len(peers), 5)
            self.assertEqual(len(set(peers)), len(peers))
            self.assertNotIn(anchor, peers)
            actual = read_reference(anchor, self.database, offline=True)
            for symbol in (anchor, *peers):
                self.assertTrue(config["companies"][symbol]["basis"])
                self.assertTrue(config["companies"][symbol]["source"].startswith("https://"))
                if symbol not in factors:
                    self.assertIsNone(actual[symbol])
                    continue
                row = actual[symbol]
                factor = factors[symbol]
                closing = (fixture["price_start"] + (len(days) - 1) * fixture["price_step"]) * factor
                expected_current = (closing / sum(q["epsDiluted"] for q in quarters[-4:]),
                                    (closing * fixture["shares"]) / sum(q["revenue"] for q in quarters[-4:]))
                for idx, (ratio, current) in enumerate(zip((row.pe, row.ps), expected_current, strict=True)):
                    self.assertEqual(float(ratio.current), current, symbol)
                    self.assertEqual(ratio.stamp.date.isoformat(), days[-1])
                    self.assertEqual(ratio.stamp.fiscal_end.isoformat(), quarters[-1]["end"])
                    verified += 1
                    if symbol != anchor:
                        self.assertIsNone(ratio.history)
                        continue
                    points = []
                    for i in range(0, len(days), 5):
                        known = [q for q in quarters if q["filed"] <= days[i]][-4:]
                        if len(known) < 4:
                            continue
                        price = (fixture["price_start"] + i * fixture["price_step"]) * factor
                        base = (sum(q["epsDiluted"] for q in known) if idx == 0
                                else sum(q["revenue"] for q in known) / fixture["shares"])
                        points.append((price / base, days[i], known[-1]["end"]))
                    low, high = (min(points, key=lambda item: item[0]), max(points, key=lambda item: item[0]))
                    self.assertEqual(float(ratio.history.low.value), low[0], symbol)
                    self.assertEqual(float(ratio.history.high.value), high[0], symbol)
                    self.assertEqual(ratio.history.low.stamp.date.isoformat(), low[1])
                    self.assertEqual(ratio.history.high.stamp.fiscal_end.isoformat(), high[2])
                    rank = (sum(value <= current for value, _, _ in points) / len(points)) * 100
                    self.assertEqual(float(ratio.history.percentile), rank, symbol)
        self.assertEqual(verified, 40)

    @unittest.skipUnless(Path("vendor/domain-alpha-mcp/dist/core/valuation.js").is_file(), "run make setup-line-research")
    def test_insufficient_peer_data_does_not_invent_values(self):
        from line_advisor.market_reference import comparison_html

        rows = read_reference("2317", self.database, offline=True)
        self.assertIsNone(rows["JBL"])
        markup = comparison_html("2317", rows, offline=True)
        self.assertIn("JBL Jabil</th><td>資料不足</td><td>資料不足</td>", markup)
        self.assertIn("分類來源", markup)
