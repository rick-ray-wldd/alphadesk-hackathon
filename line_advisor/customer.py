from dataclasses import dataclass
from datetime import timedelta
from html import escape
from urllib.parse import quote

from fastapi.responses import HTMLResponse

from .combo_policy import flagged
from .full_lab import asks_about_valuation
from .links import VisitLinks, display_time
from .number_display import show_money
from .open_research import VettedResearch, review_draft
from .organism import REPORTS_URL
from .pages import document
from .research import DISCLAIMER
from .workflow import Case

LIFETIME = timedelta(days=7)
SHARE_URL = "https://line.me/R/share?text="


def reviewed_customer(case: Case) -> VettedResearch | None:
    research = case.vetted
    if case.simulated or case.published is None or case.published_at is None or research is None:
        return None
    review, verified = review_draft(research.draft.model_dump(), research.evidence, research.background)
    if review.status != "passed" or verified is None:
        return None
    verified = verified.model_copy(update={"review_route": research.review_route})
    if (verified.summary() != case.published or case.prepared != case.published
            or case.evidence_version != verified.version or case.sources != verified.sources()):
        return None
    visible = [case.published.topic, case.published.narrative, *verified.sources().values()]
    visible.extend(item.summary for item in verified.background.values())
    return verified if not any(flagged(line) or asks_about_valuation(line) for line in visible) else None


@dataclass(frozen=True)
class CustomerDraft:
    text: str
    share_uri: str


def customer_lead(research: VettedResearch) -> str:
    first = next(iter(research.evidence.items()), None)
    if first:
        ref, row = first
        return f"{row.label} 為 {row.fact.value} {row.fact.unit}〔{ref}〕。"
    topic = next(iter(research.background.values())).topic
    return f"這次整理的是 {topic}。"


def draft_for_customer(case: Case, links: VisitLinks) -> CustomerDraft | None:
    research = reviewed_customer(case)
    if research is None or case.published_at is None:
        return None
    expires = case.published_at + LIFETIME
    stamp = str(int(expires.timestamp()))
    if not links.allowed("customer", case.id, stamp, links.sign("customer", case.id, stamp)):
        return None
    url = links.issue("customer", case.id, expires_at=expires)
    end = f"研究摘要與出處\n{url}\n{DISCLAIMER}"
    base = "您好，整理了一下這次研究的重點，提供您參考。"
    lead = customer_lead(research)
    for draft in (f"{base}\n{lead}\n{end}", f"{base}\n{end}"):
        share = SHARE_URL + quote(draft, safe="")
        if len(share) <= 1000:
            return CustomerDraft(text=draft, share_uri=share)
    return None


def customer_page(research: VettedResearch) -> HTMLResponse:
    summary = research.summary()
    narrative = summary.narrative.removesuffix(f"\n{DISCLAIMER}")
    rows = []
    for ref, row in research.evidence.items():
        fact = row.fact
        snapshot = f" · 快照 {display_time(row.snapshot_at)}" if row.snapshot_at else ""
        shown = show_money(fact.value, fact.unit)
        rows.append(f'<li>{escape(row.label)} <strong>{escape(shown)}</strong>〔{escape(ref)}〕'
                    f'<br><a href="{escape(fact.url, quote=True)}">{escape(fact.source)}</a>{escape(snapshot)}</li>')
    facts = f"<h2>數字與出處</h2><ul>{''.join(rows)}</ul>" if rows else ""
    background = "".join(f'<p>{escape(item.summary)}<br><a href="{REPORTS_URL}">{escape(item.citation)}</a></p>'
                         for item in research.background.values())
    context = f"<h2>產業背景</h2>{background}" if background else ""
    response = document("客戶研究摘要", f"<section><h2>{escape(summary.topic)}</h2><p>{escape(narrative)}</p>"
                        f"{facts}{context}<p>{DISCLAIMER}</p></section>", synthetic=False)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response
