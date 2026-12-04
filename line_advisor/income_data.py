from datetime import date
from decimal import Decimal, localcontext
import json
from pathlib import Path
import re
import subprocess
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError

from demo_core.models import WorkflowError

from .domain_alpha import TICKER, ToolFact, tool_environment
from .open_research import EvidenceRow

METRICS = {"revenue": "全公司營收", "grossProfit": "全公司毛利"}
HOSTS = {"www.nasdaq.com", "api.nasdaq.com", "nasdaq.com", "www.zacks.com", "zacks.com"}
MONEY = re.compile(r"([+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,15})(?:\.[0-9]{1,4})?)(萬|億)?\Z")
PERCENT = re.compile(r"[+-]?[0-9]{1,3}(?:\.[0-9]{1,4})?%?\Z")
ORDER_IN_TEXT = re.compile(r"(?<![-0-9.])([0-9]+(?:\.[0-9]{1,4})?)\s*(萬|億)")
BRIDGE = Path(__file__).with_name("segment_focus.mjs")


class IncomeBaseline(BaseModel, frozen=True):
    revenue: EvidenceRow
    gross: EvidenceRow


class ConsensusQuote(BaseModel, frozen=True):
    metric: Literal["revenue", "grossProfit"]
    period: str
    value: Decimal = Field(gt=0, max_digits=24, decimal_places=8)
    unit: Literal["USD", "TWD"]
    sourceName: str = Field(min_length=1, max_length=120)
    date: date
    url: str = Field(max_length=500)
    sourceType: Literal["sellside"]


class IncomeFactor(BaseModel, frozen=True):
    name: str
    unit: str
    low: Decimal | None = None
    high: Decimal | None = None
    suggested_low: Decimal | None = None
    suggested_high: Decimal | None = None
    source: str


class IncomeDraft(BaseModel):
    key: str
    case_id: str
    row: int
    affected_line: str
    currency: Literal["USD", "TWD"]
    period: str
    baseline: tuple[IncomeBaseline, ...]
    factors: tuple[IncomeFactor, ...]
    input_events: set[str] = Field(default_factory=set)
    editing: int | None = None
    finished_key: str | None = None

    @property
    def stage(self) -> int:
        return next((i for i, factor in enumerate(self.factors) if factor.low is None), len(self.factors))

    @property
    def current_factor(self) -> int:
        return self.editing if self.editing is not None else self.stage


class IncomeScenario(BaseModel, frozen=True):
    factors: tuple[IncomeFactor, ...]
    affected_line: str
    delta_low: Decimal
    delta_high: Decimal
    gross_delta_low: Decimal
    gross_delta_high: Decimal
    currency: Literal["USD", "TWD"]
    period: str
    baseline: tuple[IncomeBaseline, ...] = ()
    consensus: dict[str, ConsensusQuote] = Field(default_factory=dict)


def scenario_from(draft: IncomeDraft, quotes: dict[str, ConsensusQuote]) -> IncomeScenario:
    order, share, timing, margin = draft.factors
    assert all(factor.low is not None and factor.high is not None for factor in draft.factors)
    with localcontext() as context:
        context.prec = 60
        low = order.low * share.low * timing.low / 10_000
        high = order.high * share.high * timing.high / 10_000
        gross = [revenue * rate / 100 for revenue in (low, high) for rate in (margin.low, margin.high)]
    return IncomeScenario(factors=draft.factors, affected_line=draft.affected_line, delta_low=low, delta_high=high,
                          gross_delta_low=min(gross), gross_delta_high=max(gross), currency=draft.currency,
                          period=draft.period, baseline=draft.baseline, consensus=quotes)


def from_company_filing(fact: ToolFact) -> bool:
    host = urlsplit(fact.url).hostname
    return host == "data.sec.gov" or (host == "api.finmindtrade.com" and "TaiwanStockFinancialStatements" in fact.url)


def baselines_from(ticker: str, evidence: list[EvidenceRow]) -> tuple[IncomeBaseline, ...]:
    pairs = {}
    for row in evidence:
        fact = row.fact
        if row.ticker == ticker and fact.metric in METRICS and from_company_filing(fact):
            key = (fact.period, fact.unit, fact.url, row.snapshot_at)
            pairs.setdefault(key, {}).setdefault(fact.metric, row)
    known = {}
    for key in sorted(pairs, key=lambda item: (item[0], item[3] is None), reverse=True):
        pair = pairs[key]
        if pair.keys() != METRICS.keys():
            continue
        revenue, gross = pair["revenue"], pair["grossProfit"]
        if Decimal(revenue.fact.value) > 0 and Decimal(gross.fact.value) <= Decimal(revenue.fact.value):
            known.setdefault(revenue.fact.period, IncomeBaseline(revenue=revenue, gross=gross))
    return tuple(known.values())[:4]


def annual_baseline(baseline: tuple[IncomeBaseline, ...], currency: str) -> tuple[Decimal, Decimal] | None:
    if len(baseline) != 4 or any(row.revenue.fact.unit != currency for row in baseline):
        return None
    try:
        periods = [date.fromisoformat(row.revenue.fact.period) for row in baseline]
    except ValueError:
        return None
    if any(not 65 <= (newer - older).days <= 110 for newer, older in zip(periods, periods[1:])):
        return None
    return (sum(Decimal(row.revenue.fact.value) for row in baseline),
            sum(Decimal(row.gross.fact.value) for row in baseline))


def amount_value(value: str) -> Decimal:
    if amount := MONEY.fullmatch(value):
        return Decimal(amount[1].replace(",", "")) * {None: 1, "萬": 10_000, "億": 100_000_000}[amount[2]]
    raise WorkflowError(422, "訂單金額請輸入數字，支援公司幣別的「萬」或「億」。")


def parse_range(message: str, factor: IncomeFactor) -> tuple[Decimal, Decimal]:
    words = message.split()
    if len(words) != 2:
        raise WorkflowError(422, "請輸入「區間 低值 高值」，兩個值以空格分開。")
    if factor.unit == "%":
        if not all(PERCENT.fullmatch(word) for word in words):
            raise WorkflowError(422, "此因子請輸入百分比，例如「區間 25% 40%」。")
        low, high = (Decimal(word.removesuffix("%")) for word in words)
        minimum = -100 if factor.name == "增量毛利率" else 0
        if not minimum <= low <= high <= 100:
            raise WorkflowError(422, f"低值需小於或等於高值，且介於 {minimum}% 和 100%。")
    else:
        low, high = (amount_value(word) for word in words)
        if not 0 <= low <= high <= Decimal("1e16"):
            raise WorkflowError(422, "訂單金額的低值與高值請依序填入，且均須大於或等於零。")
    return low, high


def suggested_factors(question: str, currency: str, baseline: tuple[IncomeBaseline, ...]) -> tuple[IncomeFactor, ...]:
    quote = ORDER_IN_TEXT.findall(question)
    order = None
    order_source = "理專消息沒有一筆可辨識、同幣別的訂單金額。請依合約或消息原文填寫。"
    units_present = {unit.upper() for unit in re.findall(r"USD|TWD|美元|台幣|臺幣", question, re.I)}
    allowed = {"USD", "美元"} if currency == "USD" else {"TWD", "台幣", "臺幣"}
    if len(quote) == 1 and any(term in question for term in ("訂單", "大單", "合約")) and not (units_present - allowed):
        value, scale = quote[0]
        try:
            amount = amount_value(value + scale)
        except WorkflowError:
            amount = None
        if amount is not None and amount <= Decimal("1e16"):
            order = amount
            order_source = f"理專提交的待驗證消息提到 {value}{scale}。{'幣別待確認，接受即採 ' + currency + '。' if not units_present else ''}"
    margins = []
    filings = []
    for base in baseline:
        rev = base.revenue.fact
        margin = Decimal(base.gross.fact.value) * 100 / Decimal(rev.value)
        if rev.unit == currency and -100 <= margin <= 100:
            margins.append(margin.quantize(Decimal("0.01")))
            filings.append(rev.period)
    margin_source = (f"{baseline[0].revenue.fact.source}（{'、'.join(filings)}）；合併毛利率作為增量假設的參考。"
                     if margins else "無同幣別官方營收及毛利可估歷史區間。請填理專觀察。")
    return (
        IncomeFactor(name="訂單金額", unit=currency, suggested_low=order, suggested_high=order, source=order_source),
        IncomeFactor(name="本公司可認列比例", unit="%", suggested_low=0, suggested_high=100,
                     source="試算邊界。由本公司認列零至全額；目前沒有合約的分配比例。"),
        IncomeFactor(name="明年認列比重（認列時點）", unit="%", suggested_low=0, suggested_high=100,
                     source="試算邊界。以零至全額落在目標年度表達認列時點；目前沒有交付排程。"),
        IncomeFactor(name="增量毛利率", unit="%", suggested_low=min(margins) if margins else None,
                     suggested_high=max(margins) if margins else None, source=margin_source),
    )


def matching_consensus(raw: list[object], period: str, unit: str) -> dict[str, ConsensusQuote]:
    found = {}
    for item in raw:
        try:
            quote = ConsensusQuote.model_validate(item)
        except ValidationError:
            continue
        source = urlsplit(quote.url)
        if (quote.period != period or quote.unit != unit or source.scheme != "https" or source.netloc not in HOSTS
                or not re.search(r"nasdaq|zacks", quote.sourceName, re.I)):
            continue
        previous = found.get(quote.metric)
        if previous is None or quote.date > previous.date:
            found[quote.metric] = quote
    return found


def native_consensus(ticker: str, period: str, unit: str, home: Path) -> dict[str, ConsensusQuote]:
    if TICKER.fullmatch(ticker):
        try:
            output = subprocess.run(["node", str(BRIDGE), ticker, str(home), "consensus"], capture_output=True,
                                    check=True, timeout=4, env=tool_environment())
            return matching_consensus(json.loads(output.stdout, parse_float=Decimal), period, unit)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return {}
