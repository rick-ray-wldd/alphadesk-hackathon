from functools import lru_cache
import json
from pathlib import Path
from string import Template
from typing import Annotated, Literal
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, Field, field_validator

from .activity import ResearchActivity
from .combo_navigation import append_combo_actions
from .forecast_ledger import LockedForecast
from .links import VisitLinks, display_time
from .number_display import show_money_in_text
from .organism import REPORTS_URL
from .research import DISCLAIMER
from .segment_focus import ATTRIBUTION, NEWS_LABEL
from .workflow import Case

FLEX_DIR = Path(__file__).with_name("flex")


class StrictModel(BaseModel, extra="forbid"):
    pass


class UriAction(StrictModel):
    type: Literal["uri"]
    label: str = Field(min_length=1, max_length=20)
    uri: str = Field(max_length=1000)

    @field_validator("uri")
    @classmethod
    def check_uri(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
            raise ValueError("Expected an HTTP(S) visit link")
        return value


class PostbackAction(StrictModel):
    type: Literal["postback"]
    label: str = Field(min_length=1, max_length=20)
    data: str = Field(min_length=1, max_length=300)
    displayText: str | None = Field(default=None, max_length=300)


class Text(StrictModel):
    type: Literal["text"]
    text: str = Field(min_length=1, max_length=2000)
    size: Literal["xs", "sm", "xl"] | None = None
    weight: Literal["bold"] | None = None
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    wrap: bool | None = None
    align: Literal["center", "end"] | None = None
    decoration: Literal["underline"] | None = None
    action: UriAction | None = None
    flex: int | None = Field(default=None, ge=0, le=12)


class Button(StrictModel):
    type: Literal["button"]
    action: Annotated[UriAction | PostbackAction, Field(discriminator="type")]
    style: Literal["primary"] | None = None
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")


class Columns(StrictModel):
    type: Literal["box"]
    layout: Literal["horizontal"]
    spacing: Literal["sm", "md"] | None = None
    contents: list[Text] = Field(min_length=2)


Pixels = Annotated[str, Field(pattern=r"^\d+px$")]


class OutlinedAction(StrictModel):
    type: Literal["box"]
    layout: Literal["vertical"]
    paddingAll: Pixels
    cornerRadius: Pixels
    borderWidth: Pixels
    borderColor: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    action: Annotated[UriAction | PostbackAction, Field(discriminator="type")]
    contents: list[Text] = Field(min_length=1, max_length=1)


class Box(StrictModel):
    type: Literal["box"]
    layout: Literal["vertical"]
    spacing: Literal["sm", "md"] | None = None
    backgroundColor: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    paddingAll: Pixels | None = None
    paddingStart: Pixels | None = None
    paddingTop: Pixels | None = None
    paddingBottom: Pixels | None = None
    contents: list[Annotated[Text | Button | Annotated[Columns | OutlinedAction, Field(discriminator="layout")],
                             Field(discriminator="type")]] = Field(min_length=1)


class Bubble(StrictModel):
    type: Literal["bubble"]
    header: Box | None = None
    body: Box
    footer: Box | None = None


class FlexMessage(StrictModel):
    type: Literal["flex"]
    altText: str = Field(min_length=1, max_length=150)
    contents: Bubble


@lru_cache(maxsize=4)
def load_template(name: str) -> dict:
    return json.loads((FLEX_DIR / f"{name}.json").read_text(encoding="utf-8"))


def render(name: str, **values: str) -> dict:
    def substitute(value):
        if isinstance(value, str):
            return Template(value).substitute(values)
        if isinstance(value, list):
            return [substitute(item) for item in value]
        return {key: substitute(item) for key, item in value.items()} if isinstance(value, dict) else value

    message = FlexMessage.model_validate(substitute(load_template(name)))
    return message.model_dump(exclude_none=True)


def confirmation_card(case: Case, links: VisitLinks, *, forecast_enabled: bool = False,
                      simulation_postback: bool = False, ray_audit: bool = False) -> dict:
    card = case.confirmation
    if card is None:
        raise ValueError("A confirmation card must be issued first.")
    info = ["覆核已通過。確認後才會產生可給客戶的研究摘要。" if case.vetted else
            "覆核已通過。確認後才會產生可給客戶的合成資料摘要。"]
    if case.simulated:
        info[0] = "模擬 · 確認後會鎖定固定情境的 EPS 共識，不計入真實準確率。"
    if case.vetted:
        info.append(case.vetted.review_label)
        if notice := case.vetted.snapshot_notice():
            info.append(notice)
    if forecast_enabled and not case.simulated:
        info.append("核准時會鎖定摘要中可核對的未來 EPS 共識。")
    if case.segment_focus is not None:
        names = "、".join(case.segment_focus.names) or "無選定業務"
        if len(names) > 400:
            names = names[:400] + "…"
        info.append(f"重點業務：{names}\n{ATTRIBUTION}")
    if case.question_kind == "news":
        info.append(f"{NEWS_LABEL}（待驗證）\n{case.question}")
    info.append(DISCLAIMER)
    operation = "simulate_confirm" if simulation_postback else "confirm"
    message = render("confirmation", topic=case.topic, expires=display_time(card.expires_at), details="\n".join(info),
                     postback=urlencode({"op": operation, "case": case.id, "card": card.id}),
                     audit_url=links.issue("audit-retention" if ray_audit else "audit", case.id))
    if simulation_postback:
        message["altText"] = "研究摘要待確認 · 模擬"
    if ray_audit and case.segment_focus is not None:
        append_income_action(message, case)
    return message


def append_income_action(message: dict, case: Case) -> None:
    action = {"type": "postback", "label": "試算損益表", "data": urlencode({"op": "income_open", "flow": case.id})}
    message["contents"]["footer"]["contents"].append({"type": "button", "action": action})


def facts_text(case: Case) -> str:
    if case.published is None:
        raise ValueError("The customer report must be approved first.")
    lines = [f"{fact.label} {show_money_in_text(fact.value)}{fact.source_label}" for fact in case.published.facts]
    if case.vetted:
        lines.extend(f"{item.summary}\n{item.citation}" for item in case.vetted.background.values())
    return "\n".join(lines)


def result_card(case: Case, links: VisitLinks, *, share_uri: str | None = None, include_internal: bool = True,
                activity: ResearchActivity | None = None) -> dict:
    if case.published is None:
        raise ValueError("The customer report must be approved first.")
    heading = "研究結果 · 合成資料"
    narrative = case.published.narrative.removesuffix(f"\n{DISCLAIMER}")
    if case.vetted:
        heading = "研究結果"
        narrative = f"{case.vetted.review_label}\n{narrative}"
        if notice := case.vetted.snapshot_notice():
            narrative = f"{notice}\n{narrative}"
    if case.simulated:
        heading = "研究結果 · 模擬"
    forecast_details = case.forecast_notice
    if case.forecasts:
        locks = "\n".join(f"{item.ticker} {item.fact.period} EPS 共識 {item.value_text}〔{item.ref}〕"
                          for item in case.forecasts)
        first = case.forecasts[0]
        command = "模擬公布" if first.simulated else "對帳"
        label = "模擬 · 預測已鎖定" if first.simulated else "預測已鎖定"
        forecast_details = f"{label}\n{locks}\n財報公布後輸入「{command} {first.ticker} {first.fact.period}」。"
    message = render("result", heading=heading, topic=case.topic, summary=narrative, facts=facts_text(case),
                     report_url=links.issue("report", case.id))
    body = message["contents"]["body"]["contents"]
    if forecast_details:
        body.append({"type": "text", "text": forecast_details, "size": "sm", "wrap": True})
    body.append({"type": "text", "text": DISCLAIMER, "size": "sm", "color": "#4C6155", "wrap": True})
    if case.vetted and case.vetted.background:
        message["contents"]["footer"]["contents"].append({
            "type": "button", "action": {"type": "uri", "label": "有機體研究報告集", "uri": REPORTS_URL},
        })
    if share_uri:
        message["contents"]["footer"]["contents"].append({
            "type": "button", "action": {"type": "uri", "label": "分享給客戶", "uri": share_uri},
        })
    if include_internal:
        if case.segment_focus is not None:
            body.append({"type": "text", "text": ATTRIBUTION, "size": "sm", "wrap": True})
            if case.conversation is None:
                append_income_action(message, case)
        append_combo_actions(message, case, links)
        if activity is not None:
            title = "我的研究清單" if case.conversation is None else "團隊研究清單"
            history_uri = links.issue("research-history", case.id)
            body.extend(activity_link(line, title, history_uri) for line in (activity.recent_mentions() or (title,)))
    if activity is not None:
        body.append(scorecard_badge(activity, links))
    return FlexMessage.model_validate(message).model_dump(exclude_none=True)


def activity_link(line: str, label: str, url: str) -> dict:
    return {"type": "text", "text": line, "size": "sm", "color": "#164B3B", "wrap": True,
            "decoration": "underline", "action": {"type": "uri", "label": label, "uri": url}}


def advisor_task_card(title: str, lines: list[str], *, handoff_url: str | None = None) -> dict:
    body = [{"type": "text", "text": title, "size": "xl", "weight": "bold", "color": "#164B3B", "wrap": True}]
    body.extend({"type": "text", "text": show_money_in_text(line), "size": "sm", "wrap": True} for line in lines)
    body.append({"type": "text", "text": DISCLAIMER, "size": "sm", "color": "#4C6155", "wrap": True})
    bubble = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": body}}
    if handoff_url:
        button = {"type": "button", "action": {"type": "uri", "label": "開啟交接頁", "uri": handoff_url}}
        bubble["footer"] = {"type": "box", "layout": "vertical", "contents": [button]}
    return FlexMessage.model_validate({"type": "flex", "altText": title, "contents": bubble}).model_dump(exclude_none=True)


def scorecard_badge(activity: ResearchActivity, links: VisitLinks) -> dict:
    return {**activity_link(activity.scorecard().badge, "預估成績單", links.issue("scorecard", activity.anchor.id)),
            "align": "end"}


def reconciliation_card(case: Case, forecast: LockedForecast, links: VisitLinks, *, activity: ResearchActivity) -> dict:
    if forecast.settlement is None:
        raise ValueError("The forecast must be reconciled first.")
    actual = forecast.settlement.observation
    heading = "對帳結果 · 模擬" if forecast.simulated else "對帳結果"
    accuracy = f"{forecast.accuracy_text()}\n{forecast.backtest_text()}"
    if forecast.simulated:
        accuracy += "\n模擬情境，獨立保存，不計入真實準確率。"
    message = render("reconciliation", heading=heading, topic=f"{forecast.ticker} {forecast.fact.period} 季度 EPS",
                  comparison=(f"鎖定值 {forecast.value_text}\n實際值 {actual.actual:f} {forecast.fact.unit}（{actual.reported_on}）"
                              f"\n誤差（鎖定－實際）{forecast.error_text()}"),
                  accuracy=accuracy,
                  sources=f"預估來源：{forecast.fact.source}\n實際來源：{forecast.actual_source}",
                  disclaimer=DISCLAIMER, audit_url=links.issue("audit", case.id))
    message["contents"]["body"]["contents"].insert(-1, scorecard_badge(activity, links))
    return FlexMessage.model_validate(message).model_dump(exclude_none=True)


def audit_card(case: Case, links: VisitLinks, *, ray_audit: bool = False) -> dict:
    details = "研究摘要已核准。" if case.published else "研究案件待處理。"
    if case.segment_focus is not None:
        details += f"\n{ATTRIBUTION}\n{DISCLAIMER}"
    return render("audit", topic=case.topic, details=details, fingerprint=(case.fingerprint or "")[:16],
                  audit_url=links.issue("audit-retention" if ray_audit else "audit", case.id))
