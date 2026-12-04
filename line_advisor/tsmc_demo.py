from datetime import timedelta
from hashlib import sha256
import re
from unicodedata import normalize
from urllib.parse import quote

from demo_core.models import WorkflowError

from .combo_policy import flagged
from .feature_menu import DEMO_FOOTER
from .links import VisitLinks
from .research_flow import action, card, line
from .tsmc_demo_data import FIXTURE, DemoContent, DemoSession, VoiceTopic
from .workflow import AdvisorWorkflow, Case

VOICE_PROMPT = "請直接傳語音，我會在本機轉成文字。"
DEMO = "示範資料"
RED = "#9B2525"
VOICE_ENTRY = "op=demo_voice"
ANSWER_SLOTS = ("1", "2", "3", "4")
TSMC_IN_SPEECH = re.compile(r"[台臺][積积][電电]|(?<![A-Za-z])TSMC(?![A-Za-z])|(?<!\d)2330(?!\d)|[輝辉][達达]|大[單单]", re.I)


def voice_quick_reply(message: dict) -> dict:
    message["quickReply"] = {"items": [{"type": "action", "action": {"type": "postback", "label": "語音", "data": VOICE_ENTRY}}]}
    return message


def uri(label: str, url: str) -> dict:
    return {"type": "button", "action": {"type": "uri", "label": label, "uri": url}}


def demo_card(title: str, lines: list[dict], buttons: list[dict]) -> dict:
    message = card(title, [line(DEMO), *lines], buttons)
    message["contents"]["body"]["contents"].append({**line(DEMO_FOOTER), "size": "xs"})
    return message


def load_demo() -> tuple[DemoContent, str]:
    raw = FIXTURE.read_bytes()
    return DemoContent.model_validate_json(raw), sha256(raw).hexdigest()


def voice_topics(transcript: str) -> tuple[VoiceTopic, ...] | None:
    transcript = normalize("NFKC", transcript)
    if not TSMC_IN_SPEECH.search(transcript):
        return None
    if len(transcript) < 70:
        return ()
    content, _ = load_demo()
    statements = re.split(r"[。！？；!?\n]+", transcript)
    topics = []
    for theme in content.audio_topics:
        counts = [(sum(keyword.casefold() in item.casefold() for keyword in theme.keywords), item.strip()) for item in statements]
        match, excerpt = max(counts, default=(0, ""), key=lambda pair: pair[0])
        if match:
            topics.append(VoiceTopic(label=theme.label, excerpt=excerpt[:220], question=theme.question))
    return tuple(topics)


def transcript_card(key: str, transcript: str, topics: tuple[VoiceTopic, ...], *, matched: bool) -> dict:
    snippet = transcript if len(transcript) <= 1400 else transcript[:1400] + "…（逐字稿過長，請分段傳送查看完整內容。）"
    body = [line(f"我聽到的是：\n{snippet}"), line("示範環境：本地端。逐字稿只在本地端處理，未送外部模型。"),
            line("錄音所述情報待核對。" if matched else "目前示範版僅支援 2330。")]
    buttons = []
    if topics:
        for index, topic in enumerate(topics, 1):
            body.append(line(f"{index}. {topic.question}\n逐字稿摘錄「{topic.excerpt}」"))
            buttons.append(action(f"選第 {index} 題 · {topic.label}"[:20], "demo_voice_pick", key, index - 1))
    return demo_card("錄音逐字稿與候選題" if topics else "我聽到的是（逐字稿）", body, buttons)


def result_title(content: DemoContent) -> str:
    if order := content.order_scenario:
        return f"研究情境：情報若屬實，{content.period} 年美元營收影響區間為 0～{order.annual_usd_100m:f} 億美元"
    analysis = content.analysis
    return f"研究情境：情報若屬實，{content.period} 年美元營收成長區間為 {analysis.growth_low:+f}%～{analysis.growth_high:+f}%"


def brief_card(key: str, session: DemoSession, links: VisitLinks) -> dict:
    body = [line(session.content.preface), line("你要決定的三件事", heading=True)]
    for index, item in enumerate(session.content.decisions, 1):
        details = f"{item.label}\n{item.context}\n建議題／設定：{item.recommendation}\n建議答案：{item.answer}"
        if item.alternative:
            details += f"\n備選題：{item.alternative}"
        if note := session.decision_notes.get(str(index)):
            details += f"\n理專選定：{note}"
        body.append(line(details))
    message = demo_card("台積電 2330 ｜研究報告卡", body, [
        action("三題都是", "demo_yes", key),
        *(action(f"Q{index} 我有自己的選項", "demo_edit_q", key, index) for index in range(1, 4)),
        uri("開啟研究報告", links.issue("tsmc-brief", key)), action("查看六階段", "demo_stages", key),
    ])
    return voice_quick_reply(message)


def factors_card(key: str, session: DemoSession) -> dict:
    analysis = session.content.analysis
    body = [line(f"{factor.name}\n{factor.range}\n出處 {factor.source}\n排除理由 {factor.excluded}")
            for factor in analysis.factors]
    body.append(line(f"最弱的一步\n{analysis.weakest}"))
    return demo_card("2330 四個因子區間", body, [action("填理專的回答", "demo_answers", key), action("返回上一步", "demo_back", key)])


def answers_card(key: str, session: DemoSession) -> dict:
    fields = session.content.analysis.answer_fields
    body = [line(f"{i}. {item}\n{session.advisor_answers.get(str(i), '待理專填寫')}") for i, item in enumerate(fields, 1)]
    complete = all(slot in session.advisor_answers for slot in ANSWER_SLOTS)
    body.append(line("四欄已填完，可以確認或點欄位修改。" if complete else
                     "可直接輸入下一個空欄，也可點選欄位指定填寫。套用建議答案會補齊空欄。"))
    buttons = [action("套用建議答案（示範）", "demo_apply_answers", key)]
    buttons.extend(action(f"填第 {i} 欄", "demo_answer_prompt", key, i) for i in ANSWER_SLOTS)
    if complete:
        buttons.append({**action("確認", "demo_verify", key), "style": "primary"})
    buttons.append(action("返回上一步", "demo_back", key))
    return demo_card("我的回答（理專填）", body, buttons)


def order_judgment_card(key: str, session: DemoSession) -> dict:
    scenario = session.content.order_scenario
    assert scenario is not None
    lines = [line(scenario.assumption), *(line(text) for text in scenario.capacity), line(scenario.source)]
    if session.order_judgment:
        lines.append(line(f"目前選擇：{scenario.options[session.order_judgment].label}"))
    choices = [action(option.label, "demo_order_judgment", key, choice) for choice, option in scenario.options.items()]
    return demo_card(scenario.title, lines, [*choices, action("返回上一步", "demo_back", key)])


def statement_card(key: str, session: DemoSession, links: VisitLinks) -> dict:
    content = session.content
    analysis = content.analysis
    if order := content.order_scenario:
        changed = line(f"{order.affected_line}\n情報量化 +{order.annual_usd_100m:f} 億美元（約 {content.order_share:+.1f}%）")
        body = [line(f"{content.period} 年美元營收主線 {analysis.usd_100m:,f} 億美元（這是假設）。"),
                {**changed, "color": RED, "weight": "bold"},
                line("紅字是訂單全數屬於新增時的試算上緣。訂單沒有來源。"), line(order.source)]
        if session.order_judgment:
            choice = order.options[session.order_judgment]
            body.append(line(f"理專判斷：{choice.label}。{choice.explanation}"))
    else:
        changed = line(f"{content.period} 年美元營收\n情報量化：{analysis.growth_low:+f}%～{analysis.growth_high:+f}%")
        body = [{**changed, "color": RED, "weight": "bold"}]
    body += [line(f"取用成長率 {analysis.growth_selected:+f}%，相當於 {analysis.usd_100m:,f} 億美元，約新台幣 {analysis.twd_trillion:f} 兆（這是假設）。"),
        line(f"CoWoS 需求／供給 {analysis.cowos_low:f}～{analysis.cowos_high:f} 倍。"),
        line(f"共識 {analysis.consensus:+f}%，差距主要在非 AI HPC。"),
        line(analysis.cross_check), line(f"最弱的一步：{analysis.weakest}"), line(f"還查不到的數字：{analysis.missing}"),
        line("出處：隊友的台積電核心問題拆解。")]
    buttons = [uri("開啟研究報告", links.issue("tsmc-brief", key)), action("分享給客戶", "demo_share", key),
               action("返回上一步", "demo_back", key), uri("查閱稽核", links.issue("audit", key))]
    return demo_card(result_title(content), body, buttons)


class TsmcDemo:
    def __init__(self, workflow: AdvisorWorkflow, links: VisitLinks):
        self.workflow, self.links = workflow, links

    def start(self, key: str, requester_alias: str, *, transcript_sha256: str | None = None, topic: str | None = None) -> dict:
        with self.workflow.store.change() as change:
            ledger = change.ledger
            session = ledger.demo_2330.get(key)
            if session is None:
                content, edition = load_demo()
                session = DemoSession(content=content, edition=edition, created_at=self.workflow.now(), transcript_sha256=transcript_sha256)
                if topic:
                    session.decision_notes["1"] = topic
                ledger.demo_2330[key] = session
                case = Case(id=key, created_at=session.created_at, topic=f"{content.company} {content.ticker} · {DEMO}",
                            evidence_version=edition, requester_alias=requester_alias, question=topic or content.ticker, simulated=True,
                            sources={ref: f"{source.name}（{source.date}）" for ref, source in content.sources.items()})
                ledger.cases[key] = case
                detail = f"理專開啟 2330 示範資料 {content.version}。發問者代號 {requester_alias}。"
                if transcript_sha256:
                    detail += f" 本機逐字稿 SHA-256 {transcript_sha256}。"
                self.workflow.record(change, case, "demo_2330_opened", "A", detail)
            else:
                if ledger.cases[key].requester_alias != requester_alias:
                    raise WorkflowError(404, "找不到這筆 2330 示範。")
                return self.current(key, session)
            ledger.active_demo_2330_by_requester[requester_alias] = key
        return brief_card(key, session, self.links)

    def get(self, key: str) -> DemoSession:
        ledger, _ = self.workflow.store.read()
        if key not in ledger.demo_2330:
            raise WorkflowError(404, "找不到這筆 2330 示範。")
        return ledger.demo_2330[key]

    def current(self, key: str, session: DemoSession) -> dict:
        if session.phase == "result":
            return statement_card(key, session, self.links)
        if session.phase == "judgment":
            return order_judgment_card(key, session)
        if session.phase == "answers":
            return answers_card(key, session)
        if session.phase == "factors":
            return factors_card(key, session)
        return brief_card(key, session, self.links)

    @staticmethod
    def active_key(ledger, requester_alias: str) -> str | None:
        key = ledger.active_demo_2330_by_requester.get(requester_alias)
        if key is None and (legacy := ledger.active_demo_2330):
            previous = ledger.cases.get(legacy)
            if previous is not None and previous.requester_alias == requester_alias:
                key = legacy
        return key

    def text(self, event: str, operation: str, value: str, requester_alias: str) -> dict:
        reply = self.press(None, operation, value, event, requester_alias)
        return reply or demo_card("2330 示範", [line("請先輸入 2330 開啟示範路徑。")], [])

    def answer_text(self, event: str, value: str, requester_alias: str) -> dict | None:
        return self.press(None, "demo_answer_text", value, event, requester_alias)

    def save_answer(self, change, case, session: DemoSession, slot: str, value: str) -> None:
        session.advisor_answers[slot] = value
        session.requested_answer = None
        self.workflow.record(change, case, "demo_2330_advisor_answer", "A", f"理專儲存第 {slot} 欄回答。")

    def press(self, key: str | None, operation: str, value: str, event: str, requester_alias: str) -> dict | None:
        with self.workflow.store.change() as change:
            ledger = change.ledger
            from_text = key is None
            if from_text:
                original = ledger.demo_2330_text_cases.get(event)
                if original is None:
                    original = next((candidate for candidate, demo in ledger.demo_2330.items()
                                     if event in demo.events and ledger.cases[candidate].requester_alias == requester_alias), None)
                if original is not None:
                    case = ledger.cases.get(original)
                    session = ledger.demo_2330.get(original)
                    if case is None or session is None or case.requester_alias != requester_alias:
                        raise WorkflowError(404, "找不到這筆 2330 示範。")
                    ledger.demo_2330_text_cases[event] = original
                    return self.current(original, session)
                if (key := self.active_key(ledger, requester_alias)) is None:
                    return None
            session = ledger.demo_2330.get(key)
            case = ledger.cases.get(key)
            if session is None or case is None or case.requester_alias != requester_alias:
                raise WorkflowError(404, "找不到這筆 2330 示範。")
            if from_text:
                if operation == "demo_answer_text" and session.phase != "answers":
                    return None
                ledger.demo_2330_text_cases[event] = key
            ledger.active_demo_2330_by_requester[requester_alias] = key
            if operation in {"demo_stages", "demo_stage"}:
                return self.stages(key, session, value)
            if operation == "demo_edit_q" and value in {"1", "2", "3"}:
                decision = session.content.decisions[int(value) - 1]
                return demo_card(decision.label, [line(decision.recommendation), line(f"輸入「2330 Q{value} 你的版本」修改。")],
                                 [action("返回三題總覽", "demo_brief", key)])
            if operation == "demo_brief":
                return brief_card(key, session, self.links)
            if operation == "demo_share" and session.phase == "result":
                return self.share_prompt(key, session)
            if operation == "demo_share_confirm":
                if session.customer_approved_at is None and session.phase == "result" and value == session.edition:
                    session.customer_approved_at = self.workflow.now()
                    case.approver_alias = requester_alias
                    self.workflow.record(change, case, "demo_2330_share_approved", "A", f"理專確認 2330 客戶示範簡版。指紋 {value}。")
                if session.customer_approved_at is not None:
                    return self.customer_card(key, session)
                raise WorkflowError(409, "請重新確認正在分享的示範區間。")
            if event in session.events:
                return self.current(key, session)
            if operation in {"demo_q1", "demo_q2", "demo_q3"} and 2 <= len(value) <= 200:
                if flagged(value):
                    raise WorkflowError(422, "請填寫可驗證的公司營運資訊或研究問題。")
                session.decision_notes[operation[-1]] = value
                self.workflow.record(change, case, "demo_2330_decisions", "A", f"理專修改 Q{operation[-1]}，保留 2330 固定模型基準。")
                session.events.add(event)
                return brief_card(key, session, self.links)
            if operation == "demo_yes" and session.phase == "brief":
                session.phase = "factors"
                self.workflow.record(change, case, "demo_2330_decisions", "A", "理專一次確認三件事。")
            elif operation == "demo_answers" and session.phase == "factors":
                session.phase = "answers"
                self.workflow.record(change, case, "demo_2330_factors", "A", "理專查看四個因子的上下緣與排除理由。")
            elif operation == "demo_answer_prompt" and session.phase == "answers":
                if value not in ANSWER_SLOTS:
                    raise WorkflowError(422, "請點選第 1 到 4 欄。")
                session.requested_answer = value
                session.events.add(event)
                return {"type": "text", "text": f"請直接輸入第 {value} 欄的內容"}
            elif operation in {"demo_answer_write", "demo_answer_text"} and session.phase == "answers":
                answer = value.strip()
                if operation == "demo_answer_write":
                    explicit = re.fullmatch(r"([1-4])\s+(\S.*)", answer, re.DOTALL)
                    if explicit is None:
                        raise WorkflowError(422, "請直接輸入回答，或用「2330 回答 1 你的回答」指定欄位。")
                    slot, answer = explicit.groups()
                else:
                    slot = session.requested_answer or next((n for n in ANSWER_SLOTS if n not in session.advisor_answers), None)
                    if slot is None:
                        return answers_card(key, session)
                if not 0 < len(answer) <= 200 or flagged(answer):
                    raise WorkflowError(422, "請直接輸入 1 到 200 字的研究回答。")
                self.save_answer(change, case, session, slot, answer)
            elif (session.phase == "answers" and (operation == "demo_apply_answers" or
                    (operation == "demo_verify" and all(slot in session.advisor_answers for slot in ANSWER_SLOTS)))):
                if operation == "demo_apply_answers":
                    suggestions = session.content.analysis.suggested_answers or load_demo()[0].analysis.suggested_answers
                    if suggestions is None:
                        raise WorkflowError(503, "示範建議答案暫時無法讀取，請直接輸入回答。")
                    for slot, suggestion in zip(ANSWER_SLOTS, suggestions, strict=True):
                        if slot not in session.advisor_answers:
                            self.save_answer(change, case, session, slot, suggestion)
                session.phase = "judgment" if session.content.order_scenario else "result"
                session.requested_answer = None
                detail = "理專套用隊友核心問題拆解的示範建議答案，已填欄位照留。" if operation == "demo_apply_answers" else "理專確認四欄回答。"
                self.workflow.record(change, case, "demo_2330_answers_confirmed", "A", detail)
            elif (operation == "demo_order_judgment" and session.phase == "judgment"
                  and (order := session.content.order_scenario) and value in order.options):
                session.order_judgment = value
                session.phase = "result"
                self.workflow.record(change, case, "demo_2330_order_judgment", "A", f"理專選擇「{order.options[value].label}」。",
                                     mode="local_rules")
            elif operation == "demo_back":
                session.requested_answer = None
                result_parent = "judgment" if session.content.order_scenario else "answers"
                session.phase = {"result": result_parent, "judgment": "answers", "answers": "factors",
                                 "factors": "brief", "brief": "brief"}[session.phase]
                self.workflow.record(change, case, "demo_2330_back", "A", "理專返回 2330 示範前一步。")
            else:
                return self.current(key, session)
            if session.phase == "result" and operation in {"demo_verify", "demo_apply_answers", "demo_order_judgment"}:
                self.workflow.record(change, case, "demo_2330_result", "A", f"示範資料指紋 {session.edition}。", mode="local_rules")
            session.events.add(event)
            return self.current(key, session)

    def share_prompt(self, key: str, session: DemoSession) -> dict:
        if session.customer_approved_at is not None:
            return self.customer_card(key, session)
        return demo_card("客戶簡版待確認", [line("請核准一張美元營收影響區間圖與示範摘要。")], [
            action("確認提供摘要", "demo_share_confirm", key, session.edition), action("返回上一步", "demo_result_view", key)])

    def customer_card(self, key: str, session: DemoSession) -> dict:
        expires = session.customer_approved_at + timedelta(days=7)
        link = self.links.issue("tsmc-customer", key, expires_at=expires)
        share = "https://line.me/R/share?text=" + quote(f"台積電 2330｜示範資料\n{link}", safe="")
        return demo_card("客戶示範簡版已核准", [line("營收影響區間連結可由理專手動分享。")], [
            uri("開啟客戶簡版", link), uri("LINE 手動分享", share), action("返回研究報告卡", "demo_brief", key)])

    def stages(self, key: str, session: DemoSession, value: str) -> dict:
        if value == "anchor":
            body = [line("同業市場數據比較，不構成投資建議")]
            if not session.content.peer_multiples:
                body.append(line("示範版只列同業倍數，不給目標價。這份拆解沒有同業倍數。"))
            else:
                body.append(columns("同業", "本益比", "股價營收比"))
            for row in session.content.peer_multiples:
                body.append(columns(f"{row.company} {row.ticker}", multiples(row.pe), multiples(row.ps)))
                body.append(line(f"{row.date} · {row.source}"))
            return demo_card("估值錨點 · 同業倍數", body, [action("返回六階段", "demo_stages", key)])
        if value:
            item = next((stage for stage in session.content.stages if stage.id == value), None)
            if item:
                body = [line(item.status), *(line(text) for text in item.lines)]
                buttons = []
                if item.id == "prep" and item.lines:
                    body[1]["weight"] = "bold"
                    buttons.append(action("回到三件事", "demo_brief", key))
                if item.id == "model" and session.content.quarterly_statement:
                    buttons.append(uri("開啟季度損益表", self.links.issue("tsmc-brief", key) + "#quarterly-statement"))
                if item.id == "article":
                    buttons.append(uri("開啟研究報告", self.links.issue("tsmc-brief", key)))
                buttons.append(action("返回六階段", "demo_stages", key))
                return demo_card(item.title, body, buttons)
        return demo_card("2330 六階段", [line(f"{item.title} · {item.status}") for item in session.content.stages],
                         [*(action(item.title, "demo_stage", key, item.id) for item in session.content.stages),
                          action("返回三題總覽", "demo_brief", key)])


def multiples(value: str | None) -> str:
    return f"{value} 倍" if value is not None else "資料不足"


def columns(*values: str) -> dict:
    return {"type": "box", "layout": "horizontal", "spacing": "sm",
            "contents": [{**line(value), "flex": 1} for value in values]}
