# Domain Alpha

**把你在自己行業裡知道的事，變成一個可以用數字回答、可以和下一次財報對帳的投資問題。**

Domain Alpha 是一個 MCP 伺服器（也可以當命令列用）。把它接到 Claude 或 ChatGPT，對它說「幫我研究 NVDA」或「幫我研究 2330」，它會：

（支援美股與台股。）

1. 自動抓財報、股價、分析師預期、新聞，算出「不加任何看法」時最貼近財報的數字。
2. 用白話問你：你和這家公司是什麼關係、你親眼看到什麼是外面的人不知道的。
3. 帶你把那件事定義成一個核心問題，拆成幾個數字相乘或相加，算出答案與區間。
4. 告訴你：你的答案讓營收、每股盈餘偏離市場預期多少。這個偏離就是你的預期差。
5. 財報前把預測寫死，財報後自動對帳：你比市場準，還是市場比你準。

它不給買賣建議。判斷由你做，機械性的工作由程式做。

## 誰做什麼？

| 步驟 | 程式自動做 | 對話裡的 AI 做 | 你做 |
|---|---|---|---|
| 1 備料 | 抓財報（美股 SEC、台股含月營收）、股價、EPS 共識、新聞；算趨勢推估與區間 | 讀財報新聞稿，補上財測、分業務營收、法說提問主題 | 說你和這家公司的關係 |
| 2 核心問題 | 提供問題種子；所有計算、區間、最弱一步、反推市場隱含值 | 用白話一次問一題，把你的話整理成定義與算式 | 提問題、給你從經驗知道的數字 |
| 3 模型 | 營收 → 營業利益 → 每股盈餘；標出要你看的假設 | 解釋數字 | 確認標「要」的假設 |
| 4 估值 | 歷史倍數區間、河流圖、情境股價 | 說明位置 | 定倍數與機率 |
| 5 報告 | Markdown、HTML（含圖）、Excel 簡明損益表 | 唸重點 | 寫一句話的結論 |
| 6 對帳 | 填實際值、算誤差與 1／5／20 日股價報酬 | 帶你找出是哪一步錯 | 財報前給信心分數 |

## 三種用法

### 一、接到 Claude Desktop（在自己電腦上跑）

需要 [Node.js 20 以上](https://nodejs.org)。不用先下載這個專案，也不用任何帳號或金鑰。

打開 Claude Desktop 的設定 → 開發者 → 編輯設定檔，加入：

```json
{
  "mcpServers": {
    "domain-alpha": {
      "command": "npx",
      "args": ["-y", "domain-alpha-mcp"]
    }
  }
}
```

重開 Claude Desktop，對它說：「幫我研究 COST」。研究檔會存在 `~/DomainAlpha/`。

- 第一次啟動會先從 npm 下載，會比較久；之後直接用快取。
- Cursor 等其他支援 MCP 的工具，用同一組 `command` 與 `args`。

想改程式或固定版本，就把專案抓下來：

```bash
git clone https://github.com/zyaoceng/domain-alpha-mcp.git
```

```bash
npm --prefix domain-alpha-mcp install
```

`npm install` 會順便編譯。之後執行 `node domain-alpha-mcp/dist/cli.js connect`，它會印出已經填好路徑的設定。

也可以包成 Claude Desktop 的一鍵安裝檔（`.mcpb`）：專案裡已經有 `manifest.json`，build 之後在專案資料夾執行 `npx @anthropic-ai/mcpb pack`，把產生的檔案拖進 Claude Desktop 的設定 → 擴充功能。這個 manifest 還沒有實際打包驗證過，打包工具若回報欄位錯誤請照訊息修正。

想用還沒發佈到 npm 的最新版，把 `domain-alpha-mcp` 換成 `github:zyaoceng/domain-alpha-mcp`（需要 git，啟動時會先編譯）。

Claude Code：

```bash
claude mcp add domain-alpha -- npx -y domain-alpha-mcp
```

### 二、接到 ChatGPT 或 claude.ai（給家人用最方便）

ChatGPT 與 claude.ai 網頁版只接受網址形式的連接器，所以要把伺服器放到一台有網址的機器上。接好之後，使用者只要在手機或網頁上對話，不用裝任何東西。

本機先試：

```bash
npm run http
```

打開 `http://localhost:3333` 會看到說明頁，連接器網址是 `http://localhost:3333/mcp`。

用 Render 部署（不用自己管主機）：

1. 打開 `https://render.com/deploy?repo=https://github.com/zyaoceng/domain-alpha-mcp`，登入 Render。
2. 畫面會要你填 `DOMAIN_ALPHA_KEYS`：自己想一串 16 個字以上的英數字當金鑰，多個人用就用逗號分開。
3. 部署完成後，連接器網址是 `https://<你的服務名稱>.onrender.com/u/<金鑰>/mcp`。

- 設定在專案裡的 `render.yaml`。預設用免費方案：15 分鐘沒人用會休眠，喚醒約一分鐘；磁碟不保留，重啟後研究檔與帳本會清空。
- 要保留資料，照 `render.yaml` 裡的註解改成付費方案並掛上磁碟。

其他主機（任何能跑 Docker 或 Node 的都可以）：

```bash
docker build -t domain-alpha .
```

```bash
docker run -p 3333:3333 -v domain-alpha-data:/data -e PUBLIC_URL=https://你的網域 -e DOMAIN_ALPHA_KEYS=給媽媽的一串亂碼,給自己的另一串 domain-alpha
```

- 每個人用自己的網址：`https://你的網域/u/<金鑰>/mcp`。每把金鑰有獨立的研究檔與帳本。
- 金鑰是 8–64 個英數字、底線或連字號。設了 `DOMAIN_ALPHA_KEYS` 之後，只有清單上的金鑰能用。
- 金鑰寫在網址裡，等同密碼，不要公開貼出來。要開放給不認識的人用，請在前面加上正式的登入機制。
- claude.ai：設定 → 連接器 → 新增自訂連接器，貼上網址。
- ChatGPT（只能在網頁版新增）：打開 `chatgpt.com/plugins` → 按「＋」→ Add custom MCP server → 貼上網址，驗證方式選 No authentication。OpenAI 的說明寫的是 Business、Enterprise、Edu 方案可以完整使用，Pro 方案只能用讀取類的工具；其他方案沒有列出，請以你帳號裡實際看到的選項為準。
- 兩邊的選單名稱可能改版，原則都是「新增自訂 MCP 連接器、貼網址」。

報告與 Excel 會變成可以點開的連結（`/u/<金鑰>/files/...`）。

### 三、不用 AI，直接跑命令列

這是把流程裡能用程式做的部分一次跑完，不需要任何 Agent：

```bash
npx tsx src/cli.ts run NVDA
```

會印出下一季的數字、問題種子、還查不到的資料，並在 `~/DomainAlpha/NVDA/` 產出：

- `NVDA_deep_日期.html`：瀏覽器直接開的報告，含年度營收、季度營收、EV/Sales 河流圖。
- `NVDA_deep_日期.md`：同一份內容的 Markdown。
- `NVDA_簡明損益表.xlsx`：三個分頁（簡明損益表、營收模型、說明），四欄對帳（我的預估、賣方共識、公司財測、財報實際）。

產出的樣子可以直接看 [examples/COST](examples/COST) 與 [examples/2330](examples/2330)。

其他指令：

| 指令 | 用途 |
|---|---|
| `run <代號> preview` | 財報前預覽 |
| `run <代號> review` | 財報後對帳並出報告 |
| `accuracy <代號>` | 趨勢推估在這家公司過去有多準 |
| `lock <代號> --confidence 70` | 財報前把預測寫進帳本 |
| `reconcile [代號]` | 財報後填實際值、算股價報酬 |
| `ledger [代號]` | 看帳本與準度統計 |
| `auto [代號 ...]` | 例行更新：所有研究過的公司重跑一次，自動判斷要出預覽（財報前 10 天內）或對帳（財報已公布），並寫一份「研究摘要」 |
| `status` | 不連網，列出研究過的公司、下一次財報日、預測有沒有鎖定 |
| `connect` | 印出接到 Claude Desktop、Claude Code、ChatGPT 的設定 |
| `evidence <代號> --file x.json` | 記錄財測、共識等數字（格式見 [docs/輸入格式.md](docs/輸入格式.md)） |
| `segments <代號> --file x.json` | 記錄分業務營收 |
| `assume <代號> op_margin 1Q27 65 --unit pct --basis "原因"` | 放進自己的假設 |

build 之後可以用 `node dist/cli.js` 取代 `npx tsx src/cli.ts`。沒有下載專案也可以直接跑：`npx -y -p domain-alpha-mcp domain-alpha run NVDA`。

想每天自動更新、完全不開 AI：把 `auto` 排進系統排程。例如 macOS 或 Linux 的 crontab（每天早上 7 點）：

```text
0 7 * * * cd /絕對路徑/domain-alpha-mcp && node dist/cli.js auto >> "$HOME/DomainAlpha/auto.log" 2>&1
```

跑完會在工作區寫一份 `研究摘要_日期.md`：每家公司下一季的數字、和上次比變了什麼、離財報還有幾天、預測鎖了沒。

## 對話長什麼樣子？

第一步固定是「先看數字，再選題」。AI 只給事實，題目由你選，你選之前它不會往下做。

> 你：幫我研究 COST。
>
> AI：（照順序給你四段）
> 1. 財務指標與簡明損益表：最近幾季的營收、年增、毛利率、營業利益率、每股盈餘，以及下一季的起點與分析師預期。
> 2. 各部門的營收與獲利：每個部門的營收、占比、年增、營業利益率。
> 3. 上一季法說會，分析師問了什麼：照被問的次數排序，每個主題附一句代表性的提問。
> 4. 你要研究哪一個問題？A. 沿用分析師問最多的主題，選一個。B. 你自己注意到、覺得重要的問題。
>
> 你：我選 B。會員費漲價以後，停車場還是一樣難停，身邊沒有人退會，我想知道漲價有沒有傷到會員數。
>
> AI：我把它定義成：「漲價之後，付費會員數和續約率有沒有掉？」用「下一季會員費收入」來量，因為它等於會員數 × 平均費率；新開店帶來的會員不算漲價的效果。這樣定義對嗎？
>
> 你：對。
>
> ……（AI 把答案拆成幾個查得到的數字，每個數字標來源與上下限，程式算出答案的區間、最弱的一步，以及市場隱含的數字；你從經驗知道的數字，它會請你給最低、最可能、最高。）

- 第 2、3 段要靠對話裡的 AI 上網讀財報與法說會逐字稿後記錄；查不到的段落會照實寫「尚無資料」。
- 伺服器會擋住兩件事：你還沒選題，AI 就自己定題；以及 AI 拿別的題目冒充「分析師的主題」。
- 想確認你用的模型會不會照這個流程走，可以跑 `node scripts/eval-first-step.mjs <代號> <模型>`（需要 Claude Code 的 `claude` 指令）。

## 數字有多準？

詳細方法與數字在 [docs/準度.md](docs/準度.md)。重點：

| 預測什麼 | 做法 | 樣本外誤差（中位數） |
|---|---|---|
| 下一季營收 | 本工具的趨勢推估（回測選方法、加權） | 2.1% |
| 下一季營收 | 上一季 × 最近 4 季季增率平均 | 4.3% |
| 下一季每股盈餘 | 機械模型（營收 × 利益率…） | 18.7% |
| 下一季每股盈餘 | 分析師共識原值 | 8.7% |
| 下一季每股盈餘 | 共識 ×（1＋這家公司過去超出共識的中位數） | 5.0% |

樣本：40 家美股、每家最近 12 季（營收）或 4 季（每股盈餘），每次預測都只用當時已知的資料。

台股另外有月營收（20 家、160 次）：

| 當時知道什麼 | 季營收誤差（中位數） |
|---|---|
| 只有歷史走勢 | 6.8% |
| 已公布這一季 1 個月的營收 | 4.2% |
| 已公布 2 個月 | 2.2% |
| 已公布 3 個月 | 0.0% |

台股的季營收在財報前一個月就確定了，還不確定的是利潤率。

所以這個工具的預設是：

- 還沒放進你的看法時，每股盈餘等於「共識加上慣例超出幅度」，營收依序用已公布的月營收（台股）、賣方共識、公司財測加慣例、趨勢推估。
- 你改任何一個假設，數字才會偏離；報告會寫出偏離幾 %。
- 趨勢推估另外列出，當獨立對照，不混進去。

這樣做的理由：機械模型的雜訊不會被誤認成「我看得比市場準」。

## 資料從哪裡來？有什麼限制？

| 資料 | 來源 | 需要設定嗎 |
|---|---|---|
| 美股季度財報（營收、營業利益、淨利、EPS、股數、現金、負債） | SEC EDGAR 結構化資料 | 不用 |
| 台股季度財報、月營收 | FinMind 開放資料（整理自公開資訊觀測站） | 不用；用量大時可設 `FINMIND_TOKEN` |
| 股價 | Yahoo Finance 圖表資料 | 不用 |
| 美股 EPS 共識、過去四季實際與共識 | Nasdaq.com 公開頁面 | 不用 |
| 新聞標題 | Google News RSS | 不用 |
| 營收共識 | Alpha Vantage | 選配：`ALPHAVANTAGE_API_KEY`（免費申請） |
| 公司財測、分業務營收、法說提問 | 財報新聞稿與逐字稿 | 由對話裡的 AI 讀了之後用工具記錄，或自己用命令列記錄 |

限制：

- 美股只支援向 SEC 申報 10-Q／10-K 的公司；外國發行人（20-F，例如 ADR）還沒有接。
- 台股支援上市與上櫃公司（輸入 2330 或 2330.TW）；ETF 沒有財報，不支援。
- 台股沒有免費的分析師共識來源，也沒有調整後每股盈餘的概念；每股盈餘用財報的基本每股盈餘。
- 台股的財報公布日用法定期限估計（第一季 5/15、第二季 8/14、第三季 11/14、年度隔年 3/31），實際日期請看公司公告。
- SEC 的結構化資料比財報新聞稿晚幾天到幾週。這段期間可以用 `record_evidence` 先記錄新聞稿上的實際值。
- 調整後每股盈餘是用「公布的調整後 EPS − GAAP EPS」的中位數推算的，屬於推論。
- Yahoo、Nasdaq、FinMind 的資料是公開介面，不是正式的資料授權；抓不到時報告會寫「尚無資料」，不會硬填。
- SEC 要求自動化工具表明身分。預設用通用名稱可以讀結構化資料；想讓工具讀公司代號官方清單，請設 `SEC_USER_AGENT="你的名字 你的信箱"`。

## 設定

| 環境變數 | 用途 | 預設 |
|---|---|---|
| `DOMAIN_ALPHA_HOME` | 研究檔放哪裡 | `~/DomainAlpha` |
| `SEC_USER_AGENT` | 向 SEC 表明身分的字串 | 通用名稱 |
| `ALPHAVANTAGE_API_KEY` | 美股營收共識 | 不使用 |
| `FINMIND_TOKEN` | 台股資料的用量上限較高 | 不使用 |
| `PORT`、`HOST`、`PUBLIC_URL` | HTTP 模式 | 3333、127.0.0.1、`http://localhost:3333` |
| `DOMAIN_ALPHA_KEYS` | HTTP 模式允許的金鑰（逗號分隔） | 不限制 |

研究檔全部是一般檔案：`case.json`（你的問題、算式、假設、記錄的數字）、`ledger.json`（帳本）、報告與 Excel。想放進筆記軟體（例如 Obsidian），把 `DOMAIN_ALPHA_HOME` 指到筆記庫裡的一個資料夾就可以，不需要外掛。

## 隱私

- 伺服器不含任何語言模型，也不會把你的研究內容送到任何地方；它只對外抓公開資料。
- 你說的話由你用的 Claude 或 ChatGPT 處理；存下來的研究檔在你自己的電腦（或你自己部署的主機）上。
- 對外請求只帶公司代號與通用的程式名稱，不帶你的個人資料。

## 18 個工具

`research_start`、`save_company_primer`、`record_evidence`、`set_segments`、`record_call_topics`、`save_user_edge`、`define_core_question`、`build_equation_chain`、`set_assumptions`、`get_model`、`set_valuation`、`save_answer`、`generate_report`、`lock_prediction`、`reconcile`、`ledger`、`check_accuracy`、`list_research`。

對話端只要先呼叫 `research_start`，之後每個工具的回傳都會附上「給助理」的下一步，照著做就能把使用者帶完。

## 開發

```bash
npm run typecheck
```

```bash
npm test
```

```bash
npm run backtest
```

- `scripts/backtest-basket.ts`：40 檔營收回測，`-- --grid` 可以掃參數。
- `scripts/backtest-eps.ts`：每股盈餘三種做法的比較。
- `scripts/backtest-tw.ts`：台股用月營收推季營收的準度。
- `scripts/mcp-smoke.ts`：用真正的 MCP 客戶端跑完整流程。
- 程式結構：`src/core/`（不含語言模型的引擎）、`src/mcp/`（工具與引導文字）、`src/cli.ts`。

## 之後可以做的事

- 台股的分析師共識與法說會日期。
- 設了 `SEC_USER_AGENT` 之後自動讀財報新聞稿，抓財測與分業務營收。
- 英文版報告。
- 正式的登入機制，讓伺服器可以公開給不認識的人用。

## English

Domain Alpha is an MCP server (and a plain CLI) that turns what you know from your own industry into one quantified question about a listed company, then checks it against the next earnings report.

- Give it a ticker (US filers such as `NVDA`, or Taiwan codes such as `2330`). It pulls financial statements, prices, analyst EPS expectations and news with no API key.
- With no view from you, the numbers equal the best mechanical predictor we could backtest: consensus EPS times the company's usual beat (median error 5.0% vs 8.7% for raw consensus, 40 US companies), and for Taiwan the quarter's revenue from published monthly revenue (error about 0% once three months are out).
- Your own observations enter through a chain of numbers (`build_equation_chain`); the server does all arithmetic, finds the weakest step, and back-solves what the market implies.
- Before earnings you lock the prediction; after earnings `reconcile` fills in actuals and stock returns.
- Quick start: add `"command": "npx", "args": ["-y", "domain-alpha-mcp"]` to your MCP client config (Claude Desktop, Claude Code, Cursor). Or clone the repo, run `npm install` (it builds), and `node dist/cli.js connect` prints the config, including the HTTP mode used by ChatGPT and claude.ai.
- Tool output and reports are currently written in Traditional Chinese; the chat model translates on the fly.
- It is a research tool, not investment advice.

## 授權與聲明

MIT 授權。公司代號對照表來自 SEC 公開資料（經 [sec-cik-mapper](https://github.com/jadchaar/sec-cik-mapper) 整理）。

這是整理你自己判斷的研究工具，不是投資建議；所有數字都可能有錯，請自行查證。
