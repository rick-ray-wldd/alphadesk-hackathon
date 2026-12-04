from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from m1.demo import replay
from m1.workflow import DEMO_CHARGES, monthly_increase
from m4.api import STATE_DIRECTORY, create_app
from m4.workflow import DemoClock


class SubscriptionRuleTest(unittest.TestCase):
    def test_only_compares_consecutive_bills_of_the_same_subscription(self):
        september, october, november = DEMO_CHARGES
        self.assertIsNone(monthly_increase([october, september]))
        self.assertIsNone(monthly_increase([september, november]))
        different_subscription = november.model_copy(update={"subscription_id": "MOCK-OTHER"})
        self.assertIsNone(monthly_increase([october, different_subscription]))
        increase = monthly_increase([november, september, october])
        self.assertEqual((increase.difference_twd, increase.next_billing_on), (70, date(2026, 12, 15)))


class M1ApiTest(unittest.TestCase):
    def setUp(self):
        STATE_DIRECTORY.mkdir(exist_ok=True)
        folder = self.enterContext(TemporaryDirectory(dir=STATE_DIRECTORY))
        self.clock = DemoClock(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc))
        self.client = self.enterContext(TestClient(create_app(Path(folder) / "ledger.sqlite3", clock=self.clock)))

    def scan(self):
        return self.client.post("/api/m1/scan").raise_for_status().json()

    def approve(self, confirmation_id):
        return self.client.post(f"/api/m1/confirmations/{confirmation_id}/approve", json={"actor": "holder"})

    def test_replay_and_console_routes(self):
        self.assertIn("帳務與訂閱巡檢", self.client.get("/m1").raise_for_status().text)
        self.assertIn('href="/m1"', self.client.get("/").raise_for_status().text)
        replay(self.client)

    def test_rescan_does_not_duplicate_and_expired_card_does_not_create_reminder(self):
        first = self.scan()
        self.assertEqual(self.scan(), first)
        self.clock.start += timedelta(minutes=5)
        response = self.approve(first["inspection"]["confirmation_id"])
        self.assertEqual((response.status_code, response.json()["outcome"]), (409, "expired"))
        self.assertEqual(self.approve(first["inspection"]["confirmation_id"]).status_code, 409)
        current = self.scan()
        self.assertIsNone(current["inspection"]["reminder_on"])
        self.assertEqual([r["kind"] for r in current["receipts"]][-1], "reminder_confirmation_expired")
        self.assertEqual(len(current["receipts"]), 4)

    def test_reset_preserves_m4_state_and_stale_m1_confirmation_cannot_approve(self):
        self.client.post("/api/m4/transactions", json={"scenario": "overseas"}).raise_for_status()
        first = self.scan()["inspection"]
        reset = self.client.post("/api/m1/reset").raise_for_status().json()
        self.assertIsNone(reset["inspection"])
        self.assertEqual(reset["receipts"], [])
        second = self.scan()["inspection"]
        self.assertNotEqual(second["confirmation_id"], first["confirmation_id"])
        self.assertEqual(self.approve(first["confirmation_id"]).status_code, 404)
        m4 = self.client.get("/api/m4").raise_for_status().json()
        self.assertEqual(m4["ledger"]["transactions"][0]["amount_twd"], 40)
