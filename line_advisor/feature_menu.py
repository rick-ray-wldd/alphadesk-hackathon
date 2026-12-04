from .research_flow import card, line

DEMO_FOOTER = "資料在本地端處理・每個數字有出處・不給目標價"

FEATURES = (
    ("語音／法說會錄音", "直接傳短語音或一段錄音，在本地端轉成文字。", "開始語音", "demo_voice"),
    ("丟一條情報", "貼上新消息，整理成理專可驗證的核心問題。", "輸入情報", "menu_news"),
    ("輸入代號研究", "開啟台積電 2330 示範，先確認你要決定的三件事。", "研究 2330", "menu_2330"),
    ("交接", "依股票或討論群整理已核准的研究與待追事項。", "開啟交接", "menu_handoff"),
)


def feature_menu() -> dict:
    bubbles = []
    for title, description, button_label, op in FEATURES:
        button = {"type": "button", "action": {"type": "postback", "label": button_label, "data": f"op={op}"}}
        bubble = card(title, [line("示範資料"), line(description)], [button])["contents"]
        bubble["body"]["contents"].append({**line(DEMO_FOOTER), "size": "xs"})
        bubbles.append(bubble)
    return {"type": "flex", "altText": "AlphaDesk 功能卡｜示範資料", "contents": {"type": "carousel", "contents": bubbles}}
