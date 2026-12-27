import logging
import os
import sys
from datetime import datetime, timedelta
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from cloud.firestore_store import InMemoryStore  # noqa: E402
from cloud.models import TAIPEI_TZ, JobStatus, format_taipei  # noqa: E402
from cloud.notifier import EmailNotifier  # noqa: E402
from cloud.tasks_client import NoopTaskScheduler  # noqa: E402
from cloud.web import create_app  # noqa: E402
from cloud.worker import run_worker_job  # noqa: E402


class _CapturingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


class _CapturingEmailNotifier(EmailNotifier):
    def __init__(self) -> None:
        super().__init__(
            smtp_host="smtp.gmail.com",
            smtp_port=587,
            smtp_user="bot@example.com",
            smtp_password="dummy-app-password",
        )
        self.captured_messages: list[EmailMessage] = []

    def send_job_result(self, job) -> bool:
        msg = self.build_message(job, job.notify_email)
        self.captured_messages.append(msg)
        return True


@pytest.fixture(autouse=True)
def _restore_logging_level():
    prev_level = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    yield
    logging.disable(prev_level)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cloud_e2e_submit_to_auto_apply_form():
    """
    必過端對端測試：透過新實作 Web UI (/settings, /jobs) 設定與排程，
    由 cloud.worker.run_worker_job 實際啟動無頭 Chromium 送出請假申請至 auto-apply_form。
    """
    store = InMemoryStore()
    scheduler = NoopTaskScheduler()
    app = create_app(store=store, scheduler=scheduler, auth_mode="local")
    client = TestClient(app)

    # 1. 透過 Web UI POST /settings 設定 auto-apply_form 的 9 題欄位（含 password 型別）
    settings_payload: dict[str, str | list[str]] = {
        "base_url": "https://docs.google.com/forms/d/e/1FAIpQLSfD0hmBHbgzWdwh2gbSoWkZxbzAxpbiXEIyy_yaMk_bTNYGQg/viewform",
        "submit_form_id": "mG61Hd",
        "submit_button_id": "div[aria-label='Submit'], div[aria-label='提交']",
        "prelaunch_time": "0.2",
        "ntp_server": "local",
        "browser_options": "--incognito, --headless",
        "notify_email": "verify@example.com",
        "row_index": ["0", "1", "2", "3", "4", "5", "6", "7", "8"],
        "field_label_0": "1. 姓名",
        "field_key_0": "entry.497400789",
        "field_type_0": "text",
        "field_default_0": "劉韋忻",
        "field_options_0": "",
        "field_required_0": "1",
        "field_label_1": "2. 員工代號",
        "field_key_1": "entry.364080156",
        "field_type_1": "text",
        "field_default_1": "781541",
        "field_options_1": "",
        "field_required_1": "1",
        "field_label_2": "3. 假別",
        "field_key_2": "entry.1790867136",
        "field_type_2": "select",
        "field_default_2": "特休",
        "field_options_2": "補休\n特休\n事假",
        "field_required_2": "1",
        "field_label_3": "4. 請假起點日期",
        "field_key_3": "entry.184210529",
        "field_type_3": "date_group",
        "field_default_3": "2026-12-20",
        "field_options_3": "",
        "field_required_3": "1",
        "field_label_4": "5. 請假終點日期",
        "field_key_4": "entry.1203553174",
        "field_type_4": "date_group",
        "field_default_4": "2026-12-20",
        "field_options_4": "",
        "field_required_4": "1",
        "field_label_5": "6. 近假還是長假",
        "field_key_5": "entry.774510678",
        "field_type_5": "select",
        "field_default_5": "近假",
        "field_options_5": "近假\n長假",
        "field_required_5": "1",
        "field_label_6": "7. 其他補充事項",
        "field_key_6": "entry.384652859",
        "field_type_6": "textarea",
        "field_default_6": "",
        "field_options_6": "",
        "field_label_7": "8. 請再次確認填寫內容正確",
        "field_key_7": "entry.208788989",
        "field_type_7": "select",
        "field_default_7": "我確認了",
        "field_options_7": "我確認了",
        "field_required_7": "1",
        "field_label_8": "9. 請假密碼",
        "field_key_8": "entry.11260725",
        "field_type_8": "password",
        "field_default_8": "k0xukPId",
        "field_options_8": "",
        "field_required_8": "1",
    }
    res_settings = client.post("/settings", data=settings_payload, follow_redirects=False)
    assert res_settings.status_code == 303
    assert (
        store.get_settings().base_url
        == "https://docs.google.com/forms/d/e/1FAIpQLSfD0hmBHbgzWdwh2gbSoWkZxbzAxpbiXEIyy_yaMk_bTNYGQg"
    )
    assert "k0xukPId" not in client.get("/settings").text
    assert "k0xukPId" not in client.get("/").text

    # 2. 透過 Web UI POST /jobs 建立短延遲排程（密碼留空沿用預設，備註寫入時間戳）
    now_taipei = datetime.now(TAIPEI_TZ)
    marker = f"Cloud E2E 驗證 {now_taipei.strftime('%Y-%m-%d %H:%M:%S')}"
    execute_at_str = (now_taipei + timedelta(seconds=6)).strftime("%Y-%m-%d %H:%M:%S")

    res_job = client.post(
        "/jobs",
        data={
            "execute_at": execute_at_str,
            "memo": "auto-apply_form E2E 驗證",
            "field__entry.497400789": "劉韋忻",
            "field__entry.364080156": "781541",
            "field__entry.1790867136": "特休",
            "field__entry.184210529": "2026-12-20",
            "field__entry.1203553174": "2026-12-20",
            "field__entry.774510678": "近假",
            "field__entry.384652859": marker,
            "field__entry.208788989": "我確認了",
            "field__entry.11260725": "",
        },
        headers={"Accept": "application/json"},
    )
    assert res_job.status_code == 201
    job_id = res_job.json()["job_id"]
    assert scheduler.scheduled and scheduler.scheduled[0][0] == job_id

    # 3. 執行雲端 Worker（真實啟動 Playwright Chromium 提交至 auto-apply_form）
    handler = _CapturingHandler()
    test_logger = logging.getLogger(f"cloud_e2e_{job_id}")
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.handlers.clear()
    test_logger.addHandler(handler)

    notifier = _CapturingEmailNotifier()
    rc = await run_worker_job(job_id, store=store, notifier=notifier, logger=test_logger)

    assert rc == 0
    saved = store.get_job(job_id)
    assert saved is not None
    assert saved.status == JobStatus.SUCCEEDED
    assert saved.submitted_at is not None

    # 4. 驗證確實提交成功（導向 formResponse）且敏感密碼完全遮蔽
    all_logs = "\n".join(handler.messages)
    assert "請假申請提交成功" in all_logs
    assert "k0xukPId" not in all_logs
    assert "****" in all_logs

    assert len(notifier.captured_messages) == 1
    email_msg = notifier.captured_messages[0]
    email_body = email_msg.get_content()
    assert marker in email_body
    assert "k0xukPId" not in email_msg["Subject"]
    assert "k0xukPId" not in email_body
    assert "entry.11260725: ****" in email_body

    print(f"\n[E2E_VERIFIED] job_id={job_id} marker={marker} submitted_at_taipei={format_taipei(saved.submitted_at)}")
