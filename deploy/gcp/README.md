# Auto Apply — GCP 雲端手動部署手冊（方案 A）

本手冊採用 **GCP 全 Serverless 方案 A**，所有資源預設部署於 **`asia-east1`（台灣彰化）**，以達成最低網路延遲、套用 Tier 1 免費額度，並在搭配 Google AI Pro 每月 US\$10 GCP Credit 時維持實付 **US\$0 / 月**。

---

## 一、前置準備與環境變數

請先確認本機已安裝並登入 `gcloud` CLI（建議在專案根目錄執行以下指令）：

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="asia-east1"
export AR_REPO="auto-apply"
export QUEUE_NAME="auto-apply-queue"
export WEB_SERVICE="auto-apply-web"
export WORKER_JOB="auto-apply-worker"

# 你的 Google 登入帳號（IAP 白名單）與寄信設定
export ALLOWED_EMAIL="you@gmail.com"
export SMTP_USER="you@gmail.com"

gcloud config set project "${PROJECT_ID}"
```

---

## 二、啟用必要 GCP APIs

> **AI Studio 專案前置提醒 (`gen-lang-client-*`)**：若使用 Google AI Studio 自動建立的新專案，並以 Service Account 執行部署，需先以個人 Google 帳號在 GCP Console 手動啟用一次 **Service Usage API (`serviceusage.googleapis.com`)**，後續 `gcloud services enable` 才可順利執行。

```bash
gcloud services enable \
  cloudresourcemanager.googleapis.com \
  iam.googleapis.com \
  run.googleapis.com \
  cloudtasks.googleapis.com \
  firestore.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  iap.googleapis.com \
  cloudbuild.googleapis.com
```

---

## 三、建立基礎設施資源

### 1. Artifact Registry 與自動清理規則（保留最新 2 版）

```bash
gcloud artifacts repositories create "${AR_REPO}" \
  --repository-format=docker \
  --location="${REGION}" \
  --description="Auto Apply container images"

gcloud artifacts repositories set-cleanup-policies "${AR_REPO}" \
  --location="${REGION}" \
  --policy=deploy/gcp/ar-cleanup-policy.json \
  --no-dry-run
```

### 2. Firestore (Native Mode)

```bash
gcloud firestore databases create \
  --location="${REGION}" \
  --type=firestore-native
```

### 3. Cloud Tasks Queue（防重複執行：`max-attempts=1`）

```bash
gcloud tasks queues create "${QUEUE_NAME}" \
  --location="${REGION}" \
  --max-attempts=1 \
  --max-concurrent-dispatches=5
```

### 4. Secret Manager（Gmail 應用程式密碼）

至 Google 帳戶 →「安全性」→「兩步驟驗證」→「應用程式密碼」產生 16 碼寄信密碼後存入 Secret Manager：

```bash
printf '%s' "YOUR_GMAIL_APP_PASSWORD" | gcloud secrets create auto-apply-smtp-password \
  --data-file=- \
  --replication-policy="user-managed" \
  --locations="${REGION}"
```

> **版本控管提醒**：Secret Manager 每月前 6 個啟用版本免費；日後更新密碼時請記得銷毀舊版本。

---

## 四、建立 3 個最小權限 Service Accounts 與 IAM 授權

```bash
export WEB_SA="auto-apply-web-sa@${PROJECT_ID}.iam.gserviceaccount.com"
export INVOKER_SA="auto-apply-tasks-invoker-sa@${PROJECT_ID}.iam.gserviceaccount.com"
export WORKER_SA="auto-apply-worker-sa@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud iam service-accounts create auto-apply-web-sa --display-name="Auto Apply Web UI SA"
gcloud iam service-accounts create auto-apply-tasks-invoker-sa --display-name="Auto Apply Cloud Tasks Invoker SA"
gcloud iam service-accounts create auto-apply-worker-sa --display-name="Auto Apply Worker Job SA"

# 1. Web UI SA：讀寫 Firestore、建立/刪除 Cloud Tasks
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${WEB_SA}" --role="roles/datastore.user"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${WEB_SA}" --role="roles/cloudtasks.enqueuer"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${WEB_SA}" --role="roles/cloudtasks.taskDeleter"

# 允許 Web UI SA 在建立 Cloud Task 時代表 Tasks Invoker SA 簽發 OAuth Token
gcloud iam service-accounts add-iam-policy-binding "${INVOKER_SA}" \
  --member="serviceAccount:${WEB_SA}" \
  --role="roles/iam.serviceAccountUser"

# 2. Worker SA：讀寫 Firestore 與讀取 SMTP Secret
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${WORKER_SA}" --role="roles/datastore.user"
gcloud secrets add-iam-policy-binding auto-apply-smtp-password \
  --member="serviceAccount:${WORKER_SA}" \
  --role="roles/secretmanager.secretAccessor"
```

---

## 五、建置並推送容器映像檔至 Artifact Registry

可使用本機 Docker 或透過 Cloud Build 建置雙目標映像（`--target web` 與 `--target worker`）：

### 方式 A：使用本機 Docker 建置與推送

```bash
gcloud auth configure-docker "${REGION}-docker.pkg.dev"

export WEB_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/web:latest"
export WORKER_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/worker:latest"

docker build --platform linux/amd64 --target web -t "${WEB_IMAGE}" .
docker push "${WEB_IMAGE}"

docker build --platform linux/amd64 --target worker -t "${WORKER_IMAGE}" .
docker push "${WORKER_IMAGE}"
```

### 方式 B：使用 Cloud Build 雲端建置（免本機 Docker）

```bash
export WEB_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/web:latest"
export WORKER_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/worker:latest"

cat << 'EOF' > /tmp/cloudbuild-auto-apply.yaml
steps:
  - name: "gcr.io/cloud-builders/docker"
    args: ["build", "--target", "web", "-t", "${_WEB_IMAGE}", "."]
  - name: "gcr.io/cloud-builders/docker"
    args: ["build", "--target", "worker", "-t", "${_WORKER_IMAGE}", "."]
images:
  - "${_WEB_IMAGE}"
  - "${_WORKER_IMAGE}"
EOF

gcloud builds submit . \
  --region="${REGION}" \
  --config=/tmp/cloudbuild-auto-apply.yaml \
  --substitutions="_WEB_IMAGE=${WEB_IMAGE},_WORKER_IMAGE=${WORKER_IMAGE}"
```

---

## 六、部署 Cloud Run Job (`worker`) 與 Cloud Run Service (`web`)

### 1. 部署 Worker Job（2 vCPU / 2 GiB / `--max-retries=0`）

```bash
gcloud run jobs deploy "${WORKER_JOB}" \
  --image="${WORKER_IMAGE}" \
  --region="${REGION}" \
  --service-account="${WORKER_SA}" \
  --cpu=2 \
  --memory=2Gi \
  --task-timeout=10m \
  --max-retries=0 \
  --set-env-vars="TZ=Asia/Taipei,GCP_PROJECT_ID=${PROJECT_ID},SMTP_USER=${SMTP_USER},SMTP_FROM=${SMTP_USER}" \
  --set-secrets="SMTP_PASSWORD=auto-apply-smtp-password:latest"
```

### 2. 授權 Cloud Tasks Invoker SA 觸發 Worker Job

> **重要**：因為 Cloud Tasks 呼叫 `:run` API 時透過 `containerOverrides` 注入 `JOB_ID`，必須在該 Job 上授予 **`roles/run.developer`**（包含 `run.jobs.runWithOverrides` 權限），僅給 `roles/run.invoker` 會回傳 403。

```bash
gcloud run jobs add-iam-policy-binding "${WORKER_JOB}" \
  --region="${REGION}" \
  --member="serviceAccount:${INVOKER_SA}" \
  --role="roles/run.developer"
```

### 3. 部署 Web UI Service（`min-instances=0` + Direct IAP）

```bash
gcloud run deploy "${WEB_SERVICE}" \
  --image="${WEB_IMAGE}" \
  --region="${REGION}" \
  --service-account="${WEB_SA}" \
  --cpu=1 \
  --memory=512Mi \
  --min-instances=0 \
  --max-instances=2 \
  --no-allow-unauthenticated \
  --iap \
  --set-env-vars="TZ=Asia/Taipei,GCP_PROJECT_ID=${PROJECT_ID},GCP_REGION=${REGION},CLOUD_TASKS_QUEUE=${QUEUE_NAME},WORKER_JOB_NAME=${WORKER_JOB},TASKS_INVOKER_SA=${INVOKER_SA},PRE_WAKE_SECONDS=150,AUTH_MODE=iap,ALLOWED_EMAILS=${ALLOWED_EMAIL}"
```

授權 IAP Service Agent 轉發請求至 Web Service：

```bash
export PROJECT_NUMBER=$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')
gcloud workload-identity service-agents generate \
  --service=iap.googleapis.com \
  --location="global" \
  --project="${PROJECT_ID}"

gcloud run services add-iam-policy-binding "${WEB_SERVICE}" \
  --region="${REGION}" \
  --member="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com" \
  --role="roles/run.invoker"
```

#### 個人 Gmail（無 Workspace Organization）首次設定 Direct IAP 注意事項

無組織個人專案無法使用 Google 代管 OAuth 用戶端；若僅在 Cloud Run Security 勾選 IAP 而未綁定自訂 OAuth，開啟網址時會出現 `Empty Google Account OAuth client ID(s)/secret(s).`（或 `502`）。請依下列實測驗證流程設定：

1. **設定 OAuth 同意畫面與測試使用者**：至 **GCP Console → Google Auth Platform → 目標對象 (Audience)**，將使用者類型設為 **外部 (External)**，並在 **測試使用者 (Test users)** 加入允許登入的 Google 帳號（如 `you@gmail.com`）。
2. **建立 Custom OAuth Client 與重新導向 URI**：至 **Google Auth Platform → 用戶端 (Clients)** 建立 **網頁應用程式 (Web application)**，取得 `CLIENT_ID` 與 `CLIENT_SECRET`，並編輯該用戶端加入 **已授權的重新導向 URI**：
   ```text
   https://iap.googleapis.com/v1/oauth/clientIds/<CLIENT_ID>:handleRedirect
   ```
3. **綁定 Custom OAuth 至 `auto-apply-web` IAP 設定**：若個人專案 Console 未顯示「自動產生憑證 / Custom OAuth」欄位，可直接以 `gcloud iap settings set` 綁定（綁定後立即刪除暫存檔）：
   ```bash
   (
     umask 077
     trap 'rm -f /tmp/iap-settings.yaml' EXIT
     cat << 'EOF' > /tmp/iap-settings.yaml
   accessSettings:
     oauthSettings:
       clientId: "<CLIENT_ID>"
       clientSecret: "<CLIENT_SECRET>"
   EOF
     gcloud iap settings set /tmp/iap-settings.yaml \
       --project="${PROJECT_ID}" \
       --resource-type=cloud-run \
       --region="${REGION}" \
       --service="${WEB_SERVICE}"
   )
   ```
4. **授予使用者 IAP 存取權限 (`roles/iap.httpsResourceAccessor`)**：至 **Cloud Run → `auto-apply-web` → 安全性 (Security) → 編輯政策 (Edit policy)** 新增主體（或執行 CLI）：
   ```bash
   gcloud iap web add-iam-policy-binding \
     --project="${PROJECT_ID}" \
     --region="${REGION}" \
     --resource-type=cloud-run \
     --service="${WEB_SERVICE}" \
     --member="user:${ALLOWED_EMAIL}" \
     --role="roles/iap.httpsResourceAccessor"
   ```
5. 等待 30～60 秒生效後，訪問 Web URL 即會導向 Google OAuth 登入（若尚未送審，在「未驗證應用程式」畫面點選「進階 → 前往 …」即可）。

#### 新增其他登入使用者（含非 Gmail 信箱）

1. **帳號前置條件**：非 `@gmail.com` 信箱仍可用原本信箱[註冊免費 Google 帳號](https://accounts.google.com/SignUpWithoutGmail)（或使用 Google Workspace 帳號）。
2. **補齊 3 處授權**：將新使用者加入 **Google Auth Platform → 測試使用者**、授予 `roles/iap.httpsResourceAccessor`，並以自訂分隔符 `^@^` 更新應用層白名單 `ALLOWED_EMAILS`（因值內含逗號 `,`）：
   ```bash
   gcloud run services update "${WEB_SERVICE}" \
     --region="${REGION}" \
     --project="${PROJECT_ID}" \
     --update-env-vars="^@^ALLOWED_EMAILS=${ALLOWED_EMAIL},other@company.com"
   ```
3. 新使用者建立排程時，可展開首頁「進階單次覆寫 → 本次通知 Email」填入自己的收件信箱（注意：現行單人架構共用同一份 `settings/default` 與排程列表）。

---

## 七、成本與 Google AI Pro US\$10 Credit 防呆檢查表

- [ ] **綁定 Credit**：以 Google AI Pro 主訂閱帳號於 Google Developer Program / AI Studio 領取頁面啟用每月 US\$10 GCP Credit，並確認綁定至本專案相同的 Billing Account。
- [ ] **確認帳單帳戶型態**：
  - **月結型 (Postpay)**：每月約 US\$0.10 費用直接由 US\$10 Credit 全額折抵，實付 US\$0。
  - **預付型 (Prepay)**：須確保帳戶內仍有大於 US\$0 的預付餘額（首次最低儲值 US\$5），折抵才會生效（會優先扣抵 Credit）。
- [ ] **維持 `min-instances=0`**：確認 `auto-apply-web` 沒有開啟任何常駐實例。
- [ ] **Artifact Registry Cleanup Policy 已生效**：確認 `keep-latest-2-versions` 與 `delete-untagged-images` 已啟用（`--no-dry-run`）。
- [ ] **設定 Budget Alert**：於 **GCP Console → Billing → Budgets & alerts** 新增每月 US\$1 與 US\$5 預算警示通知信。

---

## 八、上線後雲端端對端冒煙測試（使用 `auto-apply_form`）

1. 用手機或電腦開啟 `auto-apply-web` 網址並完成 Google IAP 登入。
2. 進入 **「預設設定 (`/settings`)」**，填入測試表單 `auto-apply_form` 網址（`https://docs.google.com/forms/d/e/1FAIpQLSfD0hmBHbgzWdwh2gbSoWkZxbzAxpbiXEIyy_yaMk_bTNYGQg`）、設定 `entry.11260725` 為 `password` 型別並填寫測試密碼與個人收件信箱後儲存。
3. 回到 **「排程預約 (`/`)」**，設定 5 分鐘後的台灣時間送出排程（於備註寫入測試標記）。
4. 確認於目標時間前 150 秒觸發 `auto-apply-worker`、準點提交至 `auto-apply_form`，並檢查：
   - 網頁歷史紀錄顯示 `succeeded` 與實際 `submitted_at`。
   - 信箱收到結果通知信，且密碼顯示為 `****`。
   - GCP Cloud Logging 記錄中無任何明文密碼。
5. 驗證完成後，於 `/settings` 點擊 **「一鍵載入 v02 正式表單範本」**，填入正式個人資料與密碼即可正式啟用！

---

## 九、選配：綁定自訂網域（Cloudflare + Cloud Run Domain Mapping）

若希望以自有子網域（例如 `auto-apply.example.com`）取代預設 `.run.app` 網址，且維持 **US\$0／月** 額外費用與現有 Direct IAP 驗證，可直接使用 Cloud Run 內建網域對應（支援 `asia-east1`，目前屬 Preview 階段，無 GA SLA；若需正式 GA／WAF／TLS 1.2+ 強制控制，則改用月費約 US\$18+ 之 External ALB）：

1. **Google Search Console 網域驗證**：於 Cloud Run →「管理自訂網域」或 Search Console 驗證主網域所有權，在 Cloudflare 根網域新增對應 `TXT`（`google-site-verification=...`）紀錄並完成驗證（勿更動既有 `A` 紀錄）。
2. **建立 Domain Mapping**：於 Cloud Run →「管理自訂網域」→「新增對應」，選擇 `auto-apply-web`（`asia-east1`）並輸入子網域（如 `auto-apply`）。建議採「一服務一子網域」模式（Cloud Run Domain Mapping 僅能綁定根路徑 `/`）。
3. **Cloudflare 新增灰雲 CNAME**：新增 `CNAME` 紀錄指向 `ghs.googlehosted.com`（貼上時留意勿夾帶全形冒號或空白），**務必關閉 Proxy（維持灰雲 DNS Only）**；若網域有設 CAA 紀錄，須允許 `pki.goog` 與 `letsencrypt.org`。
4. **等待憑證與驗證**：約 15 分鐘～24 小時完成 Google 代管 TLS 憑證核發後，以 `curl -I https://<your-subdomain>/` 應回傳 `HTTP/2 302` 並導向 Google IAP OAuth 登入頁（含 `x-goog-iap-generated-response: true`）。
5. **注意事項與常見排錯**：
   - 維持現有 Direct IAP 與 Custom OAuth `:handleRedirect` 設定不變（實測 Direct IAP 不會阻擋 Google 代管憑證核發），且應用程式碼無需修改。
   - 建議保留預設 `.run.app` 網址啟用（受同一套 IAP 與 `ALLOWED_EMAILS` 保護），避免日後調整網域對應受 GCP 已知限制影響。
   - **憑證久候不核發排錯**：若剛建立對應時 DNS 紀錄尚未設好或輸入有誤，可能觸發 Google 憑證佈建退避重試，使 Console 長時間停在 `Waiting for certificate provisioning. You must configure your DNS records for certificate issuance to begin.`。確認公開 DNS 的 `CNAME` 已正確解析至 `ghs.googlehosted.com.` 後，**維持 Cloudflare DNS 不動**，於 GCP Console 刪除該筆 Domain Mapping 並立刻重新建立，即可重置核發排程（通常 10～15 分鐘內生效）。
