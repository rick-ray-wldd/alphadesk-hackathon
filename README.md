# AlphaDesk｜銀行內部的 AI 理專代理

**一般 AI 給你答案；AlphaDesk 給你可以負責的答案。**
把你手上的獨家資料，一鍵變成立刻看得出「預期差」在哪裡的個股報告。

## Demo：加 LINE 好友直接試用

<img src="docs/assets/alphadesk-line-qr.png" alt="AlphaDesk LINE 加好友 QR code" width="260">

- 掃描 QR code 或開啟 https://line.me/R/ti/p/@712emcab 加好友
- 在對話輸入「選單」或「2330」開始（台積電 2330 示範路徑）
- 競賽原型・示範資料・資料在本地端處理・不給目標價

## 一頁簡報

[AlphaDesk-one-page-pitch.pdf](docs/AlphaDesk-one-page-pitch.pdf)

![AlphaDesk 一頁簡報](docs/assets/pitch-v3.1.png)

---

# 臺大 × 華南金融科技黑客松（2026-12-04）

隊伍「Wabba Lubba Dub Dub」。
規範：只用模擬資料；不放任何憑證、Access Code、Kiro 兌換碼、個資或交易資料。

## M4 本機 demo

先用已安裝的 Python 3.11 以上版本與 `uv` 準備專案依賴。第一次需要下載 `uv.lock` 指定的套件。裝好後，重播、測試和展示都可離線執行。

```sh
make setup
make demo-m4
make test
make serve-m4
```

`make demo-m4` 從空 SQLite 呼叫同一套 FastAPI 路由，重播一般交易、NT$40 海外交易、確認卡過期、重新出卡、核准、重送及收據。`make serve-m4` 啟動後，在 [本機畫面](http://127.0.0.1:8040/) 注入交易。確認卡倒數與收據會跟著畫面捲動。「重置 demo」開啟乾淨的一輪，之前的收據保留到本機服務關閉。

頁面可用 `make serve-m4 REVIEW=recorded` 改用標明的預置覆核樣本。角色選單供本機示範 A～D；確認與扣款全用合成資料。巡檢從畫面手動觸發。

同平台與相容 Python 的備援機可預先準備依賴。將專案的 `.m4-state/uv-cache` 一起備份，離線時用 `UV_OFFLINE=1 make setup` 建好虛擬環境，再跑 `make demo-m4`。

## M1 訂閱巡檢

`make demo-m1` 從空資料庫重播串流月費從 NT$390 漲至 NT$460 的合成帳單。巡檢產生一張提醒確認卡，A 級核准後建立 12/14 的本機提醒紀錄，重送核准只保留一筆。啟動 `make serve-m4` 後，可從頁首選「M1 訂閱巡檢」操作同一個例子。

[開發計畫](docs/DEV-PLAN.md) · [三分鐘 M4 口白與點擊](docs/DEMO-SCRIPT.md) · [產品線](docs/PRODUCT-LINE.md) · [備份計畫](docs/BACKUP-PLAN.md)

## LINE 理專研究助手

`make demo-line-offline` 從空 SQLite 重播 LINE 問題、覆核退回、確認卡、客戶摘要和稽核。`make serve-line-offline` 開啟本機可點的 Flex 預覽。正式通道、推播和未連結選單的設定見交接文件。[LINE 交接](docs/LINE-ADVISOR.md) · [LINE 三分鐘口白](docs/DEMO-SCRIPT-LINE.md)
