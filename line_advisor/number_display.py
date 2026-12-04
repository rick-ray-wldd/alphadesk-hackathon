from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

MONEY = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?\Z", re.I)
CURRENCY_TEXT = re.compile(r"(?<![\w,.])([+-]?[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?) (USD|TWD)(?![\w/])", re.I)
SCALES = ((10**12, "兆"), (10**8, "億"), (10**4, "萬"))


def show_money(raw: str, unit: str) -> str:
    original = f"{raw} {unit}"
    if unit not in {"USD", "TWD"} or len(raw) > 64 or not MONEY.fullmatch(raw):
        return original
    amount = Decimal(raw)
    if not -40 <= amount.adjusted() <= 40:
        return original
    sign = "+" if raw.startswith("+") else ""
    grouped = f"{sign}{amount:,f}"
    for scale, label in SCALES:
        if abs(amount) >= scale:
            with localcontext() as context:
                context.prec = 70
                compact = (amount / scale).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            return f"{sign}{compact:,f} {label} {unit}（{grouped}）"
    return f"{grouped} {unit}"


def show_money_in_text(value: str) -> str:
    return CURRENCY_TEXT.sub(lambda match: show_money(match[1], match[2]), value)
