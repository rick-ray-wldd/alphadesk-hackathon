from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
from datetime import datetime, timezone
import sqlite3
import unittest

from fastapi.testclient import TestClient

from m4.api import STATE_DIRECTORY, create_app
from m4.demo import replay
from m4.workflow import DemoClock, review_recorded_example


class ApiTest(unittest.TestCase):
    def setUp(self):
        STATE_DIRECTORY.mkdir(exist_ok=True)
        folder = self.enterContext(TemporaryDirectory(dir=STATE_DIRECTORY))
        self.db = Path(folder) / "ledger.sqlite3"

    def test_offline_replay_uses_public_api(self):
        with TestClient(create_app(self.db)) as client:
            replay(client)

    def test_only_known_scenarios_and_explicit_actors_are_accepted(self):
        with TestClient(create_app(self.db)) as client:
            for payload in ({"scenario": "unknown"}, {"scenario": "domestic", "amount_twd": 1}):
                self.assertEqual(client.post("/api/m4/transactions", json=payload).status_code, 422)
            response = client.post("/api/m4/confirmations/absent/decision",
                                   json={"actor": "unknown", "decision": "approve"})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(client.get("/api/m4").json()["receipts"], [])

    def test_recorded_review_is_identified_as_a_fixture(self):
        with TestClient(create_app(self.db, reviewer=review_recorded_example)) as client:
            client.post("/api/m4/transactions", json={"scenario": "overseas"}).raise_for_status()
            state = client.get("/api/m4").raise_for_status().json()
            review = state["ledger"]["case"]["review"]
            self.assertEqual((review["mode"], review["model_calls"]), ("recorded_example", 0))

    def test_serve_console_and_reject_unexpected_host(self):
        with TestClient(create_app(self.db)) as client:
            page = client.get("/").raise_for_status()
            self.assertIn("異常交易與爭議處理", page.text)
            self.assertIn("text/html", page.headers["content-type"])
            self.assertEqual(client.get("/", headers={"Host": "other.test"}).status_code, 400)

    def test_reset_starts_fresh_and_cannot_approve_a_previous_run(self):
        clock = DemoClock(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc))
        with TestClient(create_app(self.db, clock=clock)) as client:
            def post(path, **payload):
                return client.post(f"/api/m4/{path}", json=payload).raise_for_status().json()

            def view():
                return client.get("/api/m4").raise_for_status().json()

            def approve(card_id):
                return client.post(f"/api/m4/confirmations/{card_id}/decision",
                                   json={"actor": "holder", "decision": "approve"})

            initial = view()
            post("transactions", scenario="overseas")
            previous = view()["ledger"]["confirmations"][0]
            approve(previous["id"]).raise_for_status()
            advanced = post("demo-clock/advance")
            self.assertNotEqual(advanced["now"], initial["now"])

            reset = post("reset")
            self.assertEqual(reset["now"], initial["now"])
            self.assertEqual(reset["ledger"]["run_number"], 2)
            self.assertEqual(reset["ledger"]["card_status"], "active")
            self.assertEqual(reset["ledger"]["transactions"], [])
            self.assertEqual(reset["receipts"], [])
            with closing(sqlite3.connect(self.db)) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0],
                                 len(advanced["receipts"]))

            post("transactions", scenario="overseas")
            current = view()["ledger"]["confirmations"][0]
            self.assertNotEqual(current["id"], previous["id"])
            self.assertEqual(approve(previous["id"]).status_code, 404)
            self.assertEqual(view()["ledger"]["card_status"], "active")
            self.assertEqual(approve(current["id"]).raise_for_status().json()["card_status"], "paused")
