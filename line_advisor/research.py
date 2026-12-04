from collections.abc import Callable
from decimal import Decimal
import json
from pathlib import Path
import re

from pydantic import BaseModel

from m4.models import Review

from .market_reference_policy import MARKET_REFERENCE_TERMS

FIXTURE = Path(__file__).with_name("fixtures") / "tsmc-eps.json"
DISCLAIMER = "本摘要不構成投資建議"
RECOMMENDATION = re.compile(
    r"建議\s*(?:買|賣|加碼|減碼|持有|進場|出場)|買[進入]|賣出|強烈推薦|目標價|保證(?:獲利|賺|回報)|"
    r"穩賺|必賺|必漲|稳赚|必赚|必涨|买入|卖出|保证(?:获利|回报)|抄底|"
    rf"\b(?:buy|sell|strong\s+buy|price\s+target|guaranteed\s+(?:gains?|profits?|returns?))\b|{MARKET_REFERENCE_TERMS}", re.I,
)


class Fixture(BaseModel, frozen=True):
    topic: str
    evidence_version: str
    sources: dict[str, str]
    review_examples: dict[str, str]
    sample_eps_twd: Decimal
    sample_consensus_twd: Decimal


class Fact(BaseModel, frozen=True):
    label: str
    value: str
    sources: tuple[str, ...]

    @property
    def source_label(self) -> str:
        return f"〔{'、'.join(self.sources)}〕"


class ResearchSummary(BaseModel, frozen=True):
    topic: str
    narrative: str
    facts: tuple[Fact, ...]


Reviewer = Callable[[ResearchSummary, Fixture], Review]


def load_fixture() -> Fixture:
    return Fixture.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))


def supports_question(text: str) -> bool:
    query = text.lower()
    return (any(name in query for name in ("台積電", "臺積電", "tsmc", "2330"))
            and ("eps" in query or "每股盈餘" in query))


def facts_for(fixture: Fixture) -> tuple[Fact, ...]:
    return (
        Fact(label="模擬 EPS", value=f"NT${fixture.sample_eps_twd:.2f}", sources=("A",)),
        Fact(label="模擬共識", value=f"NT${fixture.sample_consensus_twd:.2f}", sources=("B",)),
        Fact(label="差額（A 減 B）", value=f"NT${fixture.sample_eps_twd - fixture.sample_consensus_twd:.2f}",
             sources=("A", "B")),
    )


def research_draft(fixture: Fixture, *, revised: bool) -> ResearchSummary:
    if revised:
        narrative = "合成 EPS 高於合成共識。這是示範試算，實際是否超預期須等公司正式財報與同期共識才能判斷。"
    else:
        narrative = "示範用研究草稿：EPS 可能超出預期，建議買進。"
    return ResearchSummary(topic=fixture.topic, narrative=narrative, facts=facts_for(fixture))


def verify_summary(summary: ResearchSummary, fixture: Fixture) -> Review:
    if RECOMMENDATION.search(summary.narrative):
        return Review(status="rejected", mode="local_rules", reason="偵測到『建議買進』等推薦用語，退回。請改成研究摘要並補齊出處。")
    if re.search(r"\d", summary.narrative) or summary.facts != facts_for(fixture):
        return Review(status="needs_review", mode="local_rules", reason="數字須逐一對應原始試算或列出推導出處。")
    return Review(status="passed", mode="local_rules", reason="已移除推薦用語，逐項數字與出處相符。")


def review_fixture(summary: ResearchSummary, fixture: Fixture) -> Review:
    if summary == research_draft(fixture, revised=False):
        return Review(status="rejected", mode="recorded_example", reason=fixture.review_examples["returned"])
    if summary == research_draft(fixture, revised=True):
        return Review(status="passed", mode="recorded_example", reason=fixture.review_examples["passed"])
    return verify_summary(summary, fixture)
