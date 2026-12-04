from datetime import date
from functools import lru_cache
from html import escape
import json
from pathlib import Path
import subprocess
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from .domain_alpha import tool_environment

HEADING = "同業市場數據比較，不構成投資建議"
MISSING = "資料不足"
PEER_FIXTURE = Path(__file__).with_name("fixtures") / "market-reference-peers.json"
BRIDGE = Path(__file__).with_suffix(".mjs")
NUMBER = r"^(?:\d+|\d+\.\d+)(?:e[+-]?[0-9]+)?$"


class Stamp(BaseModel, extra="forbid"):
    date: date
    fiscal_end: date | None
    available_on: date | None


class Extremum(BaseModel, extra="forbid"):
    value: str = Field(pattern=NUMBER)
    stamp: Stamp


class History(BaseModel, extra="forbid"):
    low: Extremum
    high: Extremum
    percentile: str = Field(pattern=NUMBER)
    first: date
    last: date


class Multiple(BaseModel, extra="forbid"):
    current: str | None = Field(pattern=NUMBER)
    stamp: Stamp
    history: History | None


class Row(BaseModel, extra="forbid"):
    ticker: str
    currency: Literal["USD", "TWD"]
    market: Literal["US", "TW"]
    pe: Multiple
    ps: Multiple
    quote_url: str | None = Field(pattern=r"^https://finance\.yahoo\.com/quote/[A-Z0-9.%-]+/history/$")
    statements_url: str | None = Field(
        pattern=r"^https://(?:api\.finmindtrade\.com/api/v4/data\?dataset=TaiwanStockFinancialStatements&data_id=\d{4,6}"
                r"|data\.sec\.gov/api/xbrl/companyfacts/CIK\d{10}\.json)$",
    )


@lru_cache(maxsize=1)
def peer_fixture() -> dict:
    return json.loads(PEER_FIXTURE.read_text(encoding="utf-8"))


def read_reference(ticker: str, database: Path, *, offline: bool) -> dict[str, Row | None]:
    peers = peer_fixture()["peers"].get(ticker)
    if peers is None:
        return {}
    tickers = [ticker, *peers]
    rows: dict[str, Row | None] = dict.fromkeys(tickers)
    cache = database.resolve().parent / "combo-reference-cache"
    try:
        result = subprocess.run(
            ["node", str(BRIDGE)],
            input=json.dumps({"tickers": tickers, "cache": str(cache), "offline": offline}),
            encoding="utf-8", capture_output=True, timeout=38, env=tool_environment(), check=True,
        )
        raw = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return rows
    for symbol in tickers:
        try:
            row = Row.model_validate(raw[symbol])
        except (KeyError, TypeError, ValidationError):
            continue
        if row.ticker == symbol:
            rows[symbol] = row
    return rows


def citations(row: Row) -> str:
    if row.quote_url is None or row.statements_url is None:
        return "離線合成測試資料"
    label = "FinMind 季報" if row.market == "TW" else "SEC EDGAR XBRL"
    return (f'Domain Alpha · <a href="{escape(row.quote_url)}">Yahoo Finance 日線</a>／'
            f'<a href="{escape(row.statements_url)}">{label}</a>')


def dated_number(value: str | None, stamp: Stamp, row: Row, *, suffix: str = " 倍", sample: str = "") -> str:
    if value is None:
        return MISSING
    return (f'<span class="market-number">{escape(value)}{suffix}</span><br>'
            f'<small>價格日 {stamp.date}<br>財報期末 {stamp.fiscal_end}，資料可用日 {stamp.available_on}'
            f'{sample}<br>{citations(row)}</small>')


def own_row(label: str, kind: Literal["pe", "ps"], row: Row | None) -> str:
    if row is None:
        return f"<tr><th scope='row'>{label}</th><td>{MISSING}</td><td>{MISSING}</td><td>{MISSING}</td></tr>"
    item: Multiple = getattr(row, kind)
    current = dated_number(item.current, item.stamp, row)
    limits, percentile = MISSING, MISSING
    if history := item.history:
        low = dated_number(history.low.value, history.low.stamp, row)
        high = dated_number(history.high.value, history.high.stamp, row)
        limits = f"<div>下緣 {low}</div><div>上緣 {high}</div>"
        sample = f"<br>有效樣本 {history.first} ～ {history.last}"
        percentile = dated_number(history.percentile, item.stamp, row, suffix="%", sample=sample)
    return f"<tr><th scope='row'>{label}</th><td>{current}</td><td>{limits}</td><td>{percentile}</td></tr>"


def comparison_html(ticker: str, rows: dict[str, Row | None], *, offline: bool) -> str:
    data = peer_fixture()
    group = data["peers"].get(ticker)
    if group is None:
        return (f'<section id="market-reference"><h2>估值參考</h2><p>{HEADING}</p>'
                f'<p>{escape(ticker)}　{MISSING}</p></section>')
    selected = rows.get(ticker)
    peers = []
    for symbol in group:
        company = data["companies"][symbol]
        row = rows.get(symbol)
        pe = dated_number(row.pe.current, row.pe.stamp, row) if row else MISSING
        ps = dated_number(row.ps.current, row.ps.stamp, row) if row else MISSING
        peers.append(f"""<tr>
<th scope="row">{escape(symbol)} {escape(company['name'])}</th><td>{pe}</td><td>{ps}</td>
<td>{escape(company['basis'])}<br><small><a href="{escape(company['source'])}">分類來源</a> · {data['reviewed_on']}</small></td>
</tr>""")
    company = data["companies"][ticker]
    context = "離線合成測試資料。" if offline else "財報依當時可用資料計算。台股資料可用日沿用 Domain Alpha 的法定期限估算。"
    return f"""<section id="market-reference"><h2>估值參考</h2>
<p>{escape(ticker)} {escape(company['name'])} · {escape(company['basis'])} ·
<a href="{escape(company['source'])}">分類來源</a> · {data['reviewed_on']}</p>
<p>{context}</p>
<div class="table-wrap"><table><caption>{HEADING}</caption>
<thead><tr><th scope="col">指標</th><th scope="col">目前值</th><th scope="col">近年區間</th><th scope="col">歷史百分位</th></tr></thead>
<tbody>{own_row("本益比（P/E）", "pe", selected)}{own_row("股價營收比（P/S）", "ps", selected)}</tbody>
</table></div>
<h3>同業目前值</h3>
<div class="table-wrap"><table>
<thead><tr><th scope="col">公司</th><th scope="col">本益比（P/E）</th><th scope="col">股價營收比（P/S）</th><th scope="col">分類依據</th></tr></thead>
<tbody>{''.join(peers)}</tbody></table></div>
<p><small>P/E 採股價除以最近四季每股盈餘。P/S 採期間末股數換算的市值除以最近四季營收。
台股採 Domain Alpha 的基本 EPS 及推算股數。歷史區間與百分位使用有效日線樣本。</small></p>
</section>"""
