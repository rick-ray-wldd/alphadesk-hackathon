from collections import OrderedDict
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
import json
import re
from threading import Lock
from unicodedata import normalize
from urllib.parse import urlsplit

from pydantic import ValidationError

from .domain_alpha import MarketData
from .links import display_time
from .number_display import show_money
from .open_research import EvidenceRow
from .organism import OrganismReports
from .research import DISCLAIMER

PREFIX = "全接："
HEADING = "全接測試版（內部）"
DENIED = "此功能尚未開放"
UNAVAILABLE = "全接測試版暫時無法使用"
SEE_LAB = f"{HEADING}\n請到 lab 查看"
COOKIE = "alphadesk_lab"
MAX_RESPONSE = 256 * 1024
VALUATION = re.compile(
    r"估[值價价]|(?:目[標标]|隱含|隐含|合理|公允|加權|加权)股?[價价]|情境|敏感度|本益比|市盈率|"
    r"valuation|scenarios?|sensitivity|fair[\W_]*value|(?:target|implied)[\W_]*(?:share[\W_]*)?price|"
    r"price[\W_]*target|\b(?:P\s*/\s*E|EV\s*/\s*Sales)\b", re.I,
)
FACT_LABELS = {
    "revenue": "單季營收", "grossProfit": "單季毛利", "opIncome": "單季營業利益", "netIncome": "單季淨利",
    "epsDiluted": "單季稀釋每股盈餘", "monthlyRevenue": "月營收", "close": "最近可得收盤價",
    "consensusEps": "分析師季度 EPS 共識",
}
SOURCES = {
    "data.sec.gov": "SEC EDGAR", "api.finmindtrade.com": "FinMind", "finance.yahoo.com": "Yahoo Finance",
    "www.nasdaq.com": "Nasdaq／Zacks",
}


class LabUnavailable(Exception):
    pass


def asks_about_valuation(value: str) -> bool:
    normalized = normalize("NFKC", value)
    compact = re.sub(r"(?<=[\u3400-\u9fff])[\W_\u200b-\u200f\u2060]+(?=[\u3400-\u9fff])", "", normalized)
    return bool(VALUATION.search(normalized) or VALUATION.search(compact))


def lab_document(question: str) -> dict:
    session = HTTPConnection("127.0.0.1", 8791, timeout=2)
    try:
        session.request("GET", "/lab/")
        response = session.getresponse()
        if response.status != 200:
            raise LabUnavailable
        cookies = SimpleCookie(response.getheader("Set-Cookie") or "")
        cookie = cookies.get(COOKIE)
        if cookie is None or not re.fullmatch(r"[a-f0-9]{32}", cookie.value):
            raise LabUnavailable
    except (OSError, HTTPException, CookieError, ValueError):
        raise LabUnavailable from None
    finally:
        session.close()

    request = HTTPConnection("127.0.0.1", 8791, timeout=40)
    try:
        request.request("POST", "/lab/api/research", body=json.dumps({"question": question}).encode(),
                        headers={"Content-Type": "application/json", "Accept": "application/json",
                                 "Cookie": f"{COOKIE}={cookie.value}"})
        response = request.getresponse()
        if response.status == 200:
            body = response.read(MAX_RESPONSE + 1)
            if len(body) <= MAX_RESPONSE:
                document = json.loads(body)
                if isinstance(document, dict):
                    return document
    except (OSError, HTTPException, ValueError, RecursionError):
        raise LabUnavailable from None
    finally:
        request.close()
    raise LabUnavailable


def verified_tool_rows(events: list) -> set[EvidenceRow]:
    proof = set()
    for item in events:
        if not isinstance(item, dict) or item.get("status") != "ok" or item.get("origin") not in ("live", "snapshot"):
            continue
        try:
            data = MarketData.model_validate({name: item[name] for name in ("ticker", "fetched_at", "facts")})
            taken = data.fetched_at if item["origin"] == "snapshot" else None
            proof.update(EvidenceRow(ticker=data.ticker, fact=fact, snapshot_at=taken) for fact in data.facts)
        except (KeyError, ValidationError):
            continue
    return proof


class FullLab:
    def __init__(self):
        self.backgrounds = {(item.citation, item.summary) for item, _ in OrganismReports().reports.values()}
        self.answers: OrderedDict[str, str] = OrderedDict()
        self.answer_lock = Lock()
        self.request_locks = tuple(Lock() for _ in range(8))

    def answer(self, question: str, event_id: str) -> str:
        with self.request_locks[hash(event_id) % len(self.request_locks)]:
            with self.answer_lock:
                if event_id in self.answers:
                    self.answers.move_to_end(event_id)
                    return self.answers[event_id]
            answer = self.fetch_answer(question)
            with self.answer_lock:
                self.answers[event_id] = answer
                if len(self.answers) > 256:
                    self.answers.popitem(last=False)
            return answer

    def fetch_answer(self, question: str) -> str:
        if not question or len(question) > 1200:
            return f"{HEADING}\n請在「全接：」後輸入簡短的研究問題。"
        if asks_about_valuation(question):
            return SEE_LAB
        try:
            return self.render(lab_document(question))
        except (LabUnavailable, ValueError, RecursionError):
            return UNAVAILABLE

    def render(self, document: dict) -> str:
        summary = document.get("summary")
        if (document.get("policy_hit") == "valuation" or any(asks_about_valuation(name) for name in document)
                or asks_about_valuation(json.dumps(summary, ensure_ascii=False))):
            return SEE_LAB
        status = document.get("status")
        if status in ("unavailable", "blocked"):
            return f"{HEADING}\n目前沒有可顯示的研究摘要。"
        if status not in ("supported", "partial") or not isinstance(summary, dict):
            raise LabUnavailable
        facts, backgrounds, events = summary.get("facts"), summary.get("background"), document.get("market_events")
        if not isinstance(facts, list) or not isinstance(backgrounds, list) or not isinstance(events, list):
            raise LabUnavailable
        proof = verified_tool_rows(events)
        lines = []
        for item in facts[:6]:
            try:
                row = EvidenceRow.model_validate({key: item[key] for key in ("ticker", "fact", "snapshot_at")})
            except (KeyError, TypeError, ValidationError):
                continue
            if row not in proof or row.fact.label != FACT_LABELS[row.fact.metric]:
                continue
            source = SOURCES[urlsplit(row.fact.url).netloc]
            snapshot = f" · 快照 {display_time(row.snapshot_at)}" if row.snapshot_at else ""
            lines.append(f"{row.ticker} {FACT_LABELS[row.fact.metric]}（{row.fact.period}）\n"
                         f"{show_money(row.fact.value, row.fact.unit)} · {source}{snapshot}")
        for item in backgrounds[:2]:
            if isinstance(item, dict):
                citation, background = item.get("citation"), item.get("summary")
                if isinstance(citation, str) and isinstance(background, str) and (citation, background) in self.backgrounds:
                    lines.append(f"{background}\n{citation}")
        if not lines:
            return f"{HEADING}\n目前沒有可顯示的研究摘要。"
        lead = "現有來源只能回答部分問題。" if status == "partial" else "可核對的研究資料"
        return "\n\n".join((HEADING, lead, *lines, DISCLAIMER))
