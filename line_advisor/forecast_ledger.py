from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import subprocess
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from .domain_alpha import ToolFact, ToolUnavailable, tool_environment
from .open_research import VettedResearch

CLI = Path(__file__).with_name("domain_alpha_ledger.mjs").resolve()
DEMO_FIXTURE = CLI.parent / "fixtures" / "reconcile-demo.json"
COMMAND = re.compile(r"(模擬預測|模擬公布|對帳)\s+([A-Za-z][A-Za-z0-9]{0,5}(?:-[A-Za-z0-9]{1,3})?)(?:\s+(\d{4}-(?:0[1-9]|1[0-2])))?\s*\Z")
NO_PREDICTION = "沒有可驗證的未來 EPS 共識，未鎖定預測。"


class LedgerScore(BaseModel, frozen=True):
    samples: int = Field(ge=0)
    mape: float | None = Field(ge=0, allow_inf_nan=False)
    enough_samples: bool


class Accuracy(BaseModel, frozen=True):
    samples: int = Field(ge=0)
    mdape: float | None = Field(ge=0, allow_inf_nan=False)


class Observation(BaseModel, frozen=True):
    actual: Decimal = Field(allow_inf_nan=False)
    reported_on: date
    checked_at: AwareDatetime
    entry: dict


class Settlement(BaseModel, frozen=True):
    observation: Observation
    ledger_score: LedgerScore
    revenue_backtest: Accuracy | None


class LockedForecast(BaseModel):
    ticker: str
    ref: str
    fact: ToolFact
    snapshot_at: AwareDatetime | None = None
    locked_at: AwareDatetime
    entry: dict
    simulated: bool
    receipt_fingerprint: str | None = None
    settlement: Settlement | None = None

    @property
    def value_text(self) -> str:
        return f"{self.fact.value} {self.fact.unit}"

    @property
    def actual_source(self) -> str:
        return "本機模擬財報 fixture" if self.simulated else "Nasdaq／Zacks 財報公布（Domain Alpha）"

    def error_text(self) -> str:
        assert self.settlement is not None
        actual = self.settlement.observation.actual
        difference = Decimal(self.fact.value) - actual
        percentage = f"{abs(difference / actual) * 100:.2f}%" if actual != 0 else "不適用（實際值為零）"
        return f"{difference:+f} {self.fact.unit}，絕對百分比誤差 {percentage}"

    def accuracy_text(self) -> str:
        assert self.settlement is not None
        score = self.settlement.ledger_score
        mape = f"{score.mape:.2f}%" if score.mape is not None else "尚無可計算樣本"
        limitation = "" if score.enough_samples else "，樣本不足"
        return f"EPS 帳本 MAPE {mape}（{score.samples} 期{limitation}）"

    def backtest_text(self) -> str:
        assert self.settlement is not None
        history = self.settlement.revenue_backtest
        if history is None or history.mdape is None:
            return "Domain Alpha 營收歷史回測暫無可用資料"
        prefix = "模擬營收" if self.simulated else "營收"
        return f"Domain Alpha {prefix}歷史回測 MdAPE {history.mdape:.2f}%（{history.samples} 期）"


class ForecastLedger:
    def __init__(self, cache: Path, *, simulated: bool = False, fixture_clock: datetime | None = None):
        self.cache = cache.resolve()
        self.simulated = simulated
        self.fixture_clock = fixture_clock

    def execute(self, operation: str, data: dict, *, timeout: float = 3) -> dict:
        try:
            result = subprocess.run(["node", str(CLI), operation, str(self.cache), "demo" if self.simulated else "live"],
                                    input=json.dumps(data).encode(), capture_output=True, check=True,
                                    env=tool_environment(), timeout=timeout)
            payload = json.loads(result.stdout)
            if isinstance(payload, dict):
                return payload
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        raise ToolUnavailable

    def lock(self, vetted: VettedResearch | None, now: datetime) -> list[LockedForecast]:
        now = self.fixture_clock or now
        rows = []
        seen = set()
        year_month = now.astimezone(timezone.utc).strftime("%Y-%m")
        for ref, row in vetted.evidence.items() if vetted else ():
            fact = row.fact
            market_url = f"https://www.nasdaq.com/market-activity/stocks/{row.ticker.lower()}/earnings"
            key = (row.ticker, fact.period)
            if (fact.metric == "consensusEps" and fact.unit == "USD/股" and fact.url == market_url
                    and len(fact.period) == 7 and fact.period >= year_month and key not in seen):
                rows.append((ref, row))
                seen.add(key)
        if not rows:
            return []
        data = {"locked_at": now.isoformat(), "forecasts": [
            {"ticker": row.ticker, "period": row.fact.period, "value": row.fact.value, "source": row.fact.source}
            for _, row in rows
        ]}
        entries = self.execute("lock", data).get("entries")
        if not isinstance(entries, list) or len(entries) != len(rows):
            raise ToolUnavailable
        forecasts = []
        try:
            for (ref, row), entry in zip(rows, entries, strict=True):
                if (entry["ticker"] != row.ticker or entry["ym"] != row.fact.period or entry["epsBasis"] != "adjusted"
                        or Decimal(str(entry["eps"]["mine"])) != Decimal(row.fact.value)):
                    raise ToolUnavailable
                forecasts.append(LockedForecast(ticker=row.ticker, ref=ref, fact=row.fact, snapshot_at=row.snapshot_at,
                                                locked_at=now, entry=entry, simulated=self.simulated))
        except (KeyError, TypeError, InvalidOperation, ValidationError):
            raise ToolUnavailable from None
        return forecasts

    def observe(self, lock: LockedForecast, now: datetime) -> Observation | Literal["pending", "before_lock"]:
        data = self.execute("reconcile", {"ticker": lock.ticker, "entry": lock.entry, "checked_at": now.isoformat()}, timeout=11)
        status = data.pop("status", None)
        if status in ("pending", "before_lock"):
            return status
        if status == "settled":
            try:
                return Observation.model_validate(data)
            except ValidationError:
                pass
        raise ToolUnavailable

    def accuracy(self, ticker: str) -> Accuracy | None:
        try:
            return Accuracy.model_validate(self.execute("accuracy", {"ticker": ticker}, timeout=9))
        except (ToolUnavailable, ValidationError):
            return None

    def score(self, ticker: str, entries: list[dict]) -> LedgerScore:
        try:
            return LedgerScore.model_validate(self.execute("score", {"ticker": ticker, "entries": entries}))
        except ValidationError:
            raise ToolUnavailable from None
