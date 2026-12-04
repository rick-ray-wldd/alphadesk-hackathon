from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from demo_core.models import CONFIRMATION_MINUTES, Actor, Level, ReceiptEvent, WorkflowError, require_holder
from demo_core.storage import LedgerChange, LedgerStore

from .models import (
    CARD_ALIAS,
    POLICY_VERSION,
    Case,
    Confirmation,
    Dashboard,
    Decision,
    DecisionResult,
    Ledger,
    Outcome,
    Review,
    ReviewEvidence,
    Scenario,
    Transaction,
)

CARD_LIFETIME = timedelta(minutes=CONFIRMATION_MINUTES)
KNOWN_MERCHANT = "模擬通勤"
Reviewer = Callable[[ReviewEvidence], Review]


class DemoClock:
    def __init__(self, start: datetime | None = None):
        self.start = start

    def now(self) -> datetime:
        return self.start or datetime.now(timezone.utc)


def review_with_rules(evidence: ReviewEvidence) -> Review:
    if evidence.country != "TW" and "new_merchant" in evidence.signals:
        return Review(status="passed", mode="local_rules", reason="海外網路交易與新商家訊號一致。")
    return Review(status="needs_review", mode="local_rules", reason="交易證據需要人工確認。")


def review_recorded_example(evidence: ReviewEvidence) -> Review:
    if evidence.transaction_id == "MOCK-TXN-OVERSEAS" and evidence.amount_twd == 40:
        return Review(status="passed", mode="recorded_example", reason="預置覆核樣本：需由持卡人確認是否暫停。")
    return Review(status="needs_review", mode="recorded_example", reason="這筆證據沒有對應的覆核樣本。")


class M4Workflow:
    def __init__(self, store: LedgerStore[Ledger], now: Callable[[], datetime], reviewer: Reviewer):
        self.store = store
        self.now = now
        self.reviewer = reviewer

    def dashboard(self) -> Dashboard:
        ledger, receipts = self.store.read()
        return Dashboard(now=self.demo_now(ledger), ledger=ledger, receipts=receipts)

    def demo_now(self, ledger: Ledger) -> datetime:
        return self.now() + timedelta(minutes=ledger.clock_offset_minutes)

    def advance_clock(self) -> Dashboard:
        with self.store.change() as change:
            change.ledger.clock_offset_minutes += CONFIRMATION_MINUTES
        return self.dashboard()

    def reset(self) -> Dashboard:
        ledger = self.store.reset()
        return Dashboard(now=self.demo_now(ledger), ledger=ledger, receipts=[])

    def inject(self, scenario: Scenario) -> Transaction:
        with self.store.change() as change:
            existing = next((item for item in change.ledger.transactions if item.scenario == scenario), None)
            if existing:
                return existing

            now = self.demo_now(change.ledger)
            overseas = scenario == "overseas"
            transaction = Transaction(
                id=f"MOCK-TXN-{scenario.upper()}", scenario=scenario,
                amount_twd=40 if overseas else 25,
                merchant="模擬海外商家" if overseas else KNOWN_MERCHANT,
                country="JP" if overseas else "TW", channel="online" if overseas else "in_person",
                occurred_at=now,
            )
            change.ledger.transactions.append(transaction)
            self.record(change, now, "transaction_injected", "C", transaction.id)
            if transaction.country != "TW" and transaction.channel == "online" and transaction.merchant != KNOWN_MERCHANT:
                self.open_case(change, transaction, now)
            return transaction

    def issue(self, case_id: str, actor: Actor) -> Confirmation:
        require_holder(actor)
        with self.store.change() as change:
            ledger = change.ledger
            case = ledger.case
            if case is None or case.id != case_id:
                raise WorkflowError(404, "找不到這筆模擬案件。")
            if case.review.status != "passed" or ledger.card_status != "active":
                raise WorkflowError(409, "案件需要人工確認，或模擬卡片已暫停。")

            now = self.demo_now(ledger)
            pending = next((item for item in ledger.confirmations if item.status == "pending"), None)
            if pending and pending.status_at(now) == "pending":
                return pending
            if pending:
                self.expire(change, pending, now, "A")
            return self.add_confirmation(change, case, now, "A")

    def decide(self, confirmation_id: str, actor: Actor, decision: Decision) -> DecisionResult:
        require_holder(actor)
        with self.store.change() as change:
            ledger = change.ledger
            confirmation = next((item for item in ledger.confirmations if item.id == confirmation_id), None)
            if confirmation is None:
                raise WorkflowError(404, "找不到這張確認卡。")

            now = self.demo_now(ledger)
            outcome: Outcome
            if confirmation.status == "approved" and decision == "approve":
                outcome = "already_approved"
            elif confirmation.status == "expired":
                outcome = "expired"
            elif confirmation.status != "pending":
                outcome = "closed"
            elif confirmation.status_at(now) == "expired":
                self.expire(change, confirmation, now, "A")
                outcome = "expired"
            elif (
                ledger.case is None
                or ledger.case.id != confirmation.case_id
                or ledger.case.evidence_version != confirmation.evidence_version
                or ledger.case.review.status != "passed"
                or ledger.card_status != "active"
            ):
                raise WorkflowError(409, "請重新核對案件與卡片狀態。")
            elif decision == "reject":
                confirmation.status = "rejected"
                self.record(change, now, "confirmation_rejected", "A", "模擬持卡人拒絕。", confirmation)
                outcome = "rejected"
            else:
                confirmation.status = "approved"
                self.record(change, now, "confirmation_approved", "A", "模擬持卡人核准。", confirmation)
                ledger.card_status = "paused"
                self.record(change, now, "mock_card_paused", "A", f"{CARD_ALIAS}：啟用 → 暫停。", confirmation)
                outcome = "approved"
            return DecisionResult(outcome=outcome, confirmation=confirmation, card_status=ledger.card_status)

    def sweep(self) -> Dashboard:
        with self.store.change() as change:
            now = self.demo_now(change.ledger)
            for confirmation in change.ledger.confirmations:
                if confirmation.status == "pending" and confirmation.status_at(now) == "expired":
                    self.expire(change, confirmation, now, "C")
            day = now.astimezone(timezone(timedelta(hours=8))).date()
            if change.ledger.last_sweep != day:
                change.ledger.last_sweep = day
                self.record(change, now, "daily_sweep", "C", "已巡檢模擬案件及逾期確認卡。")
        return self.dashboard()

    def open_case(self, change: LedgerChange[Ledger], transaction: Transaction, now: datetime) -> None:
        signals = ("overseas_online", "new_merchant")
        evidence = ReviewEvidence(
            card_alias=CARD_ALIAS, transaction_id=transaction.id,
            amount_twd=transaction.amount_twd, country=transaction.country,
            channel=transaction.channel, signals=signals,
        )
        try:
            review = self.reviewer(evidence)
        except TimeoutError:
            review = Review(status="needs_review", mode="unavailable", reason="覆核逾時，請人工確認。")
        run_number = change.ledger.run_number
        case = Case(
            id=f"MOCK-CASE-{run_number:02}", transaction_id=transaction.id,
            signals=signals, review=review, evidence_version=f"{transaction.id}:{POLICY_VERSION}:{run_number}",
        )
        change.ledger.case = case
        self.record(change, now, "anomaly_detected", "C", "海外網路交易、新商家。", case_id=case.id)
        self.record(change, now, "review_completed", "C", review.reason, case_id=case.id)
        if review.status == "passed":
            self.add_confirmation(change, case, now, "C")

    def add_confirmation(self, change: LedgerChange[Ledger], case: Case, now: datetime, level: Level) -> Confirmation:
        run_number = change.ledger.run_number
        prefix = "MOCK-CONF" if run_number == 1 else f"MOCK-CONF-R{run_number:02}"
        confirmation = Confirmation(
            id=f"{prefix}-{len(change.ledger.confirmations) + 1:02}", case_id=case.id,
            expires_at=now + CARD_LIFETIME, evidence_version=case.evidence_version,
        )
        change.ledger.confirmations.append(confirmation)
        self.record(change, now, "confirmation_issued", level, "暫停模擬卡片，五分鐘內有效。", confirmation)
        return confirmation

    def expire(self, change: LedgerChange[Ledger], confirmation: Confirmation, now: datetime, level: Level) -> None:
        confirmation.status = "expired"
        self.record(change, now, "confirmation_expired", level, "確認已過期，卡片狀態未變。", confirmation)

    @staticmethod
    def record(change: LedgerChange[Ledger], now: datetime, kind: str, level: Level, detail: str,
               confirmation: Confirmation | None = None, *, case_id: str | None = None) -> None:
        case_id = confirmation.case_id if confirmation else case_id
        case = change.ledger.case if case_id else None
        change.events.append(ReceiptEvent(
            kind=kind, at=now, level=level, detail=detail,
            case_id=case_id,
            confirmation_id=confirmation.id if confirmation else None,
            policy_version=POLICY_VERSION,
            evidence_version=case.evidence_version if case else None,
            review_mode=case.review.mode if case else None,
        ))
