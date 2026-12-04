from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field

from demo_core.models import (
    CONFIRMATION_MINUTES, Actor, DemoLedger, Level, Receipt, ReceiptEvent, TimedConfirmation,
    WorkflowError, require_holder,
)
from demo_core.storage import LedgerChange, LedgerStore
from m4.models import Review

from .activity import ResearchActivity, TAIPEI
from .domain_alpha import ToolUnavailable
from .forecast_ledger import ForecastLedger, LockedForecast, NO_PREDICTION, Settlement
from .income_data import IncomeDraft, IncomeScenario
from .open_research import OpenPreparation, OpenResearch, VettedResearch, review_draft
from .research import Fixture, ResearchSummary, Reviewer, research_draft, verify_summary
from .retention_records import CustomerDraftRecord
from .segment_focus import FocusSession, NEWS_LABEL, QuestionKind, SegmentFocus
from .tsmc_demo_data import DemoSession
from .voice_data import VoiceJob

POLICY = "LINE-ADVISOR-v1"
LIVE_RESEARCH_LIMITS = json.loads((Path(__file__).with_name("fixtures") / "live-research-limits.json").read_text())
Approval = Literal["approved", "already_approved", "expired"]
Delivery = Literal["not_requested", "disabled", "pending", "accepted", "retry_expired"]


class Case(BaseModel):
    id: str
    topic: str
    evidence_version: str
    sources: dict[str, str]
    created_at: datetime
    # Shared chats use a keyed hash. Older cases and Ray's private chat use None.
    conversation: str | None = None
    requester_alias: str | None = None
    question: str | None = None
    segment_focus: SegmentFocus | None = None
    question_kind: QuestionKind | None = None
    audio_transcript_sha256: str | None = None
    income_scenarios: dict[str, IncomeScenario] = Field(default_factory=dict)
    locked_income: set[str] = Field(default_factory=set)
    vetted: VettedResearch | None = None
    research_message: str | None = None
    company_choices: tuple[str, ...] = ()
    researched_tickers: tuple[str, ...] = ()
    prepared: ResearchSummary | None = None
    confirmation: TimedConfirmation | None = None
    published: ResearchSummary | None = None
    published_at: datetime | None = None
    approval_event_hash: str | None = None
    customer_shared_at: datetime | None = None
    approver_alias: str | None = None
    retained_drafts: dict[str, CustomerDraftRecord] = Field(default_factory=dict)
    fingerprint: str | None = None
    delivery: Delivery = "not_requested"
    retry_key: str | None = None
    push_until: datetime | None = None
    forecasts: tuple[LockedForecast, ...] = ()
    forecast_notice: str | None = None
    simulated: bool = False


def owned_by(case: Case, owner: str | None, include_legacy: bool = False) -> bool:
    return owner is None or case.requester_alias == owner or (include_legacy and case.requester_alias is None)


class HandoffDraft(BaseModel, frozen=True):
    summary: str
    url: str
    expires_at: AwareDatetime


class HandoffEntry(BaseModel, frozen=True):
    code: str
    tickers: tuple[str, ...]
    studied_at: AwareDatetime
    asker_code: str
    synthetic: bool
    summary: tuple[str, ...]
    forecasts: tuple[str, ...]
    sent_draft: HandoffDraft | None = None
    awaiting_share_confirmation: bool = False


class HandoffSnapshot(BaseModel, frozen=True):
    title: str
    created_at: AwareDatetime
    simulated: bool
    entries: tuple[HandoffEntry, ...]
    followups: tuple[str, ...]
    owner_alias: str | None = None


class AdvisorLedger(DemoLedger):
    cases: dict[str, Case] = Field(default_factory=dict)
    request_cases: dict[str, str] = Field(default_factory=dict)
    recorded_chat_events: set[str] = Field(default_factory=set)
    chat_fingerprint: str | None = None
    handoffs: dict[str, HandoffSnapshot] = Field(default_factory=dict)
    research_focus: dict[str, FocusSession] = Field(default_factory=dict)
    active_research_focus: str | None = None
    active_focus_by_owner: dict[str, str] = Field(default_factory=dict)
    income_draft: IncomeDraft | None = None
    income_drafts_by_owner: dict[str, IncomeDraft] = Field(default_factory=dict)
    income_requests: dict[str, str] = Field(default_factory=dict)
    voice_jobs: dict[str, VoiceJob] = Field(default_factory=dict)
    demo_2330: dict[str, DemoSession] = Field(default_factory=dict)
    active_demo_2330: str | None = None
    active_demo_2330_by_requester: dict[str, str] = Field(default_factory=dict)
    demo_2330_text_cases: dict[str, str] = Field(default_factory=dict)
    research_quota_day: str | None = None
    research_quota_events: dict[str, set[str]] = Field(default_factory=dict)


def receipt_fingerprint(event: ReceiptEvent) -> str:
    evidence = event.model_dump(mode="json", exclude={"fingerprint", "id"})
    payload = json.dumps(evidence, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


class AdvisorWorkflow:
    def __init__(self, store: LedgerStore[AdvisorLedger], fixture: Fixture, reviewer: Reviewer,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), *,
                 open_research: OpenResearch | None = None, forecasting: ForecastLedger | None = None):
        self.store, self.fixture, self.reviewer, self.now = store, fixture, reviewer, now
        self.open_research = open_research
        self.forecasting = forecasting
        self.private_owner_alias: str | None = None
        self.research_locks = tuple(Lock() for _ in range(16))

    def guest_scope(self, owner: str | None) -> str | None:
        return owner if self.private_owner_alias is not None and owner != self.private_owner_alias else None

    def guest_private_case(self, case: Case) -> bool:
        return case.conversation is None and self.guest_scope(case.requester_alias) is not None

    def active_focus(self, ledger: AdvisorLedger, owner: str | None) -> str | None:
        scope = self.guest_scope(owner)
        return ledger.active_focus_by_owner.get(scope) if scope else ledger.active_research_focus

    def set_focus(self, ledger: AdvisorLedger, owner: str | None, value: str | None) -> None:
        scope = self.guest_scope(owner)
        if scope is None:
            ledger.active_research_focus = value
        elif value is None:
            ledger.active_focus_by_owner.pop(scope, None)
        else:
            ledger.active_focus_by_owner[scope] = value

    def active_income(self, ledger: AdvisorLedger, owner: str | None) -> IncomeDraft | None:
        scope = self.guest_scope(owner)
        return ledger.income_drafts_by_owner.get(scope) if scope else ledger.income_draft

    def set_income(self, ledger: AdvisorLedger, owner: str | None, draft: IncomeDraft | None) -> None:
        scope = self.guest_scope(owner)
        if scope is None:
            ledger.income_draft = draft
        elif draft is None:
            ledger.income_drafts_by_owner.pop(scope, None)
        else:
            ledger.income_drafts_by_owner[scope] = draft

    def start(self, request_id: str, *, question: str = "", conversation: str | None = None,
              requester_alias: str | None = None, selected_ticker: str | None = None,
              retained_question: str | None = None, segment_focus: SegmentFocus | None = None,
              question_kind: QuestionKind | None = None, audio_transcript_sha256: str | None = None,
              flow_case_id: str | None = None, limited_actor: str | None = None) -> Case:
        request_key = sha256(request_id.encode()).hexdigest()
        if self.open_research is None:
            return self.save_request(request_key, conversation, requester_alias, None, retained_question=retained_question)
        # External reads run outside the SQLite writer transaction. Coalesce redelivery before doing them.
        with self.research_locks[int(request_key[0], 16)]:
            with self.store.change() as change:
                existing = self.request_case(change.ledger, request_key, conversation)
                if existing:
                    if limited_actor is not None and existing.requester_alias != requester_alias:
                        raise WorkflowError(404, "找不到這件研究。")
                    return existing
                if limited_actor is not None:
                    ledger = change.ledger
                    today = self.now().astimezone(TAIPEI).date().isoformat()
                    if ledger.research_quota_day != today:
                        ledger.research_quota_day = today
                        ledger.research_quota_events = {}
                    used = ledger.research_quota_events.setdefault(limited_actor, set())
                    if request_key in used:
                        raise WorkflowError(409, "這則研究已受理，請重新傳送研究問題。")
                    if (len(used) >= LIVE_RESEARCH_LIMITS["per_advisor_daily"]
                            or sum(map(len, ledger.research_quota_events.values())) >= LIVE_RESEARCH_LIMITS["global_daily"]):
                        raise WorkflowError(429, "今日示範額度已用完")
                    used.add(request_key)
            inputs = {"selected_ticker": selected_ticker} if selected_ticker else {}
            if segment_focus is not None:
                inputs["focus_segments"] = segment_focus.names
            if question_kind == "news":
                inputs["question_kind"] = question_kind
            preparation = self.open_research.prepare(question, **inputs)
            return self.save_request(request_key, conversation, requester_alias, preparation, retained_question=retained_question,
                                     segment_focus=segment_focus, question_kind=question_kind,
                                     audio_transcript_sha256=audio_transcript_sha256, flow_case_id=flow_case_id)

    @staticmethod
    def request_case(ledger: AdvisorLedger, request_key: str, conversation: str | None) -> Case | None:
        case_id = ledger.request_cases.get(request_key)
        if case_id is None:
            return None
        case = ledger.cases[case_id]
        if case.conversation != conversation:
            raise WorkflowError(404, "找不到這件研究。")
        return case

    def save_request(self, request_key: str, conversation: str | None, requester_alias: str | None,
                     open_result: OpenPreparation | None, *, retained_question: str | None = None,
                     segment_focus: SegmentFocus | None = None, question_kind: QuestionKind | None = None,
                     audio_transcript_sha256: str | None = None, flow_case_id: str | None = None) -> Case:
        with self.store.change() as change:
            ledger = change.ledger
            existing = self.request_case(ledger, request_key, conversation)
            if existing:
                return existing
            fixture = self.fixture
            vetted = open_result.vetted if open_result else None
            if open_result is None:
                topic, version, sources = fixture.topic, fixture.evidence_version, fixture.sources
            elif vetted:
                topic, version, sources = open_result.topic, vetted.version, vetted.sources()
            else:
                topic, version, sources = open_result.topic, "no-evidence", {}
            if flow_case_id is not None:
                case = ledger.cases.get(flow_case_id)
                if case is None or case.conversation != conversation or case.segment_focus is None:
                    raise WorkflowError(404, "找不到這個研究流程案件。")
                case.topic, case.evidence_version, case.sources, case.vetted = topic, version, sources, vetted
            else:
                case = Case(id=uuid4().hex, topic=topic, evidence_version=version, created_at=self.now(), sources=sources,
                            conversation=conversation, requester_alias=requester_alias, question=retained_question, vetted=vetted,
                            segment_focus=segment_focus, question_kind=question_kind, audio_transcript_sha256=audio_transcript_sha256,
                            researched_tickers=open_result.researched_tickers if open_result else ("2330",),
                            simulated=self.forecasting is not None and self.forecasting.simulated)
            ledger.cases[case.id] = case
            ledger.request_cases[request_key] = case.id
            assignment = "已將問題分派給開放研究代理。" if open_result else "單一入口將台積電 EPS 題目分派給研究代理。"
            if requester_alias:
                assignment += f" 發問者代號 {requester_alias}。"
            self.record(change, case, "assigned", "C", assignment)
            if segment_focus is not None and flow_case_id is None:
                selected = "、".join(segment_focus.names) or "無選定業務"
                cite = segment_focus.citation or "Domain Alpha 分部資料不足"
                self.record(change, case, "segment_focus_selected", "A", f"已送出重點業務：{selected}。{cite}")
            if question_kind == "news" and flow_case_id is None:
                self.record(change, case, "core_news_question", "A", f"理專選擇「{NEWS_LABEL}」。所述消息待驗證。")
            if audio_transcript_sha256 is not None and flow_case_id is None:
                self.record(change, case, "voice_summary_linked", "A",
                            f"理專採用已覆核的本機錄音摘要立題。逐字稿 SHA-256 {audio_transcript_sha256}。", mode="local_rules")
            if open_result:
                self.record_open_research(change, case, open_result)
                return case
            self.record(change, case, "sources_attached", "D", " · ".join(f"{key} {source}" for key, source in case.sources.items()))
            draft = research_draft(fixture, revised=False)
            initial = self.review(draft)
            if initial.mode == "unavailable":
                self.record(change, case, "review_unavailable", "C", initial.reason, mode=initial.mode)
                return case
            if initial.status == "passed":
                initial = verify_summary(draft, fixture)
            self.record(change, case, "review_returned", "C", initial.reason, mode=initial.mode)
            revised = research_draft(fixture, revised=True)
            self.record(change, case, "research_rewritten", "C", "研究代理改為合成資料研究摘要，並附逐項出處。")
            review = self.review(revised)
            verified = verify_summary(revised, fixture)
            self.record(change, case, "review_checked", "C", review.reason, mode=review.mode)
            if review.status == verified.status == "passed":
                self.issue_confirmation(change, case, revised)
            return case

    def record_open_research(self, change: LedgerChange[AdvisorLedger], case: Case, preparation: OpenPreparation) -> None:
        if case.sources:
            self.record(change, case, "sources_attached", "D", " · ".join(case.sources.values()))
        for review in preparation.reviews:
            kind = "review_checked" if review.status == "passed" else "review_returned"
            self.record(change, case, kind, "C", review.reason, mode=review.mode)
        if preparation.vetted:
            self.issue_confirmation(change, case, preparation.vetted.summary())
        else:
            case.research_message = preparation.message
            case.company_choices = preparation.company_choices
            self.record(change, case, "research_unavailable", "C", preparation.message)

    def issue_confirmation(self, change: LedgerChange[AdvisorLedger], case: Case, summary: ResearchSummary) -> None:
        case.prepared = summary
        case.confirmation = TimedConfirmation(id=uuid4().hex, case_id=case.id, evidence_version=case.evidence_version,
                                              expires_at=self.now() + timedelta(minutes=CONFIRMATION_MINUTES))
        self.record(change, case, "confirmation_issued", "C", "已出卡，五分鐘內由 A 級理專核准。")

    def review(self, summary: ResearchSummary) -> Review:
        try:
            return self.reviewer(summary, self.fixture)
        except TimeoutError:
            return Review(status="needs_review", mode="unavailable", reason="覆核逾時，需由理專重新發起研究。")

    @staticmethod
    def conversation_case(ledger: AdvisorLedger, case_id: str, card_id: str, conversation: str | None) -> Case | None:
        case = ledger.cases.get(case_id)
        if case and case.conversation == conversation and case.confirmation and case.confirmation.id == card_id:
            return case
        return None

    def reject_confirmation(self, case_id: str, card_id: str, *, conversation: str | None, request_id: str) -> None:
        with self.store.change() as change:
            if self.note_chat_event(change.ledger, request_id):
                case = self.conversation_case(change.ledger, case_id, card_id, conversation)
                self.record(change, case, "confirmation_denied", "D", "只有理專本人能核准。")

    def record_membership(self, request_id: str, kind: Literal["join", "leave"],
                          source_type: str, conversation: str) -> None:
        with self.store.change() as change:
            if self.note_chat_event(change.ledger, request_id):
                action = "加入" if kind == "join" else "離開"
                self.record(change, None, f"chat_{kind}", "C", f"官方帳號{action} {source_type} {conversation[:16]}。")

    @staticmethod
    def note_chat_event(ledger: AdvisorLedger, request_id: str) -> bool:
        key = sha256(request_id.encode()).hexdigest()
        if key in ledger.recorded_chat_events:
            return False
        ledger.recorded_chat_events.add(key)
        return True

    def confirm(self, case_id: str, card_id: str, actor: Actor, *, push_enabled: bool,
                conversation: str | None = None, approval_event_hash: str | None = None,
                approver_alias: str | None = None) -> tuple[Approval, Case]:
        require_holder(actor)
        with self.store.change() as change:
            case = self.conversation_case(change.ledger, case_id, card_id, conversation)
            card = case.confirmation if case else None
            if case is None or card is None:
                raise WorkflowError(404, "找不到這張確認卡。")
            if card.status == "approved":
                if case.delivery == "pending" and case.push_until and self.now() >= case.push_until:
                    case.delivery = "retry_expired"
                    self.record(change, case, "push_retry_expired", "C", "推播重試時限已到，保留原始收據。")
                return "already_approved", case
            if card.status_at(self.now()) == "expired":
                self.expire(change, case, "A")
                return "expired", case
            if (card.status != "pending" or case.prepared is None
                    or card.evidence_version != case.evidence_version
                    or not self.valid_prepared(case)):
                raise WorkflowError(409, "研究資料需重新覆核。")
            card.status = "approved"
            case.approver_alias = approver_alias
            approval_detail = "已驗證的 LINE 理專按下確認。"
            if approver_alias:
                approval_detail += f" 核准人代號 {approver_alias}。"
            self.record(change, case, "confirmation_approved", "A", approval_detail)
            if self.forecasting is not None:
                self.lock_forecasts(change, case)
            case.published = case.prepared
            publication = self.record(change, case, "report_published", "A", "已產生可給客戶的研究摘要並保存來源。")
            case.published_at = publication.at
            case.approval_event_hash = approval_event_hash
            case.delivery = "pending" if push_enabled and not case.simulated else "disabled"
            if case.delivery == "pending":
                case.retry_key = str(uuid4())
                case.push_until = self.now() + timedelta(hours=23)
            else:
                self.record(change, case, "push_disabled", "C", "本次未開放 LINE 推播。")
            return "approved", case

    def lock_forecasts(self, change: LedgerChange[AdvisorLedger], case: Case, *, level: Level = "A") -> None:
        assert self.forecasting is not None
        try:
            forecasts = self.forecasting.lock(case.vetted, self.now())
        except ToolUnavailable:
            case.forecast_notice = "Domain Alpha 暫時無法鎖定。研究摘要已核准，帳本未新增預測。"
            self.record(change, case, "forecast_unavailable", "C", case.forecast_notice)
            return
        if not forecasts:
            case.forecast_notice = NO_PREDICTION
            self.record(change, case, "forecast_skipped", "C", NO_PREDICTION)
            return
        for forecast in forecasts:
            at = forecast.locked_at.isoformat()
            status = "模擬流程 · " if forecast.simulated else ""
            receipt = self.record(change, case, "forecast_locked", level,
                                  f"{status}{forecast.ticker} {forecast.fact.period} EPS 共識 {forecast.value_text}"
                                  f"〔{forecast.ref}〕 · {forecast.fact.source} · {at}",
                                  at=None if self.forecasting.fixture_clock else forecast.locked_at)
            forecast.receipt_fingerprint = receipt.fingerprint
        case.forecasts = tuple(forecasts)

    def reconcile(self, ticker: str, period: str | None, actor: Actor, *, conversation: str | None,
                  simulated: bool, owner: str | None = None, include_legacy: bool = False) -> tuple[Case, LockedForecast]:
        require_holder(actor)
        tool = self.forecasting
        if tool is None or simulated != tool.simulated:
            raise WorkflowError(404, "此模式未啟用模擬對帳。" if simulated else "此預覽請用「模擬公布 AVGO」。")
        ledger, _ = self.store.read()
        candidates = [(case.id, forecast) for case in reversed(ledger.cases.values())
                      if case.conversation == conversation and owned_by(case, owner, include_legacy)
                      for forecast in case.forecasts if forecast.ticker == ticker and forecast.simulated == simulated
                      and (period is None or forecast.fact.period == period)]
        if not candidates:
            raise WorkflowError(404, "這個聊天室沒有符合的鎖定預測。")
        periods = sorted({forecast.fact.period for _, forecast in candidates})
        if len(periods) > 1:
            command = "模擬公布" if simulated else "對帳"
            raise WorkflowError(409, f"請指定對帳期間（{'、'.join(periods)}），例如「{command} {ticker} {periods[0]}」。")
        case_id, locked = max(candidates, key=lambda match: match[1].locked_at)
        return self.settle_forecast(ledger.cases[case_id], locked)

    def simulate_release(self, event_id: str, ticker: str, period: str, vetted: VettedResearch, actor: Actor, *,
                         conversation: str | None, requester_alias: str) -> tuple[Case, LockedForecast]:
        require_holder(actor)
        if self.forecasting is None or not self.forecasting.simulated:
            raise ValueError("Simulation requires a simulation ledger")
        # A new command can start a fresh run. Delivery retries stay bound to their first run.
        key = sha256(f"simulation-release/{event_id}".encode()).hexdigest()
        with self.store.change() as change:
            ledger = change.ledger
            case = self.request_case(ledger, key, conversation)
            if case is None:
                case = next((item for item in reversed(ledger.cases.values())
                             if item.simulated and item.conversation == conversation and item.published
                             and self.same_activity_owner(item, requester_alias, conversation)
                             and any(lock.ticker == ticker and lock.fact.period == period and not lock.settlement
                                     for lock in item.forecasts)), None)
                if case is None:
                    case = Case(id=uuid4().hex, topic=vetted.summary().topic, evidence_version=vetted.version,
                                sources=vetted.sources(), vetted=vetted, created_at=self.now(), simulated=True,
                                conversation=conversation, requester_alias=requester_alias, delivery="disabled")
                    ledger.cases[case.id] = case
                    self.record(change, case, "simulation_seeded", "A", "理專啟動固定情境重播，載入模擬用的鎖定資料。")
                    self.lock_forecasts(change, case, level="C")
                    if not case.forecasts:
                        raise WorkflowError(503, "模擬預測無法鎖定，請稍後重試。")
                ledger.request_cases[key] = case.id
            forecast = next((lock for lock in case.forecasts if lock.ticker == ticker and lock.fact.period == period), None)
            if forecast is None:
                raise WorkflowError(404, "這個聊天室沒有符合的模擬預測。")
        return self.settle_forecast(case, forecast)

    def settle_forecast(self, case: Case, locked: LockedForecast) -> tuple[Case, LockedForecast]:
        tool = self.forecasting
        if tool is None or tool.simulated != locked.simulated:
            raise WorkflowError(404, "找不到可用於此預測的帳本。")
        if locked.settlement:
            return case, locked
        case_id, ticker, simulated, conversation = case.id, locked.ticker, locked.simulated, case.conversation

        try:
            observed = tool.observe(locked, self.now())
            if observed == "pending":
                raise WorkflowError(409, "Domain Alpha 尚未找到此期已公布的 EPS。預測仍保持鎖定。")
            if observed == "before_lock":
                raise WorkflowError(409, "財報日早於或等於鎖定日，無法證明先鎖定，這筆不計準確率。")
            accuracy = tool.accuracy(ticker)
            with self.store.change() as change:
                case = change.ledger.cases[case_id]
                forecast = next(item for item in case.forecasts if item.ref == locked.ref)
                if forecast.settlement:
                    return case, forecast
                entries = [item.settlement.observation.entry for other in change.ledger.cases.values()
                           if other.conversation == conversation and self.same_activity_owner(other, case.requester_alias, conversation)
                           for item in other.forecasts
                           if item.simulated == simulated and item.ticker == ticker and item.settlement]
                score = tool.score(ticker, [*entries, observed.entry])
                forecast.settlement = Settlement(observation=observed, ledger_score=score, revenue_backtest=accuracy)
                status = "模擬 · " if simulated else ""
                self.record(change, case, "forecast_reconciled", "A",
                            f"{status}{ticker} {forecast.fact.period} · 鎖定 {forecast.value_text} · "
                            f"實際 {observed.actual:f} {forecast.fact.unit}（{forecast.actual_source}，{observed.reported_on}） · "
                            f"誤差 {forecast.error_text()} · {forecast.accuracy_text()} · {forecast.backtest_text()} · "
                            f"鎖定收據 {forecast.receipt_fingerprint}", at=None if tool.fixture_clock else observed.checked_at)
                return case, forecast
        except ToolUnavailable:
            raise WorkflowError(503, "目前無法從 Domain Alpha 核對實際 EPS，原本的預測仍保持鎖定。") from None

    def valid_prepared(self, case: Case) -> bool:
        if case.vetted is None:
            return verify_summary(case.prepared, self.fixture).status == "passed" if case.prepared else False
        research = case.vetted
        review, vetted = review_draft(research.draft.model_dump(), research.evidence, research.background)
        if review.status != "passed" or vetted is None:
            return False
        vetted = vetted.model_copy(update={"review_route": research.review_route})
        return (case.prepared == vetted.summary()
                and case.sources == vetted.sources() and case.evidence_version == vetted.version)

    def accept_push(self, case_id: str, retry_key: str) -> Case:
        with self.store.change() as change:
            case = change.ledger.cases[case_id]
            if case.delivery == "pending" and case.retry_key == retry_key:
                case.delivery = "accepted"
                self.record(change, case, "push_accepted", "C", "推播請求已被傳輸端接受。")
            return case

    def sweep(self) -> list[Case]:
        with self.store.change() as change:
            now = self.now()
            for case in change.ledger.cases.values():
                if case.confirmation and case.confirmation.status_at(now) == "expired":
                    self.expire(change, case, "C")
            return list(reversed(change.ledger.cases.values()))

    def get(self, case_id: str) -> tuple[Case, list[Receipt]]:
        ledger, receipts = self.store.read()
        case = ledger.cases.get(case_id)
        if case is None:
            raise WorkflowError(404, "找不到這件研究。")
        return case, [event for event in receipts if event.case_id == case_id]

    def activity(self, case_id: str) -> ResearchActivity:
        ledger, _ = self.store.read()
        anchor = ledger.cases.get(case_id)
        if anchor is None:
            raise WorkflowError(404, "找不到這件研究。")
        cases = [case for case in ledger.cases.values()
                 if case.conversation == anchor.conversation and case.simulated == anchor.simulated
                 and self.same_activity_owner(case, anchor.requester_alias, anchor.conversation)]
        cases.sort(key=lambda case: case.created_at)
        return ResearchActivity(anchor, tuple(cases), self.now())

    def same_activity_owner(self, case: Case, owner: str | None, conversation: str | None) -> bool:
        if self.private_owner_alias is None or conversation is not None:
            return True
        owner = owner or self.private_owner_alias
        return owned_by(case, owner, owner == self.private_owner_alias)

    def expire(self, change: LedgerChange[AdvisorLedger], case: Case, level: Level) -> None:
        card = case.confirmation
        if card and card.status == "pending":
            card.status = "expired"
            self.record(change, case, "confirmation_expired", level, "確認逾時，摘要仍未對客戶發布。")

    def record(self, change: LedgerChange[AdvisorLedger], case: Case | None, kind: str, level: Level,
               detail: str, *, mode: Literal["local_rules", "recorded_example", "unavailable"] | None = None,
               at: datetime | None = None) -> ReceiptEvent:
        event = ReceiptEvent(kind=kind, at=at or self.now(), level=level, detail=detail, case_id=case.id if case else None,
                             confirmation_id=case.confirmation.id if case and case.confirmation else None,
                             policy_version=POLICY, evidence_version=case.evidence_version if case else None,
                             review_mode=mode, previous_fingerprint=case.fingerprint if case else change.ledger.chat_fingerprint)
        event.fingerprint = receipt_fingerprint(event)
        if case:
            case.fingerprint = event.fingerprint
        else:
            change.ledger.chat_fingerprint = event.fingerprint
        change.events.append(event)
        return event
