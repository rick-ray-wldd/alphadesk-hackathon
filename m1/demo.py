from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from m4.api import STATE_DIRECTORY, create_app
from m4.workflow import DemoClock


def replay(client: TestClient) -> None:
    base = "/api/m1"
    initial = client.get(base).raise_for_status().json()
    assert initial["inspection"] is None and initial["receipts"] == []
    scanned = client.post(f"{base}/scan").raise_for_status().json()
    inspection = scanned["inspection"]
    increase = inspection["increase"]
    assert [charge["amount_twd"] for charge in inspection["charges"]] == [390, 390, 460]
    assert (increase["difference_twd"], increase["annualized_difference_twd"]) == (70, 840)
    assert inspection["status"] == "pending" and inspection["reminder_on"] is None
    print("M1 離線重播，從空 SQLite 開始")
    print(f"  合成串流月費 NT${increase['previous_twd']} → NT${increase['current_twd']}")
    print(f"  每月增加 NT${increase['difference_twd']}，價格不變時每年多 NT${increase['annualized_difference_twd']}")

    approve_url = f"{base}/confirmations/{inspection['confirmation_id']}/approve"
    assert client.post(approve_url, json={"actor": "staff"}).status_code == 403
    approved = client.post(approve_url, json={"actor": "holder"}).raise_for_status().json()
    retried = client.post(approve_url, json={"actor": "holder"}).raise_for_status().json()
    assert (approved["outcome"], retried["outcome"]) == ("created", "already_created")
    final = client.get(base).raise_for_status().json()
    assert final["inspection"]["reminder_on"] == "2026-12-14"
    assert len(final["receipts"]) == 5
    assert [entry["kind"] for entry in final["receipts"]].count("reminder_created") == 1
    print(f"  A 級持卡人核准 {inspection['confirmation_id']}，建立 {final['inspection']['reminder_on']} 本機提醒紀錄")
    print("  5 筆收據，重送核准後仍只有 1 筆建立提醒的收據")


def main() -> None:
    STATE_DIRECTORY.mkdir(exist_ok=True)
    clock = DemoClock(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc))
    with TemporaryDirectory(prefix="replay-m1-", dir=STATE_DIRECTORY) as scratch:
        with TestClient(create_app(Path(scratch) / "ledger.sqlite3", clock=clock)) as client:
            replay(client)


if __name__ == "__main__":
    main()
