from collections.abc import Callable
from decimal import Decimal
from hashlib import sha256
import re
from zoneinfo import ZoneInfo

from demo_core.models import WorkflowError

from .cards import activity_link
from .income_data import (
    ConsensusQuote, IncomeDraft, IncomeFactor, IncomeScenario, annual_baseline, baselines_from, parse_range,
    scenario_from, suggested_factors,
)
from .links import VisitLinks
from .number_display import show_money
from .open_research import EvidenceRow
from .research_flow import PAGE_SIZE, action, card, line, say
from .workflow import AdvisorWorkflow, Case

CHANGED_COLOR = "#9B2525"
COMPANY_ROW = -1
WEAKEST = "整條推算最弱的一步：明年認列比重。還缺交付與驗收排程。"


def available_rows(case: Case) -> list[int]:
    focus = case.segment_focus
    assert focus is not None
    return [i for i, row in enumerate(focus.rows) if i in focus.selected or row.required] or list(range(len(focus.rows))) or [COMPANY_ROW]


def name_for(case: Case, row: int) -> str:
    return "公司整體" if row == COMPANY_ROW else case.segment_focus.rows[row].name


def income_picker(case: Case, page: int) -> dict:
    indices = available_rows(case)
    pages = (len(indices) + PAGE_SIZE - 1) // PAGE_SIZE
    if not 0 <= page < pages:
        raise WorkflowError(400, "找不到這一頁的試算項目。")
    buttons = [action(name_for(case, i)[:20], "income_pick", case.id, i)
               for i in indices[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    if page > 0:
        buttons.append(action("上一頁", "income_open", case.id, page - 1))
    if page + 1 < pages:
        buttons.append(action("下一頁", "income_open", case.id, page + 1))
    lead = "選一個會受情報影響的業務。" if indices != [COMPANY_ROW] else "Domain Alpha 分部資料不足，可針對公司整體試算。"
    return card(f"{case.segment_focus.ticker} · 試算損益表", [line(lead)], buttons)


def money(value: Decimal, *, delta: bool = False) -> str:
    number = f"{value:{'+' if delta else ''},.8f}".rstrip("0").rstrip(".")
    return "0" if number in ("-0", "+0") else number


def display_range(low: Decimal, high: Decimal, unit: str, *, delta: bool = False) -> str:
    if unit == "%":
        return f"{money(low, delta=delta)}%～{money(high, delta=delta)}%"
    return "～".join(scenario_money(value, unit, delta=delta) for value in (low, high))


def scenario_money(value: Decimal, unit: str, *, delta: bool = False) -> str:
    raw = f"{value:{'+' if delta and value != 0 else ''}f}"
    if "." in raw:
        raw = raw.rstrip("0").rstrip(".")
    return show_money(raw, unit)


def evidence_limits(index: int, has_reference: bool) -> tuple[str, str]:
    if index == 0:
        return ("推算（理專情報）", "排除負值；未見正式合約，其他金額仍待核對。")
    if index in (1, 2):
        return ("推算（認列定義）", "比例不能低於 0% 或高於 100%；缺少合約條款與交付排程，範圍無法再縮。")
    if has_reference:
        return ("推算（官方財報）", "歷史上下緣取已公布季的最低與最高毛利率；合約成本未明，區間外仍可能發生。")
    return ("推算（缺公司資料）", "沒有可核對的當期成本或歷史毛利，未排除任何可填區間。")


def factor_prompt(case: Case, draft: IncomeDraft) -> dict:
    index = draft.current_factor
    factor = draft.factors[index]
    ready = factor.suggested_low is not None and factor.suggested_high is not None
    suggestion = (display_range(factor.suggested_low, factor.suggested_high, factor.unit) if ready else "目前無可採用的建議區間")
    example = "區間 25% 40%" if factor.unit == "%" else "區間 1.5億 2.5億"
    source_type, exclusions = evidence_limits(index, ready)
    body = [line(f"{case.question}（研究命題）"), line(f"{draft.affected_line} · 目標年度 {draft.period}"),
            line(f"因子 {index + 1}／{len(draft.factors)} · {factor.name}"),
            line(f"建議上下緣 {suggestion}"), line(f"來源類型 {source_type}\n{factor.source}"),
            line(f"已排除範圍與理由 {exclusions}"), line(WEAKEST), line(f"輸入低值和高值，例如「{example}」。")]
    if factor.low is not None:
        body.append(line(f"目前設定 {display_range(factor.low, factor.high, factor.unit)}"))
    buttons = [action("接受建議區間", "income_accept", case.id, f"{draft.key}:{index}")] if ready else []
    if factor.name == "增量毛利率":
        links = dict.fromkeys((row.revenue.fact.source, row.revenue.fact.url) for row in draft.baseline)
        body.extend(activity_link(source, "查閱財報原始資料", url) for source, url in links)
    buttons.append(action("改選業務", "income_open", case.id))
    buttons.append(action("返回上一步", "income_prev", case.id, draft.key))
    return card(f"③ 設定區間 · {factor.name}", body, buttons)


def assumption_review(case: Case, draft: IncomeDraft) -> dict:
    body = [line(f"{draft.affected_line} · {draft.period} 年"), line("請先確認這四項假設。確認後才會計算損益表。")]
    buttons = [action("確認", "income_verify", case.id, draft.key)]
    for index, factor in enumerate(draft.factors):
        body.append(line(f"{index + 1}. {factor.name}　{display_range(factor.low, factor.high, factor.unit)}"))
        buttons.append(action(f"改第 {index + 1} 項", "income_edit", case.id, f"{draft.key}:{index}"))
    buttons.append(action("返回上一步", "income_prev", case.id, draft.key))
    return card("④ 假設確認", body, buttons)


def consensus_line(low: Decimal | None, high: Decimal | None, quote: ConsensusQuote | None) -> str:
    if quote is None:
        return "共識（Nasdaq／Zacks）\n無共識"
    result = f"共識\n{scenario_money(quote.value, quote.unit)}\n{quote.sourceName}（{quote.date}）"
    if low is not None and high is not None:
        lower_gap, upper_gap = ((estimate - quote.value) / quote.value for estimate in (low, high))
        if lower_gap > Decimal(".1") or upper_gap < Decimal("-.1"):
            result += "\n整段差距超過 10%，請檢視假設"
        elif max(abs(lower_gap), abs(upper_gap)) > Decimal(".1"):
            result += "\n部分區間差距超過 10%"
        result += f"\n相對共識 {lower_gap:+.2%}～{upper_gap:+.2%}"
    return result


def income_result(case: Case, scenario_id: str, links: VisitLinks, *, draft_key: str | None = None) -> dict:
    scenario = case.income_scenarios[scenario_id]
    currency, period = scenario.currency, scenario.period
    baseline = annual_baseline(scenario.baseline, currency)
    body = [line(f"{case.segment_focus.ticker} · 明年 {period} · {currency}"),
            line("其他業務維持原基準。營收影響＝訂單金額 × 本公司可認列比例 × 明年認列比重；毛利影響＝營收影響 × 增量毛利率。")]
    changed = line(f"{scenario.affected_line}\n情報量化：{display_range(scenario.delta_low, scenario.delta_high, currency, delta=True)}")
    body.append({**changed, "color": CHANGED_COLOR, "weight": "bold"})
    if baseline is not None:
        first = scenario.baseline[-1].revenue.fact.period
        last = scenario.baseline[0].revenue.fact.period
        body.append(line(f"調整前以最近四個已公布季度的合計作為比較基準。季末 {first}～{last}。"))
    else:
        body.append(line("同幣別且連續四季的官方基準資料不足，保留這則情報的影響區間。"))
    totals = (("全公司營收", "revenue", scenario.delta_low, scenario.delta_high),
              ("全公司毛利", "grossProfit", scenario.gross_delta_low, scenario.gross_delta_high))
    for i, (title, metric, low, high) in enumerate(totals):
        before = baseline[i] if baseline is not None else None
        after = (before + low, before + high) if before is not None else (None, None)
        before_display = scenario_money(before, currency) if before is not None else "資料不足"
        body.append(line(f"{title}｜調整前 {before_display}"))
        impact = display_range(low, high, currency, delta=True)
        estimate = display_range(*after, currency) if before is not None else "資料不足"
        projected = f"調整後 · 由下而上推估\n{estimate}\n影響 {impact}"
        quote = scenario.consensus.get(metric)
        contents = [{**line(value), "flex": 1} for value in (projected, consensus_line(*after, quote))]
        body.append({"type": "box", "layout": "horizontal", "spacing": "sm", "contents": contents})
        if quote:
            body.append(activity_link("共識出處", "共識出處", quote.url))
    assumptions = [f"{factor.name} {display_range(factor.low, factor.high, factor.unit)}" for factor in scenario.factors]
    body.append(line("理專確認的因子\n" + "\n".join(assumptions)))
    body.append(line("還查不到的數字\n正式合約金額、本公司實際可認列比例、明年交付與驗收比重、本單實際毛利率。"
                     "毛利率最近的參照為已公布的合併歷史毛利率（如上列財報可取得）。"))
    sources = dict.fromkeys((row.revenue.fact.source, row.revenue.fact.url) for row in scenario.baseline)
    body.extend(activity_link(f"基準出處 {source}", "查閱財報原始資料", url) for source, url in sources)
    buttons = []
    if scenario_id in case.locked_income:
        body.append(line("此預估區間已鎖定。"))
    else:
        buttons.append(action("鎖定預估", "income_lock", case.id, scenario_id))
    buttons.append(action("分享給客戶", "income_share", case.id, scenario_id))
    if draft_key:
        buttons.append(action("返回上一步", "income_prev", case.id, draft_key))
    buttons.append({"type": "button", "action": {"type": "uri", "label": "開啟稽核", "uri": links.issue("audit-retention", case.id)}})
    impact = display_range(scenario.delta_low, scenario.delta_high, currency, delta=True)
    title = f"研究情境：情報若屬實，對 {period} 年營收的影響區間為 {impact}（主要落在{scenario.affected_line}）"
    return card(title, body, buttons)


class IncomeScenarios:
    def __init__(self, workflow: AdvisorWorkflow, links: VisitLinks, lookup: Callable[[str], list[EvidenceRow]],
                 consensus: Callable[[str, str, str], dict[str, ConsensusQuote]]):
        self.workflow, self.links, self.lookup, self.consensus = workflow, links, lookup, consensus

    def press(self, operation: str, case_id: str, value: str | None, event_key: str) -> dict | None:
        case, _ = self.workflow.get(case_id)
        if case.segment_focus is None or case.conversation is not None or case.simulated:
            raise WorkflowError(404, "找不到可以試算的單一公司研究。")
        if operation == "income_open":
            if value is None or re.fullmatch(r"[0-9]{1,3}", value):
                return income_picker(case, int(value or 0))
            raise WorkflowError(400, "找不到這一頁的試算項目。")
        if operation in {"income_accept", "income_edit", "income_prev", "income_verify"}:
            match = re.fullmatch(r"([0-9a-f]{12})(?::([0-3]))?", value or "")
            if match is None:
                raise WorkflowError(422, "請使用最新的因子或假設確認卡。")
            index = int(match[2]) if match[2] is not None else None
            if operation == "income_accept" and index is not None:
                return self.advance(event_key, case_id=case.id, stage=index, draft_key=match[1])
            return self.review_action(operation, case.id, match[1], index, event_key)
        if operation != "income_pick" or not value or not re.fullmatch(r"-?[0-9]{1,3}", value):
            raise WorkflowError(422, "請從試算卡選一個業務。")
        row = int(value)
        if row not in available_rows(case):
            raise WorkflowError(422, "請從試算卡選一個業務。")
        ticker = case.segment_focus.ticker
        if case.researched_tickers != (ticker,):
            raise WorkflowError(422, "損益表試算只支援一家公司。")
        return self.begin(case, row, event_key)

    def open_default(self, case: Case, event_key: str) -> dict:
        ledger, _ = self.workflow.store.read()
        draft = self.workflow.active_income(ledger, case.requester_alias)
        if draft and draft.case_id == case.id:
            return self.current(ledger.cases[case.id], draft)
        return self.begin(case, available_rows(case)[0], event_key)

    def begin(self, case: Case, row: int, event_key: str) -> dict:
        if case.question is None:
            raise WorkflowError(409, "請先確認核心問題，再填寫因子區間。")
        ticker = case.segment_focus.ticker
        vetted = list(case.vetted.evidence.values()) if case.vetted else []
        baseline = baselines_from(ticker, vetted)
        if len(baseline) < 4:
            baseline = baselines_from(ticker, [*vetted, *self.lookup(ticker)])
        currency = baseline[0].revenue.fact.unit if baseline else ("TWD" if ticker.isdecimal() else "USD")
        period = str(case.created_at.astimezone(ZoneInfo("Asia/Taipei")).year + 1)
        draft = IncomeDraft(key=event_key[:12], case_id=case.id, row=row, affected_line=f"{name_for(case, row)}營收", currency=currency,
                            period=period, baseline=baseline, factors=suggested_factors(case.question or "", currency, baseline),
                            input_events={event_key})
        with self.workflow.store.change() as change:
            existing = self.workflow.active_income(change.ledger, case.requester_alias)
            if existing is not None and event_key in existing.input_events:
                entry = change.ledger.cases[existing.case_id]
                return self.current(entry, existing)
            self.workflow.set_income(change.ledger, case.requester_alias, draft)
            entry = change.ledger.cases[case.id]
            self.workflow.record(change, entry, "income_factors_opened", "A", f"理專就 {draft.affected_line} 開始確認四個因子。")
        return factor_prompt(case, draft)

    def current(self, case: Case, draft: IncomeDraft) -> dict:
        if draft.finished_key is not None:
            return income_result(case, draft.finished_key, self.links, draft_key=draft.key)
        if draft.current_factor == len(draft.factors):
            return assumption_review(case, draft)
        return factor_prompt(case, draft)

    def advance(self, event_key: str, *, manual: str | None = None, case_id: str | None = None, stage: int | None = None,
                draft_key: str | None = None, requester_alias: str | None = None) -> dict:
        with self.workflow.store.change() as change:
            ledger = change.ledger
            owner = ledger.cases[case_id].requester_alias if case_id is not None else requester_alias
            draft = self.workflow.active_income(ledger, owner)
            if draft is None or (case_id is not None and draft.case_id != case_id):
                return say("先從研究確認卡點「試算損益表」，再選要調整的業務。")
            case = ledger.cases[draft.case_id]
            index = draft.current_factor
            if (draft.finished_key or event_key in draft.input_events or index == len(draft.factors)
                    or draft_key is not None and draft_key != draft.key or stage is not None and stage != index):
                return self.current(case, draft)
            factor = draft.factors[index]
            if manual is None:
                low, high = factor.suggested_low, factor.suggested_high
                if low is None or high is None:
                    return factor_prompt(case, draft)
                source = f"接受建議區間。{factor.source}"
            else:
                low, high = parse_range(manual, factor)
                source = "理專手動輸入。"
            applied = factor.model_copy(update={"low": low, "high": high})
            draft.factors = (*draft.factors[:index], applied, *draft.factors[index + 1:])
            draft.editing = None
            draft.input_events.add(event_key)
            self.workflow.record(change, case, "income_factor_checked", "A",
                                 f"{factor.name} {format(low, 'f')}～{format(high, 'f')} {factor.unit}。{source}", mode="local_rules")
            if draft.stage == len(draft.factors):
                self.workflow.record(change, case, "income_assumptions_presented", "C", "四項因子已填入，等待理專確認。")
            return self.current(case, draft)

    def review_action(self, operation: str, case_id: str, draft_key: str, index: int | None, event_key: str) -> dict | None:
        with self.workflow.store.change() as change:
            ledger = change.ledger
            case = ledger.cases[case_id]
            if target := ledger.income_requests.get(event_key):
                if target != case_id:
                    raise WorkflowError(404, "找不到這件研究。")
                return income_result(ledger.cases[target], event_key, self.links, draft_key=draft_key)
            draft = self.workflow.active_income(ledger, case.requester_alias)
            if draft is None or draft.case_id != case_id or draft.key != draft_key:
                raise WorkflowError(409, "請使用最新的假設確認卡。")
            if event_key in draft.input_events:
                return self.current(case, draft)
            if operation == "income_prev":
                if draft.finished_key is not None:
                    draft.finished_key = None
                elif draft.editing is not None:
                    draft.editing = None
                elif draft.stage > 0:
                    draft.editing = draft.stage - 1
                else:
                    return None
                draft.input_events.add(event_key)
                self.workflow.record(change, case, "research_flow_back", "A", "理專返回上一個試算步驟。")
                return self.current(case, draft)
            if draft.finished_key is not None or draft.current_factor != len(draft.factors):
                return self.current(case, draft)
            draft.input_events.add(event_key)
            if operation == "income_edit" and index is not None:
                draft.editing = index
                self.workflow.record(change, case, "research_flow_back", "A", f"理專返回修改第 {index + 1} 項假設。")
                return self.current(case, draft)
            if operation != "income_verify" or index is not None:
                raise WorkflowError(422, "請先確認完整的因子區間。")
            self.workflow.record(change, case, "income_assumptions_confirmed", "A", "理專確認所有假設後開始計算。")
            result = scenario_from(draft, {})
            ticker = case.segment_focus.ticker
            quotes = self.consensus(ticker, draft.period, draft.currency)
            result = result.model_copy(update={"consensus": quotes})
            case.income_scenarios[event_key] = result
            ledger.income_requests[event_key] = case.id
            draft.finished_key = event_key
            self.workflow.record(change, case, "income_scenario_checked", "A",
                                 f"{result.period} {ticker} {result.affected_line} 變動 {result.delta_low}～{result.delta_high} {result.currency}；"
                                 f"全公司毛利變動 {result.gross_delta_low}～{result.gross_delta_high} {result.currency}。",
                                 mode="local_rules")
            return self.current(case, draft)

    def final_case(self, case_id: str, scenario_id: str, *, lock: bool = False) -> Case:
        with self.workflow.store.change() as change:
            case = change.ledger.cases.get(case_id)
            if case is None or case.conversation is not None or scenario_id not in case.income_scenarios:
                raise WorkflowError(404, "找不到理專已確認的研究情境。")
            if lock and scenario_id not in case.locked_income:
                case.locked_income.add(scenario_id)
                value = case.income_scenarios[scenario_id]
                digest = sha256(value.model_dump_json().encode("utf-8")).hexdigest()
                self.workflow.record(change, case, "income_scenario_locked", "A",
                                     f"已鎖定 {value.period} 年營收與毛利的情境區間。SHA-256 {digest}。")
            return case

    def locked_view(self, case: Case, scenario_id: str) -> dict:
        ledger, _ = self.workflow.store.read()
        draft = self.workflow.active_income(ledger, case.requester_alias)
        key = draft.key if draft and draft.case_id == case.id and draft.finished_key == scenario_id else None
        return income_result(case, scenario_id, self.links, draft_key=key)
