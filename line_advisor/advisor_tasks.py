from datetime import date, datetime, timedelta
from functools import lru_cache
from html import escape
from pathlib import Path
import re
from typing import Literal
from urllib.parse import urlencode

from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from demo_core.models import WorkflowError

from .activity import TAIPEI, author_code, company_tickers, locked_estimates
from .cards import advisor_task_card
from .company_directory import company_directory
from .customer import LIFETIME as CUSTOMER_LIFETIME, customer_lead, reviewed_customer
from .forecast_ledger import LockedForecast
from .links import VisitLinks, display_time
from .pages import document
from .research import DISCLAIMER
from .workflow import AdvisorWorkflow, Case, HandoffDraft, HandoffEntry, HandoffSnapshot, owned_by

HANDOFF_LIFETIME = timedelta(days=7)
CUSTOMERS = Path(__file__).with_name("fixtures") / "morning-customers.json"
GROUP_PAGE_SIZE = 12
CASE_CODE = re.compile(r"[0-9a-f]{12}\Z")
PRIVATE_ONLY = "請由理專本人在一對一私訊操作。"
DUE_LABELS = {
    "bond_maturity": "債券到期",
    "fund_distribution": "基金配息日",
    "kyc_expiry": "KYC 到期",
}


class SyntheticEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["bond_maturity", "fund_distribution", "kyc_expiry"]
    days_from_today: int


class SyntheticCustomer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(pattern=r"^SYN-0[1-5]$")
    holdings: tuple[str, ...]
    events: tuple[SyntheticEvent, ...]


class MorningFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    synthetic: Literal[True]
    customers: tuple[SyntheticCustomer, ...] = Field(min_length=5, max_length=5)


@lru_cache(maxsize=1)
def morning_fixture() -> MorningFixture:
    return MorningFixture.model_validate_json(CUSTOMERS.read_bytes())


def say(message: str) -> dict:
    return {"type": "text", "text": message}


def forecast_status(lock: LockedForecast) -> str:
    lead = f"{lock.ticker} {lock.fact.period} 季度 EPS 鎖定 {lock.value_text}（{lock.fact.source}）"
    if lock.settlement is None:
        return f"{lead}，尚未對帳。"
    observed = lock.settlement.observation
    return (f"{lead}，已對帳，實際 {observed.actual:f} {lock.fact.unit}，公布 {observed.reported_on}"
            f"（{lock.actual_source}），{lock.error_text()}。")


def forecast_followups(cases: list[Case], ticker: str | None) -> list[str]:
    locks = [lock for case in cases for lock in locked_estimates(case, ticker)]
    settled = {(lock.ticker, lock.fact.period): lock.settlement.observation.reported_on
               for lock in locks if lock.settlement}
    open_periods = dict.fromkeys((lock.ticker, lock.fact.period) for lock in locks if lock.settlement is None)
    followups = []
    for symbol, period in open_periods:
        lead = f"{symbol} {period} 季度 EPS"
        if published_on := settled.get((symbol, period)):
            followups.append(f"{lead} 已於 {published_on} 公布，另有一筆以上的鎖定尚未對帳。")
        else:
            followups.append(f"{lead} 尚未對帳，公布日未確認。")
    return followups


def handoff_entry(case: Case, ticker: str | None, links: VisitLinks) -> HandoffEntry:
    evidence = case.vetted.evidence.values() if case.vetted else ()
    facts = [f"{row.label} {row.fact.value} {row.fact.unit}（{row.fact.source}）"
             for row in evidence if ticker is None or row.ticker == ticker]
    if not facts and case.vetted and case.vetted.background:
        facts = [f"產業背景 · {item.citation}" for item in case.vetted.background.values()]
    symbols = (ticker,) if ticker else company_tickers(case)
    research = reviewed_customer(case) if case.approval_event_hash else None
    sent_draft = None
    if research is not None and case.customer_shared_at and case.published_at:
        expires = case.published_at + CUSTOMER_LIFETIME
        sent_draft = HandoffDraft(summary=customer_lead(research), url=links.issue("customer", case.id, expires_at=expires),
                                  expires_at=expires)
    return HandoffEntry(code=case.id[:12], tickers=symbols, studied_at=case.created_at,
                        asker_code=author_code(case), synthetic=case.vetted is None or case.simulated, summary=tuple(facts[:3]),
                        forecasts=tuple(forecast_status(lock) for lock in locked_estimates(case, ticker)),
                        sent_draft=sent_draft, awaiting_share_confirmation=research is not None and sent_draft is None)


def render_handoff_card(snapshot: HandoffSnapshot, url: str | None = None) -> dict:
    mode = "（模擬）" if snapshot.simulated else ""
    location = "交接頁有效七天" if url else "LINE 對話內摘要"
    lines = [f"已核准研究 {len(snapshot.entries)} 筆 · {location}"]
    for entry in snapshot.entries[:3]:
        label = "、".join(entry.tickers) or "產業研究"
        synthetic = "（合成）" if entry.synthetic else ""
        lines.append(f"{label}{synthetic} · {entry.studied_at.astimezone(TAIPEI).date()} · 發問者代號 {entry.asker_code}\n"
                     f"{entry.forecasts[0] if entry.forecasts else '未鎖定預估'}")
        if not url:
            lines.extend((f"案件代號 {entry.code}", *entry.summary[:1]))
    sent = [entry.sent_draft.summary for entry in snapshot.entries if entry.sent_draft]
    sent_note = (f"\n{sent[0]}" + ("（連結見交接頁）" if url else "")) if sent else ""
    lines.append(f"已由理專確認轉傳 {len(sent)} 則{sent_note}")
    if pending := next((entry for entry in snapshot.entries if entry.awaiting_share_confirmation), None):
        lines.append(f"轉傳待確認。實際轉傳後可在私訊輸入「已發 {pending.code}」。")
    lines.append(f"待追蹤 {len(snapshot.followups)} 項" + (f"\n{snapshot.followups[0]}" if snapshot.followups else ""))
    return advisor_task_card(f"理專交接 · {snapshot.title}{mode}", lines, handoff_url=url)


def handoff_page(snapshot: HandoffSnapshot, now: datetime) -> HTMLResponse:
    entries = []
    draft_summaries = []
    for entry in snapshot.entries:
        tickers = "、".join(entry.tickers) or "產業研究"
        synthetic = "（合成）" if entry.synthetic else ""
        info = [*entry.summary, *(entry.forecasts or ("未鎖定預估。",))]
        if entry.awaiting_share_confirmation:
            info.append("有可轉傳稿，待理專確認是否已發。")
        details = "".join(f"<li>{escape(line)}</li>" for line in info)
        entries.append(f'<section><h2>{escape(tickers)}{synthetic}</h2><p>案件代號 {escape(entry.code)} · '
                       f'{display_time(entry.studied_at)} · 發問者代號 {escape(entry.asker_code)}</p><ul>{details}</ul></section>')
        if draft := entry.sent_draft:
            link = (f'<a href="{escape(draft.url, quote=True)}">客戶摘要連結</a>'
                    if draft.expires_at > now else "客戶摘要連結已到期")
            draft_summaries.append(f"<li>{escape(draft.summary)} {link}</li>")
    sent = "".join(draft_summaries) or "<li>目前沒有經理專確認轉傳的訊息稿。</li>"
    queue = "".join(f"<li>{escape(item)}</li>" for item in snapshot.followups) or "<li>目前沒有待追蹤事項。</li>"
    title = f"理專交接 · {snapshot.title}" + ("（模擬）" if snapshot.simulated else "")
    sections = (f'<section><p>交接快照 {display_time(snapshot.created_at)}</p></section>{"".join(entries)}'
                f'<section><h2>已確認轉傳的客戶稿</h2><ul>{sent}</ul></section>'
                f'<section><h2>待追蹤</h2><ul>{queue}</ul><p>{DISCLAIMER}</p></section>')
    response = document(title, sections, synthetic=False)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


class AdvisorTasks:
    def __init__(self, workflow: AdvisorWorkflow, links: VisitLinks):
        self.workflow = workflow
        self.links = links
        self.simulated = workflow.forecasting is not None and workflow.forecasting.simulated

    def handoff(self, request_id: str, target: str, *, owner: str | None = None, include_legacy: bool = False) -> dict:
        target = target.strip()
        group_code = target.removeprefix("群組").strip()
        group = target == "群組" or target.startswith("群組 ")
        ticker = None if group else company_directory().resolve_model(target)
        if not group and ticker is None:
            return say("請輸入「交接 2454」或「交接 群組」。")
        now = self.workflow.now()
        line_only = self.workflow.guest_scope(owner) is not None
        with self.workflow.store.change() as change:
            ledger = change.ledger
            if snapshot := ledger.handoffs.get(request_id):
                if snapshot.owner_alias != owner:
                    raise WorkflowError(404, "找不到這份交接。")
                if line_only:
                    return render_handoff_card(snapshot)
                cutoff = snapshot.created_at + HANDOFF_LIFETIME
                if cutoff <= now:
                    return say("交接連結已到期，請重新輸入交接指令。")
                return render_handoff_card(snapshot, self.links.issue("handoff", request_id, expires_at=cutoff))
            eligible = sorted((case for case in ledger.cases.values() if case.simulated == self.simulated
                               and owned_by(case, owner, include_legacy)),
                              key=lambda case: case.created_at, reverse=True)
            if group:
                groups = tuple(dict.fromkeys(case.conversation for case in eligible
                                             if case.conversation and re.fullmatch(r"[0-9a-f]{64}", case.conversation)
                                             and case.published is not None and case.confirmation is not None
                                             and case.confirmation.status == "approved"))
                if not groups:
                    return say("目前沒有已核准的群組研究可以交接。")
                matching = [room for room in groups if room[:16] == group_code]
                if len(matching) == 1:
                    conversation = matching[0]
                elif not group_code and len(groups) == 1:
                    conversation = groups[0]
                    group_code = conversation[:16]
                elif group_code and not re.fullmatch(r"[1-9][0-9]{0,3}", group_code):
                    return say("找不到這個群組代號，請輸入「交接 群組」再選一次。")
                else:
                    return self.group_picker([room[:16] for room in groups], int(group_code or "1"))
                title = f"群組 {group_code}"
            else:
                conversation = None
                title = ticker
            scoped = [case for case in eligible if case.conversation == conversation
                      and (ticker is None or ticker in company_tickers(case))]
            published = [case for case in scoped if case.published is not None]
            if not published:
                return say(f"{title} 目前沒有已核准的研究可以交接。")
            followups = forecast_followups(published, ticker)
            pending = sum(case.confirmation is not None and case.confirmation.status_at(now) == "pending" for case in scoped)
            if pending:
                followups.append(f"有 {pending} 筆研究待理專確認。")
            entries = tuple(handoff_entry(case, ticker, self.links) for case in published)
            snapshot = HandoffSnapshot(title=title, created_at=now, simulated=self.simulated, entries=entries,
                                       followups=tuple(followups), owner_alias=owner)
            if line_only:
                return render_handoff_card(snapshot)
            ledger.handoffs = {key: item for key, item in ledger.handoffs.items()
                               if item.created_at + HANDOFF_LIFETIME > now}
            ledger.handoffs[request_id] = snapshot
        return render_handoff_card(snapshot, self.links.issue("handoff", request_id, expires_at=now + HANDOFF_LIFETIME))

    @staticmethod
    def group_picker(codes: list[str], page: int) -> dict:
        offset = (page - 1) * GROUP_PAGE_SIZE
        if offset >= len(codes):
            return say("沒有這一頁的群組，請輸入「交接 群組」。")
        shown = codes[offset : offset + GROUP_PAGE_SIZE]
        options = [{"type": "action", "action": {"type": "postback", "label": f"群組 {code}",
                    "data": urlencode({"op": "handoff_group", "code": code})}} for code in shown]
        if offset + len(shown) < len(codes):
            options.append({"type": "action", "action": {"type": "message", "label": "下一頁",
                            "text": f"交接 群組 {page + 1}"}})
        return {**say("請選擇要交接的群組代號。"), "quickReply": {"items": options}}

    def mark_shared(self, code: str, *, owner: str | None = None, include_legacy: bool = False) -> dict:
        code = code.strip().lower()
        if not CASE_CODE.fullmatch(code):
            return say("請輸入「已發」及交接卡上的案件代號。")
        with self.workflow.store.change() as change:
            matches = [case for case in change.ledger.cases.values() if case.id.startswith(code)
                       and owned_by(case, owner, include_legacy)]
            if len(matches) != 1 or not matches[0].approval_event_hash or reviewed_customer(matches[0]) is None:
                return say("找不到有可轉傳客戶稿的案件。")
            case = matches[0]
            if case.customer_shared_at is None:
                case.customer_shared_at = self.workflow.now()
                self.workflow.record(change, case, "customer_share_marked", "A", "理專確認已轉傳客戶稿。")
        return say(f"已存下案件 {code} 的轉傳確認。下一次產生交接卡時會列入。")

    def morning(self, *, owner: str | None = None, include_legacy: bool = False) -> dict:
        now = self.workflow.now()
        today = now.astimezone(TAIPEI).date()
        ledger, _ = self.workflow.store.read()
        locks = [lock for case in ledger.cases.values() if case.conversation is None and case.simulated == self.simulated
                 and owned_by(case, owner, include_legacy)
                 for lock in locked_estimates(case)]
        stock_events: dict[str, tuple[set[date], set[date]]] = {}
        for lock in locks:
            if lock.settlement is None or lock.settlement.observation.checked_at > now:
                continue
            event = lock.settlement.observation
            released, reconciled = stock_events.setdefault(lock.ticker, (set(), set()))
            released.add(event.reported_on)
            reconciled.add(event.checked_at.astimezone(TAIPEI).date())
        due = []
        releases = []
        followups = []
        for customer in morning_fixture().customers:
            due.extend(f"{customer.code} · {DUE_LABELS[event.kind]}" for event in customer.events if event.days_from_today == 0)
            for ticker in customer.holdings:
                released, reconciled = stock_events.get(ticker, (set(), set()))
                if today in released:
                    releases.append(f"{customer.code} · {ticker} 財報公布")
                if today in reconciled:
                    followups.append(f"{customer.code} · {ticker} 今日新對帳，待回訪")
        source = "模擬對帳帳本" if self.simulated else "Domain Alpha 對帳帳本"
        return advisor_task_card("客戶晨報 · 合成", [
            f"{today} 台北 · 五位合成客戶",
            "今日到期與配息\n" + ("\n".join(due) or "今日無到期或配息。"),
            f"持股財報公布 · {source}\n" + ("\n".join(releases) or "帳本尚無今日已核實的公布。"),
            f"回訪 · {source}\n" + ("\n".join(followups) or "今日無新對帳待回訪。"),
        ])

    def snapshot(self, handoff_id: str) -> HandoffSnapshot:
        ledger, _ = self.workflow.store.read()
        snapshot = ledger.handoffs.get(handoff_id)
        if snapshot is None:
            raise WorkflowError(404, "找不到這份交接。")
        return snapshot
