from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from demo_core.models import DemoLedger, Receipt, TimedConfirmation

Scenario = Literal["domestic", "overseas"]
CardStatus = Literal["active", "paused"]
ReviewStatus = Literal["passed", "needs_review", "rejected"]
Decision = Literal["approve", "reject"]
Outcome = Literal["approved", "rejected", "expired", "already_approved", "closed"]

CARD_ALIAS = "MOCK-CARD-01"
POLICY_VERSION = "M4-v1"


class Transaction(BaseModel):
    id: str
    scenario: Scenario
    amount_twd: int
    merchant: str
    country: str
    channel: str
    occurred_at: datetime


class ReviewEvidence(BaseModel, frozen=True):
    card_alias: str
    transaction_id: str
    amount_twd: int
    country: str
    channel: str
    signals: tuple[str, ...]


class Review(BaseModel, frozen=True):
    status: ReviewStatus
    mode: Literal["local_rules", "recorded_example", "unavailable"]
    reason: str
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_twd: float = 0


class Case(BaseModel):
    id: str
    transaction_id: str
    signals: tuple[str, ...]
    review: Review
    evidence_version: str


class Confirmation(TimedConfirmation):
    action: Literal["pause_mock_card"] = "pause_mock_card"


class Ledger(DemoLedger):
    clock_offset_minutes: int = 0
    card_status: CardStatus = "active"
    transactions: list[Transaction] = Field(default_factory=list)
    case: Case | None = None
    confirmations: list[Confirmation] = Field(default_factory=list)
    last_sweep: date | None = None


class Dashboard(BaseModel):
    now: datetime
    policy_version: str = POLICY_VERSION
    card_alias: str = CARD_ALIAS
    ledger: Ledger
    receipts: list[Receipt]


class DecisionResult(BaseModel):
    outcome: Outcome
    confirmation: Confirmation
    card_status: CardStatus
