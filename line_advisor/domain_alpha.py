import argparse
from datetime import date
from os import environ
from pathlib import Path
import re
import subprocess
from threading import BoundedSemaphore
from typing import Literal, Protocol
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, Field, field_validator

CLI = Path(__file__).with_name("domain_alpha_cli.mjs").resolve()
SNAPSHOTS = Path(__file__).with_name("fixtures") / "domain-alpha"
SNAPSHOT_TICKERS = ("2330", "2454", "2317", "NVDA", "AVGO")
TICKER = re.compile(r"^(?:[0-9]{4,6}|[A-Z][A-Z0-9]{0,5}(?:-[A-Z0-9]{1,3})?)\Z")


class ToolUnavailable(Exception):
    pass


class ToolFact(BaseModel, frozen=True, extra="forbid"):
    metric: Literal["revenue", "grossProfit", "opIncome", "netIncome", "epsDiluted", "monthlyRevenue", "close", "consensusEps"]
    label: str = Field(min_length=1, max_length=30)
    value: str = Field(pattern=r"^-?[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?$", max_length=45)
    unit: Literal["USD", "TWD", "USD/股", "TWD/股"]
    period: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?$")
    source: str = Field(min_length=1, max_length=80)
    url: str = Field(max_length=500)

    @field_validator("period")
    @classmethod
    def valid_period(cls, value: str) -> str:
        date.fromisoformat(value if len(value) == 10 else f"{value}-01")
        return value

    @field_validator("url")
    @classmethod
    def valid_source(cls, value: str) -> str:
        url = urlsplit(value)
        hosts = {"data.sec.gov", "api.finmindtrade.com", "finance.yahoo.com", "www.nasdaq.com"}
        if url.scheme != "https" or url.netloc not in hosts or not url.path:
            raise ValueError("Unrecognized Domain Alpha source")
        return value


class MarketData(BaseModel, frozen=True, extra="forbid"):
    ticker: str
    fetched_at: AwareDatetime
    facts: tuple[ToolFact, ...] = Field(min_length=1, max_length=36)


class MarketTool(Protocol):
    def fetch(self, ticker: str) -> MarketData: ...


def validated_data(raw: bytes, ticker: str) -> MarketData:
    data = MarketData.model_validate_json(raw)
    if data.ticker != ticker:
        raise ValueError("Domain Alpha returned a different ticker")
    return data


def tool_environment() -> dict[str, str]:
    return {name: environ[name] for name in ("PATH", "SEC_USER_AGENT") if name in environ}


class DomainAlpha:
    def __init__(self, cache: Path, *, timeout: float = 11):
        self.cache = cache.resolve()
        self.timeout = timeout
        self.slots = BoundedSemaphore(4)

    def fetch(self, ticker: str) -> MarketData:
        if not TICKER.fullmatch(ticker) or not self.slots.acquire(blocking=False):
            raise ToolUnavailable
        try:
            output = subprocess.run(["node", str(CLI), ticker, str(self.cache)],
                                    capture_output=True, check=True, timeout=self.timeout, env=tool_environment())
            return validated_data(output.stdout, ticker)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise ToolUnavailable from None
        finally:
            self.slots.release()


def load_snapshot(ticker: str, directory: Path = SNAPSHOTS) -> MarketData:
    if ticker not in SNAPSHOT_TICKERS:
        raise ToolUnavailable
    try:
        return validated_data((directory / f"{ticker}.json").read_bytes(), ticker)
    except (OSError, ValueError):
        raise ToolUnavailable from None


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh the audited Domain Alpha snapshot files.")
    parser.add_argument("--output", type=Path, default=SNAPSHOTS)
    args = parser.parse_args()
    tool = DomainAlpha(Path(".line-state/domain-alpha-refresh"), timeout=60)
    args.output.mkdir(parents=True, exist_ok=True)
    failed = []
    for ticker in SNAPSHOT_TICKERS:
        try:
            data = tool.fetch(ticker)
        except ToolUnavailable:
            failed.append(ticker)
            continue
        target = args.output / f"{ticker}.json"
        pending = target.with_suffix(".tmp")
        pending.write_text(data.model_dump_json(indent=2) + "\n", encoding="utf-8")
        pending.replace(target)
        print(f"{ticker} {data.fetched_at.isoformat()} ({len(data.facts)} 筆)")
    if failed:
        parser.exit(1, f"Domain Alpha 未更新：{', '.join(failed)}\n")


if __name__ == "__main__":
    main()
