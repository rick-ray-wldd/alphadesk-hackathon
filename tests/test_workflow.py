from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from m4.storage import SQLiteLedgerStore
from m4.workflow import DemoClock, M4Workflow, WorkflowError, review_with_rules


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = Path(".m4-state")
        directory.mkdir(exist_ok=True)
        scratch = self.enterContext(TemporaryDirectory(dir=directory))
        self.db_path = Path(scratch) / "ledger.sqlite3"
        self.store = SQLiteLedgerStore(self.db_path)
        self.clock = DemoClock(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc))
        self.workflow = M4Workflow(self.store, self.clock.now, review_with_rules)

    def kinds(self):
        return [receipt.kind for receipt in self.workflow.dashboard().receipts]

    def raise_demo_alert(self):
        self.workflow.inject("overseas")
        return self.workflow.dashboard().ledger.confirmations[0]

    def test_fresh_scenarios_are_idempotent_and_only_overseas_opens_case(self):
        initial = self.workflow.dashboard()
        self.assertEqual(initial.ledger.card_status, "active")
        self.assertEqual(initial.receipts, [])
        baseline = self.workflow.inject("domestic")
        self.assertEqual(self.workflow.inject("domestic"), baseline)
        self.assertIsNone(self.workflow.dashboard().ledger.case)
        alert = self.workflow.inject("overseas")
        self.assertEqual(alert.amount_twd, 40)
        self.assertEqual(self.workflow.inject("overseas"), alert)
        view = self.workflow.dashboard()
        self.assertEqual(view.ledger.case.signals, ("overseas_online", "new_merchant"))
        self.assertEqual(view.ledger.case.review.model_calls, 0)
        self.assertEqual(self.kinds(), ["transaction_injected", "transaction_injected",
                                       "anomaly_detected", "review_completed", "confirmation_issued"])

    def test_roles_expiry_reissue_and_retry(self):
        first = self.raise_demo_alert()
        for actor in ("staff", "scheduler", "external"):
            with self.assertRaises(WorkflowError) as failure:
                self.workflow.decide(first.id, actor, "approve")
            self.assertEqual(failure.exception.status, 403)
        self.workflow.advance_clock()
        expired = self.workflow.decide(first.id, "holder", "approve")
        self.assertEqual((expired.outcome, expired.card_status), ("expired", "active"))
        next_card = self.workflow.issue(first.case_id, "holder")
        self.assertNotEqual(next_card.id, first.id)
        self.assertEqual(self.workflow.issue(first.case_id, "holder"), next_card)
        self.assertEqual(self.workflow.decide(first.id, "holder", "approve").outcome, "expired")
        decision = self.workflow.decide(next_card.id, "holder", "approve")
        self.assertEqual((decision.outcome, decision.card_status), ("approved", "paused"))
        self.assertEqual(self.workflow.decide(next_card.id, "holder", "approve").outcome, "already_approved")
        self.assertEqual(self.kinds().count("mock_card_paused"), 1)
        self.assertEqual(self.kinds().count("confirmation_expired"), 1)

    def test_concurrent_approval_persists_once(self):
        confirmation = self.raise_demo_alert()

        def approve():
            return self.workflow.decide(confirmation.id, "holder", "approve").outcome

        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(approve) for _ in range(2)]
            outcomes = [call.result() for call in calls]
        self.assertCountEqual(outcomes, ["approved", "already_approved"])
        reopened = M4Workflow(SQLiteLedgerStore(self.db_path), self.clock.now, review_with_rules)
        self.assertEqual(reopened.dashboard().ledger.card_status, "paused")
        receipts = reopened.dashboard().receipts
        self.assertEqual([event.kind for event in receipts[-2:]], ["confirmation_approved", "mock_card_paused"])
        self.assertEqual(receipts[-1].evidence_version, confirmation.evidence_version)

    def test_receipts_are_append_only(self):
        self.raise_demo_alert()
        for statement in (
            "UPDATE receipts SET event = '{}' WHERE id = 1",
            "DELETE FROM receipts WHERE id = 1",
        ):
            with self.subTest(statement=statement), self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                with closing(sqlite3.connect(self.db_path)) as connection, connection:
                    connection.execute(statement)
        self.assertEqual(len(self.workflow.dashboard().receipts), 4)

    def test_rejection_and_sweeps(self):
        first = self.raise_demo_alert()
        result = self.workflow.decide(first.id, "holder", "reject")
        self.assertEqual((result.outcome, result.card_status), ("rejected", "active"))
        self.workflow.sweep()
        reissued = self.workflow.issue(first.case_id, "holder")
        self.workflow.advance_clock()
        self.workflow.sweep()
        self.workflow.sweep()
        confirmed = self.workflow.dashboard().ledger.confirmations
        self.assertEqual([(item.id, item.status) for item in confirmed],
                         [(first.id, "rejected"), (reissued.id, "expired")])
        self.assertEqual(self.kinds().count("daily_sweep"), 1)

    def test_review_timeout_and_data_minimization(self):
        def timeout(evidence):
            self.assertEqual(set(evidence.model_dump()),
                             {"card_alias", "transaction_id", "amount_twd", "country", "channel", "signals"})
            raise TimeoutError

        workflow = M4Workflow(self.store, self.clock.now, timeout)
        workflow.inject("overseas")
        state = workflow.dashboard().ledger
        self.assertEqual(state.case.review.status, "needs_review")
        self.assertEqual(state.confirmations, [])
        self.assertEqual(state.card_status, "active")

    def test_unexpected_failure_rolls_back_transaction_and_receipts(self):
        def fail(_evidence):
            raise RuntimeError("test failure")

        workflow = M4Workflow(self.store, self.clock.now, fail)
        with self.assertRaises(RuntimeError):
            workflow.inject("overseas")
        view = workflow.dashboard()
        self.assertEqual(view.ledger.transactions, [])
        self.assertEqual(view.receipts, [])
