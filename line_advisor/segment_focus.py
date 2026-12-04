from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from .domain_alpha import TICKER, tool_environment

ATTRIBUTION = "研究流程參考隊友的有機體研究 workflow"
QuestionKind = Literal["research", "news"]
NEWS_LABEL = "新消息／預期差"
NEWS_METRIC = "全公司營收與毛利的變動"
NEWS_UNIT = "公司原始幣別"
QUARTER = re.compile(r"([1-4])Q(\d{2})\Z", re.ASCII)
BRIDGE = Path(__file__).with_name("segment_focus.mjs")
DEMO_SEGMENTS = Path(__file__).with_name("fixtures") / "research-flow" / "segments.json"


class SegmentRow(BaseModel, frozen=True):
    name: str
    revenue: Decimal | None
    share: Decimal | None
    growth: Decimal | None
    required: bool


class SegmentFocus(BaseModel, frozen=True):
    ticker: str
    period: str | None = None
    citation: str | None = None
    rows: tuple[SegmentRow, ...] = ()
    selected: frozenset[int] = frozenset()

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(row.name for i, row in enumerate(self.rows) if i in self.selected or row.required)


class FocusSession(BaseModel):
    focus: SegmentFocus
    question: str
    requester_alias: str
    submitted: bool = False
    core_question: str | None = None
    question_kind: QuestionKind | None = None
    question_event: str | None = None
    audio_transcript_sha256: str | None = None


class SegmentHistory(BaseModel):
    names: list[str] = Field(min_length=1, max_length=48)
    values: dict[str, dict[str, Decimal]]
    source: str = Field(min_length=1, max_length=300)
    date: date


def read_focus(ticker: str, document: object) -> SegmentFocus:
    empty = SegmentFocus(ticker=ticker)
    try:
        history = SegmentHistory.model_validate(document)
    except ValidationError:
        return empty
    names = list(dict.fromkeys(history.names))
    if any(not name.strip() or len(name) > 90 for name in names):
        return empty
    periods = {p for name in names for p in history.values.get(name, {}) if QUARTER.fullmatch(p)}
    if not periods:
        return empty
    period = max(periods, key=lambda p: (int(p[2:]), int(p[0])))
    previous = f"{period[0]}Q{(int(period[2:]) - 1) % 100:02}"
    revenues = [history.values.get(name, {}).get(period) for name in names]
    # Vendor uses the sum of disclosed line items. A missing component makes the denominator uncertain.
    total = sum(revenues) if None not in revenues else Decimal(0)
    rows = []
    for name, revenue in zip(names, revenues, strict=True):
        old = history.values.get(name, {}).get(previous)
        share = revenue * 100 / total if revenue is not None and total > 0 else None
        growth = (revenue - old) * 100 / old if revenue is not None and old and old > 0 else None
        required = revenue is not None and total > 0 and revenue * 5 > total
        rows.append(SegmentRow(name=name, revenue=revenue, share=share, growth=growth, required=required))
    return SegmentFocus(ticker=ticker, period=period, citation=f"{history.source}（{history.date}）", rows=tuple(rows),
                        selected=frozenset(i for i, row in enumerate(rows) if row.required))


def native_focus(ticker: str, home: Path) -> SegmentFocus:
    if TICKER.fullmatch(ticker):
        try:
            result = subprocess.run(["node", str(BRIDGE), ticker, str(home)], capture_output=True, check=True,
                                    timeout=4, env=tool_environment())
            return read_focus(ticker, json.loads(result.stdout, parse_float=Decimal))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return SegmentFocus(ticker=ticker)


def demo_focus(ticker: str) -> SegmentFocus:
    document = json.loads(DEMO_SEGMENTS.read_text(encoding="utf-8"), parse_float=Decimal)
    return read_focus(ticker, document.get(ticker))
