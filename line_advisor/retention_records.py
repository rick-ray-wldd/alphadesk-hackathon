from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from .workflow import AdvisorWorkflow


class CustomerDraftRecord(BaseModel):
    text: str
    offered_at: datetime
    line_reply_accepted_at: datetime | None = None


def draft_fingerprint(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def record_customer_draft(workflow: AdvisorWorkflow, case_id: str, text: str, *, accepted: bool = False) -> None:
    fingerprint = draft_fingerprint(text)
    with workflow.store.change() as change:
        case = change.ledger.cases[case_id]
        draft = case.retained_drafts.get(fingerprint)
        if draft is None and not accepted:
            event = workflow.record(change, case, "customer_draft_offered", "C", f"客戶訊息稿 SHA-256 {fingerprint}")
            case.retained_drafts[fingerprint] = CustomerDraftRecord(text=text, offered_at=event.at)
        elif draft is not None and accepted and draft.line_reply_accepted_at is None:
            event = workflow.record(change, case, "customer_draft_reply_accepted", "C",
                                    f"LINE 已接受含客戶訊息稿的回覆請求。SHA-256 {fingerprint}")
            draft.line_reply_accepted_at = event.at
