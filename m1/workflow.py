from calendar import monthrange
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from demo_core.models import (
    CONFIRMATION_MINUTES,
    Actor,
    DemoLedger,
    Level,
    Receipt,
    ReceiptEvent,
    WorkflowError,
    require_holder,
)
from demo_core.storage import LedgerChange, LedgerStore

POLICY_VERSION = "M1-v1"
Approval = Literal["created", "already_created", "expired"]


class Charge(BaseModel, frozen=True):
    subscription_id: str
    billed_on: date
    amount_twd: int


DEMO_CHARGES = tuple(
    Charge(subscription_id="MOCK-STREAMING", billed_on=date(2026, month, 15), amount_twd=amount)
    for month, amount in ((9, 390), (10, 390), (11, 460))
)


class PriceIncrease(BaseModel, frozen=True):
    previous_twd: int
    current_twd: int
    difference_twd: int
    annualized_difference_twd: int
    next_billing_on: date


def monthly_increase(charges: Sequence[Charge]) -> PriceIncrease | None:
    """Compare consecutive bills of one subscription with known monthly cadence."""
    ordered = sorted(charges, key=lambda charge: charge.billed_on)
    if len(ordered) < 2:
        return None
    previous, current = ordered[-2:]
    previous_month = previous.billed_on.year * 12 + previous.billed_on.month - 1
    current_month = current.billed_on.year * 12 + current.billed_on.month - 1
    if (
        current.subscription_id != previous.subscription_id
        or current_month != previous_month + 1
        or current.amount_twd <= previous.amount_twd
    ):
        return None
    year, month_index = divmod(current_month + 1, 12)
    month = month_index + 1
    billing_day = min(current.billed_on.day, monthrange(year, month)[1])
    difference = current.amount_twd - previous.amount_twd
    return PriceIncrease(
        previous_twd=previous.amount_twd,
        current_twd=current.amount_twd,
        difference_twd=difference,
        annualized_difference_twd=difference * 12,
        next_billing_on=date(year, month, billing_day),
    )


class Inspection(BaseModel):
    charges: tuple[Charge, ...]
    increase: PriceIncrease
    confirmation_id: str
    expires_at: datetime
    status: Literal["pending", "approved", "expired"] = "pending"
    reminder_on: date | None = None


class M1Ledger(DemoLedger):
    inspection: Inspection | None = None


class M1View(BaseModel):
    run_number: int
    inspection: Inspection | None
    receipts: list[Receipt]


class M1Workflow:
    def __init__(self, store: LedgerStore[M1Ledger], now: Callable[[], datetime]):
        self.store = store
        self.now = now

    def dashboard(self) -> M1View:
        ledger, receipts = self.store.read()
        return M1View(run_number=ledger.run_number, inspection=ledger.inspection, receipts=receipts)

    def scan(self) -> M1View:
        with self.store.change() as change:
            if change.ledger.inspection is None:
                increase = monthly_increase(DEMO_CHARGES)
                if increase is None:
                    raise RuntimeError("The M1 demo requires a month-over-month increase.")
                now = self.now()
                inspection = Inspection(
                    charges=DEMO_CHARGES,
                    increase=increase,
                    confirmation_id=f"MOCK-M1-CONF-{change.ledger.run_number:02}",
                    expires_at=now + timedelta(minutes=CONFIRMATION_MINUTES),
                )
                change.ledger.inspection = inspection
                self.record(change, inspection, now, "subscription_scanned", "C", "已比對三筆合成月費。")
                self.record(change, inspection, now, "price_increase_detected", "C",
                            f"月費 NT${increase.previous_twd} → NT${increase.current_twd}。")
                self.record(change, inspection, now, "reminder_proposed", "C", "已出卡，請持卡人確認是否建立提醒。")
        return self.dashboard()

    def approve(self, confirmation_id: str, actor: Actor) -> Approval:
        require_holder(actor)
        with self.store.change() as change:
            inspection = change.ledger.inspection
            if inspection is None or inspection.confirmation_id != confirmation_id:
                raise WorkflowError(404, "找不到這張確認卡。")
            if inspection.status == "approved":
                return "already_created"
            if inspection.status == "expired":
                return "expired"
            now = self.now()
            if now >= inspection.expires_at:
                inspection.status = "expired"
                self.record(change, inspection, now, "reminder_confirmation_expired", "A", "確認已過期，未建立提醒。")
                return "expired"
            inspection.status = "approved"
            inspection.reminder_on = inspection.increase.next_billing_on - timedelta(days=1)
            self.record(change, inspection, now, "reminder_approved", "A", "模擬持卡人核准。")
            self.record(change, inspection, now, "reminder_created", "A",
                        f"已建立 {inspection.reminder_on} 的本機提醒紀錄。")
            return "created"

    def reset(self) -> M1View:
        ledger = self.store.reset()
        return M1View(run_number=ledger.run_number, inspection=None, receipts=[])

    @staticmethod
    def record(change: LedgerChange[M1Ledger], inspection: Inspection, now: datetime,
               kind: str, level: Level, detail: str) -> None:
        latest_bill = inspection.charges[-1]
        change.events.append(ReceiptEvent(
            kind=kind, at=now, level=level, detail=detail, confirmation_id=inspection.confirmation_id,
            policy_version=POLICY_VERSION, evidence_version=f"{latest_bill.subscription_id}:{latest_bill.billed_on}",
        ))
