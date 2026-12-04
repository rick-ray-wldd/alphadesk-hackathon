from collections import OrderedDict
from collections.abc import Callable
import hmac
import re
from threading import Lock
from time import monotonic
from typing import Literal
from unicodedata import normalize
from urllib.parse import parse_qs, urlencode

from demo_core.models import WorkflowError

from .advisor_tasks import AdvisorTasks, PRIVATE_ONLY
from .cards import audit_card, confirmation_card, reconciliation_card, result_card
from .company_directory import company_directory
from .customer import draft_for_customer
from .feature_menu import feature_menu
from .forecast_ledger import COMMAND
from .full_lab import DENIED, PREFIX, FullLab
from .income_cards import IncomeScenarios
from .income_data import ConsensusQuote
from .links import VisitLinks
from .open_research import EvidenceRow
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
from .workflow import AdvisorWorkflow, Case

QUESTION = "台積電這季 EPS 會超預期嗎？客戶在問"
GroupMode = Literal["mention", "all"]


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
                 voice: VoiceResearch | None = None, tsmc_demo: TsmcDemo | None = None):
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
        is_ray = user_id == self._ray_user_id
        event_type = event.get("type")
        incoming = event.get("message") if event_type == "message" else None
        token = event.get("replyToken")
        if (self.tsmc_demo is not None and source_type == "user" and event.get("mode", "active") == "active"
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
        elif source_type != "user" or not is_ray:
            return True
        if event.get("mode", "active") != "active" or not isinstance(token, str) or not token:
            return True
        pending_push = None
        try:
            if isinstance(incoming, dict):
                if (conversation and self.group_mode == "mention"
                        and not any(target.get("isSelf") is True for target in mention_targets(incoming))):
                    return True
                requester = f"user/{user_id}" if isinstance(user_id, str) and user_id else f"event/{event_id}"
                requester_alias = self.identity_hash(f"requester/{conversation or 'direct'}/{requester}")[:16]
                message = self.research(incoming, event_id, conversation=conversation, requester_alias=requester_alias, is_ray=is_ray)
            elif event_type == "postback" and isinstance(event.get("postback"), dict):
                message, pending_push = self.postback(event["postback"].get("data"), event_id,
                                                      conversation=conversation, is_ray=is_ray)
            else:
                return True
        except WorkflowError as error:
            message = text(str(error))
        if isinstance(message, tuple):
            if self.reply(token, *message) and pending_push is not None:
                record_customer_draft(self.workflow, pending_push.id, message[1]["text"], accepted=True)
        else:
            self.reply(token, message)
        return self.send_pending_push(pending_push)

    def reply(self, token: str, message: dict, *additional: dict) -> bool:
        try:
            self.gateway.reply(token, message, *additional)
        except GatewayError:
            # A previously consumed reply token does not prevent an authorized push retry.
            return False
        return True

    def research(self, message: dict, event_id: str, *, conversation: str | None, requester_alias: str,
                 is_ray: bool) -> dict | tuple[dict, dict]:
        if self.voice and message.get("type") in ("audio", "file"):
            if conversation is not None or not is_ray:
                return flow_text("請由理專在官方帳號私訊傳送錄音。")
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
        if self.tsmc_demo and conversation is None and is_ray:
            if normalize("NFKC", query).strip() == "2330":
                return self.tsmc_demo.start(self.identity_hash(f"tsmc-demo/{event_id}")[:32], requester_alias)
            if news := re.fullmatch(r"2330\s+情報\s+(.+)", normalize("NFKC", query).strip(), re.DOTALL):
                if len(news[1]) > 200 or flagged(news[1]):
                    return demo_card("輸入 2330 情報", [flow_line("請用一則簡短、可核對的公司營運消息。")], [])
                return self.tsmc_demo.start(self.identity_hash(f"tsmc-demo/{event_id}")[:32], requester_alias, topic=news[1])
            if demo_input := re.fullmatch(r"2330\s+(回答|Q[123])\s+(.+)", normalize("NFKC", query).strip(), re.DOTALL):
                command = "demo_answer_write" if demo_input[1] == "回答" else f"demo_{demo_input[1].lower()}"
                try:
                    return self.tsmc_demo.text(self.identity_hash(f"tsmc-demo-event/{event_id}"), command, demo_input[2])
                except WorkflowError as error:
                    return demo_card("2330 示範輸入", [flow_line(str(error))], [])
        if self.research_flow and (entry := ENTRY.fullmatch(query.strip())):
            if conversation is not None or not is_ray:
                return flow_text("請由理專在官方帳號私訊開啟研究流程。")
            return self.research_flow.start(self.identity_hash(f"research-focus/{event_id}")[:32], entry[1] or "", requester_alias)
        if match := re.fullmatch(r"留存\s+([0-9a-f]{32})", query):
            if conversation is not None or not is_ray:
                return text("請由理專本人在官方帳號私訊開啟留存紀錄。")
            case, _ = self.workflow.get(match[1])
            return audit_card(case, self.links, ray_audit=not case.simulated)
        command, _, argument = " ".join(normalize("NFKC", query).split()).partition(" ")
        if self.income_scenarios and command in ("區間", "試算"):
            if conversation is not None or not is_ray:
                return flow_text("請由理專在官方帳號私訊試算。")
            if command == "試算":
                return flow_text("從研究確認卡點「試算損益表」，再逐個輸入「區間 低值 高值」。")
            try:
                return self.income_scenarios.advance(self.identity_hash(f"research-income/{event_id}"), manual=argument)
            except WorkflowError as error:
                return flow_text(str(error))
        if command in ("交接", "已發") or (command == "晨報" and not argument):
            if not is_ray or conversation is not None:
                return text(PRIVATE_ONLY)
            if command == "交接":
                return self.advisor_tasks.handoff(self.identity_hash(f"handoff/{event_id}")[:32], argument)
            if command == "已發":
                return self.advisor_tasks.mark_shared(argument)
            return self.advisor_tasks.morning()
        if command := COMMAND.fullmatch(query):
            if not is_ray:
                return text("只有理專本人能執行對帳。")
            operation, ticker, period = command.groups()
            if operation != "對帳" and self.simulation is not None:
                return self.simulation_action(operation, ticker.upper(), period, event_id, conversation, requester_alias)
            if operation == "模擬預測":
                return text("請在離線對帳預覽輸入固定的 AVGO 研究問題。")
            case, forecast = self.workflow.reconcile(ticker.upper(), period, "holder", conversation=conversation,
                                                     simulated=operation == "模擬公布")
            return reconciliation_card(case, forecast, self.links, activity=self.workflow.activity(case.id))
        if self.research_flow and conversation is None and is_ray:
            quick = re.fullmatch(r"快速(?:模式)?(?:\s+(.+))?", query.strip(), re.DOTALL)
            if quick:
                if not quick[1]:
                    return flow_text("快速模式直接產生研究摘要。請輸入「快速 公司代號」或「快速 研究問題」。")
                query = quick[1]
            else:
                return self.research_or_flow(query, event_id, requester_alias, mentions)
        return self.fast_research(query, event_id, conversation, requester_alias, mentions)

    def research_or_flow(self, query: str, event_id: str, requester_alias: str, mentions: list[dict]) -> dict:
        try:
            inquiry = self.research_flow.receive_question(self.identity_hash(f"research-question/{event_id}"), query.strip())
            if inquiry is not None:
                return inquiry if isinstance(inquiry, dict) else self.start_factors(inquiry, event_id)
            entry = default_entry(query.strip())
            if entry is not None:
                return self.research_flow.start(self.identity_hash(f"research-focus/{event_id}")[:32], entry, requester_alias)
        except WorkflowError as error:
            return flow_text(str(error))
        return self.fast_research(query, event_id, None, requester_alias, mentions)

    def start_factors(self, case: Case, event_id: str) -> dict:
        return self.income_scenarios.open_default(case, self.identity_hash(f"research-factor-draft/{event_id}"))

    def fast_research(self, query: str, event_id: str, conversation: str | None, requester_alias: str | None,
                      mentions: list[dict]) -> dict:
        if self.workflow.open_research is None and not supports_question(query):
            return text(f"目前示範一個合成研究題目。可輸入『{QUESTION}』。")
        # A remaining @ can be a LINE display name when mention offsets are missing or invalid.
        retained_question = None if mentions and "@" in query else query
        case = self.workflow.start(event_id, question=query, conversation=conversation, requester_alias=requester_alias,
                                   retained_question=retained_question)
        return self.research_reply(case, query)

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

    def research_reply(self, case: Case, question: str) -> dict:
        if case.published:
            return result_card(case, self.links, activity=self.workflow.activity(case.id))
        if case.confirmation and case.confirmation.status == "pending":
            return confirmation_card(case, self.links, forecast_enabled=self.workflow.forecasting is not None,
                                     ray_audit=case.conversation is None and not case.simulated)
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
        return audit_card(case, self.links, ray_audit=case.conversation is None and not case.simulated)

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
                 is_ray: bool) -> tuple[dict | tuple[dict, dict], Case | None]:
        if not isinstance(raw, str) or len(raw) > 300:
            return text("無法辨識這個操作。"), None
        try:
            fields = parse_qs(raw, max_num_fields=3)
        except ValueError:
            return text("無法辨識這個操作。"), None
        command = fields.get("op", [])
        if self.tsmc_demo and len(command) == 1 and command[0].startswith("menu_"):
            if conversation is not None or not is_ray:
                return demo_card("AlphaDesk 功能卡", [flow_line("請由理專在官方帳號一對一私訊操作。")], []), None
            return self.menu_action(command[0], event_id), None
        if self.tsmc_demo and len(command) == 1 and command[0].startswith("demo_"):
            if conversation is not None or not is_ray:
                return demo_card("2330 示範", [flow_line("請由理專在官方帳號一對一私訊操作。")], []), None
            op, key = command[0], fields.get("flow", [""])[0]
            value = fields.get("v", [""])[0]
            try:
                if op == "demo_voice":
                    return demo_card("🎙 語音", [flow_line(VOICE_PROMPT)], []), None
                if op == "demo_voice_pick" and self.voice and value in {"0", "1", "2"}:
                    job = self.voice.get(key)
                    index = int(value)
                    if index >= len(job.demo_topics):
                        raise WorkflowError(404, "找不到這個錄音候選題。")
                    focus_key = self.identity_hash(f"tsmc-demo-voice/{key}/{index}")[:32]
                    return self.tsmc_demo.start(focus_key, job.requester_alias, transcript_sha256=job.transcript_sha256,
                                                topic=job.demo_topics[index].question), None
                return self.tsmc_demo.press(key, op, value, self.identity_hash(f"tsmc-demo-action/{event_id}")), None
            except WorkflowError as error:
                return demo_card("2330 示範", [flow_line(str(error))], []), None
        if self.voice and command in (["voice_status"], ["voice_topic"]):
            if conversation is not None or not is_ray:
                return flow_text("請由理專在官方帳號私訊查看錄音摘要。"), None
            key = fields.get("flow", [""])[0]
            try:
                if command == ["voice_status"]:
                    job = self.voice.get(key)
                    return (self.voice_reply(key, job) if job.state in {"failed", "ready"} else self.voice.status(key)), None
                if self.voice.local_only or self.research_flow is None:
                    return flow_text("目前示範版僅支援 2330。"), None
                job = self.voice.get(key)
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
            if conversation is not None or not is_ray:
                return flow_text("請由理專在官方帳號私訊試算。"), None
            try:
                case_id = fields.get("flow", [""])[0]
                value = fields.get("v", [None])[0]
                if command in (["income_lock"], ["income_share"]):
                    case = self.income_scenarios.final_case(case_id, value or "", lock=command == ["income_lock"])
                    if command == ["income_lock"]:
                        return self.income_scenarios.locked_view(case, value), None
                    shared = self.research_flow.prepare_for_share(case)
                    return self.research_reply(shared, shared.question or ""), None
                result = self.income_scenarios.press(command[0], case_id, value, self.identity_hash(f"research-income/{event_id}"))
                if result is None:
                    new_key = self.identity_hash(f"research-revised/{case_id}/{event_id}")[:32]
                    result = self.research_flow.back_to_question(case_id, new_key)
                return result, None
            except WorkflowError as error:
                return flow_text(str(error)), None
        if self.research_flow and command in (["focus_pick"], ["focus_page"], ["focus_done"], ["focus_exit"],
                                               ["focus_back"], ["focus_topic_pick"], ["focus_manual"], ["focus_use_news"], ["focus_topic"]):
            if conversation is not None or not is_ray:
                return flow_text("請由理專在官方帳號私訊操作研究流程。"), None
            key = fields.get("flow", [""])[0]
            try:
                result = self.research_flow.press(command[0], key, fields.get("v", [""])[0])
                return (result if isinstance(result, dict) else self.start_factors(result, event_id)), None
            except WorkflowError as error:
                return flow_text(str(error)), None
        if command == ["handoff_group"] and len(fields.get("code", [])) == 1:
            if not is_ray or conversation is not None:
                return text(PRIVATE_ONLY), None
            return self.advisor_tasks.handoff(self.identity_hash(f"handoff/{event_id}")[:32], f"群組 {fields['code'][0]}"), None
        if command == ["pick_company"] and len(fields.get("case", [])) == len(fields.get("ticker", [])) == 1:
            case_id, ticker = fields["case"][0], fields["ticker"][0]
            case, _ = self.workflow.get(case_id)
            if case.conversation != conversation or ticker not in case.company_choices:
                return text("找不到這個公司選項。"), None
            with self.company_prompts_lock:
                context = self.company_prompts.get(case_id)
            question = context[1] if context and context[0] > monotonic() else ticker
            result = self.workflow.start(event_id, question=question, conversation=conversation,
                                         requester_alias=case.requester_alias, selected_ticker=ticker,
                                         retained_question=case.question)
            return self.research_reply(result, question), None
        if command == ["research"]:
            if self.workflow.open_research:
                if self.research_flow and conversation is None and is_ray:
                    voice_hint = " 也可傳送語音或音檔整理成研究問題。" if self.voice else ""
                    intro = flow_text(f"預設逐步研究：輸入公司名稱、代號或新情報。例如「NVDA」。快速模式：輸入「快速 研究問題」直接產稿。{voice_hint}")
                    return (voice_quick_reply(intro) if self.tsmc_demo else intro), None
                return text("請輸入上市公司的名稱、代號或想了解的產業主題。"), None
            return text(f"請輸入研究問題，例如『{QUESTION}』。"), None
        if command in (["pending"], ["audit"]):
            cases = [case for case in self.workflow.sweep() if case.conversation == conversation]
            if command == ["audit"]:
                if not cases:
                    return text("目前沒有研究收據。"), None
                case = cases[0]
                return audit_card(case, self.links, ray_audit=is_ray and conversation is None and not case.simulated), None
            pending = next((case for case in cases if case.confirmation and case.confirmation.status == "pending"), None)
            if pending:
                return confirmation_card(pending, self.links, forecast_enabled=self.workflow.forecasting is not None,
                                         ray_audit=is_ray and conversation is None and not pending.simulated), None
            return text("目前沒有待確認的研究。"), None
        if command in (["confirm"], ["simulate_confirm"]) and len(fields.get("case", [])) == len(fields.get("card", [])) == 1:
            simulated = command == ["simulate_confirm"]
            if simulated and self.simulation is None:
                return text("此聊天室無法操作模擬確認卡。"), None
            workflow = self.simulation.workflow if simulated else self.workflow
            case_id, card_id = fields["case"][0], fields["card"][0]
            if not is_ray:
                workflow.reject_confirmation(case_id, card_id, conversation=conversation, request_id=event_id)
                return text("只有理專本人能核准"), None
            share_customer = self.customer_sharing and not simulated
            approval_event = self.identity_hash(f"approval/{event_id}") if share_customer else None
            approver = None if simulated else self.identity_hash(f"approver/{self._ray_user_id}")[:16]
            outcome, case = workflow.confirm(case_id, card_id, "holder", conversation=conversation,
                                             push_enabled=self.gateway.push_enabled and not simulated,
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

    def menu_action(self, op: str, event_id: str) -> dict:
        if op == "menu_2330":
            alias = self.identity_hash(f"requester/direct/user/{self._ray_user_id}")[:16]
            return self.tsmc_demo.start(self.identity_hash(f"tsmc-demo-menu/{event_id}")[:32], alias)
        if op == "menu_news":
            return demo_card("📰 丟一條情報", [flow_line("點進 2330 示範可直接寫「2330 情報 客戶說有新訂單」。其它個股用「情報 公司及消息」。")], [])
        if op == "menu_handoff":
            return self.advisor_tasks.handoff(self.identity_hash(f"handoff/{event_id}")[:32], "")
        return demo_card("AlphaDesk 功能卡", [flow_line("示範版規劃中")], [])

    def send_pending_push(self, case: Case | None) -> bool:
        if case is None or case.delivery != "pending" or not case.published or not case.retry_key:
            return True
        if not self.gateway.push_enabled:
            return True
        try:
            activity = self.workflow.activity(case.id) if case.conversation is None else None
            self.gateway.push_to_ray(result_card(case, self.links, include_internal=False, activity=activity), case.retry_key)
        except GatewayError:
            return False
        self.workflow.accept_push(case.id, case.retry_key)
        return True
