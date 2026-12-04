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
TSMC_IN_SPEECH = re.compile(r"[台臺][積积][電电]|(?<![A-Za-z])TSMC(?![A-Za-z])|(?<!\d)2330(?!\d)|[輝辉][達达]|大[單单]", re.I)


def voice_quick_reply(message: dict) -> dict:
    message["quickReply"] = {"items": [{"type": "action", "action": {"type": "postback", "label": "🎙 語音", "data": VOICE_ENTRY}}]}
    return message


def uri(label: str, url: str) -> dict:
    return {"type": "button", "action": {"type": "uri", "label": label, "uri": url}}


def demo_card(title: str, lines: list[dict], buttons: list[dict]) -> dict:
    message = card(title, [line(DEMO), *lines], buttons)
    message["contents"]["body"]["contents"].append(line(DEMO_FOOTER))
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


def answers_card(key: str, session: DemoSession, index: str = "") -> dict:
    fields = session.content.analysis.answer_fields
    body = [line(f"{i}. {item}\n{session.advisor_answers.get(str(i), '待理專填寫')}") for i, item in enumerate(fields, 1)]
    if index in {"1", "2", "3", "4"}:
        body.append(line(f"輸入「2330 回答 {index} 你的回答」即可儲存第 {index} 欄。"))
    else:
        body.append(line("點欄位後輸入回答。四欄填完可確認。"))
    buttons = [action(f"填第 {i} 欄", "demo_answer_prompt", key, i) for i in range(1, 5)]
    if len(session.advisor_answers) == 4:
        buttons.append(action("確認", "demo_verify", key))
    buttons.append(action("返回上一步", "demo_back", key))
    return demo_card("我的回答（理專填）", body, buttons)


def statement_card(key: str, session: DemoSession, links: VisitLinks) -> dict:
    content = session.content
    analysis = content.analysis
    changed = line(f"{content.period} 年美元營收\n情報量化：{analysis.growth_low:+f}%～{analysis.growth_high:+f}%")
    body = [{**changed, "color": RED, "weight": "bold"},
        line(f"取用成長率 {analysis.growth_selected:+f}%，相當於 {analysis.usd_100m:,f} 億美元，約新台幣 {analysis.twd_trillion:f} 兆（這是假設）。"),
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
                            evidence_version=edition, requester_alias=requester_alias, simulated=True,
                            sources={ref: f"{source.name}（{source.date}）" for ref, source in content.sources.items()})
                ledger.cases[key] = case
                detail = f"理專開啟 2330 示範資料 {content.version}。"
                if transcript_sha256:
                    detail += f" 本機逐字稿 SHA-256 {transcript_sha256}。"
                self.workflow.record(change, case, "demo_2330_opened", "A", detail)
            ledger.active_demo_2330 = key
        return brief_card(key, session, self.links)

    def get(self, key: str) -> DemoSession:
        ledger, _ = self.workflow.store.read()
        if key not in ledger.demo_2330:
            raise WorkflowError(404, "找不到這筆 2330 示範。")
        return ledger.demo_2330[key]

    def current(self, key: str, session: DemoSession) -> dict:
        if session.phase == "result":
            return statement_card(key, session, self.links)
        if session.phase == "answers":
            return answers_card(key, session)
        if session.phase == "factors":
            return factors_card(key, session)
        return brief_card(key, session, self.links)

    def text(self, event: str, operation: str, value: str) -> dict:
        ledger, _ = self.workflow.store.read()
        if not (key := ledger.active_demo_2330):
            return demo_card("2330 示範", [line("請先輸入 2330 開啟示範路徑。")], [])
        return self.press(key, operation, value, event)

    def press(self, key: str, operation: str, value: str, event: str) -> dict:
        with self.workflow.store.change() as change:
            session = change.ledger.demo_2330.get(key)
            if session is None:
                raise WorkflowError(404, "找不到這筆 2330 示範。")
            case = change.ledger.cases[key]
            change.ledger.active_demo_2330 = key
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
                return answers_card(key, session, value)
            elif operation == "demo_answer_write" and session.phase == "answers":
                answer = re.fullmatch(r"([1-4])\s+(\S.{0,199})", value.strip(), re.DOTALL)
                if answer is None or flagged(answer[2]):
                    raise WorkflowError(422, "請輸入「2330 回答 1 你的回答」，欄位用 1 到 4。")
                session.advisor_answers[answer[1]] = answer[2]
                self.workflow.record(change, case, "demo_2330_advisor_answer", "A", f"理專儲存第 {answer[1]} 欄回答。")
            elif operation == "demo_verify" and session.phase == "answers" and len(session.advisor_answers) == 4:
                session.phase = "result"
                self.workflow.record(change, case, "demo_2330_result", "A", f"理專確認四欄回答。示範資料指紋 {session.edition}。",
                                     mode="local_rules")
            elif operation == "demo_back":
                session.phase = {"result": "answers", "answers": "factors", "factors": "brief", "brief": "brief"}[session.phase]
                self.workflow.record(change, case, "demo_2330_back", "A", "理專返回 2330 示範前一步。")
            else:
                return self.current(key, session)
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
                body.append(line("資料不足。這份拆解沒有同業倍數。"))
            else:
                body.append(columns("同業", "本益比", "股價營收比"))
            for row in session.content.peer_multiples:
                body.append(columns(f"{row.company} {row.ticker}", multiples(row.pe), multiples(row.ps)))
                body.append(line(f"{row.date} · {row.source}"))
            return demo_card("估值錨點 · 同業倍數", body, [action("返回六階段", "demo_stages", key)])
        if value:
            item = next((stage for stage in session.content.stages if stage.id == value), None)
            if item:
                return demo_card(item.title, [line(item.status), *(line(text) for text in item.lines)], [action("返回六階段", "demo_stages", key)])
        return demo_card("2330 六階段", [line(f"{item.title} · {item.status}") for item in session.content.stages],
                         [*(action(item.title, "demo_stage", key, item.id) for item in session.content.stages),
                          action("返回三題總覽", "demo_brief", key)])


def multiples(value: str | None) -> str:
    return f"{value} 倍" if value is not None else "資料不足"


def columns(*values: str) -> dict:
    return {"type": "box", "layout": "horizontal", "spacing": "sm",
            "contents": [{**line(value), "flex": 1} for value in values]}
