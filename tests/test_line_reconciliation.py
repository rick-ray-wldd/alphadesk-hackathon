from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore
from line_advisor.api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app, fixture_packet, live_app, reconciliation_demo
from line_advisor.cards import FlexMessage
from line_advisor.demo import action, post_event, visit
from line_advisor.forecast_ledger import DEMO_FIXTURE, ForecastLedger
from line_advisor.research import DISCLAIMER
from line_advisor.simulation import ReconciliationSimulation, fixture_research
from line_advisor.transport import RecordedGateway, signature
from line_advisor.webhook import QUESTION
from line_advisor.workflow import AdvisorLedger, receipt_fingerprint

FIXTURE = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
RELEASE = "模擬公布 AVGO"


def flex_text(message: dict) -> str:
    return "\n".join(part["text"] for part in message["contents"]["body"]["contents"])


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "reconcile.sqlite3"
        self.gateway = RecordedGateway(push_enabled=False)
        self.store = SQLiteDemoStore(self.database, AdvisorLedger)
        app = reconciliation_demo(self.database, gateway=self.gateway)
        self.client = self.enterContext(TestClient(app))

    def ask(self, *, question=FIXTURE["question"], **source):
        post_event(self.client, "question", question, **source).raise_for_status()
        return self.gateway.replies[-1]

    def confirm(self, card, **source):
        post_event(self.client, "postback", action(card, "postback")["data"], **source).raise_for_status()
        return self.gateway.replies[-1]

    def only_case(self):
        return next(iter(self.store.read()[0].cases.values()))

    def test_confirmation_locks_exact_sourced_forecast_only_once(self):
        card = self.ask()
        before = self.only_case()
        self.assertEqual(before.forecasts, ())
        self.assertIsNone(before.published)
        self.ask(question=RELEASE)
        self.assertEqual(self.gateway.replies[-1]["text"], "這個聊天室沒有符合的鎖定預測。")

        approved = self.confirm(card, event_id="approved")
        forecast, = self.only_case().forecasts
        self.assertEqual((forecast.ticker, forecast.fact.period, forecast.fact.value), ("AVGO", "2027-01", "3.66"))
        self.assertEqual(forecast.entry["eps"]["mine"], 3.66)
        self.assertEqual(forecast.entry["epsBasis"], "adjusted")
        self.assertTrue(forecast.simulated)
        self.assertIn("預測已鎖定", flex_text(approved))

        self.confirm(card, event_id="repeated-approval")
        records = [row for row in self.store.read()[1] if row.kind == "forecast_locked"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].at, forecast.locked_at)
        self.assertEqual(records[0].fingerprint, forecast.receipt_fingerprint)

    def test_no_lock_for_historical_values_or_for_industry_background_only(self):
        for question in (QUESTION, "可插拔光模組和 CPO 在供應鏈上有什麼差別？"):
            with self.subTest(question=question):
                approved = self.confirm(self.ask(question=question))
                self.assertIn("未鎖定預測", flex_text(approved))
        ledger, receipts = self.store.read()
        self.assertTrue(all(case.published and not case.forecasts for case in ledger.cases.values()))
        self.assertEqual(sum(row.kind == "forecast_skipped" for row in receipts), 2)
        self.assertEqual(sum(row.kind == "forecast_locked" for row in receipts), 0)

    def test_simulated_actual_and_native_accuracy_are_distinguished(self):
        self.confirm(self.ask())
        card = self.ask(question=RELEASE)
        forecast, = self.only_case().forecasts
        result = forecast.settlement
        self.assertEqual(result.observation.actual, Decimal("4"))
        self.assertEqual(result.observation.reported_on.isoformat(), FIXTURE["release"]["dateReported"])
        self.assertAlmostEqual(result.ledger_score.mape, 8.5)
        self.assertEqual(result.ledger_score.samples, 1)
        self.assertFalse(result.ledger_score.enough_samples)
        self.assertEqual(result.revenue_backtest.samples, 8)
        self.assertAlmostEqual(result.revenue_backtest.mdape, 1.49, places=2)
        self.assertEqual(card["altText"], "對帳結果 · 模擬")
        self.assertEqual(self.gateway.pushes, [])

    def test_audit_shows_both_events_and_keeps_receipt_chain_valid(self):
        self.confirm(self.ask())
        result = self.ask(question=RELEASE)
        timeline = visit(self.client, action(result, "uri")["uri"]).raise_for_status().text
        _, receipts = self.store.read()
        lock, match = (row for row in receipts if row.kind in ("forecast_locked", "forecast_reconciled"))
        self.assertLess(lock.at, match.at)
        self.assertIn(lock.fingerprint, match.detail)
        self.assertLess(timeline.index("預測鎖定"), timeline.index("財報對帳"))
        self.assertIn("本機模擬財報 fixture", timeline)
        previous = None
        for row in receipts:
            self.assertEqual(row.previous_fingerprint, previous)
            self.assertEqual(row.fingerprint, receipt_fingerprint(row))
            previous = row.fingerprint

    def test_card_displays_both_sources_and_omits_price_targets_or_advice(self):
        self.confirm(self.ask())
        result = self.ask(question=RELEASE)
        FlexMessage.model_validate(result)
        display = flex_text(result)
        self.assertIn("Nasdaq／Zacks 分析師共識", display)
        self.assertIn("本機模擬財報 fixture", display)
        self.assertIn("樣本不足", display)
        self.assertTrue(display.endswith(DISCLAIMER))
        for phrase in ("目標價", "隱含股價", "保證獲利", "建議買進"):
            self.assertNotIn(phrase, display)

    def test_repeating_release_keeps_original_settlement_and_receipt(self):
        self.confirm(self.ask())
        first = flex_text(self.ask(question=RELEASE, event_id="earnings"))
        with patch.object(ForecastLedger, "execute", side_effect=AssertionError("unexpected native call")):
            second = flex_text(self.ask(question=RELEASE, event_id="earnings-retry"))
        self.assertEqual(first, second)
        self.assertEqual(sum(row.kind == "forecast_reconciled" for row in self.store.read()[1]), 1)

    def test_only_ray_can_reconcile_and_only_in_the_original_chat(self):
        group = {"source_type": "group", "chat_id": "demo-group"}
        member = {**group, "user_id": "offline-member", "mentionees": [{"isSelf": True}]}
        card = self.ask(**member)
        self.confirm(card, **group)
        denied = self.ask(question=RELEASE, **member)
        self.assertIn("只有理專本人", denied["text"])
        private = self.ask(question=RELEASE)
        self.assertIn("沒有符合", private["text"])
        permitted = self.ask(question=RELEASE, **group, mentionees=[{"isSelf": True}])
        self.assertEqual(permitted["altText"], "對帳結果 · 模擬")

    def test_simulated_release_requires_a_configured_simulation(self):
        service = ForecastLedger(self.database.parent)
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER,
                         ray_user_id=OFFLINE_ACTOR, forecasting=service)
        with TestClient(app, base_url="http://localhost") as client, patch.object(service, "execute") as run:
            post_event(client, "question", RELEASE).raise_for_status()
        self.assertIn("未啟用模擬對帳", self.gateway.replies[-1]["text"])
        self.assertEqual(self.store.read()[1], [])
        run.assert_not_called()

    def test_live_market_pending_result_can_be_retried_without_changing_lock(self):
        self.confirm(self.ask())
        with self.store.change() as change:
            case = next(iter(change.ledger.cases.values()))
            case.simulated = False
            case.forecasts[0].simulated = False
            original = case.forecasts[0].receipt_fingerprint
            entry = deepcopy(case.forecasts[0].entry)
        service = ForecastLedger(self.database.parent)
        run_native = service.execute
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER,
                         ray_user_id=OFFLINE_ACTOR, forecasting=service)
        observed = False

        def recorded_market(operation, data, **limits):
            nonlocal observed
            if operation == "reconcile":
                self.assertEqual(data["ticker"], "AVGO")
                self.assertEqual(data["entry"], entry)
                if not observed:
                    observed = True
                    return {"status": "pending"}
                resolved = deepcopy(entry)
                resolved["eps"]["actual"] = 4
                resolved["reconciledAt"] = "2027-03-04T21:00:00Z"
                return {"status": "settled", "actual": "4", "entry": resolved, "reported_on": "2027-03-04",
                        "checked_at": "2027-03-04T21:00:00Z"}
            if operation == "accuracy":
                return {"samples": 3, "mdape": 2.0}
            return run_native(operation, data, **limits)

        with (TestClient(app, base_url="http://localhost") as client,
              patch.object(service, "execute", side_effect=recorded_market)):
            post_event(client, "question", "對帳 AVGO 2027-01").raise_for_status()
            self.assertIn("尚未找到此期已公布", self.gateway.replies[-1]["text"])
            self.assertIsNone(self.only_case().forecasts[0].settlement)
            post_event(client, "question", "對帳 AVGO 2027-01").raise_for_status()
        result = self.gateway.replies[-1]
        self.assertEqual(result["altText"], "對帳結果")
        self.assertIn("Nasdaq／Zacks 財報公布", flex_text(result))
        self.assertEqual(self.only_case().forecasts[0].receipt_fingerprint, original)

    def test_lock_failure_keeps_case_approved_but_does_not_invent_a_forecast(self):
        card = self.ask()
        with patch.object(ForecastLedger, "execute", return_value={"entries": [{"ticker": "AVGO"}]}):
            result = self.confirm(card)
        self.assertIn("帳本未新增預測", flex_text(result))
        self.assertIsNotNone(self.only_case().published)
        self.assertEqual(self.only_case().forecasts, ())
        self.assertIn("forecast_unavailable", [row.kind for row in self.store.read()[1]])

    def test_zero_actual_and_duplicate_period_do_not_distort_native_mape(self):
        self.confirm(self.ask())
        self.ask(question=RELEASE)
        (forecast,) = self.only_case().forecasts
        first = forecast.settlement.observation.entry
        zero = deepcopy(first)
        zero["ym"] = "2027-04"
        zero["eps"]["actual"] = 0
        later = deepcopy(first)
        later["lockedAt"] = "2026-12-04T13:00:00Z"
        later["eps"]["mine"] = 5
        result = ForecastLedger(self.database.parent, simulated=True).score("AVGO", [later, zero, first])
        self.assertAlmostEqual(result.mape, 8.5)
        self.assertEqual(result.samples, 1)


class VendorIntegrityTest(unittest.TestCase):
    def test_every_vendored_domain_alpha_file_has_the_original_sha256(self):
        repo = Path(__file__).resolve().parents[1]
        manifest = json.loads(Path(__file__).with_name("vendor-domain-alpha-sha256.json").read_text(encoding="utf-8"))
        output = subprocess.check_output(["git", "ls-files", "-z", "--", "vendor/domain-alpha-mcp"], cwd=repo)
        self.assertEqual(set(output.decode().strip("\0").split("\0")), set(manifest))
        for filename, expected in manifest.items():
            with self.subTest(filename=filename):
                self.assertEqual(sha256((repo / filename).read_bytes()).hexdigest(), expected)


class LiveSimulationTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.database = directory / "live.sqlite3"
        self.simulation_db = directory / "live-simulation.sqlite3"
        self.gateway = RecordedGateway(push_enabled=True)
        self.ray = "U" + "a" * 32
        self.group = {"source_type": "group", "chat_id": "demo-filming-group", "mentionees": [{"isSelf": True}]}

    def live_client(self):
        with (patch("line_advisor.api.read_keychain", side_effect=[b"mock-line-token", OFFLINE_SIGNER, self.ray.encode()]),
              patch("line_advisor.api.live_research") as real_research,
              patch("line_advisor.api.LineGateway", return_value=self.gateway)):
            app = live_app(self.database, push_enabled=True)
        real_research.return_value.prepare.side_effect = AssertionError("Simulation invoked the live research model")
        return self.enterContext(TestClient(app, base_url="http://localhost"))

    def simulate(self, client, *, command=RELEASE, user_id=None, **source):
        post_event(client, "question", command, user_id=user_id or self.ray, **source).raise_for_status()
        return self.gateway.replies[-1]

    def saved_demo(self):
        return SQLiteDemoStore(self.simulation_db, AdvisorLedger).read()

    def test_live_signed_release_marks_card_and_audit_and_does_not_touch_main_database(self):
        client = self.live_client()
        before = self.database.read_bytes()
        result = self.simulate(client, **self.group)
        self.assertEqual(result["altText"], "對帳結果 · 模擬")
        self.assertIn("不計入真實準確率", flex_text(result))
        self.assertIn("實際值 4 USD/股", flex_text(result))
        url = action(result, "uri")["uri"]
        html = visit(client, url).raise_for_status().text
        self.assertIn("<h1>研究案件稽核 · 模擬</h1>", html)
        self.assertIn("固定模擬情境，不計入真實帳本或準確率。", html)
        self.assertIn("載入固定模擬情境", html)
        self.assertIn("預測鎖定", html)
        self.assertIn("財報對帳", html)
        self.assertEqual(client.get(urlsplit(url).path).status_code, 403)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self.gateway.pushes, [])
        _, receipts = self.saved_demo()
        self.assertNotIn("confirmation_approved", [item.kind for item in receipts])

    def test_live_group_does_not_allow_non_ray_to_release_and_unsupported_ticker_has_no_case(self):
        client = self.live_client()
        reply = self.simulate(client, user_id="U" + "b" * 32, **self.group)
        self.assertIn("只有理專本人", reply["text"])
        reply = self.simulate(client, command="模擬公布 NVDA", **self.group)
        self.assertIn("固定模擬情境是 AVGO", reply["text"])
        self.assertEqual(self.saved_demo()[1], [])
        self.assertEqual(self.gateway.pushes, [])

    def test_fresh_message_repeats_demo_in_same_chat_but_webhook_redelivery_reuses_case(self):
        client = self.live_client()
        first = self.simulate(client, event_id="first", **self.group)
        repeated = self.simulate(client, event_id="first", **self.group)
        second = self.simulate(client, event_id="second", **self.group)
        first_path = urlsplit(action(first, "uri")["uri"]).path
        self.assertEqual(urlsplit(action(repeated, "uri")["uri"]).path, first_path)
        self.assertNotEqual(urlsplit(action(second, "uri")["uri"]).path, first_path)
        self.assertEqual(flex_text(second), flex_text(first))
        ledger, receipts = self.saved_demo()
        self.assertEqual(len(ledger.cases), 2)
        self.assertEqual(sum(item.kind == "forecast_reconciled" for item in receipts), 2)

    def test_explicit_simulated_confirmation_is_scoped_and_reuses_its_case_for_release(self):
        client = self.live_client()
        card = self.simulate(client, command="模擬預測 AVGO", **self.group)
        self.assertIn("模擬 · 確認後", flex_text(card))
        case = next(iter(self.saved_demo()[0].cases.values()))
        self.assertGreater(case.confirmation.expires_at, datetime.now(timezone.utc))
        data = action(card, "postback")["data"]
        self.assertIn("op=simulate_confirm", data)
        postback = {"source_type": "group", "chat_id": self.group["chat_id"]}
        post_event(client, "postback", data, user_id="U" + "b" * 32, **postback).raise_for_status()
        self.assertIn("只有理專本人", self.gateway.replies[-1]["text"])
        post_event(client, "postback", data, user_id=self.ray, source_type="group", chat_id="other-chat").raise_for_status()
        self.assertIn("找不到這張確認卡", self.gateway.replies[-1]["text"])
        post_event(client, "postback", data, user_id=self.ray, **postback).raise_for_status()
        self.assertIn("研究結果 · 模擬", flex_text(self.gateway.replies[-1]))
        result = self.simulate(client, **self.group)
        self.assertEqual(urlsplit(action(result, "uri")["uri"]).path, f"/audit/{case.id}")
        self.assertEqual(self.gateway.pushes, [])

    def test_real_accuracy_uses_only_real_forecasts_even_after_simulating_the_same_period(self):
        tool = ForecastLedger(self.database.parent)
        clock = datetime.fromisoformat(FIXTURE["clock"])
        app = create_app(self.database, gateway=self.gateway, signing_key=OFFLINE_SIGNER, ray_user_id=self.ray,
                         clock=lambda: clock, forecasting=tool, open_research=fixture_research(FIXTURE),
                         simulation=ReconciliationSimulation(self.simulation_db))
        client = self.enterContext(TestClient(app, base_url="http://localhost"))
        self.gateway.push_enabled = False
        self.simulate(client, command=FIXTURE["question"])
        data = action(self.gateway.replies[-1], "postback")["data"]
        post_event(client, "postback", data, user_id=self.ray).raise_for_status()
        store = SQLiteDemoStore(self.database, AdvisorLedger)
        before = store.read()
        real_lock = next(iter(before[0].cases.values())).forecasts[0]
        self.assertFalse(real_lock.simulated)
        self.assertIn("8.50%", flex_text(self.simulate(client)))
        self.assertEqual(store.read(), before)

        run_native = tool.execute

        def observed_market(operation, data, **options):
            if operation == "reconcile":
                entry = deepcopy(real_lock.entry)
                entry["eps"]["actual"] = 6
                entry["reconciledAt"] = "2027-03-04T21:00:00Z"
                return {"status": "settled", "actual": "6", "entry": entry, "reported_on": "2027-03-04",
                        "checked_at": "2027-03-04T21:00:00Z"}
            if operation == "accuracy":
                return {"samples": 4, "mdape": 2.0}
            self.assertEqual(len(data["entries"]), 1)
            return run_native(operation, data, **options)

        with patch.object(tool, "execute", side_effect=observed_market):
            real = self.simulate(client, command="對帳 AVGO 2027-01")
        self.assertEqual(real["altText"], "對帳結果")
        self.assertIn("EPS 帳本 MAPE 39.00%（1 期，樣本不足）", flex_text(real))
        self.assertIn("實際值 6 USD/股", flex_text(real))
        self.assertNotIn("模擬", flex_text(real))

    def test_unsigned_live_release_has_no_effect(self):
        client = self.live_client()
        body, signed = fixture_packet("question", RELEASE, user_id=self.ray)
        self.assertEqual(client.post("/line/webhook", content=body).status_code, 401)
        self.assertEqual(client.post("/line/webhook", content=body + b" ", headers={"X-Line-Signature": signed}).status_code, 401)
        self.assertEqual(self.saved_demo()[1], [])
        self.assertEqual(self.gateway.replies, [])
