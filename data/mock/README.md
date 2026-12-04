# 模擬金融資料

產生器只使用 Python 3 標準函式庫和固定亂數種子。帳戶與交易 ID 使用 `MOCK-` 前綴，分數、時間、分類與金額由亂數產生。每個帳戶的信用分數在其交易列中相同。時間使用 UTC，金額為整數新台幣。資料完全由程式產生，未讀取任何實際帳戶或交易。

在專案根目錄執行下列指令，將 CSV 存到已排除在 Git 之外的目錄。預設種子是 `55`，三個帳戶各兩筆交易，對應已附的 [sample.csv](sample.csv)。用相同的 Python 版本、種子及參數可產生一模一樣的檔案。

```sh
mkdir -p data/mock/generated
python3 data/mock/generate.py --seed 55 --accounts 3 --transactions-per-account 2 > data/mock/generated/transactions.csv
```
