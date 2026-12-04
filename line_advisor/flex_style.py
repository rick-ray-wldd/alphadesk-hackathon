from copy import deepcopy
import re

AMBER = "#E8A838"
INK = "#182A24"
GREEN = "#164B3B"
GRAY = "#505A56"
ADVISOR_TITLES = re.compile(r"^[①②③④⑤]|勾選|待確認|要判斷|我的回答|四個因子|研究報告卡|交接|設定區間")
EMOJI = re.compile(r"[0-9#*]\ufe0f?\u20e3|[\U0001f000-\U0001faff\U000e0020-\U000e007f"
                   r"\u2600-\u27bf\u200d\ufe0e\ufe0f\u2194-\u2199\u21a9\u21aa\u231a\u231b\u23e9-\u23fa\u24c2"
                   r"\u25aa\u25ab\u25b6\u25c0\u25fb-\u25fe\u2934\u2935\u2b05-\u2b07"
                   r"\u2b1b\u2b1c\u2b50\u2b55\u3030\u303d\u3297\u3299]")


def display_text(value: str) -> str:
    return EMOJI.sub("", value).strip() or "—"


def action_copy(action: dict) -> None:
    for key in ("label", "displayText"):
        if key in action:
            action[key] = display_text(action[key])


def outline(button: dict) -> dict:
    action = button["action"]
    return {"type": "box", "layout": "vertical", "paddingAll": "10px", "cornerRadius": "8px",
            "borderWidth": "1px", "borderColor": "#789087", "action": action,
            "contents": [{"type": "text", "text": action["label"], "color": GREEN,
                          "size": "sm", "weight": "bold", "align": "center", "wrap": True}]}


def style_components(box: dict, primary: dict | None = None) -> None:
    for index, component in enumerate(box["contents"]):
        if "action" in component:
            action_copy(component["action"])
        kind = component["type"]
        if kind == "box":
            style_components(component)
        elif kind == "text":
            component["text"] = display_text(component["text"])
            component.setdefault("color", GRAY)
        elif kind == "button":
            if component is primary:
                component.update(style="primary", color=GREEN)
            else:
                box["contents"][index] = outline(component)


def style_bubble(bubble: dict) -> None:
    body = bubble["body"]
    title = body["contents"][0]
    role = "理專" if ADVISOR_TITLES.search(title["text"]) else "AI"
    bubble["header"] = {
        "type": "box", "layout": "vertical", "backgroundColor": AMBER, "paddingStart": "18px",
        "paddingTop": "7px", "paddingBottom": "7px",
        "contents": [{"type": "text", "text": role, "size": "xs", "weight": "bold", "color": INK}],
    }
    body.update(paddingAll="18px", spacing="md")
    title.update(size="xl", weight="bold", color=INK, wrap=True)
    style_components(body)
    if footer := bubble.get("footer"):
        footer.update(spacing="sm", paddingAll="18px", paddingTop="0px")
        buttons = [node for node in footer["contents"] if node["type"] == "button"]
        if buttons:
            primary = next((button for button in buttons if button.get("style") == "primary"), None)
            primary = primary or next((button for button in buttons if not button["action"]["label"].startswith(
                ("返回", "上一頁", "下一頁", "取消"))), buttons[0])
            style_components(footer, primary)


def line_presentation(message: dict) -> dict:
    if message["type"] != "flex" and "quickReply" not in message:
        return message
    message = deepcopy(message)
    for item in message.get("quickReply", {}).get("items", []):
        action_copy(item["action"])
    if message["type"] == "flex":
        message["altText"] = display_text(message["altText"])
        container = message["contents"]
        for bubble in container["contents"] if container["type"] == "carousel" else (container,):
            style_bubble(bubble)
    elif message["type"] == "text":
        message["text"] = display_text(message["text"])
    return message
