# Proposal

## Why

目前 `auto-apply` 僅能在本機執行，每次請假皆需手動編輯 `config.ini`、保持電腦開機並依賴作業系統排程（`launchd`、`at` 或 Windows 工作排程器），無法在手機上隨時操作。將專案遷移至 GCP 全 Serverless 架構（方案 A：Cloud Run Service + Cloud Tasks + Cloud Run Jobs + Firestore + GCP Artifact Registry），可讓使用者透過手機網頁隨時設定個人欄位與 30 天內的精準搶點排程，且在每月約 US\$0.10 的極低費用下由 Google AI Pro 每月 US\$10 GCP Credit 全額覆蓋，同時保留原本機 CLI 相容性。

## What Changes

- 重構核心執行模組 `src/auto_apply.py`：
  - 抽出可重用非同步執行介面 `execute_apply(...)`，支援 `before_submit_hook` 取消檢查與選填 `sensitive_keys` 遮蔽。
  - 新增 `normalize_base_url(...)`（自動移除結尾 `/edit`、`/viewform` 與查詢參數）及改用 `urllib.parse.urlencode(...)` 的 `build_target_url(...)`（不做選填空值特殊剔除）。
  - 支援時區感知排程（`Asia/Taipei` / UTC）、GCP 主機系統時鐘或 `time.google.com` 對時（保留本機預設 `pool.ntp.org`），以及可關閉本地檔案日誌的純 `stdout` 輸出模式。
  - 針對敏感欄位（如 `password` 型別）在預載 URL 與送出參數日誌中遮蔽為 `****`。
- 新增雲端模組 `src/cloud/`：
  - 欄位模型與設定支援 5 種型別（`text`、`textarea`、`select`、`date_group`、`password`），內建正式目標表單 `ㄊㄞ線上請假登記系統v02版` 10 題結構範本（不含任何個人資料）。
  - Firestore 狀態儲存層（`settings/default` 保存預設欄位、表單參數與請假密碼；`jobs/{job_id}` 追蹤 `scheduled` / `running` / `succeeded` / `failed` / `cancelled` 生命週期）。
  - Cloud Tasks 單次延遲排程器（上限 30 天、預設提前 150 秒喚醒、以 `oauth_token` 呼叫 Cloud Run Jobs v2 `:run` 並透過 `containerOverrides` 注入 `JOB_ID`，支援取消任務）。
  - Cloud Run Job Worker 入口（雙重檢查未取消後以無頭 Chromium 預載並精準送出，回寫結果並觸發通知）。
  - Gmail SMTP (`STARTTLS` 587) Email 通知模組（`SMTP_PASSWORD` 由 Secret Manager 掛載，通知內文自動將 `password` 欄位遮蔽為 `****`）。
  - 手機友善 FastAPI Web UI（Cloud Run Direct IAP + `ALLOWED_EMAILS` 白名單雙層驗證、`date_group` 原生日曆選擇器、`02:24:00～03:40:59` 每日維護時段與 300 秒間隔非阻斷黃色警示、v02 範本一鍵載入與 `config.ini` 貼上匯入）。
- 新增容器與 GCP 部署資產：
  - 更新 `pyproject.toml`（新增 `web` / `worker` optional dependencies、`auto-apply-web` / `auto-apply-worker` 入口及 setuptools 套件配置）。
  - 新增 Multi-target `Dockerfile`（`web` 與 `worker`）與 `.dockerignore`。
  - 新增 `deploy/gcp/README.md` 手動 `gcloud` / Console 部署手冊與 `deploy/gcp/ar-cleanup-policy.json`（Artifact Registry 保留最新 2 版清理規則）。
- 新增雲端單元測試 `tests/test_2_cloud_unit.py`，並規範以 `auto-apply_form`（公開測試表單）作為必過端對端實測驗證目標。
- **Non-Goals（明確不納入本次變更）**：
  - 不實作 4 種登記模式（`近假`、`長假`、`長假號碼牌`、`取消`）與第 `3.5` 題五位數序號之間的前端連動驗證、自動清空或一鍵帶入當日按鈕。
  - 不在 `build_target_url` 加入選填欄位空值特殊剔除邏輯。
  - 不建置 Cloud Storage 截圖保存與 Terraform / GitHub Actions 自動化（採手動 `gcloud` / Console 部署先行）。

## Capabilities

### New Capabilities

- `core-form-submission`: 可重用的精準表單提交引擎，提供網址正規化與標準編碼、時區感知對時與排程、點擊前取消檢查掛鉤、敏感欄位日誌遮蔽與純 stdout 日誌模式，並維持既有機 CLI 完全相容。
- `cloud-web-ui`: 手機友善的 FastAPI Web 管理介面，提供 Google IAP + Email 白名單驗證、5 種欄位型別與 v02 表單範本設定、30 天內單次排程建立與取消、維護時段／頻率警示及 `config.ini` 匯入。
- `cloud-scheduled-worker`: 雲端單次排程與執行管線，包含 Cloud Tasks 提前喚醒派發、Firestore 設定與任務生命週期管理、冪等性 Cloud Run Job 執行與遮蔽敏感欄位的 Gmail SMTP Email 通知。
- `gcp-deployment`: 多目標容器建置與 GCP (`asia-east1`) 資源部署規格，涵蓋 Artifact Registry 清理策略、最小權限 IAM、成本防呆設定及對 `auto-apply_form` 的端對端驗證驗收標準。

### Modified Capabilities

<!-- 目前 openspec/specs/ 尚無既有主規格，本次能力均為新建立。 -->

## Impact

- **修改檔案**：`src/auto_apply.py`、`pyproject.toml`。
- **新增檔案**：`src/cloud/`（模組與 HTML 模板）、`tests/test_2_cloud_unit.py`、`Dockerfile`、`.dockerignore`、`deploy/gcp/README.md`、`deploy/gcp/ar-cleanup-policy.json`。
- **新增選用依賴**：`fastapi`、`uvicorn[standard]`、`jinja2`、`python-multipart`、`google-cloud-firestore`、`google-cloud-tasks`、`google-cloud-secret-manager`。
- **相容性**：既有本機 `uv run auto-apply` CLI 指令與現有 27 項測試維持 100% 相容。
