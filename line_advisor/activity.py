from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import re
from statistics import median
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .domain_alpha import TICKER
from .forecast_ledger import LockedForecast, Observation

if TYPE_CHECKING:
    from .workflow import Case


TAIPEI = ZoneInfo("Asia/Taipei")


def company_tickers(case: Case) -> tuple[str, ...]:
    evidence = case.vetted.evidence.values() if case.vetted else ()
    symbols = (*case.researched_tickers, *(item.ticker for item in (*evidence, *case.forecasts)))
    return tuple(dict.fromkeys(ticker for ticker in symbols if TICKER.fullmatch(ticker)))


def author_code(case: Case) -> str:
    alias = case.requester_alias or ""
    return alias[:8] if re.fullmatch(r"[0-9a-f]{16}", alias) else "未留代號"


def locked_estimates(case: Case, ticker: str | None = None) -> tuple[LockedForecast, ...]:
    return tuple(lock for lock in case.forecasts if lock.simulated == case.simulated
                 and (ticker is None or lock.ticker == ticker))


@dataclass(frozen=True)
class ScoreRow:
    lock: LockedForecast
    actual: Observation
    ape: Decimal | None
    included: bool


@dataclass(frozen=True)
class ForecastScorecard:
    simulated: bool
    resolved: int
    rows: tuple[ScoreRow, ...]

    @property
    def badge(self) -> str:
        errors = [row.ape for row in self.rows if row.included and row.ape is not None]
        middle = f"{median(errors):.2f}%" if errors else "—"
        mode = "（模擬）" if self.simulated else ""
        notice = " · 樣本不足" if len(errors) < 3 else ""
        return f"AlphaDesk 預估紀錄{mode}：{self.resolved} 次已對帳，誤差中位數 {middle}{notice}"


@dataclass(frozen=True)
class ResearchActivity:
    anchor: Case
    cases: tuple[Case, ...]
    now: datetime

    @property
    def published(self) -> tuple[Case, ...]:
        return tuple(case for case in self.cases if case.published is not None)

    def scorecard(self) -> ForecastScorecard:
        locks = sorted((lock for case in self.cases for lock in locked_estimates(case) if lock.settlement),
                       key=lambda lock: lock.locked_at)
        periods = {(lock.ticker, lock.fact.period) for lock in locks}
        counted: set[tuple[str, str]] = set()
        rows = []
        for lock in locks:
            assert lock.settlement is not None
            actual = lock.settlement.observation
            key = lock.ticker, lock.fact.period
            ape = abs((Decimal(lock.fact.value) - actual.actual) / actual.actual) * 100 if actual.actual else None
            included = ape is not None and key not in counted
            if included:
                counted.add(key)
            rows.append(ScoreRow(lock, actual, ape, included))
        rows.sort(key=lambda row: (row.actual.checked_at, row.lock.locked_at), reverse=True)
        return ForecastScorecard(self.anchor.simulated, len(periods), tuple(rows))

    def recent_mentions(self) -> tuple[str, ...]:
        older = self.cases[:self.cases.index(self.anchor)]
        today = self.now.astimezone(TAIPEI).date()
        lines = []
        for ticker in company_tickers(self.anchor):
            previous = next((case for case in reversed(older) if case.published is not None
                             and ticker in company_tickers(case)), None)
            if previous is None:
                continue
            days = max(0, (today - previous.created_at.astimezone(TAIPEI).date()).days)
            when = f"{days} 天前" if days else "今天稍早"
            locks = locked_estimates(previous, ticker)
            estimates = "、".join(f"{lock.fact.period} EPS {lock.value_text}" for lock in locks)
            detail = f"當時鎖定的預估是 {estimates}" if estimates else "當時未鎖定預估"
            lines.append(f"{ticker} 這檔 {when}也研究過（發問者代號 {author_code(previous)}），{detail}。")
        return tuple(lines)
