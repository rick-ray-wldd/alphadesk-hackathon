# 競賽 AWS 使用守則

- 只開競賽當下需要的服務。開之前先記下服務、區域和用途，收工時可以照清單逐個找回來。
- AWS 服務、資料庫、儲存和 API 都保持非公開。RDS 關閉公開存取，S3 開啟全部四項 Block Public Access，並檢查 bucket policy 沒有公開授權。[S3 官方說明](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html)
- 只上傳模擬資料。個資、客戶資料與真實交易資料不得上傳。提交或上傳 GitHub 前先掃描憑證與敏感資料。
- 需要 Bedrock 時，只授權並呼叫目前要用的一個模型。應用程式設定每分鐘請求上限、並行上限和輸出 token 上限。遇到節流時採有限次退避重試。[Bedrock 配額說明](https://docs.aws.amazon.com/bedrock/latest/userguide/quotas.html)

## 每天收工前檢查一次，資源用完就關

- [ ] **EC2**　停止用完的執行個體。確認是否仍有不需要的 EBS 磁碟、快照或公有 IPv4，這些可能繼續計費。[EC2 停止與啟動](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/how-ec2-instance-stop-start-works.html)
- [ ] **SageMaker**　停止不用的 notebook、Studio 執行中的應用和訓練工作。即時推論端點用完且備份完成後刪除。[SageMaker 各資源關閉方式](https://docs.aws.amazon.com/sagemaker/latest/dg/sm-shut-down-resources-per-feature.html)
- [ ] **RDS**　停止不用且支援停止的資料庫。停止期間儲存仍可能計費。不支援停止且確定不再使用的競賽資料庫，先驗證備份再刪除。[RDS 停止說明](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_StopInstance.html)
- [ ] **S3、Lambda、Bedrock**　確認 S3 仍禁止公開存取，停掉用完的 Lambda 排程或觸發器，結束背景模型呼叫，確認沒有持續重試。
- [ ] **查區域與費用**　巡一遍隊伍用過的區域。若有帳單權限，查看費用是否有異常。有人明天還要用的資源，記下負責人和何時會關。
