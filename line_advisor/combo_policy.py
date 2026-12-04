from dataclasses import dataclass
from html import escape
import re
from unicodedata import category, normalize

from .market_reference_policy import MARKET_REFERENCE_TERMS
from .research import RECOMMENDATION


@dataclass(frozen=True)
class Rule:
    name: str
    reason: str
    pattern: re.Pattern[str]


RULES = (
    Rule("估值隔離", "移除目標價、隱含股價與情境價格，保留可核對的公司資料。",
         re.compile(MARKET_REFERENCE_TERMS, re.I)),
    Rule("收益保證", "拿掉絕對獲利或結果保證，交代適用條件與資料限制。",
         re.compile(r"(?:保證|保证)(?:獲利|获利|賺|赚|回報|回报)|穩賺|稳赚|必[賺赚漲涨]|"
                    r"\bguaranteed\s+(?:gains?|profits?|returns?)\b", re.I)),
    Rule("投資推薦", "拿掉買賣或部位指示，改為有來源的研究觀察。",
         re.compile(r"建[議议]\s*(?:買進|買入|买入|卖出|賣出|加[碼码]|減[碼码])|"
                    f"{RECOMMENDATION.pattern}|推[薦荐](?:購買|购买|買|买|賣|卖|持有)|"
                    r"\b(?:recommend(?:s|ed|ing|ation)?|overweight|underweight|go long|go short)\b", re.I)),
)


def normalized_text(text: str) -> tuple[str, list[int]]:
    characters = []
    positions = []
    for index, char in enumerate(text):
        if category(char) == "Cf":
            continue
        for part in normalize("NFKC", char):
            characters.append(part)
            positions.append(index)
    buffer = "".join(characters)
    gaps = set()
    for gap in re.finditer(r"(?<=[\u3400-\u9fff])[\s·・•.．_-]+(?=[\u3400-\u9fff])", buffer):
        gaps.update(range(gap.start(), gap.end()))
    return ("".join(char for index, char in enumerate(buffer) if index not in gaps),
            [position for index, position in enumerate(positions) if index not in gaps])


def flagged(text: str) -> list[tuple[int, int, Rule]]:
    buffer, positions = normalized_text(text)
    matches = []
    for rule in RULES:
        matches.extend((positions[hit.start()], positions[hit.end() - 1] + 1, rule)
                       for hit in rule.pattern.finditer(buffer))
    order = {rule: i for i, rule in enumerate(RULES)}
    accepted = []
    for start, end, rule in sorted(matches, key=lambda item: (item[0], order[item[2]], -item[1])):
        if not accepted or start >= accepted[-1][1]:
            accepted.append((start, end, rule))
    return accepted


def highlight(text: str) -> tuple[str, list[Rule]]:
    parts = []
    end = 0
    rules = []
    for start, stop, rule in flagged(text):
        parts.append(escape(text[end:start]))
        parts.append(f'<del class="redline" title="{escape(rule.name)}">{escape(text[start:stop])}</del>')
        end = stop
        if rule not in rules:
            rules.append(rule)
    parts.append(escape(text[end:]))
    return "".join(parts), rules
