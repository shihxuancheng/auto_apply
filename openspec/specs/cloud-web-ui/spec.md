# cloud-web-ui Specification

## Purpose

提供手機與桌面友善的雲端 Web 管理介面，讓受授權使用者隨時編輯個人請假預設欄位、套用表單範本並建立或取消 30 天內的單次搶點排程。

## Requirements

### Requirement: IAP 與 Email 白名單雙層存取驗證
Web 介面 MUST 在雲端模式下驗證來自 Google Identity-Aware Proxy 的使用者身分標頭（`X-Goog-Authenticated-User-Email`），僅允許列入白名單的 Email 存取業務頁面，並於本機模式提供驗證切換機制與公開健康檢查端點。

#### Scenario: 白名單內使用者透過 IAP 存取管理頁
- **WHEN** 請求帶有符合 `ALLOWED_EMAILS` 的 `X-Goog-Authenticated-User-Email` 標頭存取首頁或設定頁
- **THEN** 系統 MUST 允許存取並顯示管理介面

#### Scenario: 未授權使用者存取業務端點
- **WHEN** 雲端模式下請求缺少 IAP 使用者標頭或 Email 不在 `ALLOWED_EMAILS` 白名單內
- **THEN** 系統 MUST 回傳 HTTP 403 拒絕存取

#### Scenario: 存取健康檢查端點
- **WHEN** 平台或監控系統呼叫 `GET /healthz`
- **THEN** 系統 MUST 回傳 HTTP 200 表示服務存活

### Requirement: 支援五種欄位型別與 v02 表單範本設定
設定頁 MUST 支援設定表單參數（`base_url`、`submit_form_id`、`submit_button_id`、`prelaunch_time`、`ntp_server`、`notify_email`）及動態欄位定義，涵蓋 `text`、`textarea`、`select`、`date_group` 與 `password` 五種型別，並提供一鍵載入 v02 正式請假表單結構範本與匯入 `config.ini` 功能。

#### Scenario: 一鍵載入 v02 正式表單範本
- **WHEN** 使用者於設定頁點擊載入 v02 正式表單範本
- **THEN** 系統 MUST 載入包含 10 題正確 Entry ID、4 項登記類型選項與 14 項有效假別選項之結構定義，且不包含任何預設個人資料

#### Scenario: 貼上原有 config.ini 內容匯入設定
- **WHEN** 使用者貼上標準 `[default]` 與 `[apply_data]` 區段的 `config.ini` 文字並送出匯入
- **THEN** 系統 MUST 解析設定並將結尾為 `_year`/`_month`/`_day` 的同前綴欄位自動合併為 `date_group` 欄位定義

#### Scenario: 敏感密碼欄位保護
- **WHEN** 欄位型別設定為 `password`（如 `9.請假密碼`）並儲存至設定後再次檢視頁面
- **THEN** Web 介面 MUST 以密碼遮罩輸入框呈現該欄位，不得於頁面純文字顯示既有密碼值

### Requirement: 依欄位型別渲染排程表單並建立 30 天內單次排程
首頁建立排程表單 MUST 依設定的欄位型別自動帶入預設值並渲染對應控制項（`select` 下拉選單、`date_group` 日曆選擇器、`password` 遮罩框等），且不額外實作登記模式與序號欄位之間的條件聯動限制；送出時 SHALL 驗證執行時間位於未來 30 天內並拆解日期欄位後建立排程。

#### Scenario: 建立合法的單次請假排程
- **WHEN** 使用者輸入未來 30 天內的台灣時間 `execute_at`、選擇起訖日曆日期並送出表單
- **THEN** 系統 MUST 將 `date_group` 拆回零補齊兩位數之 `_year`/`_month`/`_day` 參數、建立 Firestore 任務紀錄並排入雲端單次排程

#### Scenario: 目標時間超過 30 天或早於目前時間
- **WHEN** 使用者輸入過去時間或超過 30 天後的執行時間
- **THEN** 系統 MUST 拒絕建立排程並於頁面顯示明確的時間範圍驗證錯誤訊息

#### Scenario: 單次排程留空密碼欄沿用預設密碼
- **WHEN** 首頁建立排程時 `password` 型別欄位留空未覆寫
- **THEN** 系統 MUST 自動沿用預設設定中儲存的密碼值，僅在使用者明確輸入新值時進行單次覆寫

### Requirement: 每日維護時段與 300 秒頻率防呆警示
當選擇的目標時間落在系統每日維護時段（台灣時間 `02:24:00` 至 `03:40:59`），或與既有未執行排程間隔小於 300 秒時，Web 介面 SHALL 顯示非阻斷式警示提醒使用者。

#### Scenario: 排程時間落於維護時段或距前次排程小於 300 秒
- **WHEN** 使用者選定的目標時間位於 `02:24:00～03:40:59` 或與既有 `scheduled` 任務相差不足 300 秒
- **THEN** 系統 MUST 顯示醒目的黃色警示訊息提醒潛在限制，但仍允許使用者選擇強制送出

### Requirement: 檢視與取消待執行排程
首頁 MUST 列出待執行與歷史執行紀錄，並允許使用者對狀態為 `scheduled` 的任務執行取消操作。

#### Scenario: 從網頁取消待執行排程
- **WHEN** 使用者對一筆 `scheduled` 狀態的任務點擊取消按鈕
- **THEN** 系統 MUST 將該任務狀態標記為 `cancelled`、嘗試刪除對應的雲端延遲任務並於介面更新狀態
