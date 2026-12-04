from collections.abc import Callable
from decimal import Decimal
import re
from urllib.parse import urlencode

from demo_core.models import WorkflowError

from .cards import FlexMessage
from .combo_policy import flagged
from .company_directory import company_directory, folded, normalize_ticker
from .domain_alpha import TICKER
from .research import DISCLAIMER
from .segment_focus import ATTRIBUTION, NEWS_LABEL, FocusSession, QuestionKind, SegmentFocus
from .workflow import AdvisorWorkflow, Case

ENTRY = re.compile(r"研究流程(?:\s+(.+))?", re.DOTALL)
INFORMATION = re.compile(r"開始出貨|接到|拿到|宣布|傳聞|新訂單|大單|新消息|新情報")
PAGE_SIZE = 5


def default_entry(query: str) -> str | None:
    directory = company_directory()
    labels = directory.aliases.get(folded(query), set())
    ticker = normalize_ticker(query)
    if len(labels) == 1 or ((query == query.upper() or ticker.isdecimal()) and TICKER.fullmatch(ticker)
                           and directory.resolve_model(ticker)):
        return query
    parts = query.split(maxsplit=1)
    explicit = bool(parts and parts[0] == "情報")
    if not (explicit or INFORMATION.search(query)):
        return None
    news = parts[1] if explicit and len(parts) == 2 else query
    tickers = directory.exact(news)
    lead = news.split(maxsplit=1)[0] if news else ""
    if not tickers and lead == lead.upper() and TICKER.fullmatch(lead) and directory.resolve_model(lead):
        tickers = (lead,)
    if len(tickers) == 1:
        return f"{tickers[0]} {news}"
    return "" if explicit or len(tickers) > 1 else None


def say(message: str) -> dict:
    return {"type": "text", "text": f"{message}\n{ATTRIBUTION}\n{DISCLAIMER}"}


def action(label: str, operation: str, key: str, value: str | int | None = None) -> dict:
    data = {"op": operation, "flow": key}
    if value is not None:
        data["v"] = str(value)
    return {"type": "button", "action": {"type": "postback", "label": label, "data": urlencode(data)}}


def line(value: str, *, heading: bool = False) -> dict:
    if heading:
        return {"type": "text", "text": value, "size": "xl", "weight": "bold", "color": "#164B3B", "wrap": True}
    return {"type": "text", "text": value, "size": "sm", "wrap": True}


def card(title: str, body: list[dict], buttons: list[dict]) -> dict:
    bubble = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
        line(title, heading=True), *body, line(ATTRIBUTION), line(DISCLAIMER),
    ]}}
    if buttons:
        bubble["footer"] = {"type": "box", "layout": "vertical", "contents": buttons}
    return FlexMessage.model_validate({"type": "flex", "altText": title[:150], "contents": bubble}).model_dump(exclude_none=True)


def percent(value: Decimal | None) -> str:
    return "資料不足" if value is None else f"{value:,.1f}%"


def focus_card(key: str, session: FocusSession, page: int = 0) -> dict:
    focus = session.focus
    count = max(1, (len(focus.rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    if not 0 <= page < count:
        raise WorkflowError(400, "找不到這一頁的業務。")
    title = f"① {focus.ticker} · 勾選重點業務"
    body = []
    if session.audio_transcript_sha256 is not None:
        body.append(line(f"已帶入錄音預期差（待驗證）\n{session.question}"))
    if focus.rows:
        body.append(line(f"{focus.period} · 占比以已登錄分部營收合計為分母 · 成長採同季年增"))
        for i in range(page * PAGE_SIZE, min((page + 1) * PAGE_SIZE, len(focus.rows))):
            row = focus.rows[i]
            picked = i in focus.selected or row.required
            requirement = " · 占比超過 20%，必看" if row.required else ""
            body.append(line(f"{'已勾選' if picked else '未勾選'} {row.name}{requirement}\n營收占比 {percent(row.share)} · 年增 {percent(row.growth)}"))
            if not row.required and not session.submitted:
                body.append(action(f"{'取消' if picked else '勾選'}第 {i + 1} 項", "focus_pick", key, f"{i}:{int(not picked)}"))
        body.append(line(f"出處 {focus.citation}"))
    else:
        body.append(line("Domain Alpha 分部資料不足。可以繼續研究公司整體數字。"))
    footer = []
    if page > 0:
        footer.append(action("上一頁", "focus_page", key, page - 1))
    if page + 1 < count:
        footer.append(action("下一頁", "focus_page", key, page + 1))
    footer.append(action("下一步", "focus_done", key))
    footer.append(action("返回研究入口", "focus_exit", key))
    return card(title, body, footer)


def suggested_questions(focus: SegmentFocus) -> tuple[tuple[str, str], ...]:
    business = focus.names[0] if focus.names else "公司整體"
    return (
        ("營收與成長", f"{focus.ticker} 的{business}最近營收與成長，和原先預期的差異在哪？"),
        ("交付與認列", f"{focus.ticker} 的{business}在什麼交付條件下，會影響明年的營收認列？"),
        ("業務組合與毛利", f"{focus.ticker} 的{business}改變時，對明年整體毛利有多大影響？"),
    )


def question_card(key: str, session: FocusSession) -> dict:
    names = "、".join(session.focus.names) or "無選定業務"
    suggestions = suggested_questions(session.focus)
    return card(f"② {session.focus.ticker} · 核心問題", [
        line(f"研究重點 {names[:500]}"),
        *(line(f"{i + 1}. {question}") for i, (_, question) in enumerate(suggestions)),
        line(f"{NEWS_LABEL}｜也可傳一句自己的情報當命題。"),
    ], [*(action(label, "focus_topic_pick", key, i) for i, (label, _) in enumerate(suggestions)),
        action("用我的情報", "focus_manual", key), action("返回上一步", "focus_back", key)])


def manual_question_card(key: str, session: FocusSession) -> dict:
    body = [line("傳一句新的情報或核心問題。例如：剛接到 2 億大單，對明年營收／毛利的影響？")]
    buttons = []
    if session.question:
        body.append(line(f"先前帶入（待驗證）\n{session.question}"))
        buttons.append(action("採用已帶入的情報", "focus_use_news", key))
    buttons.append(action("返回上一步", "focus_topic", key))
    return card("② 用我的情報", body, buttons)


class ResearchFlow:
    def __init__(self, workflow: AdvisorWorkflow, lookup: Callable[[str], SegmentFocus]):
        self.workflow, self.lookup = workflow, lookup

    def start(self, key: str, argument: str, requester_alias: str, *, audio_question: str | None = None,
              audio_transcript_sha256: str | None = None) -> dict:
        parts = argument.split(maxsplit=1)
        ticker = company_directory().resolve_model(parts[0]) if parts else None
        if not ticker:
            return say("請輸入「研究流程 公司代號」。例如「研究流程 NVDA」。也可以在代號後面加一個問題。")
        question = parts[1] if len(parts) == 2 else ""
        if len(question) > 300:
            return say("研究問題請控制在 300 字以內。")
        if question and flagged(question):
            return say("請改用可驗證的公司營運消息或研究問題。")
        ledger, _ = self.workflow.store.read()
        session = ledger.research_focus.get(key)
        if session is None:
            focus = self.lookup(ticker)
            with self.workflow.store.change() as change:
                entry = FocusSession(focus=focus, question=audio_question or question.strip(), requester_alias=requester_alias,
                                     audio_transcript_sha256=audio_transcript_sha256)
                session = change.ledger.research_focus.setdefault(key, entry)
                if session is entry:
                    self.workflow.set_focus(change.ledger, requester_alias, None)
                    case = Case(id=key, topic=f"研究流程 · {ticker}", created_at=self.workflow.now(),
                                requester_alias=requester_alias, evidence_version="advisor-research-flow", sources={},
                                researched_tickers=(ticker,), segment_focus=focus)
                    change.ledger.cases[key] = case
                    self.workflow.record(change, case, "research_flow_opened", "A", f"理專開啟 {ticker} 的逐步研究流程。{ATTRIBUTION}")
        if session.requester_alias != requester_alias:
            raise WorkflowError(404, "找不到這張研究流程卡。")
        return question_card(key, session) if session.submitted else focus_card(key, session)

    def press(self, command: str, key: str, value: str) -> dict | Case:
        if not re.fullmatch(r"[0-9a-f]{32}", key):
            raise WorkflowError(404, "找不到這張研究流程卡。")
        with self.workflow.store.change() as change:
            session = change.ledger.research_focus.get(key)
            if session is None:
                raise WorkflowError(404, "找不到這張研究流程卡。")
            case = change.ledger.cases[key]
            owner = case.requester_alias
            if command == "focus_exit":
                if self.workflow.active_focus(change.ledger, owner) == key:
                    self.workflow.set_focus(change.ledger, owner, None)
                self.workflow.record(change, case, "research_flow_back", "A", "理專從勾選業務返回研究入口。")
                return say("輸入公司名稱或代號開始逐步研究。要直接產稿可輸入「快速 公司或問題」。")
            if command == "focus_page" and re.fullmatch(r"[0-9]{1,3}", value):
                return focus_card(key, session, int(value))
            if command == "focus_pick" and (match := re.fullmatch(r"([0-9]{1,3}):([01])", value)):
                i, chosen = int(match[1]), match[2] == "1"
                if i >= len(session.focus.rows):
                    raise WorkflowError(404, "找不到這個業務。")
                if not session.submitted and not session.focus.rows[i].required:
                    selected = set(session.focus.selected)
                    (selected.add if chosen else selected.discard)(i)
                    session.focus = session.focus.model_copy(update={"selected": frozenset(selected)})
                return focus_card(key, session, i // PAGE_SIZE)
            if command == "focus_done":
                if session.core_question is not None:
                    return case
                if not session.submitted:
                    session.submitted = True
                    case.segment_focus = session.focus
                    names = "、".join(session.focus.names) or "無選定業務"
                    source = session.focus.citation or "Domain Alpha 分部資料不足"
                    self.workflow.record(change, case, "segment_focus_selected", "A", f"已送出重點業務：{names}。{source}")
                self.workflow.set_focus(change.ledger, owner, key)
                return question_card(key, session)
            if command == "focus_back" and session.submitted and session.core_question is None:
                session.submitted = False
                if self.workflow.active_focus(change.ledger, owner) == key:
                    self.workflow.set_focus(change.ledger, owner, None)
                session.core_question, session.question_kind, session.question_event = None, None, None
                self.workflow.record(change, case, "research_flow_back", "A", "理專返回勾選業務。")
                return focus_card(key, session)
            if command in {"focus_manual", "focus_topic"} and session.submitted and session.core_question is None:
                self.workflow.set_focus(change.ledger, owner, key)
                if command == "focus_topic":
                    self.workflow.record(change, case, "research_flow_back", "A", "理專返回核心問題選項。")
                    return question_card(key, session)
                return manual_question_card(key, session)
            if session.submitted and session.core_question is None:
                if command == "focus_topic_pick" and value in {"0", "1", "2"}:
                    question = suggested_questions(session.focus)[int(value)][1]
                    return self.choose_question(change, case, session, question, "research")
                if command == "focus_use_news" and 2 <= len(session.question) <= 300 and not flagged(session.question):
                    return self.choose_question(change, case, session, session.question, "news",
                                                digest=session.audio_transcript_sha256)
            if session.core_question is not None:
                return case
            raise WorkflowError(400, "請依卡片上的順序完成研究流程。")

    def receive_question(self, event_key: str, question: str, requester_alias: str | None = None) -> dict | Case | None:
        with self.workflow.store.change() as change:
            ledger = change.ledger
            for key, candidate in ledger.research_focus.items():
                if candidate.question_event == event_key and (requester_alias is None or candidate.requester_alias == requester_alias):
                    return ledger.cases[key]
            key = self.workflow.active_focus(ledger, requester_alias)
            if key is None:
                return None
            session = ledger.research_focus[key]
            if not 2 <= len(question) <= 300 or flagged(question):
                return say("請以 2 到 300 字寫一句待驗證的消息或問題，避免買賣建議、保證或目標價。")
            session.question_event = event_key
            return self.choose_question(change, ledger.cases[key], session, question, "news")

    def choose_question(self, change, case: Case, session: FocusSession, question: str, kind: QuestionKind,
                        *, digest: str | None = None) -> Case:
        session.core_question, session.question_kind = question, kind
        case.question, case.question_kind, case.audio_transcript_sha256 = question, kind, digest
        if self.workflow.active_focus(change.ledger, case.requester_alias) == case.id:
            self.workflow.set_focus(change.ledger, case.requester_alias, None)
        label = NEWS_LABEL if kind == "news" else "建議核心問題"
        self.workflow.record(change, case, "core_news_question" if kind == "news" else "core_question_selected", "A",
                             f"理專確認「{label}」。{question}")
        if digest:
            self.workflow.record(change, case, "voice_summary_linked", "A",
                                 f"理專採用已覆核的本機錄音摘要立題。逐字稿 SHA-256 {digest}。", mode="local_rules")
        return case

    def back_to_question(self, key: str, new_key: str) -> dict:
        with self.workflow.store.change() as change:
            case = change.ledger.cases[key]
            session = change.ledger.research_focus[key]
            if case.income_scenarios:
                if new_key not in change.ledger.cases:
                    old_case = case
                    self.workflow.record(change, old_case, "research_flow_back", "A", "理專從已確認試算返回核心問題並另開修訂案。")
                    case = Case(id=new_key, topic=old_case.topic, created_at=self.workflow.now(), requester_alias=old_case.requester_alias,
                                evidence_version="advisor-research-flow", sources={}, researched_tickers=old_case.researched_tickers,
                                segment_focus=old_case.segment_focus)
                    session = session.model_copy()
                    change.ledger.cases[new_key], change.ledger.research_focus[new_key] = case, session
                    names = "、".join(session.focus.names) or "無選定業務"
                    self.workflow.record(change, case, "segment_focus_selected", "A", f"沿用前案選定的重點業務：{names}。")
                else:
                    case, session = change.ledger.cases[new_key], change.ledger.research_focus[new_key]
            session.core_question, session.question_kind, session.question_event = None, None, None
            case.question, case.question_kind, case.audio_transcript_sha256 = None, None, None
            self.workflow.set_focus(change.ledger, case.requester_alias, case.id)
            draft = self.workflow.active_income(change.ledger, case.requester_alias)
            if draft and draft.case_id == key:
                self.workflow.set_income(change.ledger, case.requester_alias, None)
            self.workflow.record(change, case, "research_flow_back", "A", "理專從設定因子返回核心問題。")
            return question_card(case.id, session)

    def prepare_for_share(self, case: Case, *, limited_actor: str | None = None) -> Case:
        if case.published is not None:
            return case
        if case.confirmation and case.prepared:
            with self.workflow.store.change() as change:
                current = change.ledger.cases[case.id]
                if current.published is None and current.confirmation.status_at(self.workflow.now()) == "expired":
                    if not self.workflow.valid_prepared(current):
                        raise WorkflowError(409, "研究資料需重新覆核。")
                    self.workflow.issue_confirmation(change, current, current.prepared)
                return current
        return self.workflow.start(f"research-flow/{case.id}", question=case.question or "", retained_question=case.question,
                                   requester_alias=case.requester_alias, selected_ticker=case.segment_focus.ticker,
                                   segment_focus=case.segment_focus, question_kind=case.question_kind,
                                   audio_transcript_sha256=case.audio_transcript_sha256, flow_case_id=case.id,
                                   limited_actor=limited_actor)
