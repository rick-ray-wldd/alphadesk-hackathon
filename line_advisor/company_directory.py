from functools import lru_cache
import json
from pathlib import Path
import re
from unicodedata import normalize

from .domain_alpha import TICKER

FIXTURE = Path(__file__).with_name("fixtures") / "taiwan-companies.json"
ALIASES = {
    "2330": ("台積電", "臺積電", "台積", "臺積", "TSMC"), "2454": ("聯發科", "發哥", "MediaTek"),
    "2317": ("鴻海", "富士康", "Foxconn"), "NVDA": ("輝達", "英偉達", "英伟达", "NVIDIA", "NVDA"),
    "AVGO": ("博通", "Broadcom", "AVGO"), "5347": ("世界先進",),
}
NUMBER = re.compile(r"(?<![A-Za-z0-9])([0-9]{4,6})(?:\s*\.\s*TW(?:O)?)?(?![A-Za-z0-9]|\s*(?:年|[-/]\d))", re.I)
CLUE_LEAD = re.compile(r"^(?:請問|可以幫我|幫我|我想知道|我想查|請查|想了解|想研究|研究|查詢|查一下)+")
CLUE_TAIL = re.compile(r"(?:[的之]?(?:最新|最近|上一季|下一季|這季|營收|股價|財報|共識|[Ee][Pp][Ss])|[？?。；，、,\s])")
NAME_SUFFIX = re.compile(r"^(?:$|[^\u3400-\u9fff]|的|之|和|跟|與|及|比|有|會|在|呢|嗎|最近|最新|去年|今年|明年|這季|上季|下季|營收|股價|財報|共識|獲利|市值)")


def folded(value: str) -> str:
    return normalize("NFKC", value).strip().casefold()


def normalize_ticker(value: str) -> str:
    ticker = "".join(normalize("NFKC", value).upper().split())
    return re.sub(r"^([0-9]{4,6})\.TW(?:O)?$", r"\1", ticker)


def edit_apart(left: str, right: str) -> bool:
    if len(left) > len(right):
        left, right = right, left
    if len(right) - len(left) > 1:
        return False
    mismatches = [index for index, (a, b) in enumerate(zip(left, right)) if a != b]
    if len(left) < len(right):
        i = mismatches[0] if mismatches else len(left)
        return left[i:] == right[i + 1:]
    if len(mismatches) != 2:
        return len(mismatches) <= 1
    a, b = mismatches
    return b == a + 1 and left[a] == right[b] and left[b] == right[a]


class CompanyDirectory:
    def __init__(self):
        names = {}
        aliases: dict[str, set[str]] = {}
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        for _, ticker, short, long_name in payload["companies"]:
            names[ticker] = short
            for name in (short, long_name):
                if name:
                    aliases.setdefault(folded(name), set()).add(ticker)
        self.tw_tickers = frozenset(names)
        for ticker, values in ALIASES.items():
            names.setdefault(ticker, values[0])
            for name in values:
                aliases[folded(name)] = {ticker}
        self.names, self.aliases = names, aliases
        self.pattern = re.compile("|".join(self.bound_name(name) for name in sorted(aliases, key=lambda n: (-len(n), n))))

    @staticmethod
    def bound_name(name: str) -> str:
        pattern = re.escape(name)
        return rf"(?<![a-z0-9]){pattern}(?![a-z0-9])" if name.isascii() else pattern

    def exact(self, question: str) -> tuple[str, ...]:
        query = folded(question)
        matches = [(m.start(), tuple(sorted(self.aliases[m.group()]))) for m in self.pattern.finditer(query)
                   if m.group().isascii() or NAME_SUFFIX.match(query[m.end():])]
        matches.extend((m.start(), (m.group(1),)) for m in NUMBER.finditer(query) if m.group(1) in self.tw_tickers)
        return tuple(dict.fromkeys(ticker for _, tickers in sorted(matches) for ticker in tickers))

    def resolve_model(self, name: str) -> str | None:
        exact = self.aliases.get(folded(name), set())
        if len(exact) == 1:
            return next(iter(exact))
        ticker = normalize_ticker(name)
        if TICKER.fullmatch(ticker) and (not ticker.isdecimal() or ticker in self.tw_tickers):
            return ticker
        return None

    def similar(self, question: str) -> tuple[str, ...]:
        clues = [folded(question)]
        first = CLUE_TAIL.split(CLUE_LEAD.sub("", clues[0]), maxsplit=1)[0]
        if first != clues[0]:
            clues.append(first)
        ordered = []
        for clue in clues:
            if not re.fullmatch(r"(?:[\u3400-\u9fff]{3,12}|[a-z][a-z0-9-]{3,11})", clue):
                continue
            for name, tickers in self.aliases.items():
                if name.isascii() == clue.isascii() and edit_apart(clue, name):
                    ordered.extend((len(name) != len(clue), name != folded(self.names[ticker]), ticker) for ticker in tickers)
        return tuple(dict.fromkeys(ticker for _, _, ticker in sorted(ordered)))[:3]

    def label(self, ticker: str) -> str:
        return f"{self.names.get(ticker, ticker)} {ticker}" if ticker in self.names else ticker


@lru_cache(maxsize=1)
def company_directory() -> CompanyDirectory:
    return CompanyDirectory()
