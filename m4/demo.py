from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from .api import STATE_DIRECTORY, create_app
from .workflow import DemoClock


def replay(client: TestClient) -> None:
    def dashboard():
        return client.get("/api/m4").raise_for_status().json()

    def post(path, **payload):
        response = client.post(f"/api/m4/{path}", json=payload)
        return response.raise_for_status().json()

    def decision(confirmation_id, actor="holder"):
        return client.post(
            f"/api/m4/confirmations/{confirmation_id}/decision",
            json={"actor": actor, "decision": "approve"},
        )

    initial = dashboard()
    assert initial["ledger"]["transactions"] == [] and initial["receipts"] == []
    print("M4 離線重播，從空 SQLite 開始")

    post("transactions", scenario="domestic")
    assert dashboard()["ledger"]["case"] is None
    print("  一般合成交易 NT$25：沒有警示")

    transaction = post("transactions", scenario="overseas")
    ledger = dashboard()["ledger"]
    case = ledger["case"]
    first = ledger["confirmations"][0]
    assert transaction["amount_twd"] == 40 and ledger["card_status"] == "active"
    assert case["signals"] == ["overseas_online", "new_merchant"] and first["status"] == "pending"
    print(f"  海外合成交易 NT${transaction['amount_twd']}：偵測海外網路交易與新商家，發出 {first['id']}")

    assert decision(first["id"], actor="staff").status_code == 403
    post("demo-clock/advance")
    denied = decision(first["id"])
    assert denied.status_code == 409
    assert denied.json()["outcome"] == "expired" and denied.json()["card_status"] == "active"
    print("  B 級行員核准遭拒；時鐘快轉五分鐘後，舊確認卡過期，模擬卡仍啟用")

    second = post(f"cases/{case['id']}/confirmation", actor="holder")
    approved = decision(second["id"]).raise_for_status().json()
    retry = decision(second["id"]).raise_for_status().json()
    assert approved["outcome"] == "approved" and approved["card_status"] == "paused"
    assert retry["outcome"] == "already_approved"
    print(f"  A 級持卡人核准 {second['id']}：模擬卡暫停，重送未重複執行")

    post("sweep")
    view = dashboard()
    receipts = view["receipts"]
    assert [entry["kind"] for entry in receipts].count("mock_card_paused") == 1
    print(f"  {len(receipts)} 筆收據，暫停執行 1 次，模型呼叫 {case['review']['model_calls']} 次")
    for receipt in receipts:
        print(f"    #{receipt['id']:02} [{receipt['level']}] {receipt['kind']}  {receipt['detail']}")


def main() -> None:
    STATE_DIRECTORY.mkdir(exist_ok=True)
    clock = DemoClock(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc))
    with TemporaryDirectory(prefix="replay-", dir=STATE_DIRECTORY) as scratch:
        app = create_app(Path(scratch) / "ledger.sqlite3", clock=clock)
        with TestClient(app) as client:
            replay(client)


if __name__ == "__main__":
    main()
