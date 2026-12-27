# gcp-deployment Specification

## Purpose

定義容器化封裝、GCP (`asia-east1`) 資源部署規範、Artifact Registry 清理與權限配置，以及以公開測試表單 `auto-apply_form` 驗證全流程成功的端對端驗收標準。

## Requirements

### Requirement: 套件與雙目標容器化封裝
專案打包設定與多階段建置配置 MUST 同時支援輕量 Web UI 容器映像與含無頭 Chromium 的 Worker 容器映像，並確保套件發佈產物包含核心模組、雲端模組與 HTML 模板資源。

#### Scenario: 建置 Web 與 Worker 雙目標映像與套件
- **WHEN** 執行 `uv build` 或分別以 `--target web` 與 `--target worker` 建置容器
- **THEN** 打包產物 MUST 包含 `auto_apply.py`、`cloud/` 模組與所有 `templates/*.html` 檔案；`web` 映像不含 Chromium 驅動，而 `worker` 映像包含相容版本的 Chromium 與系統依賴

### Requirement: GCP 區域資源配置、清理策略與最小權限手冊
部署指引與組態範本 MUST 指定以 `asia-east1` 部署，包含 Artifact Registry 清理策略（保留最新 2 個標籤版本）、3 個最小權限 Service Account 授權、防重複執行參數、Direct IAP 設定與帳單防呆步驟。

#### Scenario: 依部署指引設定權限與防呆
- **WHEN** 依 `deploy/gcp/README.md` 與 `ar-cleanup-policy.json` 建立 GCP 資源
- **THEN** Tasks Invoker SA MUST 獲授目標 Job 的 `roles/run.developer`（支援 `run.jobs.runWithOverrides`）、Web UI SA 獲授 `roles/iam.serviceAccountUser`、Cloud Tasks 設定 `max-attempts=1`、Cloud Run Job 設定 `--max-retries=0` 且 Cloud Run Service 維持 `min-instances=0`

### Requirement: 必過端對端測試驗收：真實提交至 auto-apply_form
專案實作完成後 MUST 透過新建立的 Web UI 設定與排程介面搭配背景 Worker，實際執行一次無頭瀏覽器提交至公開測試表單 `auto-apply_form`，並確認成功新增一筆資料與遮蔽敏感日誌。

#### Scenario: 透過 Web UI 與 Worker 真實提交請假資料至 auto-apply_form
- **WHEN** 經由 Web UI `POST /settings` 設定 `auto-apply_form`（公開網址 `https://docs.google.com/forms/d/e/1FAIpQLSfD0hmBHbgzWdwh2gbSoWkZxbzAxpbiXEIyy_yaMk_bTNYGQg`，且將 `entry.11260725` 設為 `password` 型別），再透過 `POST /jobs` 建立短延遲排程並於備註寫入測試識別時間戳，接著執行背景 Worker
- **THEN** 瀏覽器 MUST 成功導向 `.../formResponse` 完成新增一筆申請資料，任務狀態變為 `succeeded` 並記錄 `submitted_at`，且產出日誌與通知 Email 中的 `entry.11260725` 值 MUST 遮蔽為 `****`
