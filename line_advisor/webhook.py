from collections import OrderedDict
from collections.abc import Callable
import hmac
import logging
import re
from threading import Lock
from time import monotonic
from typing import Literal
from unicodedata import normalize
from urllib.parse import parse_qs, urlencode, urlsplit

from demo_core.models import Receipt, WorkflowError

from .advisor_tasks import AdvisorTasks, PRIVATE_ONLY
from .cards import advisor_task_card, audit_card, confirmation_card, reconciliation_card, result_card
from .company_directory import company_directory
from .customer import draft_for_customer
from .feature_menu import feature_menu
from .flex_style import line_presentation
from .forecast_ledger import COMMAND
from .full_lab import DENIED, PREFIX, FullLab
from .income_cards import IncomeScenarios
from .income_data import ConsensusQuote
from .links import VisitLinks, display_time
from .open_research import EvidenceRow
from .pages import EVENT_LABELS
from .research import DISCLAIMER, supports_question
from .research_flow import ENTRY, ResearchFlow, default_entry, say as flow_text
from .retention_records import record_customer_draft
from .segment_focus import SegmentFocus
from .simulation import ReconciliationSimulation
from .transport import Gateway, GatewayError
from .tsmc_demo import TSMC_IN_SPEECH, VOICE_PROMPT, TsmcDemo, demo_card, transcript_card, voice_quick_reply
from .research_flow import action as flow_action, line as flow_line
from .voice_data import VoiceJob
from .voice_research import VoiceResearch, line_audio_id, voice_card
from .workflow import AdvisorWorkflow, Case, owned_by

QUESTION = "台積電這季 EPS 會超預期嗎？客戶在問"
GroupMode = Literal["mention", "all"]
LOGGER = logging.getLogger(__name__)
TEXT_COMMAND_PREFIXES = ("選單", "2330", "晨報", "交接", "留存", "返回", "研究流程", "快速", "區間", "試算",
                         "已發", "對帳", "模擬預測", "模擬公布", "情報", "全接:")


def text(message: str) -> dict:
    return {"type": "text", "text": message}


def mention_targets(message: dict) -> list[dict]:
    mention = message.get("mention")
    mentionees = mention.get("mentionees") if isinstance(mention, dict) else None
    return [target for target in mentionees if isinstance(target, dict)] if isinstance(mentionees, list) else []


def question_text(query: str, mentions: list[dict]) -> str:
    if not mentions:
        return query
    # LINE's offsets index UTF-16 code units, including emoji before a mention.
    raw = query.encode("utf-16-le")
    for target in mentions:
        index, length = target.get("index"), target.get("length")
        if type(index) is int and type(length) is int and 0 <= index < index + length <= len(raw) // 2:
            start, end = index * 2, (index + length) * 2
            if raw[start:start + 2] == b"@\0":
                raw = raw[:start] + b" \0" * length + raw[end:]
    return raw.decode("utf-16-le", errors="replace").strip()


class Webhook:
    def __init__(self, workflow: AdvisorWorkflow, gateway: Gateway, links: VisitLinks, ray_user_id: str, *,
                 signing_key: bytes, group_mode: GroupMode, simulation: ReconciliationSimulation | None = None,
                 full_lab: FullLab | None = None, customer_sharing: bool = False,
                 segment_lookup: Callable[[str], SegmentFocus] | None = None,
                 income_rows: Callable[[str], list[EvidenceRow]] | None = None,
                 income_consensus: Callable[[str, str, str], dict[str, ConsensusQuote]] | None = None,
                 voice: VoiceResearch | None = None, tsmc_demo: TsmcDemo | None = None, live: bool = False):
        self.workflow, self.gateway, self.links, self._ray_user_id = workflow, gateway, links, ray_user_id
        self.identity_key = hmac.digest(signing_key, b"line-advisor/chat-identity/v1", "sha256")
        self.group_mode = group_mode
        self.simulation = simulation
        self.full_lab = full_lab
        self.customer_sharing = customer_sharing
        self.advisor_tasks = AdvisorTasks(workflow, links)
        self.research_flow = ResearchFlow(workflow, segment_lookup) if segment_lookup is not None else None
        self.income_scenarios = (IncomeScenarios(workflow, links, income_rows or (lambda _: []), income_consensus or (lambda *_: {}))
                                 if self.research_flow is not None else None)
        self.voice = voice
        self.tsmc_demo = tsmc_demo
        self.live = live
        if live:
            self.workflow.private_owner_alias = self.identity_hash(f"requester/direct/user/{ray_user_id}")[:16]
            if self.simulation:
                self.simulation.workflow.private_owner_alias = self.workflow.private_owner_alias
        self.company_prompts: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self.company_prompts_lock = Lock()

    def identity_hash(self, identity: str) -> str:
        return hmac.digest(self.identity_key, identity.encode(), "sha256").hex()

    def handle(self, event: object) -> bool:
        if not isinstance(event, dict):
            return True
        source = event.get("source")
        event_id = event.get("webhookEventId")
        if not isinstance(source, dict) or not isinstance(event_id, str) or not 0 < len(event_id) <= 100:
            return True
        source_type = source.get("type")
        user_id = source.get("userId")
        has_actor = isinstance(user_id, str) and bool(user_id)
        is_ray = user_id == self._ray_user_id
        event_type = event.get("type")
        incoming = event.get("message") if event_type == "message" else None
        token = event.get("replyToken")
        if (self.tsmc_demo is not None and source_type == "user" and has_actor and event.get("mode", "active") == "active"
                and isinstance(token, str) and token and (event_type == "follow" or isinstance(incoming, dict)
                     and incoming.get("type") == "text" and str(incoming.get("text", "")).strip() == "選單")):
            self.reply(token, feature_menu())
            return True
        if (source_type in ("user", "group", "room") and isinstance(incoming, dict)
                and incoming.get("type") == "text" and isinstance(query := incoming.get("text"), str) and PREFIX in query):
            # Match a group command after a real mention too, without opening group access.
            command = query if source_type == "user" else question_text(query, mention_targets(incoming))
            if command.startswith(PREFIX):
                if self.full_lab is not None and event.get("mode", "active") == "active" and isinstance(token, str) and token:
                    answer = (self.full_lab.answer(command[len(PREFIX):].strip(), event_id)
                              if source_type == "user" and is_ray else DENIED)
                    self.reply(token, text(answer))
                return True
        conversation = None
        if source_type in ("group", "room"):
            chat_id = source.get(f"{source_type}Id")
            if not isinstance(chat_id, str) or not chat_id:
                return True
            conversation = self.identity_hash(f"chat/{source_type}/{chat_id}")
            if event_type in ("join", "leave"):
                self.workflow.record_membership(event_id, event_type, source_type, conversation)
                return True
        elif source_type != "user" or not has_actor or (not is_ray and not (self.live or self.tsmc_demo)):
            return True
        if event.get("mode", "active") != "active" or not isinstance(token, str) or not token:
            return True
        pending_push = None
        requester = f"user/{user_id}" if has_actor else f"event/{event_id}"
        requester_alias = self.identity_hash(f"requester/{conversation or 'direct'}/{requester}")[:16]
        limited_actor = None
        if self.live:
            limited_actor = self.identity_hash(f"requester/direct/{requester}")[:16] if has_actor else "unknown"
        try:
            if isinstance(incoming, dict):
                if (conversation and self.group_mode == "mention"
                        and not any(target.get("isSelf") is True for target in mention_targets(incoming))):
                    return True
                message = self.research(incoming, event_id, conversation=conversation, requester_alias=requester_alias,
                                        is_ray=is_ray, limited_actor=limited_actor)
            elif event_type == "postback" and isinstance(event.get("postback"), dict):
                message, pending_push = self.postback(event["postback"].get("data"), event_id,
                                                      conversation=conversation, is_ray=is_ray,
                                                      requester_alias=requester_alias, limited_actor=limited_actor)
            else:
                return True
        except WorkflowError as error:
            LOGGER.warning("LINE webhook workflow failed status=%d", error.status)
            message = text(str(error))
        line_only_audit = self.live and conversation is None and not is_ray
        if isinstance(message, tuple):
            if self.reply(token, *message, line_only_audit=line_only_audit) and pending_push is not None:
                record_customer_draft(self.workflow, pending_push.id, message[1]["text"], accepted=True)
        else:
            self.reply(token, message, line_only_audit=line_only_audit)
        return self.send_pending_push(pending_push)

    def reply(self, token: str, message: dict, *additional: dict, line_only_audit: bool = False) -> bool:
        try:
            outgoing = [line_presentation(item) for item in (message, *additional)]
            if line_only_audit:
                for item in outgoing:
                    self.replace_guest_audit_links(item)
            self.gateway.reply(token, outgoing[0], *outgoing[1:])
        except GatewayError as error:
            # A previously consumed reply token does not prevent an authorized push retry.
            LOGGER.warning("LINE webhook reply failed status=%s", error.status_code)
            return False
        return True

    def replace_guest_audit_links(self, message: dict) -> None:
        if message.get("type") != "flex":
            return
        bubble = message["contents"]
        for part in bubble.get("footer", {}).get("contents", []):
            link = part.get("action", {})
            url = link.get("uri", "")
            if not url.startswith(f"{self.links.origin}/"):
                continue
            match = re.fullmatch(r"/(?:audit|compliance)/([0-9a-f]{32})", urlsplit(url).path)
            if match:
                label = "查看留存摘要"
                part["action"] = {"type": "postback", "label": label,
                                  "data": urlencode({"op": "case_audit", "case": match[1]})}
                if part["type"] == "box":
                    part["contents"][0]["text"] = label

    def research(self, message: dict, event_id: str, *, conversation: str | None, requester_alias: str,
                 is_ray: bool, limited_actor: str | None) -> dict | tuple[dict, dict]:
        if self.voice and message.get("type") in ("audio", "file"):
            if conversation is not None or (not is_ray and self.tsmc_demo is None):
                return flow_text("請在官方帳號一對一私訊傳送錄音。")
            try:
                message_id = line_audio_id(message)
            except WorkflowError as error:
                return flow_text(str(error))
            key = self.identity_hash(f"voice-content/{message_id}")[:32]
            queued = self.voice.open(key, message_id, requester_alias)
            if self.tsmc_demo is None and not self.voice.local_only:
                return queued
            job = self.voice.await_local(key, 18)
            return self.voice_reply(key, job) if job.demo_transcript or job.state in {"failed", "ready"} else (
                demo_card("轉寫中", [flow_line("示範環境：本地端。稍後點「查看錄音摘要」。")],
                          [flow_action("查看錄音摘要", "voice_status", key)]))
        query = message.get("text")
        if message.get("type") != "text" or not isinstance(query, str):
            if self.workflow.open_research:
                return text("請用文字輸入公司或產業研究問題。")
            return text(f"目前示範一個合成研究題目。可輸入『{QUESTION}』。")
        mentions = mention_targets(message)
        query = question_text(query, mentions)
        private_advisor = conversation is None and (is_ray or self.live)
        private_owner = requester_alias if self.live and conversation is None else None
        normalized = normalize("NFKC", query).strip()
        command, _, argument = " ".join(normalized.split()).partition(" ")
        demo_event = self.identity_hash(f"tsmc-demo-event/{event_id}")
        if self.tsmc_demo and conversation is None:
            if normalized.startswith("選單"):
                return feature_menu()
            if normalized == "2330":
                return self.tsmc_demo.start(self.identity_hash(f"tsmc-demo/{event_id}")[:32], requester_alias)
            if news := re.fullmatch(r"2330\s+情報\s+(.+)", normalized, re.DOTALL):
                if len(news[1]) > 200 or flagged(news[1]):
                    return demo_card("輸入 2330 情報", [flow_line("請用一則簡短、可核對的公司營運消息。")], [])
                return self.tsmc_demo.start(self.identity_hash(f"tsmc-demo/{event_id}")[:32], requester_alias, topic=news[1])
            try:
                if demo_input := re.fullmatch(r"2330\s+(回答|Q[123])\s+(.+)", normalized, re.DOTALL):
                    command = "demo_answer_write" if demo_input[1] == "回答" else f"demo_{demo_input[1].lower()}"
                    return self.tsmc_demo.text(demo_event, command, demo_input[2], requester_alias)
                if normalized.startswith("返回"):
                    return self.tsmc_demo.text(demo_event, "demo_back", "", requester_alias)
            except WorkflowError as error:
                LOGGER.warning("LINE webhook demo text failed status=%d", error.status)
                return demo_card("2330 示範輸入", [flow_line(str(error))], [])
            if normalized.startswith("2330 "):
                return demo_card("2330 示範輸入", [flow_line("輸入 2330 開啟示範，並照卡片步驟操作。")], [])
        if self.research_flow and (entry := ENTRY.fullmatch(normalized)):
            if not private_advisor:
                return flow_text("請由理專在官方帳號私訊開啟研究流程。")
            return self.research_flow.start(self.identity_hash(f"research-focus/{event_id}")[:32], entry[1] or "", requester_alias)
        if match := re.fullmatch(r"留存\s+([0-9a-f]{32})", normalized):
            if not private_advisor:
                return text("請由理專本人在官方帳號私訊開啟留存紀錄。")
            case, receipts = self.workflow.get(match[1])
            if private_owner and (case.conversation is not None or not owned_by(case, private_owner, is_ray)):
                return text("找不到這件研究。")
            if self.workflow.guest_private_case(case):
                return self.retention_summary(case, receipts)
            return audit_card(case, self.links, ray_audit=not case.simulated or case.evidence_version == self.demo_edition(case.id))
        if command == "留存":
            return text("請輸入「留存」與案件代號。")
        if self.income_scenarios and command in ("區間", "試算"):
            if not private_advisor:
                return flow_text("請由理專在官方帳號私訊試算。")
            if command == "試算":
                return flow_text("從研究確認卡點「試算損益表」，再逐個輸入「區間 低值 高值」。")
            try:
                return self.income_scenarios.advance(self.identity_hash(f"research-income/{event_id}"), manual=argument,
                                                     requester_alias=requester_alias)
            except WorkflowError as error:
                return flow_text(str(error))
        if command in ("交接", "已發") or (command == "晨報" and not argument):
            if not private_advisor:
                return text(PRIVATE_ONLY)
            if command == "交接":
                return self.advisor_tasks.handoff(self.identity_hash(f"handoff/{requester_alias}/{event_id}")[:32], argument,
                                                  owner=private_owner, include_legacy=is_ray)
            if command == "已發":
                return self.advisor_tasks.mark_shared(argument, owner=private_owner, include_legacy=is_ray)
            return self.advisor_tasks.morning(owner=private_owner, include_legacy=is_ray)
        if command := COMMAND.fullmatch(normalized):
            if not (is_ray or private_advisor):
                return text("只有理專本人能執行對帳。")
            operation, ticker, period = command.groups()
            if operation != "對帳" and self.simulation is not None:
                return self.simulation_action(operation, ticker.upper(), period, event_id, conversation, requester_alias)
            if operation == "模擬預測":
                return text("請在離線對帳預覽輸入固定的 AVGO 研究問題。")
            case, forecast = self.workflow.reconcile(ticker.upper(), period, "holder", conversation=conversation,
                                                     simulated=operation == "模擬公布", owner=private_owner, include_legacy=is_ray)
            return reconciliation_card(case, forecast, self.links, activity=self.workflow.activity(case.id))
        if self.research_flow and private_advisor:
            quick = re.fullmatch(r"快速(?:模式)?(?:\s+(.+))?", normalized, re.DOTALL)
            if quick:
                if not quick[1]:
                    return flow_text("快速模式直接產生研究摘要。請輸入「快速 公司代號」或「快速 研究問題」。")
                return self.fast_research(quick[1], event_id, conversation, requester_alias, mentions,
                                          is_ray=is_ray, limited_actor=limited_actor)
            if normalized.startswith("情報"):
                return self.research_or_flow(query, event_id, requester_alias, mentions, is_ray=is_ray, limited_actor=limited_actor)
        if self.tsmc_demo and conversation is None:
            if normalized.startswith(TEXT_COMMAND_PREFIXES):
                return text("請確認指令格式，或輸入「選單」查看可用功能。")
            try:
                answer = self.tsmc_demo.answer_text(demo_event, query, requester_alias)
                if answer is not None:
                    return answer
            except WorkflowError as error:
                LOGGER.warning("LINE webhook demo text failed status=%d", error.status)
                return demo_card("2330 示範輸入", [flow_line(str(error))], [])
        if self.research_flow and private_advisor:
            return self.research_or_flow(query, event_id, requester_alias, mentions, is_ray=is_ray, limited_actor=limited_actor)
        return self.fast_research(query, event_id, conversation, requester_alias, mentions,
                                  is_ray=is_ray, limited_actor=limited_actor)

    def research_or_flow(self, query: str, event_id: str, requester_alias: str, mentions: list[dict],
                         *, is_ray: bool, limited_actor: str | None = None) -> dict:
        try:
            inquiry = self.research_flow.receive_question(self.identity_hash(f"research-question/{event_id}"), query.strip(), requester_alias)
            if inquiry is not None:
                return inquiry if isinstance(inquiry, dict) else self.start_factors(inquiry, event_id)
            entry = default_entry(query.strip())
            if entry is not None:
                return self.research_flow.start(self.identity_hash(f"research-focus/{event_id}")[:32], entry, requester_alias)
        except WorkflowError as error:
            return flow_text(str(error))
        return self.fast_research(query, event_id, None, requester_alias, mentions, is_ray=is_ray, limited_actor=limited_actor)

    def start_factors(self, case: Case, event_id: str) -> dict:
        return self.income_scenarios.open_default(case, self.identity_hash(f"research-factor-draft/{event_id}"))

    def fast_research(self, query: str, event_id: str, conversation: str | None, requester_alias: str | None,
                      mentions: list[dict], *, is_ray: bool, limited_actor: str | None = None) -> dict:
        if self.workflow.open_research is None and not supports_question(query):
            return text(f"目前示範一個合成研究題目。可輸入『{QUESTION}』。")
        # A remaining @ can be a LINE display name when mention offsets are missing or invalid.
        retained_question = None if mentions and "@" in query else query
        case = self.workflow.start(event_id, question=query, conversation=conversation, requester_alias=requester_alias,
                                   retained_question=retained_question, limited_actor=limited_actor)
        return self.research_reply(case, query, is_ray=is_ray)

    def voice_reply(self, key: str, job: VoiceJob) -> dict | tuple[dict, dict]:
        if not job.demo_transcript:
            if self.voice and self.voice.local_only and job.state == "ready":
                return demo_card("錄音逐字稿", [flow_line("請重新傳送錄音，以本機轉寫模式產生逐字稿。")], [])
            return voice_card(key, job)
        matches_demo = self.tsmc_demo is not None and bool(TSMC_IN_SPEECH.search(normalize("NFKC", job.demo_transcript)))
        transcript = transcript_card(key, job.demo_transcript, job.demo_topics, matched=matches_demo)
        if not matches_demo or job.demo_topics:
            return transcript
        brief_key = self.identity_hash(f"tsmc-demo-voice/{key}")[:32]
        brief = self.tsmc_demo.start(brief_key, job.requester_alias, transcript_sha256=job.transcript_sha256)
        return transcript, brief

    def research_reply(self, case: Case, question: str, *, is_ray: bool) -> dict:
        can_export = (is_ray or self.live) and case.conversation is None and not case.simulated
        if case.published:
            return result_card(case, self.links, activity=self.workflow.activity(case.id))
        if case.confirmation and case.confirmation.status == "pending":
            return confirmation_card(case, self.links, forecast_enabled=self.workflow.forecasting is not None,
                                     ray_audit=can_export)
        if case.research_message:
            message = (flow_text(case.research_message) if case.segment_focus is not None
                       else text(f"{case.research_message}\n{DISCLAIMER}"))
            if case.company_choices:
                with self.company_prompts_lock:
                    now = monotonic()
                    while self.company_prompts and next(iter(self.company_prompts.values()))[0] <= now:
                        self.company_prompts.popitem(last=False)
                    self.company_prompts[case.id] = (now + 300, question)
                    self.company_prompts.move_to_end(case.id)
                    if len(self.company_prompts) > 128:
                        self.company_prompts.popitem(last=False)
                directory = company_directory()
                message["quickReply"] = {"items": [
                    {"type": "action", "action": {"type": "postback", "label": directory.label(ticker)[:20],
                     "displayText": f"研究 {ticker}", "data": urlencode({"op": "pick_company", "case": case.id, "ticker": ticker})}}
                    for ticker in case.company_choices
                ]}
            return message
        return audit_card(case, self.links, ray_audit=can_export)

    def demo_edition(self, case_id: str) -> str | None:
        ledger, _ = self.workflow.store.read()
        demo = ledger.demo_2330.get(case_id)
        return demo.edition if demo else None

    @staticmethod
    def retention_summary(case: Case, receipts: list[Receipt]) -> dict:
        lines = [case.topic, f"案件代號 {case.id}", f"資料來源 {len(case.sources)} 筆 · 收據 {len(receipts)} 筆"]
        if case.approver_alias:
            lines.append(f"核准人代號 {case.approver_alias}")
        lines.extend(f"{display_time(row.at)} · {EVENT_LABELS.get(row.kind, row.kind)}" for row in receipts[-4:])
        if case.fingerprint:
            lines.append(f"最新收據指紋 {case.fingerprint}")
        return advisor_task_card("研究留存摘要", lines)

    def simulation_action(self, operation: str, ticker: str, period: str | None, event_id: str,
                          conversation: str | None, requester_alias: str) -> dict:
        simulation = self.simulation
        assert simulation is not None
        simulation.check_scope(ticker, period)
        workflow = simulation.workflow
        if operation == "模擬預測":
            case = workflow.start(event_id, question=simulation.question, conversation=conversation, requester_alias=requester_alias)
            if case.published:
                return result_card(case, self.links, activity=workflow.activity(case.id))
            if not case.confirmation or case.confirmation.status_at(workflow.now()) != "pending":
                return text(f"這張模擬卡已失效，請重新輸入「模擬預測 {ticker}」。")
            return confirmation_card(case, self.links, forecast_enabled=True, simulation_postback=True)
        case, forecast = workflow.simulate_release(event_id, ticker, simulation.period, simulation.vetted, "holder",
                                                  conversation=conversation, requester_alias=requester_alias)
        return reconciliation_card(case, forecast, self.links, activity=workflow.activity(case.id))

    def postback(self, raw: object, event_id: str, *, conversation: str | None,
                 is_ray: bool, requester_alias: str, limited_actor: str | None) -> tuple[dict | tuple[dict, dict], Case | None]:
        if not isinstance(raw, str) or len(raw) > 300:
            return text("無法辨識這個操作。"), None
        try:
            fields = parse_qs(raw, max_num_fields=3)
        except ValueError:
            return text("無法辨識這個操作。"), None
        command = fields.get("op", [])
        private_advisor = conversation is None and (is_ray or self.live)
        private_owner = requester_alias if self.live and conversation is None else None
        if command == ["case_audit"] and len(fields.get("case", [])) == 1:
            if not private_advisor:
                return text(PRIVATE_ONLY), None
            case, receipts = self.workflow.get(fields["case"][0])
            if case.conversation is not None or not owned_by(case, private_owner, is_ray):
                return text("找不到這件研究。"), None
            return self.retention_summary(case, receipts), None
        if self.tsmc_demo and len(command) == 1 and command[0].startswith("menu_"):
            if conversation is not None:
                return demo_card("AlphaDesk 功能卡", [flow_line("請由理專在官方帳號一對一私訊操作。")], []), None
            return self.menu_action(command[0], event_id, requester_alias, is_ray=is_ray, owner=private_owner), None
        if self.tsmc_demo and len(command) == 1 and command[0].startswith("demo_"):
            if conversation is not None:
                return demo_card("2330 示範", [flow_line("請由理專在官方帳號一對一私訊操作。")], []), None
            op, key = command[0], fields.get("flow", [""])[0]
            value = fields.get("v", [""])[0]
            try:
                if op == "demo_voice":
                    return demo_card("語音", [flow_line(VOICE_PROMPT)], []), None
                if op == "demo_voice_pick" and self.voice and value in {"0", "1", "2"}:
                    job = self.voice.owned(key, requester_alias)
                    index = int(value)
                    if index >= len(job.demo_topics):
                        raise WorkflowError(404, "找不到這個錄音候選題。")
                    focus_key = self.identity_hash(f"tsmc-demo-voice/{key}/{index}")[:32]
                    return self.tsmc_demo.start(focus_key, job.requester_alias, transcript_sha256=job.transcript_sha256,
                                                topic=job.demo_topics[index].question), None
                return self.tsmc_demo.press(key, op, value, self.identity_hash(f"tsmc-demo-action/{event_id}"), requester_alias), None
            except WorkflowError as error:
                LOGGER.warning("LINE webhook demo postback failed status=%d", error.status)
                return demo_card("2330 示範", [flow_line(str(error))], []), None
        if self.voice and command in (["voice_status"], ["voice_topic"]):
            if conversation is not None or (not is_ray and self.tsmc_demo is None):
                return flow_text("請在官方帳號一對一私訊查看錄音摘要。"), None
            key = fields.get("flow", [""])[0]
            try:
                if command == ["voice_status"]:
                    job = self.voice.owned(key, requester_alias)
                    return (self.voice_reply(key, job) if job.state in {"failed", "ready"} else self.voice.status(key)), None
                if not is_ray or self.voice.local_only or self.research_flow is None:
                    return flow_text("目前示範版僅支援 2330。"), None
                job = self.voice.owned(key, requester_alias)
                ticker = fields.get("v", [""])[0]
                if (job.summary is None or job.summary.question is None or job.transcript_sha256 is None
                        or ticker not in {company.ticker for company in job.summary.companies}):
                    return flow_text("這筆錄音沒有可帶入的公司與預期差。"), None
                flow_key = self.identity_hash(f"voice-topic/{key}/{ticker}")[:32]
                return self.research_flow.start(flow_key, ticker, job.requester_alias, audio_question=job.summary.question,
                                                audio_transcript_sha256=job.transcript_sha256), None
            except WorkflowError as error:
                return flow_text(str(error)), None
        if self.income_scenarios and command in (["income_open"], ["income_pick"], ["income_accept"], ["income_edit"],
                                                   ["income_prev"], ["income_verify"], ["income_lock"], ["income_share"]):
            if not private_advisor:
                return flow_text("請由理專在官方帳號私訊試算。"), None
            try:
                case_id = fields.get("flow", [""])[0]
                if private_owner:
                    case, _ = self.workflow.get(case_id)
                    if case.conversation is not None or not owned_by(case, private_owner, is_ray):
                        return flow_text("找不到這件研究。"), None
                value = fields.get("v", [None])[0]
                if command in (["income_lock"], ["income_share"]):
                    case = self.income_scenarios.final_case(case_id, value or "", lock=command == ["income_lock"])
                    if command == ["income_lock"]:
                        return self.income_scenarios.locked_view(case, value), None
                    shared = self.research_flow.prepare_for_share(case, limited_actor=limited_actor)
                    return self.research_reply(shared, shared.question or "", is_ray=is_ray), None
                result = self.income_scenarios.press(command[0], case_id, value, self.identity_hash(f"research-income/{event_id}"))
                if result is None:
                    new_key = self.identity_hash(f"research-revised/{case_id}/{event_id}")[:32]
                    result = self.research_flow.back_to_question(case_id, new_key)
                return result, None
            except WorkflowError as error:
                return flow_text(str(error)), None
        if self.research_flow and command in (["focus_pick"], ["focus_page"], ["focus_done"], ["focus_exit"],
                                               ["focus_back"], ["focus_topic_pick"], ["focus_manual"], ["focus_use_news"], ["focus_topic"]):
            if not private_advisor:
                return flow_text("請由理專在官方帳號私訊操作研究流程。"), None
            key = fields.get("flow", [""])[0]
            try:
                if private_owner:
                    case, _ = self.workflow.get(key)
                    if case.conversation is not None or not owned_by(case, private_owner, is_ray):
                        return flow_text("找不到這件研究。"), None
                result = self.research_flow.press(command[0], key, fields.get("v", [""])[0])
                return (result if isinstance(result, dict) else self.start_factors(result, event_id)), None
            except WorkflowError as error:
                return flow_text(str(error)), None
        if command == ["handoff_group"] and len(fields.get("code", [])) == 1:
            if not private_advisor:
                return text(PRIVATE_ONLY), None
            return self.advisor_tasks.handoff(self.identity_hash(f"handoff/{requester_alias}/{event_id}")[:32],
                                              f"群組 {fields['code'][0]}", owner=private_owner, include_legacy=is_ray), None
        if command == ["pick_company"] and len(fields.get("case", [])) == len(fields.get("ticker", [])) == 1:
            case_id, ticker = fields["case"][0], fields["ticker"][0]
            case, _ = self.workflow.get(case_id)
            if (case.conversation != conversation or ticker not in case.company_choices
                    or not owned_by(case, private_owner, is_ray)):
                return text("找不到這個公司選項。"), None
            with self.company_prompts_lock:
                context = self.company_prompts.get(case_id)
            question = context[1] if context and context[0] > monotonic() else ticker
            result = self.workflow.start(event_id, question=question, conversation=conversation,
                                         requester_alias=case.requester_alias, selected_ticker=ticker,
                                         retained_question=case.question, limited_actor=limited_actor)
            return self.research_reply(result, question, is_ray=is_ray), None
        if command == ["research"]:
            if self.workflow.open_research:
                if self.research_flow and private_advisor:
                    voice_hint = " 也可傳送語音或音檔整理成研究問題。" if self.voice else ""
                    intro = flow_text(f"預設逐步研究：輸入公司名稱、代號或新情報。例如「NVDA」。快速模式：輸入「快速 研究問題」直接產稿。{voice_hint}")
                    return (voice_quick_reply(intro) if self.tsmc_demo else intro), None
                return text("請輸入上市公司的名稱、代號或想了解的產業主題。"), None
            return text(f"請輸入研究問題，例如『{QUESTION}』。"), None
        if command in (["pending"], ["audit"]):
            cases = [case for case in self.workflow.sweep() if case.conversation == conversation]
            if private_owner:
                cases = [case for case in cases if owned_by(case, private_owner, is_ray)]
            if command == ["audit"]:
                if not cases:
                    return text("目前沒有研究收據。"), None
                case = cases[0]
                if self.workflow.guest_private_case(case):
                    return self.retention_summary(*self.workflow.get(case.id)), None
                can_export = private_advisor and (not case.simulated or case.evidence_version == self.demo_edition(case.id))
                return audit_card(case, self.links, ray_audit=can_export), None
            pending = next((case for case in cases if case.confirmation and case.confirmation.status == "pending"), None)
            if pending:
                return confirmation_card(pending, self.links, forecast_enabled=self.workflow.forecasting is not None,
                                         ray_audit=private_advisor and not pending.simulated), None
            return text("目前沒有待確認的研究。"), None
        if command in (["confirm"], ["simulate_confirm"]) and len(fields.get("case", [])) == len(fields.get("card", [])) == 1:
            simulated = command == ["simulate_confirm"]
            if simulated and self.simulation is None:
                return text("此聊天室無法操作模擬確認卡。"), None
            workflow = self.simulation.workflow if simulated else self.workflow
            case_id, card_id = fields["case"][0], fields["card"][0]
            if not (is_ray or private_advisor):
                if conversation is not None:
                    workflow.reject_confirmation(case_id, card_id, conversation=conversation, request_id=event_id)
                return text("只有理專本人能核准"), None
            if private_owner:
                case, _ = workflow.get(case_id)
                if not owned_by(case, private_owner, is_ray):
                    return text("找不到這張確認卡。"), None
            share_customer = self.customer_sharing and not simulated
            approval_event = self.identity_hash(f"approval/{event_id}") if share_customer else None
            approver = None if simulated else (self.identity_hash(f"approver/{self._ray_user_id}")[:16] if is_ray else requester_alias)
            outcome, case = workflow.confirm(case_id, card_id, "holder", conversation=conversation,
                                             push_enabled=self.gateway.push_enabled and not simulated and not self.live,
                                             approval_event_hash=approval_event, approver_alias=approver)
            if outcome == "expired":
                return text("確認卡已逾時，摘要仍未發布。請重新發起研究。"), None
            draft = draft_for_customer(case, self.links) if share_customer else None
            card = result_card(case, self.links, share_uri=draft.share_uri if draft else None, activity=workflow.activity(case.id))
            if draft:
                record_customer_draft(workflow, case.id, draft.text)
            # Redelivery of the same event can retry with the same single-use reply token.
            messages = (card, text(draft.text)) if draft and approval_event == case.approval_event_hash else card
            return messages, None if simulated else case
        return text("無法辨識這個操作。"), None

    def menu_action(self, op: str, event_id: str, requester_alias: str, *, is_ray: bool, owner: str | None) -> dict:
        if op == "menu_2330":
            return self.tsmc_demo.start(self.identity_hash(f"tsmc-demo-menu/{event_id}")[:32], requester_alias)
        if op == "menu_news":
            return demo_card("丟一條情報", [flow_line("點進 2330 示範可直接寫「2330 情報 客戶說有新訂單」。其它個股用「情報 公司及消息」。")], [])
        if op == "menu_handoff":
            if not (is_ray or self.live):
                return text(PRIVATE_ONLY)
            return self.advisor_tasks.handoff(self.identity_hash(f"handoff/{requester_alias}/{event_id}")[:32], "",
                                              owner=owner, include_legacy=is_ray)
        return demo_card("AlphaDesk 功能卡", [flow_line("示範版規劃中")], [])

    def send_pending_push(self, case: Case | None) -> bool:
        if case is None or case.delivery != "pending" or not case.published or not case.retry_key:
            return True
        if self.live or not self.gateway.push_enabled:
            return True
        try:
            activity = self.workflow.activity(case.id) if case.conversation is None else None
            message = result_card(case, self.links, include_internal=False, activity=activity)
            self.gateway.push_to_ray(line_presentation(message), case.retry_key)
        except GatewayError:
            return False
        self.workflow.accept_push(case.id, case.retry_key)
        return True
