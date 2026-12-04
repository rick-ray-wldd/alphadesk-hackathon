from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

Actor = Literal["holder", "staff", "scheduler", "external"]
Level = Literal["A", "B", "C", "D"]
ACTOR_LEVELS: dict[Actor, Level] = {
    "holder": "A",
    "staff": "B",
    "scheduler": "C",
    "external": "D",
}
CONFIRMATION_MINUTES = 5
ConfirmationStatus = Literal["pending", "approved", "rejected", "expired"]


class TimedConfirmation(BaseModel):
    id: str
    case_id: str
    status: ConfirmationStatus = "pending"
    expires_at: datetime
    evidence_version: str

    def status_at(self, now: datetime) -> ConfirmationStatus:
        return "expired" if self.status == "pending" and now >= self.expires_at else self.status


class ActorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor: Actor


class ReceiptEvent(BaseModel):
    kind: str
    at: datetime
    level: Level
    detail: str
    case_id: str | None = None
    confirmation_id: str | None = None
    policy_version: str
    evidence_version: str | None = None
    review_mode: Literal["local_rules", "recorded_example", "unavailable"] | None = None
    fingerprint: str | None = None
    previous_fingerprint: str | None = None


class Receipt(ReceiptEvent):
    id: int


class DemoLedger(BaseModel):
    run_number: int = 1
    receipt_floor: int = 0


class WorkflowError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status


def require_holder(actor: Actor) -> None:
    if ACTOR_LEVELS[actor] != "A":
        raise WorkflowError(403, "示範中只有 A 級模擬持卡人可操作確認卡。")
