from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from .domain_alpha import TICKER
from .tsmc_demo_data import VoiceTopic


class MentionedCompany(BaseModel, frozen=True, extra="forbid"):
    name: str = Field(min_length=1, max_length=40)
    ticker: str = Field(min_length=1, max_length=10, pattern=TICKER.pattern.removesuffix(r"\Z") + "$")


class AudioResearchSummary(BaseModel, frozen=True, extra="forbid"):
    highlights: tuple[Annotated[str, Field(min_length=1, max_length=180)], ...] = Field(min_length=1, max_length=4)
    companies: tuple[MentionedCompany, ...] = Field(max_length=4)
    question: str | None = Field(min_length=2, max_length=260)


class VoiceJob(BaseModel):
    message_id: str | None
    requester_alias: str
    created_at: datetime
    state: Literal["waiting", "working", "ready", "failed"] = "waiting"
    transcript_sha256: str | None = None
    model: str | None = None
    summary: AudioResearchSummary | None = None
    demo_transcript: str | None = None
    demo_topics: tuple[VoiceTopic, ...] = ()
    error: str | None = None
