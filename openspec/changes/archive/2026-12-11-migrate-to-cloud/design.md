# Design

## Context

目前 [src/auto_apply.py](../../src/auto_apply.py) 是以本機單機執行設計的 Typer CLI 工具，依賴本地 `config.ini`、無時區 `datetime.now()` 與作業系統長期排程（[schedule/](../../schedule/)）。為達成在 GCP 上從手機隨時預約、秒級／毫秒級精準搶點且月成本近乎為零的目標（見 [proposal.md](./proposal.md) 與 `specs/`），需將架構拆分為輕量 Web 管理面、雲端延遲排程器與無頭瀏覽器背景執行器，同時保留原本機 CLI 與 27 項既有測試的向後相容性。

## Goals / Non-Goals

**Goals:**
- 透過「Cloud Run Service + Cloud Tasks + Cloud Run Jobs + Firestore + Artifact Registry (`asia-east1`)」達成可擴縮至 0 的全 Serverless 架構。
- 以二階段觸發（Cloud Tasks 提前喚醒 + Worker 內建 APScheduler 精準對時點擊）克服無伺服器冷啟動延遲，維持秒級／毫秒級搶點精度。
- 內建 `ㄊㄞ線上請假登記系統v02版`（10 題結構）與動態 5 種欄位型別模型，並在 UI、Log、Email 中全面遮蔽 `password` 敏感欄位。
- 控制每月費用於 Google AI Pro US\$10 GCP Credit 可全額覆蓋的範圍內（閒置約 US\$0.05～\$0.15/月）。

**Non-Goals:**
- 不做 `6→3` 登記模式與第 `3.5` 題五位數序號之間的前端條件聯動、自動清空或一鍵帶入當日日期（決策 #1）。
- 不在 `build_target_url` 實作選填欄位空值特殊剔除邏輯（決策 #4）。
- 不建置 Cloud Storage 執行截圖儲存或 Terraform／CI-CD 自動化管線（初期採手動 `gcloud` 與 Console 部署）。

## Architecture & Two-Stage Precision Timing

```mermaid
flowchart LR
    User["使用者 (手機/電腦)"] --> IAP["Cloud Run Direct IAP<br/>(Google 帳號白名單)"]
    IAP --> Web["Cloud Run Service<br/>auto-apply-web<br/>0.5~1 vCPU / 512MiB / min=0"]
    Web <--> FS["Firestore (Native)<br/>settings/default & jobs/{id}"]
    Web --> Tasks["Cloud Tasks Queue<br/>auto-apply-queue<br/>scheduleTime = T - 150s"]
    Tasks -- "POST jobs:run (OAuth + JOB_ID)" --> Job["Cloud Run Job<br/>auto-apply-worker<br/>2 vCPU / 2GiB / retries=0"]
    Job <--> FS
    Job --> SM["Secret Manager<br/>SMTP_PASSWORD"]
    Job --> Form["Google Form<br/>(Playwright Chromium)"]
    Job --> Mail["Email 通知<br/>(Gmail SMTP STARTTLS)"]
    AR["Artifact Registry (asia-east1)<br/>web + worker 映像檔<br/>(Cleanup: 保留最新 2 版)"] -.-> Web
    AR -.-> Job
```

1. **階段一（Cloud Tasks 提前喚醒，`T - 150s`）**：Web UI 建立排程後，在 Cloud Tasks 排入早於目標時間 `T` 約 150 秒的單次任務，負責吸收容器啟動、Chromium 初始化與表單頁面載入的數十秒耗時。
2. **階段二（Worker 內建精準待命與點擊，`T - prelaunch_time`）**：Worker 啟動後預載表單，交由 `APScheduler` 在記憶體內等待至精準時間點擊提交。

## Decisions

### 1. 分離 Web UI (`Cloud Run Service`) 與 Playwright (`Cloud Run Jobs`)，採用多目標 `Dockerfile`
- **決策**：將輕量 FastAPI Web UI 與重型 Playwright Chromium 拆分為兩個容器目標（`--target web` 與 `--target worker`），分別部署至 Cloud Run Service（0.5～1 vCPU / 512 MiB / `min-instances=0`）與 Cloud Run Job（2 vCPU / 2 GiB）。
- **替代方案**：單一 Cloud Run Service 同容器執行 Web + Playwright，或在 Compute Engine (`e2-micro`/`e2-small`) 常駐執行。
- **取捨理由**：單一容器需打包約 1.2～1.5 GB Chromium，會大幅拖慢手機開網頁的冷啟動；且 HTTP 請求等待 150 秒預熱不如 Cloud Run Jobs 專為背景執行設計穩定。GCE 免費 `e2-micro` 僅限美區且 1 GB RAM 跑 Chromium 過緊，台灣區 `e2-small` 則約 US\$14～16/月，超出 US\$10 Credit。

### 2. Cloud Tasks 使用 `oauth_token` 呼叫 Cloud Run Jobs v2 `:run`
- **決策**：Cloud Tasks HTTP Task 目標設為 `https://run.googleapis.com/v2/projects/{PROJECT_ID}/locations/asia-east1/jobs/auto-apply-worker:run`，認證採用 `oauth_token`（scope: `https://www.googleapis.com/auth/cloud-platform`），透過 Request Body `overrides.containerOverrides` 傳入 `JOB_ID` 環境變數。
- **權限要求**：因使用 `overrides`，Invoker Service Account 必須在目標 Job 範圍被授予 **`roles/run.developer`**（具備 `run.jobs.runWithOverrides`），僅給 `roles/run.invoker` 會被拒絕。Web UI SA 亦須對 Invoker SA 具備 `roles/iam.serviceAccountUser`。
- **替代方案**：讓 Cloud Tasks 呼叫 Web Service 的內部 HTTP endpoint 再由 Web Service 觸發 Job（多一跳冷啟動與失敗點）。直接由 Cloud Tasks 呼叫 Cloud Run API 更可靠。

### 3. 採用同區域 GCP Artifact Registry (`asia-east1`) 取代 Public GHCR
- **決策**：容器映像檔存放於 `asia-east1` GCP Artifact Registry，並套用 Cleanup Policy（保留最新 2 個有 tag 版本、1 天後清除 untagged 映像檔）。
- **替代方案**：使用公開的 GitHub Container Registry (`ghcr.io`) 省下約 US\$0.10/月儲存費。
- **取捨理由**：公開 GHCR 在 GCP 僅快取 1 小時，超過即需跨外網拉取 >1 GB Chromium 映像檔，增加冷啟動不確定性且不能私有；考量每月已有 US\$10 GCP Credit，花費約 US\$0.10/月換取同區內網極速拉取與穩定度更為划算。

### 4. Firestore 資料模型與敏感欄位存放策略
- **決策**：使用 Firestore Native Mode 兩個 Collection：
  - `settings/default`：儲存全域表單參數（`base_url`、`submit_form_id`、`submit_button_id`、`prelaunch_time`、`ntp_server`、`notify_email`）與動態欄位定義清單 `fields`（支援 `text`、`textarea`、`select`、`date_group`、`password`，附帶 `default_value` 與 `options`）。
  - `jobs/{job_id}`：儲存單次任務 `status`（`scheduled`/`running`/`succeeded`/`failed`/`cancelled`）、`execute_at`（UTC）、`config`、`apply_data`、`sensitive_keys`、`cloud_task_name`、`created_by`、`created_at`、`started_at`、`submitted_at`、`finished_at`、`error_message`。
- **密碼欄位取捨**：使用者確認將 `9.請假密碼`（`password` 型別）直接儲存在受 IAP 保護的 Firestore（方便隨時於網頁設定頁更新），取代每次進 Secret Manager 修改；但強制在 Web UI（`type="password"`）、核心 Log（含預載 `target_url` 查詢字串與送出參數摘要）及 Email 通知內文一律遮蔽為 `****`。

### 5. 雙層身分驗證（Cloud Run Direct IAP + 白名單）
- **決策**：優先採用免 Load Balancer 的 **Cloud Run Direct IAP**，並在 FastAPI 中介層再比對 `X-Goog-Authenticated-User-Email` 與 `ALLOWED_EMAILS` 環境變數；本機開發／測試可設定 `AUTH_MODE=local` 繞過 IAP 標頭檢查。
- **注意**：個人 Gmail 無 Google Workspace Organization 時，首次啟用 Cloud Run Direct IAP 需透過 GCP Console 搭配 Custom OAuth Client 完成初次設定（詳載於部署手冊）。

### 6. 時區處理與對時基準
- **決策**：容器環境強制設定 `TZ=Asia/Taipei`，程式內部明確區分 `ZoneInfo("Asia/Taipei")` 輸入展示與 UTC 儲存（同時維持本機 CLI 既有 naive `datetime` 相容性）。雲端預設 `ntp_server` 採用 `local`（直接使用已透過 Google TrueTime/NTP 同步的 GCP 主機時鐘）或 `time.google.com`，以對齊 Google 表單伺服器時鐘並避免外部 `pool.ntp.org` 抖動。

### 7. 冪等性與取消競爭條件防護
- **決策**：Cloud Tasks Queue 設定 `max-attempts=1`，Cloud Run Job 設定 `--max-retries=0`，杜絕任何自動重試導致重複請假。取消排程時同時刪除 Cloud Task 與將 Firestore 標記為 `cancelled`；Worker 於「剛啟動讀取任務時」與「APScheduler 到時點擊提交前一刻（透過 `before_submit_hook`）」雙重確認狀態仍為 `scheduled`，否則立即中止。

### 8. Email 通知機制
- **決策**：採用 Python 內建 `smtplib` 透過 Gmail SMTP (`smtp.gmail.com:587` + `STARTTLS`) 寄送成功／失敗通知信，Gmail 應用程式密碼存於 Secret Manager 並掛載為 Worker 環境變數 `SMTP_PASSWORD`，避免新增外部套件與帳單依賴。

## Risks / Trade-offs

- **[Risk] 個人 Gmail 帳號無 GCP Organization，首次啟用 Cloud Run Direct IAP 步驟較繁瑣** → Mitigation：在 `deploy/gcp/README.md` 明確列出無組織帳號透過 GCP Console 首次啟用 IAP 與建立 Custom OAuth Client 的步驟，並保留應用層 `ALLOWED_EMAILS` 驗證。
- **[Risk] 反覆建置推送 Worker 映像檔造成 Artifact Registry 容量膨脹，或誤開 `min-instances > 0` 耗盡 US\$10 Credit** → Mitigation：提供 `ar-cleanup-policy.json` 強制只保留最新 2 版並於部署手冊加入 `min-instances=0`、Secret 版本上限 ≤ 6 與 Billing Budget Alert（US\$1 / US\$5）檢查表。
- **[Risk] Google AI Pro US\$10 Credit 綁定在 Prepay 預付帳單時，若預付餘額為 US\$0 將暫停套用折抵** → Mitigation：部署手冊明確提醒檢查 Billing Account 類型（月結 Postpay 直接折抵；Prepay 須維持最小實付餘額 > \$0）並確認綁定主訂閱帳號。
- **[Risk] 目標表單題目或 Entry ID 未來改版** → Mitigation：將欄位結構抽為 Firestore 可動態編輯的 `fields` 定義，並內建 `v02` 結構範本與 `config.ini` 匯入，不需改程式碼即可更新欄位。

## Migration Plan

1. 重構 [src/auto_apply.py](../../src/auto_apply.py) 並補齊向後相容單元測試。
2. 實作 `src/cloud/`（資料模型、Firestore 存取、Cloud Tasks、Email 通知、Worker、FastAPI Web UI 與 HTML 模板）及 `tests/test_2_cloud_unit.py`。
3. 補齊 `pyproject.toml`、`Dockerfile`、`.dockerignore` 與 `deploy/gcp/` 手冊與清理規則。
4. 本地執行完整靜態檢查、打包驗證、既有測試回歸與針對 `auto-apply_form` 的端對端真實提交驗收。
5. 由使用者依 `deploy/gcp/README.md` 執行 `gcloud` 指令與 Console 設定完成 GCP 上線與真實環境試跑。
