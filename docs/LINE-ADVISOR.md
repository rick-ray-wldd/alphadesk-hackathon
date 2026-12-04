# LINE 理專研究助手｜本機交接

## 離線驗收

```sh
make test
make demo-line-offline
make demo-line-research
make demo-line-combo
make prepare-line-rich-menu
make serve-line-offline
```

在已安裝專案依賴的環境執行。`make demo-line-offline` 從空 SQLite 發送有簽章的假 LINE 事件，並輸出 `.line-state/offline-receipts.json`。`make serve-line-offline` 在 [本機預覽](http://127.0.0.1:8790/) 提供可點的 Flex 卡。正式與離線服務都只綁 `127.0.0.1`，預設連接埠為 `8790`，可用 `LINE_ADVISOR_PORT` 覆寫。預覽每次啟動使用暫存資料庫。Rich menu PNG 由 macOS Swift 依三格定義產生為 `.line-state/rich-menu.png`。

`make demo-line-offline` 保留原先的合成台積電情境。`make demo-line-research` 用錄製的模型回應重播 AVGO 財報研究和光通訊產業背景，市場資料讀自快照。這個重播不讀鑰匙圈，也不連網。需要可點擊的預覽時，可在空閒連接埠執行 `LINE_ADVISOR_PORT=8791 .venv/bin/python -m line_advisor.api --recorded-research`，再開啟 `http://127.0.0.1:8791/`。可輸入「AVGO 最近兩季營收怎麼變化？也想知道客製 ASIC 的產業背景。」或「可插拔光模組和 CPO 在供應鏈上有什麼差別？」

## 開放研究與來源

- 成員可用自然語言發問。一次分析至多兩家 Domain Alpha 支援的上市公司，也可單獨詢問有機體報告涵蓋的產業。定量欄位取自 Domain Alpha CLI 的財報、月營收、最近可得收盤價或共識。工具沒有對應資料時，摘要會明示資料不足。
- 可直接輸入「聯發科」、「發哥」、「台積」、「輝達」或 `2454.TW`。若名稱有相近的公司，LINE 會提供最多三個可點選候選。台股名稱來自 2026-12-03 下載的官方快照，證交所出表日期為 2026-12-02，櫃買中心為 2026-12-03。[證交所名錄](https://openapi.twse.com.tw/v1/opendata/t187ap03_L) · [櫃買中心名錄](https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O)
- Sonnet 5.5 先辨識代號，再從有出處的工具值選出事實與比較。規則逐字比對數值、來源和單位，驗證比較關係並擋掉推薦或保證獲利的說法。規則通過後由 OpenAI 做第二道覆核。鑰匙圈沒有 `fintech-openai-key` 時使用 Claude Haiku 5.5，卡片與報告會顯示「同一家 Anthropic」。[Anthropic Messages API](https://platform.claude.com/docs/en/api/messages/create) · [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)
- 工具或模型逾時時可使用 `2330`、`2454`、`2317`、`NVDA`、`AVGO` 的收錄快照。卡片與報告顯示快照時間。模型逾時改用快照時，介面會顯示實際完成的覆核。快照可用 `.venv/bin/python -m line_advisor.domain_alpha` 更新。錄製回應中的數字必須隨快照更新後重新對帳。
- 有機體知識庫來自經同意使用的 HTML、PDF 和 Markdown 報告正文。卡片與報告標示「有機體研究報告集（zyaoceng，主題名稱，日期）」並連回報告集。報告正文只提供產業背景，財報數字只採 Domain Alpha。所有摘要固定顯示「本摘要不構成投資建議」。[有機體研究報告集](https://zyaoceng.github.io/organism/) · [文字快照來源](../data/organism-reports/README.md)

## 預測鎖定與財報對帳

Ray 核准摘要時，AlphaDesk 會鎖定其中已通過覆核、月底尚未過期的美股季度 EPS 市場共識。卡片會顯示鎖定值，稽核頁會保留原值、期間、來源、鎖定時間與收據指紋。只有歷史財報或產業背景的摘要照常發布，並顯示「未鎖定預測」。

財報公布後，Ray 可在原聊天室輸入 `對帳 AVGO 2027-01`。在預設的群組標註模式須先 @ 官方帳號。對帳採 Domain Alpha 取得的同期間 Nasdaq／Zacks 實際 EPS，並要求公布日期晚於鎖定日。來源缺資料時會保留鎖定等待下次對帳。對帳卡會列出鎖定值、實際值、誤差和兩者來源。對帳使用原事件回覆，不會另發推播。

準確率以 EPS 帳本 MAPE（平均絕對百分比誤差，越低越準）及期數呈現。同一聊天室同一股票的每個財報期，只計入該期已對帳且最早鎖定的一筆。實際 EPS 為零時不計百分比。另列 Domain Alpha `check_accuracy` 的營收歷史回測 MdAPE（絕對百分比誤差中位數）。未滿 12 期的 EPS 帳本會標示樣本不足。目前鎖定與對帳範圍是可核驗的美股季度 EPS 共識。

Ray 可在正式 LINE 直接輸入 `模擬公布 AVGO`，重播固定的 2027-01 EPS 情境。若要拍下人工核准，先送 `模擬預測 AVGO`，點「確認提供摘要」後再送 `模擬公布 AVGO`。兩種方式都在原聊天室回覆，群組的預設標註規則照常適用。每次新訊息可重播，同一 webhook 重送會沿用既有收據。卡片和稽核頁都標示「模擬」。所有模擬記錄儲存在 `.line-state/live-simulation.sqlite3`，與真實準確率隔離。 [三分鐘口白與點擊](DEMO-SCRIPT-LINE.md)

離線重播可直接執行 `.venv/bin/python -m line_advisor.demo --reconcile`，輸出 `.line-state/reconciliation-receipts.json`。可點擊的離線預覽可用 `LINE_ADVISOR_PORT=8791 .venv/bin/python -m line_advisor.api --reconcile-demo`，輸入「AVGO 2027 年 1 月季末的 EPS 共識是多少？」並按確認，再輸入「模擬公布 AVGO」。正式 LINE 的模擬與離線預覽都使用同一份固定公布資料。

## 預估成績單與團隊研究清單

點結果卡右下的「AlphaDesk 預估紀錄」可開啟同一聊天室的成績單。每檔股票的每個已對帳財報期計一次，誤差中位數使用同一期最早鎖定且實際值非零的絕對百分比誤差。可計算樣本少於三筆時會標示「樣本不足」。成績單逐筆保留鎖定值、實際值、誤差、日期、來源和重複對帳。Domain Alpha 的營收歷史回測有資料時另外顯示。

同一聊天室再次研究同一檔股票時，結果卡會提示前次研究的日期、發問者代號和鎖定值。點提示可檢視原聊天室已核准的研究；私聊的「我的研究清單」只顯示私聊案件。頁面只列發問者代號。真實及模擬的清單與成績單各自呈現，模擬內容明示「模擬」。兩種連結分別簽署，有效 15 分鐘，持有有效連結者可在瀏覽器開啟原聊天室的對應頁。

執行 `.venv/bin/python -m line_advisor.demo --activity`，可重播群組兩次研究 AVGO、模擬公布、點成績單與團隊研究清單。

## 理專交接與客戶晨報

- Ray 私訊輸入 `交接 2454`，會收到一張交接卡和七天有效的簽章頁，內容取自該股票在自己私聊的已核准研究。輸入 `交接 群組` 可交接先前核准過的群組。若有多個群組，先點選匿名群組代號。頁面是一份固定快照，列出研究、發問者代號、鎖定值、對帳狀態及待追蹤事項。持有連結的接手理專可在瀏覽器開啟。
- LINE 原生分享由理專在選人畫面完成。實際轉傳後，Ray 可對照交接頁上的案件代號，在私訊輸入 `已發 <案件代號>`。新產生的交接頁會將這筆列為已確認轉傳，只附研究摘要與仍可使用的原客戶連結。取用交接頁不會延長原客戶連結的期限。
- Ray 私訊輸入 `晨報`，會收到台北當日的合成客戶待辦。五位合成代號的債券到期、基金配息及 KYC 日期按 fixture 的演示日計算。持股的財報公布日與新對帳回訪採私聊同模式帳本的已核實日期，季度區間本身不代表公布日。沒有當日紀錄時，卡片會照實標示。

## 群組與多人聊天室

- `make serve-line` 預設 `LINE_GROUP_MODE=mention`。群組（`group`）或多人聊天室（`room`）成員須用 LINE 的 @ 功能標註官方帳號，才會觸發回覆。總控可用 `LINE_GROUP_MODE=all make serve-line` 讓成員直接發問。兩種模式都用原事件的 reply token 在同一個聊天室回覆。[LINE 群組文件](https://developers.line.biz/en/docs/messaging-api/group-chats/) · [官方帳號被標註的 webhook](https://developers.line.biz/en/docs/messaging-api/receiving-messages/#webhook-when-a-message-including-a-mention-to-a-bot-is-sent)
- 確認卡只能在原聊天室由 Ray 核准，postback 的 `source.userId` 必須等於鑰匙圈裡的 Ray userId。LINE 的群組與多人聊天室來源文件只列出訊息事件會帶 userId。若實機的確認事件沒有帶 userId，按卡會顯示「只有理專本人能核准」並留收據，即使實際按卡的人是 Ray。[LINE Webhook 來源欄位](https://developers.line.biz/en/reference/messaging-api/nojs/#source-group)
- 分派收據與稽核頁顯示聊天室內的發問者代號。發問事件若缺 userId，改用該次事件的代號。案件資料與收據均不保留原始 userId、顯示名稱或聊天室 ID。官方帳號加入與離開只寫收據。推播仍預設關閉，啟用後須由 Ray 核准才會送給 Ray。

## 全接測試版入口

`LINE_FULL_LAB=off` 是預設，`全接：` 訊息不回覆。總控可用 `LINE_FULL_LAB=on make serve-line` 啟用。Ray 在一對一 LINE 私聊輸入 `全接：AVGO 最近一季營收？`，8790 會把問題交給 `127.0.0.1:8791` 的 lab 研究端點。其他好友或群組使用這個前綴時會收到「此功能尚未開放」。

LINE 文字卡標示「全接測試版（內部）」，只顯示能對回 lab 資料來源的事實與核對過的產業背景。估值或情境試算顯示「請到 lab 查看」。lab 連不上、超時或回傳錯誤時，原聊天室會收到「全接測試版暫時無法使用」。8790 只轉交問題本身，計費由 lab 處理。設定關閉後，展示版的研究、核准和對帳仍可照常使用。

## 客戶摘要與分享

Ray 核准後，AlphaDesk 會用同一筆 LINE 回覆送出結果卡與一則可直接轉傳的客戶訊息稿。點結果卡的「分享給客戶」會開啟 LINE 的選人畫面，由點擊者挑選對象並送出。訊息稿附的客戶版連結從核准起有效七天，持有有效連結即可讀取摘要、來源與免責文字。正式模式與錄製研究預覽都可操作這個流程。 [LINE 分享連結](https://developers.line.biz/en/docs/messaging-api/using-line-url-scheme/#sharing-text-with-friends)

## 深度研究與合規對照

在 Ray 的一對一聊天核准 AVGO 研究後，結果卡也會出現「深度研究」與「合規左右對照」。兩個連結各自簽署，有效 15 分鐘。按原確認卡可再取得內部連結，七天的客戶連結會沿用原截止時間。

深度研究依序填寫核心問題、選擇公式與兩筆來源、登錄假設、保存答案。選用原摘要的數值時，表單會顯示 Domain Alpha 原值與來源。手填試算值會標為「使用者假設」。合規對照左側顯示有留存的原稿並劃線，右側顯示已核准的摘要、來源與免責文字，頁尾可核對覆核紀錄。

先完成 `make setup-line-research`，再執行 `make demo-line-combo`。同一次離線重播會核對客戶訊息稿與七天連結，完成深度研究四步，再檢查合規對照的劃線與來源。

## 總控接手正式 LINE

1. 正式模式從 macOS 鑰匙圈讀取 `fintech-line-token`、`fintech-line-secret`、`fintech-line-ray-user-id`、`fintech-llm-key`。`fintech-llm-key` 是 Anthropic API 金鑰。獨立覆核若使用 OpenAI，金鑰另存在 `fintech-openai-key`。Ray 可在 LINE Developers Console 打開該 Messaging API channel，前往 **Basic settings**，捲到最下方找到 **Your user ID** 並存入對應的鑰匙圈項目。送給研究模型的資料只包含問題文字和查核證據，原始 userId 及對話文字不寫入案卷或收據。[LINE 取得自己的 user ID](https://developers.line.biz/en/docs/messaging-api/getting-user-ids/)
2. 用 Node.js 20 以上執行 `make setup-line-research`，建置 `vendor/` 下保留 MIT 授權與署名的 Domain Alpha。由總控執行 `make serve-line`，確認 `line-demo.raytsai.dev` 轉往 `http://127.0.0.1:8790`。有覆寫 `LINE_ADVISOR_PORT` 時，通道的目標需一致。Webhook 路徑是 `/line/webhook`。報告與稽核連結各自簽署且有效 15 分鐘。服務關閉存取日誌。通道或代理若有存取紀錄，排除查詢字串和 webhook 內容。[LINE 簽章驗證](https://developers.line.biz/en/docs/messaging-api/verify-webhook-signature/) · [Domain Alpha 授權與版本](../vendor/domain-alpha-mcp/UPSTREAM.md)
3. 確認 Ray 同意實際收到推播且總控放行後，再改用 `.venv/bin/python -m line_advisor.api --live --allow-ray-push` 啟動。推播目的地固定是鑰匙圈的 Ray userId。以一個新案件測試，按卡一次才會送出。傳輸端接受請求會記成一筆收據。 [LINE 重試鍵](https://developers.line.biz/en/docs/messaging-api/retrying-api-request/)
4. 執行 `.venv/bin/python -m line_advisor.rich_menu --dry-run` 預覽建立三格選單和上傳圖片的兩個 POST。第二個請求會使用第一個回傳的 `richMenuId`。此模式只列印計畫，無須先產生圖片。取得 Ray 授權後，總控可用 `--create-unlinked --coordinator-approved` 建立未連結的選單並上傳圖片，腳本會回傳選單 ID。是否對 Ray 帳號啟用，另由總控處理。 [LINE Rich menu 說明](https://developers.line.biz/en/docs/messaging-api/using-rich-menus/)

## 路徑

| 路徑 | 用途 |
| --- | --- |
| `POST /line/webhook` | 用原始 body 驗證 `X-Line-Signature`，錯誤或缺少即回 401。支援 Ray 私聊，以及依群組模式接收的群組與多人聊天室事件。 |
| `GET /audit/<case>` | 從確認卡或稽核卡開啟。展示發問者代號、來源、覆核、核准人與時間、指紋及推播紀錄。 |
| `GET /report/<case>` | 核准後的理專研究摘要，使用報告專用的簽署連結。 |
| `GET /customer/<case>` | 使用客戶版專用簽章，從核准起有效七天。頁面只提供發布摘要、引用來源與免責文字。 |
| `GET /scorecard/<case>` | 原聊天室和原模式的簽章成績單，列出所有已對帳預估。 |
| `GET /research-history/<case>` | 原聊天室和原模式的簽章研究清單，只顯示已核准案件。 |
| `GET /handoff/<handoff>` | 七天有效的簽章交接快照，只讀取 Ray 私訊建立的那一份。 |
| `GET/POST /deep-research/<case>` | Ray 一對一聊天的簽章入口。檢視並儲存四步研究。 |
| `GET /compliance/<case>` | Ray 一對一聊天的簽章入口。檢視原稿與已核准摘要的對照。 |
| `GET /` | 本機離線模式的假 LINE 預覽，正式模式不註冊。 |

[三分鐘口白與點擊](DEMO-SCRIPT-LINE.md)
