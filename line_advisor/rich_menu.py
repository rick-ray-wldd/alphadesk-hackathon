import argparse
import json
from pathlib import Path
import re
import subprocess

from .transport import GatewayError, LINE_API, read_keychain, send_line_request

DEFINITION = Path(__file__).with_name("fixtures") / "rich-menu.json"
DRAW = Path(__file__).with_name("draw_rich_menu.swift")
RICH_MENU_CREATE = f"{LINE_API}/v2/bot/richmenu"
RICH_MENU_CONTENT = "https://api-data.line.me/v2/bot/richmenu/{richMenuId}/content"


def prepare(target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["/usr/bin/swift", str(DRAW), str(DEFINITION), str(target)], check=True)
    if target.stat().st_size > 1_000_000:
        raise GatewayError("Rich menu 圖片超過 LINE 的 1 MB 限制。")
    return target


def create_unlinked(image: Path) -> str:
    token = read_keychain("fintech-line-token")
    definition = DEFINITION.read_bytes()
    image_data = image.read_bytes()
    try:
        response = json.loads(send_line_request(RICH_MENU_CREATE, token, definition))
    except (GatewayError, ValueError):
        raise GatewayError("LINE 未確認是否建立 rich menu。") from None
    menu_id = response.get("richMenuId") if isinstance(response, dict) else None
    if not isinstance(menu_id, str) or not re.fullmatch(r"richmenu-[0-9a-f]{32}", menu_id):
        raise GatewayError("LINE 回傳的 rich menu ID 無法辨識。")
    try:
        send_line_request(RICH_MENU_CONTENT.format(richMenuId=menu_id), token, image_data, content_type="image/png")
    except GatewayError:
        raise GatewayError(f"已建立未連結的 rich menu {menu_id}，圖片上傳未確認。") from None
    return menu_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare three LINE menu tiles. Creation is explicitly opt-in.")
    parser.add_argument("--image", type=Path, default=Path(".line-state/rich-menu.png"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print the request plan without credentials or API calls.")
    mode.add_argument("--create-unlinked", action="store_true")
    parser.add_argument("--coordinator-approved", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        print(f"POST {RICH_MENU_CREATE} [application/json] {DEFINITION}")
        print(f"POST {RICH_MENU_CONTENT} [image/png] {args.image}")
        print("第二個 POST 使用第一個 POST 回傳的 richMenuId。Dry-run 已送出 0 個 API 請求。")
        return
    if args.create_unlinked and not args.coordinator_approved:
        parser.error("--create-unlinked requires coordinator approval")
    try:
        image = prepare(args.image)
        print(f"Rich menu 圖片已產生：{image}")
        if args.create_unlinked:
            print(f"已建立未連結的 rich menu：{create_unlinked(image)}")
    except (GatewayError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
