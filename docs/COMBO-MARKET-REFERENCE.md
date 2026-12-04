# AlphaDesk 同業倍數參考

這是寫手 B 在 `4a630da` 的後續提交。理專在已核准案件的深度研究頁點公司代號旁的「估值參考」，即以同一個案件簽章開啟資料表。名單涵蓋 2330、2454、2317、NVDA、AVGO，每組 3 至 4 檔同業，分類理由、來源和查核日期保存在 [同業清單](../line_advisor/fixtures/market-reference-peers.json)。

## 數字口徑

- 所有公司使用原生 `buildValuationHistory`。本益比使用原生 P/E 及近四季 EPS。股價營收比以原生市場市值除以近四季營收，歷史序列以原生每股營收除入日線價格。取樣區間從 2023 年開始，標出有效樣本日期。
- 目前值使用最近一筆日線價格。每個目前值、區間端點與百分位都帶計算日期、財報期末、資料可用日及來源。台股的財報可用日沿用 Domain Alpha 的法定期限估算，基本 EPS 與股數採 Domain Alpha 的台股口徑。
- 股價幣別不一致、近四季財報缺漏、EPS 或股數無法支援計算時，該欄顯示資料不足。歷史序列需要至少 20 個有效觀測點，短期間資料仍可用於目前值。
- 讀取只使用 Domain Alpha 市場資料。離線測試的合成數字有明確標記。

## 整合掛勾

- `line_advisor/api.py:196` 把現有離線模式帶入 `mount_combo`。分析頁的 GET 將 `reference` 限制在同一個簽章案件的公司清單內。
- `line_advisor/research.py` 匯入多倍數參考的攔截規則，並接到既有 `RECOMMENDATION`。A 的客戶訊息稿和七天頁從同一套 `review_draft` 與 `combo_policy.flagged` 驗證輸出。
- 合併後在 `line-advisor` 執行 `make demo-line-combo`。回放會同時核對七天客戶頁、客戶訊息稿、深度研究及私有同業表；B 分支的 `.venv/bin/python -m line_advisor.combo_replay` 也可直接驗證理專頁。
