# core-form-submission Specification

## Purpose

提供可重用的精準 Google 表單預填與定時提交核心能力，確保雲端與本機模式皆具備一致的網址正規化、時區對時、敏感資料日誌遮蔽與取消中斷機制。

## Requirements

### Requirement: 網址正規化與標準查詢參數編碼
系統 MUST 將輸入的表單基礎網址正規化（移除結尾 `/edit`、`/viewform` 與多餘查詢參數），並使用標準 URL Query Encoding 編碼所有提交參數，不得額外剔除選填欄位的空值參數。

#### Scenario: 貼上 Google 表單編輯或預覽網址
- **WHEN** 設定的 `base_url` 包含結尾 `/edit?usp=drivesdk` 或 `/viewform?edit_requested=true`
- **THEN** 系統 MUST 將其正規化為標準表單基礎網址後再拼接 `/viewform?...`

#### Scenario: 提交參數包含中文、空白或保留選填欄位
- **WHEN** `apply_data` 包含中文姓名、空白字元或空字串值的選填欄位
- **THEN** 系統 MUST 對鍵值進行標準百分比編碼並保留所有傳入鍵值於預填網址查詢字串中

### Requirement: 時區感知對時與排程執行
系統 SHALL 支援具時區資訊的目標執行時間比較與排程計算，並支援依設定採用本機／雲端主機系統時鐘或指定 NTP 伺服器（如 `time.google.com`）進行對時。

#### Scenario: 雲端環境以主機系統時鐘或 Google NTP 對時
- **WHEN** `ntp_server` 設定為 `local` 時不發送外部 UDP NTP 請求直接取用系統時間，或設定為 `time.google.com` 時向該伺服器查詢時間
- **THEN** 系統 MUST 以一致的時區基準計算時間差並於 `execute_date - prelaunch_time` 準點觸發提交

#### Scenario: 目標時間已過期
- **WHEN** 目標執行時間早於對時後的目前時間
- **THEN** 系統 MUST 記錄錯誤並中止排程，不得送出表單

### Requirement: 敏感欄位日誌遮蔽與純標準輸出模式
系統 MUST 支援在預載導覽網址日誌與提交參數摘要日誌中將指定的敏感欄位（例如 `password` 欄位）遮蔽為 `****`，並支援停用本機檔案寫入改以標準輸出記錄日誌。

#### Scenario: 敏感欄位輸出至預載與提交日誌
- **WHEN** 執行表單預載與提交時有指定敏感欄位鍵名
- **THEN** 輸出至日誌的目標網址查詢參數及提交參數清單 MUST 將對應值替換為 `****`，不得出現明文密碼

#### Scenario: 雲端純標準輸出日誌模式
- **WHEN** 以停用檔案日誌處理器的模式初始化日誌
- **THEN** 系統 MUST 僅將日誌輸出至標準輸出串流，不在工作目錄產生 `auto_apply.log`

### Requirement: 送出前取消檢查掛鉤
系統 SHALL 支援於點擊送出按鈕前一刻執行前置檢查，若任務已被取消則立即中止送出流程且不觸發點擊動作。

#### Scenario: 預載完成等待期間任務被取消
- **WHEN** 排程時間到達準備點擊提交按鈕時，前置檢查回報任務已取消
- **THEN** 系統 MUST 立即中止提交流程、關閉瀏覽器並不得送出表單資料

### Requirement: 本機 CLI 與既有測試向後相容
系統 MUST 維持既有的 `auto-apply` 命令列參數（`--dry-run`、`--config`、`--execute_date`、`--version`、`--help`）與 `config.ini` 讀取行為不變。

#### Scenario: 以原有 CLI 參數執行單元與整合測試
- **WHEN** 使用既有的命令列選項與 `config.ini` 格式執行測試
- **THEN** 所有既有機 CLI 行為與 27 項既有測試 MUST 維持全數通過
