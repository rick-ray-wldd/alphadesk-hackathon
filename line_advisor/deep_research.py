from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fcntl import LOCK_EX, flock
import json
import math
from pathlib import Path
import re
import subprocess

from demo_core.models import WorkflowError

from .combo_policy import flagged
from .domain_alpha import tool_environment
from .research import load_fixture
from .workflow import Case
from .segment_focus import NEWS_LABEL, NEWS_METRIC, NEWS_UNIT

BRIDGE = Path(__file__).with_suffix(".mjs")
STEP_LABELS = ("核心問題", "公式鏈", "假設", "答案")
OPERATORS = {"+": "加", "-": "減", "*": "乘", "/": "除"}


@dataclass(frozen=True)
class Source:
    ticker: str
    label: str
    value: str
    unit: str
    citation: str


def sources(case: Case) -> dict[str, Source]:
    if case.vetted is not None:
        return {ref: Source(row.ticker, row.label, row.fact.value, row.fact.unit, row.fact.url)
                for ref, row in case.vetted.evidence.items()}
    fixture = load_fixture()
    if case.evidence_version == fixture.evidence_version:
        return {
            "A": Source("2330", "模擬 EPS", str(fixture.sample_eps_twd), "TWD/股", fixture.sources["A"]),
            "B": Source("2330", "模擬共識", str(fixture.sample_consensus_twd), "TWD/股", fixture.sources["B"]),
        }
    return {}


def text_field(data: dict[str, str], name: str, label: str, *, limit: int = 300, required: bool = True) -> str:
    value = data.get(name, "").strip()
    if required and not value or len(value) > limit:
        raise WorkflowError(422, f"請填寫{label}，最多 {limit} 字。")
    if flagged(value):
        raise WorkflowError(422, f"{label}包含推薦、收益保證或情境價格用語，請改用研究描述。")
    return value


def checked_number(value: str) -> str:
    if not re.fullmatch(r"-?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?", value, re.ASCII) or len(value) > 45:
        raise WorkflowError(422, "請輸入有效的數值。")
    try:
        numeric = float(value)
        if not math.isfinite(numeric) or Decimal(str(numeric)) != Decimal(value):
            raise ValueError()
    except (OverflowError, InvalidOperation, ValueError):
        raise WorkflowError(422, "數值超出模型能精確表示的範圍。") from None
    return value


def pick_operand(data: dict[str, str], name: str, available: dict[str, Source]) -> dict:
    ref = data.get(f"{name}_ref", "")
    if ref == "manual":
        value = checked_number(data.get(f"{name}_value", "").strip())
        basis = text_field(data, f"{name}_basis", "假設依據", limit=150)
        return {"label": f"使用者假設 {name.upper()}", "value": value, "source": f"使用者假設 · {basis}", "kind": "assumption"}
    if ref not in available:
        raise WorkflowError(422, "請選擇已核對的來源，或填寫有依據的試算假設。")
    item = available[ref]
    return {"label": item.label, "value": checked_number(item.value),
            "source": f"〔{ref}〕 {item.citation}", "kind": "fact"}


@dataclass(frozen=True)
class Progress:
    ticker: str = ""
    question: dict | None = None
    assumption: dict | None = None

    @property
    def result(self) -> dict | None:
        result = (self.question or {}).get("result")
        return result["output"] if result and result.get("ok") else None

    @property
    def step(self) -> int:
        if self.question is None:
            return 1
        if self.result is None:
            return 2
        if self.assumption is None:
            return 3
        return 5 if self.question.get("answer") else 4


class DeepResearch:
    def __init__(self, database: Path, case: Case):
        self.home = database.resolve().parent / "combo-deep" / case.id
        self.sources = sources(case)
        self.tickers = tuple(dict.fromkeys(item.ticker for item in self.sources.values()))

    def progress(self) -> Progress:
        for ticker in self.tickers:
            file = self.home / ticker / "case.json"
            try:
                model = json.loads(file.read_text(encoding="utf-8"), parse_float=str)
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                raise WorkflowError(503, "研究進度暫時無法讀取。") from None
            if questions := model.get("questions"):
                overrides = model.get("overrides", [])
                return Progress(ticker, questions[0], overrides[0] if overrides else None)
        return Progress()

    @contextmanager
    def locked(self):
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.home / "write.lock").open("a") as lock:
            flock(lock, LOCK_EX)
            yield

    def submit(self, data: dict[str, str]) -> None:
        with self.locked():
            progress = self.progress()
            submitted = data.get("step")
            if submitted not in {"1", "2", "3", "4"} or int(submitted) > progress.step:
                raise WorkflowError(409, "請依目前進度完成研究。")
            if int(submitted) < progress.step:
                return
            ticker = data.get("ticker", "") if progress.step == 1 else progress.ticker
            if ticker not in self.tickers:
                raise WorkflowError(422, "請選擇這份摘要已有來源的公司。")
            arguments = self.arguments(progress, data)
            self.call(ticker, progress.step, arguments)

    def arguments(self, progress: Progress, data: dict[str, str]) -> dict:
        if progress.step == 1:
            question = text_field(data, "question", "核心問題")
            if len(question) < 2:
                raise WorkflowError(422, "核心問題至少需要兩個字。")
            kind = data.get("question_kind") or "research"
            if kind not in {"research", "news"}:
                raise WorkflowError(422, "請選擇核心問題題型。")
            news = kind == "news"
            metric = text_field(data, "metric", "衡量指標", limit=100, required=not news) or NEWS_METRIC
            unit = text_field(data, "unit", "結果單位", limit=40, required=not news) or NEWS_UNIT
            return {"question": question, "definition": f"{NEWS_LABEL} · {metric}" if news else metric,
                    "metric": metric, "unit": unit}
        if progress.step == 2:
            operator = data.get("operator", "")
            if operator not in OPERATORS:
                raise WorkflowError(422, "請選擇四則公式之一。")
            available = self.sources
            a_ref, b_ref = data.get("a_ref"), data.get("b_ref")
            if operator in {"+", "-"} and a_ref in available and b_ref in available:
                if available[a_ref].unit != available[b_ref].unit:
                    raise WorkflowError(422, "相加減的兩筆來源須使用相同單位。")
            return {"operator": operator, "operands": [pick_operand(data, name, available) for name in ("a", "b")]}
        if progress.step == 3:
            key = data.get("key", "")
            period = data.get("period", "").strip().upper()
            if key not in {"revenue", "op_margin"} or not re.fullmatch(r"(?:[1-4]Q\d{2}|\*)", period, re.ASCII):
                raise WorkflowError(422, "請選擇模型欄位並填寫財年季度，例如 4Q27。")
            unit = "pct" if key == "op_margin" else "twd" if progress.ticker.isdigit() else "usd"
            return {"key": key, "period": period, "value": checked_number(data.get("value", "").strip()),
                    "unit": unit, "basis": text_field(data, "basis", "假設依據")}
        answer = text_field(data, "answer", "研究結論")
        falsifier = text_field(data, "falsifier", "可推翻條件", required=False)
        if any(char.isnumeric() for char in answer + falsifier):
            raise WorkflowError(422, "結論請用文字描述，系統會附上經公式鏈核對的數值。")
        return {"answer": f"{answer}（公式結果 {progress.result['value']} {progress.question['unit']}）",
                "falsifier": falsifier or None}

    def call(self, ticker: str, step: int, args: dict) -> None:
        try:
            output = subprocess.run(
                ["node", str(BRIDGE)],
                input=json.dumps({"home": str(self.home), "ticker": ticker, "step": step, "args": args},
                                 ensure_ascii=False, allow_nan=False),
                encoding="utf-8", capture_output=True, timeout=8, env=tool_environment(), check=True,
            )
            result = json.loads(output.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise WorkflowError(503, "Domain Alpha 研究工具暫時無法使用，請重試。") from None
        if not result["ok"]:
            raise WorkflowError(422, result["message"])
