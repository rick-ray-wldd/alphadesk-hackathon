import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from demo_core.storage import SQLiteDemoStore

from .api import STATE_DIR, OFFLINE_ACTOR, OFFLINE_SIGNER, create_app, fixture_packet, reconciliation_demo
from .forecast_ledger import DEMO_FIXTURE
from .open_research import OpenResearch
from .organism import OrganismReports, REPORTS_URL
from .research import DISCLAIMER
from .research_model import RecordedResearchModel
from .transport import RecordedGateway
from .webhook import QUESTION
from .workflow import AdvisorLedger, receipt_fingerprint


def post_event(client: TestClient, event: str, data: str = "", **kwargs):
    body, signed = fixture_packet(event, data, **kwargs)
    return client.post("/line/webhook", content=body, headers={"X-Line-Signature": signed, "Content-Type": "application/json"})


def action(message: dict, action_type: str) -> dict:
    return next(part["action"] for part in message["contents"]["footer"]["contents"]
                if part["action"]["type"] == action_type)


def visit(client: TestClient, uri: str):
    url = urlsplit(uri)
    return client.get(f"{url.path}?{url.query}")


def replay(database: Path) -> list[dict]:
    gateway = RecordedGateway()
    app = create_app(database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                     offline=True, clock=lambda: datetime(2026, 12, 4, 2, tzinfo=timezone.utc))
    store = SQLiteDemoStore(database, AdvisorLedger)
    with TestClient(app) as client:
        assert store.read()[1] == []
        print("LINE 離線重播，從空 SQLite 開始")
        post_event(client, "question", QUESTION, event_id="question-1").raise_for_status()
        transcript = gateway.transcript()
        before = transcript["replies"][-1]
        assert before["altText"] == "研究摘要待確認" and not transcript["pushes"]
        print("  已送出 Flex 確認卡，核准前推播 0 則")
        confirm = action(before, "postback")["data"]
        post_event(client, "postback", confirm, event_id="confirm-1").raise_for_status()
        post_event(client, "postback", confirm, event_id="confirm-1").raise_for_status()
        pushed = gateway.transcript()["pushes"]
        assert len(pushed) == 1
        report = visit(client, action(pushed[0], "uri")["uri"]).raise_for_status().text
        assert all(value in report for value in ("NT$12.10", "NT$11.80", "NT$0.30", "數字出處"))
        assert "建議買進" not in report
        print("  覆核擋推薦，核准後推播 1 則。重送維持 1 則")
        print("  客戶頁：NT$12.10〔A〕、NT$11.80〔B〕、差額 NT$0.30〔A、B〕，全為合成")
        post_event(client, "postback", "op=audit").raise_for_status()
        audit = action(gateway.transcript()["replies"][-1], "uri")["uri"]
        page = visit(client, audit).raise_for_status().text
        assert all(label in page for label in ("派工", "來源登錄", "覆核退回", "理專按下確認", "收據指紋"))
    _, receipts = store.read()
    previous = None
    for receipt in receipts:
        assert receipt.previous_fingerprint == previous and receipt.fingerprint == receipt_fingerprint(receipt)
        previous = receipt.fingerprint
        print(f"    #{receipt.id:02d} {receipt.kind:<23} {receipt.fingerprint[:16]}")
    print(f"  稽核時間軸通過，共 {len(receipts)} 筆追加式收據。")
    return [receipt.model_dump(mode="json") for receipt in receipts]


def replay_open_research(database: Path) -> list[dict]:
    gateway = RecordedGateway(push_enabled=False)
    research = OpenResearch(RecordedResearchModel(), None, reports=OrganismReports())
    app = create_app(database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                     offline=True, open_research=research)
    store = SQLiteDemoStore(database, AdvisorLedger)
    with TestClient(app) as client:
        cases = (
            ("AVGO 最近兩季營收怎麼變化？也想知道客製 ASIC 的產業背景。", "user", OFFLINE_ACTOR),
            ("可插拔光模組和 CPO 在供應鏈上有什麼差別？", "group", "offline-group-member"),
        )
        for question, chat, user in cases:
            post_event(client, "question", question, source_type=chat, user_id=user,
                       mentionees=[{"isSelf": True}] if chat == "group" else None).raise_for_status()
            card = gateway.replies[-1]
            assert card["altText"] == "研究摘要待確認" and not gateway.pushes
            confirm = action(card, "postback")["data"]
            if chat == "group":
                post_event(client, "postback", confirm, source_type=chat, user_id=user).raise_for_status()
                assert gateway.replies[-1]["text"] == "只有理專本人能核准"
            else:
                assert "AVGO 快照" in json.dumps(card, ensure_ascii=False)
            post_event(client, "postback", confirm, source_type=chat).raise_for_status()
            result = gateway.replies[-1]
            report = visit(client, action(result, "uri")["uri"]).raise_for_status().text
            assert DISCLAIMER in report and REPORTS_URL in report and not gateway.pushes
            print(f"  {chat}：確認卡、結果卡與引用來源的報告頁已核對，推播 0 則。")
    _, receipts = store.read()
    print(f"  共 {len(receipts)} 筆收據，模型回應與市場資料使用已保存的快照。")
    return [receipt.model_dump(mode="json") for receipt in receipts]


def replay_reconciliation(database: Path) -> list[dict]:
    fixture = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
    gateway = RecordedGateway(push_enabled=False)
    with TestClient(reconciliation_demo(database, gateway=gateway)) as client:
        post_event(client, "question", fixture["question"], event_id="reconcile-question").raise_for_status()
        card = gateway.replies[-1]
        assert card["altText"] == "研究摘要待確認"
        post_event(client, "postback", action(card, "postback")["data"], event_id="reconcile-confirm").raise_for_status()
        approved = json.dumps(gateway.replies[-1], ensure_ascii=False)
        assert "預測已鎖定" in approved and "3.66 USD/股" in approved
        print("  已確認並鎖定 AVGO 2027-01 EPS 共識 3.66 USD/股。")
        post_event(client, "question", "模擬公布 AVGO", event_id="reconcile-release").raise_for_status()
        result = gateway.replies[-1]
        assert result["altText"] == "對帳結果 · 模擬"
        display = json.dumps(result, ensure_ascii=False)
        for expected in ("實際值 4 USD/股", "絕對百分比誤差 8.50%", "MAPE 8.50%", "MdAPE", DISCLAIMER):
            assert expected in display
        timeline = visit(client, action(result, "uri")["uri"]).raise_for_status().text
        assert "預測鎖定" in timeline and "財報對帳" in timeline
        assert not gateway.pushes
        print("  模擬公布 EPS 4 USD/股。絕對百分比誤差 8.50%，EPS 帳本 MAPE 8.50%（1 期）。")
        print("  對帳卡另列 Domain Alpha 原生營收回測，稽核時間軸有鎖定及對帳收據，推播 0 則。")
    _, receipts = SQLiteDemoStore(database, AdvisorLedger).read()
    previous = None
    for receipt in receipts:
        assert receipt.previous_fingerprint == previous and receipt.fingerprint == receipt_fingerprint(receipt)
        previous = receipt.fingerprint
    return [receipt.model_dump(mode="json") for receipt in receipts]


def replay_activity(database: Path) -> list[dict]:
    fixture = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
    gateway = RecordedGateway(push_enabled=False)
    chat = {"source_type": "group", "chat_id": "offline-research-team"}
    mention = [{"isSelf": True}]
    with TestClient(reconciliation_demo(database, gateway=gateway)) as client:
        def research(member: str) -> dict:
            post_event(client, "question", fixture["question"], user_id=member, mentionees=mention, **chat).raise_for_status()
            pending = gateway.replies[-1]
            post_event(client, "postback", action(pending, "postback")["data"], **chat).raise_for_status()
            return gateway.replies[-1]

        research("offline-team-member-a")
        post_event(client, "question", "模擬公布 AVGO", mentionees=mention, **chat).raise_for_status()
        settlement = gateway.replies[-1]
        approved = research("offline-team-member-b")
        score_badge = next(item for item in settlement["contents"]["body"]["contents"]
                           if item.get("action", {}).get("label") == "預估成績單")
        assert "預估紀錄（模擬）：1 次已對帳，誤差中位數 8.50% · 樣本不足" in score_badge["text"]
        score = visit(client, score_badge["action"]["uri"]).raise_for_status().text
        assert all(term in score for term in ("鎖定 3.66 USD/股", "實際 4 USD/股", "本機模擬財報 fixture", "accuracyReport"))
        history_hint = next(item for item in approved["contents"]["body"]["contents"]
                            if item.get("action", {}).get("label") == "團隊研究清單")
        assert all(term in history_hint["text"] for term in ("發問者代號", "2027-01 EPS 3.66 USD/股"))
        history = visit(client, history_hint["action"]["uri"]).raise_for_status().text
        assert history.count("發問者代號") == 2 and "團隊研究清單 · 模擬" in history
        assert not any(value in history for value in ("offline-team-member", "offline-research-team"))
        assert not gateway.pushes
        print("  模擬成績單顯示 1 次已對帳、誤差中位數 8.50%、樣本不足，列出鎖定值、實際值、日期與來源。")
        print("  群組第二次研究 AVGO 時顯示前次發問者代號與鎖定值，團隊清單列出 2 筆。")
        print("  簽章頁只使用固定快照與合成群組事件，實機推播 0、模型費用 US$0。")
    _, receipts = SQLiteDemoStore(database, AdvisorLedger).read()
    return [receipt.model_dump(mode="json") for receipt in receipts]


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay the LINE advisor without network or credentials.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--open-research", action="store_true")
    mode.add_argument("--reconcile", action="store_true")
    mode.add_argument("--activity", action="store_true")
    args = parser.parse_args()
    if args.reconcile:
        run, filename = replay_reconciliation, "reconciliation-receipts.json"
    elif args.activity:
        run, filename = replay_activity, "activity-receipts.json"
    elif args.open_research:
        run, filename = replay_open_research, "open-research-receipts.json"
    else:
        run, filename = replay, "offline-receipts.json"
    STATE_DIR.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="replay-", dir=STATE_DIR) as scratch:
        receipts = run(Path(scratch) / "advisor.sqlite3")
    output = STATE_DIR / filename
    output.write_text(json.dumps(receipts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"  收據輸出：{output}")


if __name__ == "__main__":
    main()
