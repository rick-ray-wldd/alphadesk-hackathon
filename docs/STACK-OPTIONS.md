# 黑客松技術選項

等主題和 demo 流程確定，隊伍再依熟悉度、演示方式與 AWS 競賽帳號提供的權限選。下列難度以黑客松時間內完成為準。所有方案均可在本機起步，只有在正式確認可用的非公開網路與服務權限後，才評估部署。

| 選項 | 適合 | 優點 | 代價 | 部署難度 |
| --- | --- | --- | --- | --- |
| **Python FastAPI + React** | 有較多資料處理、信用規則或模型實驗 | 可直接用 Python 處理資料。React 與 API 分工清楚，可各自開發。需要 AI 再由後端呼叫 Bedrock。 | 前後端各有一套依賴，需約定 API 格式，也要處理跨來源或代理設定。 | **中**。本機跑兩個程序。若上 AWS，可將靜態前端與 API 放在只供隊伍存取的主機，或把 API 接到私有 API Gateway 與 Lambda。 |
| **Next.js 全端** | 主流程是表單、儀表板或互動 demo | 一個 TypeScript 專案就能串起 UI 和伺服器端路由。需要時由伺服器端呼叫 Bedrock、DynamoDB 或 S3。 | 複雜的批次資料處理可能得另寫腳本。要清楚區分瀏覽器與伺服器能存取的設定。 | **低至中**。可用單一本機程序跑 demo。若上 AWS，用只供隊伍存取的執行環境，另外確認服務角色權限。 |
| **本機前端 + AWS Lambda / DynamoDB** | 核心是少數 API 操作、事件或紀錄查詢 | 分別用 Lambda 執行、DynamoDB 存紀錄。需要檔案時加私有 S3，需要 AI 時才加 Bedrock。 | 資料索引、IAM、私有網路與前端存取路徑都要先想清楚。有些權限可能需要主辦開放。 | **中至高**。Lambda 可搭配私有 API Gateway。先確認 demo 裝置能從隊伍允許的網路連到私有端點。 |

用同一份模擬 CSV 比較方案。如果主要風險是資料邏輯，先試 FastAPI。主要風險是 UI 整合，就先試 Next.js。主題確定需要事件觸發或雲端資料存取時，再比較 Lambda 方案。

[FastAPI](https://fastapi.tiangolo.com/) · [React](https://react.dev/) · [Next.js](https://nextjs.org/docs) · [AWS Lambda](https://docs.aws.amazon.com/lambda/latest/dg/welcome.html) · [DynamoDB](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Introduction.html) · [API Gateway 私有 REST API](https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-private-apis.html)
