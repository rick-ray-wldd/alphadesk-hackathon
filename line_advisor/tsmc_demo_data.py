from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

FIXTURE = Path(__file__).with_name("fixtures") / "demo-2330.json"
VOICE_FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/tsmc-demo-voice.mp3"
VOICE_ID = "23302330"
MEETING_FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/tsmc-demo-meeting.mp3"
MEETING_ID = "23302331"


class Decision(BaseModel, frozen=True):
    label: str
    context: str
    recommendation: str
    alternative: str | None = None
    answer: str


class Paragraph(BaseModel, frozen=True):
    title: str
    text: str


class Stage(BaseModel, frozen=True):
    id: str
    title: str
    status: str
    lines: tuple[str, ...]


class Citation(BaseModel, frozen=True):
    name: str
    date: str
    url: str | None = None


class VoiceTheme(BaseModel, frozen=True):
    label: str
    keywords: tuple[str, ...]
    question: str


class VoiceTopic(BaseModel, frozen=True):
    label: str
    excerpt: str
    question: str


class PeerMultiple(BaseModel, frozen=True):
    company: str
    ticker: str
    pe: str | None = None
    ps: str | None = None
    date: str
    source: str


class CoreFactor(BaseModel, frozen=True):
    name: str
    range: str
    source: str
    excluded: str


class CoreAnalysis(BaseModel, frozen=True):
    growth_low: Decimal
    growth_high: Decimal
    growth_selected: Decimal
    usd_100m: Decimal = Field(gt=0)
    twd_trillion: Decimal = Field(gt=0)
    cowos_low: Decimal = Field(gt=0)
    cowos_high: Decimal = Field(gt=0)
    consensus: Decimal
    cross_check: str
    weakest: str
    missing: str
    answer_fields: tuple[str, str, str, str]
    factors: tuple[CoreFactor, CoreFactor, CoreFactor, CoreFactor]

    @model_validator(mode="after")
    def validate_ranges(self):
        if not self.growth_low <= self.growth_selected <= self.growth_high or self.cowos_low > self.cowos_high:
            raise ValueError("2330 demo ranges are out of order")
        return self


class DemoContent(BaseModel, frozen=True):
    version: str
    ticker: Literal["2330"]
    company: str
    period: str
    preface: str
    audio_topics: tuple[VoiceTheme, ...] = Field(min_length=1, max_length=3)
    decisions: tuple[Decision, Decision, Decision]
    analysis: CoreAnalysis
    report_sections: tuple[Paragraph, ...]
    customer_summary: tuple[str, ...] = Field(min_length=1, max_length=3)
    peer_multiples: tuple[PeerMultiple, ...] = ()
    stages: tuple[Stage, ...] = Field(min_length=6, max_length=6)
    sources: dict[str, Citation]


class DemoSession(BaseModel):
    content: DemoContent
    edition: str
    created_at: datetime
    transcript_sha256: str | None = None
    phase: Literal["brief", "factors", "answers", "result"] = "brief"
    customer_approved_at: datetime | None = None
    decision_notes: dict[str, str] = Field(default_factory=dict)
    advisor_answers: dict[str, str] = Field(default_factory=dict)
    events: set[str] = Field(default_factory=set)
