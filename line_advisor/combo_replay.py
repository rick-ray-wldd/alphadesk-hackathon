"""Replay the approved LINE share, four-step research and compliance comparison offline."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from .api import OFFLINE_ACTOR, OFFLINE_SIGNER, create_app
from .demo import action, post_event, visit
from .market_reference import HEADING
from .open_research import Draft, OpenResearch
from .organism import OrganismReports
from .research import DISCLAIMER
from .research_model import RecordedResearchModel
from .transport import RecordedGateway

QUESTION = "AVGO 最近兩季營收怎麼變化？也想知道客製 ASIC 的產業背景。"
RISKY_DRAFT = "建議買進，目·標·價、隱含股價、本益比及 P/S，並保\u200b證獲利。<b>原稿標記</b>"


class RecordedReview(RecordedResearchModel):
    def __init__(self):
        super().__init__()
        self.drafts = 0

    def complete(self, schema, instructions, inputs):
        original = super().complete(schema, instructions, inputs)
        if schema is Draft:
            self.drafts += 1
            if self.drafts == 1:
                return {**original, "narrative": RISKY_DRAFT}
        return original


def replay(database: Path) -> None:
    gateway = RecordedGateway(push_enabled=False)
    model = RecordedReview()
    research = OpenResearch(model, None, reports=OrganismReports())
    approval_time = datetime.now(timezone.utc).replace(microsecond=0)
    app = create_app(database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                     offline=True, open_research=research, clock=lambda: approval_time, customer_sharing=True)
    with TestClient(app) as client:
        post_event(client, "question", QUESTION).raise_for_status()
        approval = action(gateway.replies[-1], "postback")["data"]
        assert len(gateway.replies) == 1 and not gateway.pushes
        post_event(client, "postback", approval).raise_for_status()
        card, draft = gateway.replies[-2:]
        footer = card["contents"]["footer"]["contents"]
        links = {button["action"]["label"]: button["action"]["uri"] for button in footer}
        share = urlsplit(links["分享給客戶"])
        assert (share.scheme, share.netloc, share.path) == ("https", "line.me", "/R/share")
        assert parse_qs(share.query)["text"] == [draft["text"]]
        customer_url = next(line for line in draft["text"].splitlines() if "/customer/" in line)
        customer_expiry = int(parse_qs(urlsplit(customer_url).query)["until"][0])
        assert customer_expiry == int((approval_time + timedelta(days=7)).timestamp())
        customer_html = visit(client, customer_url).raise_for_status().text
        assert all(value in customer_html for value in ("295.91 億 USD（29,591,000,000）", "221.87 億 USD（22,187,000,000）",
                                                        "https://data.sec.gov/", DISCLAIMER))
        assert all(term not in customer_html for term in ("/audit/", "/compliance/", "/deep-research/", "原稿標記", "估值"))
        print("按確認後收到結果卡與客戶訊息稿。原生分享稿一致，核准後七天的客戶頁只含摘要、來源與免責文字。")
        print("同一張私聊結果卡可開啟「深度研究」和「合規左右對照」。")
        deep = urlsplit(links["深度研究"])
        destination = f"{deep.path}?{deep.query}"
        steps = (
            ("核心問題", {"ticker": "AVGO", "question": "最近一季營收比前季多嗎？", "metric": "營收差額", "unit": "USD"}),
            ("公式鏈", {"a_ref": "R01", "b_ref": "R06", "operator": "-"}),
            ("假設", {"key": "revenue", "period": "*", "value": "30000000000", "basis": "演練假設，僅用來驗證儲存"}),
            ("答案", {"answer": "是，已披露的季度營收增加", "falsifier": "若公司重列財報且差額改為負值"}),
        )
        entry = client.get(destination).raise_for_status().text
        assert all(term in entry for term in ("核心問題", "29591000000 USD", "22187000000 USD"))
        for index, (name, payload) in enumerate(steps, 1):
            response = client.post(destination, data={"step": str(index), **payload}, follow_redirects=False)
            assert response.status_code == 303, response.text
            answer = client.get(response.headers["Location"]).raise_for_status().text
            print(f"深度研究第 {index} 步 {name}通過。")
        assert "研究已儲存" in answer and "7404000000 USD" in answer and DISCLAIMER in answer
        print("兩筆 Domain Alpha 快照原值為 29591000000 與 22187000000 USD，原生公式鏈差額 7404000000 USD。")
        diff = visit(client, links["合規左右對照"]).raise_for_status().text
        left, right = diff.split('<div class="approved">', 1)
        right = right.split("</div>", 1)[0]
        assert all(f'title="{rule}"' in left for rule in ("投資推薦", "估值隔離", "收益保證"))
        assert "<b>原稿標記</b>" not in diff and all(term not in right for term in ("建議買進", "隱含股價", "保證獲利"))
        assert all(term in right for term in ("29591000000 USD", "22187000000 USD", DISCLAIMER))
        print("左側原稿有紅線及規則名；右側原值、來源與免責文字核對通過。")
        reference = client.get(destination + "&reference=AVGO").raise_for_status().text
        assert all(term in reference for term in (HEADING, "MRVL", "NVDA", "AMD", "本益比（P/E）", "股價營收比（P/S）"))
        assert all(term not in reference for term in ("目標價", "隱含股價", "合理價", "高估", "低估", "便宜", "值得"))
        customer = visit(client, links["開啟研究報告"]).raise_for_status().text
        assert HEADING not in customer and "估值參考" not in customer
        for message in gateway.replies:
            draft = message.get("text", "")
            for line in draft.splitlines():
                if urlsplit(line).path.startswith("/customer/"):
                    shared = visit(client, line).raise_for_status().text
                    terms = (HEADING, "估值參考", "股價營收比", "本益比", "/deep-research/")
                    assert all(term not in draft and term not in shared for term in terms)
                    print("實際客戶訊息稿和七天連結已核對，均無同業倍數表及內部入口。")
        print("私聊深度研究的估值參考通過，含三檔同業、來源與日期，客戶摘要無同業倍數表。")
        print("覆核退回後使用第二份錄製回應；LINE 傳輸使用記錄器，推播 0 則，實機 LLM 費用 US$0。")
        assert model.drafts == 2 and not gateway.pushes


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    with TemporaryDirectory() as scratch:
        replay(Path(scratch) / "combo.sqlite3")


if __name__ == "__main__":
    main()
