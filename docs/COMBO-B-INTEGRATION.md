# AlphaDesk 寫手 B 整合說明

`line-advisor-combo` 從 `3369d8e` 建立，交付提交 `4a630da` 已合併至 `line-advisor`。

## 既有檔案掛勾

下列行號以 B 分支為準。刪除既有 import 的位置以 `3369d8e` 為準。

| 檔案行號 | 掛勾 |
|---|---|
| `line_advisor/api.py:25` | 將 `ReviewedLedger` 綁定到既有 `AdvisorLedger` 接點，讓有原稿的案件可保存該欄位。 |
| `line_advisor/api.py:26` | 將 `ReviewedWorkflow` 綁定到既有 `AdvisorWorkflow` 接點，掛上原稿留存與補充用語覆核。 |
| `line_advisor/api.py:27` | 匯入 `mount_combo`。 |
| `line_advisor/api.py:36`（基線） | 移除由上述型別取代的 `AdvisorLedger` 與 `AdvisorWorkflow` import。 |
| `line_advisor/api.py:196` | 用既有 `checked_case` 掛上兩個內部頁面。 |
| `line_advisor/cards.py:10` | 匯入結果卡按鈕掛勾。 |
| `line_advisor/cards.py:131` | 增加 `include_internal` 關鍵字參數。 |
| `line_advisor/cards.py:161` | 判斷此卡可帶內部入口。 |
| `line_advisor/cards.py:162` | 將簽章按鈕加入結果卡頁尾，再沿用 Flex 格式驗證。 |
| `line_advisor/webhook.py:192` | 推播路徑沿用純報告卡，內部入口由理專私聊的結果卡提供。 |

## 介面與保存

- `GET /deep-research/{case_id}` 顯示目前步驟，`POST` 儲存目前步驟。四步依序呼叫 Domain Alpha 的 `saveQuestion`、`saveChain`、`setAssumptions`、`saveAnswer`。資料放在 Advisor SQLite 同層的 `combo-deep/<case_id>/`，每案寫入序列化。公式鏈輸入可選原摘要的來源編號，也可明確標成使用者假設。自由文字結論由頁面附上公式結果。
- `GET /compliance/{case_id}` 顯示已核准摘要，搭配案件既有覆核收據和可用原稿。新的私聊案件把原稿一併寫入案件，已知合成範例可重播原稿，舊資料缺原稿時畫面會顯示可用的覆核紀錄。
- 兩條路由沿用各自的 15 分鐘簽章及案件核准檢查。到期後可按原確認卡重新取得同案件結果卡。只有理專私聊的已核准結果卡會帶內部入口，深度研究另要求摘要已有公司資料。
- A 的客戶稿及七天連結沿用自己的分享範圍。建立客戶卡或客戶頁時請使用已核准摘要與來源。若 A 有獨立的客戶卡呼叫 `result_card`，請帶入 `include_internal=False`。

## 離線驗證

```sh
make setup setup-line-research
make test
make demo-line-combo
```

整合重播從私聊結果卡走完客戶訊息稿、分享、七天連結、深度研究及合規對照，模型與 LINE 皆使用記錄器。
