# cloud-scheduled-worker Specification

## Purpose

定義雲端單次延遲排程派發、Firestore 任務生命週期管理、冪等性背景 Worker 執行以及敏感欄位遮蔽的 Email 結果通知行為。

## Requirements

### Requirement: 雲端延遲排程派發與提前喚醒
排程派發器 MUST 驗證目標執行時間位於未來 30 天內，計算提前喚醒時間 `max(now, execute_at - PRE_WAKE_SECONDS)`（預設提前 150 秒），並透過 OAuth Token 呼叫 Cloud Run Jobs v2 `:run` API 注入 `JOB_ID` 環境變數建立單次任務。

#### Scenario: 建立距離執行時間大於 150 秒的雲端任務
- **WHEN** 排程目標時間 `T` 距離目前時間超過 150 秒且在 30 天以內
- **THEN** 系統 MUST 建立 `scheduleTime = T - 150s` 的單次任務，於 HTTP 請求中設定 `cloud-platform` OAuth Token 與 `containerOverrides` 傳遞 `JOB_ID`

#### Scenario: 目標時間距離現在不足 150 秒
- **WHEN** 排程目標時間 `T` 為未來時間但小於 150 秒
- **THEN** 系統 MUST 將派發時間設為立即執行（目前時間），由 Worker 接手等待至目標秒數送出

#### Scenario: 刪除已不存在或已派發之排程任務
- **WHEN** 嘗試取消的 Cloud Task 已被執行完畢或於雲端不存在
- **THEN** 取消操作 MUST 容錯處理並正常結束，不因找不到任務而拋出失敗

### Requirement: Firestore 設定與任務生命週期管理
系統 MUST 在 Firestore 保存全域設定文件與任務執行紀錄，並正確維護任務從 `scheduled` 至終止狀態（`succeeded`、`failed`、`cancelled`）之欄位更新。

#### Scenario: 任務執行成功之狀態轉換
- **WHEN** Worker 開始並完成表單提交
- **THEN** 任務狀態 MUST 依序更新為 `running` 與 `succeeded`，並記錄 `started_at`、實際 `submitted_at` 與 `finished_at`

#### Scenario: 任務執行失敗之狀態轉換
- **WHEN** 表單預載或提交過程發生超時或例外錯誤
- **THEN** 任務狀態 MUST 更新為 `failed` 並寫入 `error_message` 與 `finished_at`

### Requirement: 冪等性背景 Worker 執行控制
背景 Worker MUST 依據環境變數 `JOB_ID` 讀取任務資料，僅在狀態為 `scheduled` 時執行提交，並於點擊提交前一刻二次確認未被取消；執行失敗時應以非零狀態碼結束。

#### Scenario: 啟動時任務已非 scheduled 狀態
- **WHEN** Worker 啟動後從 Firestore 讀取到的任務狀態為 `cancelled` 或其他非 `scheduled` 狀態
- **THEN** Worker MUST 跳過瀏覽器啟動與表單送出，並以退出碼 `0` 安全結束

#### Scenario: 預載完成等待期間任務被取消
- **WHEN** 使用者於提前喚醒等待送出的期間從網頁取消該任務
- **THEN** Worker 在點擊前檢查偵測到狀態已變為 `cancelled` 後 MUST 中止送出且不計為失敗

#### Scenario: 任務提交失敗回傳錯誤狀態碼
- **WHEN** Worker 在預載或提交階段發生異常
- **THEN** Worker MUST 在更新狀態與寄送失敗通知後以非零退出碼（`1`）結束，且不透過重試重複送單

### Requirement: 敏感資訊遮蔽的 Email 執行結果通知
背景 Worker 在任務提交成功或失敗後 MUST 透過 Gmail SMTP（`STARTTLS` 埠 587）寄送結果通知信至指定信箱，且內文 MUST 將所有標記為 `password` 之欄位值遮蔽為 `****`。

#### Scenario: 寄送含密碼欄位遮蔽之成功或失敗通知信
- **WHEN** 任務完成（`succeeded`）或失敗（`failed`）且設定有收件信箱與寄信憑證
- **THEN** 系統 MUST 寄出包含台灣時間、任務狀態與欄位摘要之 Email，其中所有 `password` 欄位值皆顯示為 `****`
