# Tasks

## 1. Core Form Submission Engine Refactoring (`src/auto_apply.py`)

- [x] 1.1 新增 `normalize_base_url` 與 `build_target_url`（使用 `urllib.parse.urlencode`，不剔除空值選填參數），並補上單元測試驗證 `/edit`、`/viewform` 移除與中文／空白編碼正確性。
- [x] 1.2 新增 `mask_apply_data` 與 `mask_url_params`，並於 `_pre_load_form` 導覽日誌與 `_do_apply_leave` 提交參數日誌支援 `sensitive_keys` 遮蔽為 `****`，以單元測試驗證日誌無明文密碼輸出。
- [x] 1.3 更新 `_get_ntp_time` 與 `setup_scheduled_run` 支援 `ZoneInfo("Asia/Taipei")` / UTC 時區感知時間比較與 `ntp_server="local"` / `time.google.com` 模式，以及 `_init_log(enable_file_handler=False)` 純 `stdout` 模式，並以單元測試驗證。
- [x] 1.4 抽出共用 `execute_apply(default_config, apply_data, execute_date=None, before_submit_hook=None, sensitive_keys=None, logger=None)` 並改寫 `async_main` 呼叫之；驗證 `before_submit_hook` 中止送單與原有 25 項單元測試 (`uv run pytest -v -m unit`) 全數維持通過。

## 2. Cloud Data Models, Firestore Store, Notifier & Worker (`src/cloud/`)

- [x] 2.1 建立 `src/cloud/__init__.py` 與 `src/cloud/models.py`，實作 5 種欄位型別（`text`、`textarea`、`select`、`date_group`、`password`）、`V02_FORM_TEMPLATE`（含 10 題正確 Entry ID、4/14 選項且無個資）、`Asia/Taipei` ↔ UTC 轉換、維護時段（`02:24:00～03:40:59`）與 300 秒間隔檢查函式及對應單元測試。
- [x] 2.2 建立 `src/cloud/firestore_store.py` 封裝 Firestore `settings/default` 與 `jobs/{job_id}` 讀寫及狀態轉換（`scheduled`/`running`/`succeeded`/`failed`/`cancelled`），並以 Mock 單元測試驗證 CRUD 與狀態更新。
- [x] 2.3 建立 `src/cloud/notifier.py` 使用 `smtplib`（Gmail SMTP 587 + `STARTTLS` + `SMTP_PASSWORD`）寄送成功／失敗通知信，並以 Mock 單元測試驗證 `password` 欄位值於信件內文遮蔽為 `****`。
- [x] 2.4 建立 `src/cloud/worker.py` 實作 Cloud Run Job 入口（讀取 `JOB_ID`、非 `scheduled` 安全跳過、點擊前雙重取消檢查、更新 Firestore 狀態與寄信、失敗退出碼 `1`），並以單元測試驗證正常、取消與失敗情境。

## 3. Cloud Tasks Scheduler & Mobile-Friendly Web UI (`src/cloud/`)

- [x] 3.1 建立 `src/cloud/tasks_client.py` 實作 `CloudTasksScheduler`（30 天上限檢查、`scheduleTime = max(now, execute_at - 150s)`、`oauth_token` + Cloud Run Jobs v2 `:run` `containerOverrides` 注入 `JOB_ID` 及容錯取消），並以 Mock 單元測試驗證請求 payload 與邊界條件。
- [x] 3.2 建立 `src/cloud/web.py` 與 `src/cloud/templates/{base,index,settings}.html`，實作 IAP (`X-Goog-Authenticated-User-Email`) + `ALLOWED_EMAILS` 白名單與 `AUTH_MODE=local` 切換、`/healthz`、`/` 排程表單（依型別渲染、含維護時段與 300 秒非阻斷黃色警示、不實作模式/Q3.5 條件聯動）及任務取消。
- [x] 3.3 於 `/settings` 完成 `V02_FORM_TEMPLATE` 一鍵載入、動態欄位管理、`password` 型別遮罩輸入與 `config.ini` 貼上匯入（自動合併 `_year/_month/_day` 為 `date_group`），並於 `tests/test_2_cloud_unit.py` 以 `TestClient` 驗證所有 Web 端點與權限攔截（403/200）。

## 4. Packaging, Containerization & GCP Deployment Guide

- [x] 4.1 更新 `pyproject.toml` 新增 `web` / `worker` optional dependencies、`auto-apply-web` / `auto-apply-worker` console scripts 與 setuptools 套件／HTML 模板打包配置，並執行 `uv sync --all-extras` 與 `uv build` 驗證 wheel 內容完整。
- [x] 4.2 建立 `.dockerignore` 與 Multi-target `Dockerfile`（`web` 映像不含 Chromium；`worker` 映像包含 `playwright install --with-deps chromium`），確認映像定義完整且語法正確。
- [x] 4.3 建立 `deploy/gcp/ar-cleanup-policy.json`（保留最新 2 版、1 天後清理 untagged）與 `deploy/gcp/README.md`，完整記錄 `asia-east1` 部署指令、3 個最小權限 SA（含 `roles/run.developer` 與 `roles/iam.serviceAccountUser`）、Direct IAP 設定、Google AI Pro US\$10 Credit 與 Budget Alert 防呆檢查表。

## 5. Final Verification & Mandatory `auto-apply_form` E2E Acceptance

- [x] 5.1 執行 `uv run ruff check src tests`、`uv run pytest -v -m unit`（含既有 25 項與新增 `tests/test_2_cloud_unit.py`）與 `uv run pytest -v -m integration`（既有 2 項 Playwright 測試），確認全數通過且無任何警告或錯誤。
- [x] 5.2 執行端對端實測驗證：透過新實作的 Web UI `POST /settings` 設定 `auto-apply_form`（`https://docs.google.com/forms/d/e/1FAIpQLSfD0hmBHbgzWdwh2gbSoWkZxbzAxpbiXEIyy_yaMk_bTNYGQg`，`entry.11260725` 設為 `password` 型別），再由 `POST /jobs` 建立短延遲排程（於 `entry.384652859` 寫入含時間戳的測試識別字串）並以 `src/cloud/worker.py` 實際透過無頭 Chromium 送出，確認成功導向 `.../formResponse` 新增一筆資料、狀態更新為 `succeeded` 且記錄 `submitted_at`、日誌與通知 Email 中 `entry.11260725` 遮蔽為 `****`，並保持工作樹無未預期暫存檔案。
