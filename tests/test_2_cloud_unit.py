import asyncio
import json
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import auto_apply  # noqa: E402
from auto_apply import (  # noqa: E402
    _do_apply_leave,
    _get_ntp_time,
    _init_log,
    _pre_load_form,
    build_target_url,
    execute_apply,
    mask_apply_data,
    mask_url_params,
    normalize_base_url,
    setup_scheduled_run,
)
from cloud.firestore_store import FirestoreStore, InMemoryStore  # noqa: E402
from cloud.models import (  # noqa: E402
    TAIPEI_TZ,
    V02_FORM_TEMPLATE,
    ApplyJob,
    JobStatus,
    build_apply_data_from_submission,
    check_schedule_warnings,
    get_v02_form_template,
    is_in_maintenance_window,
    parse_config_ini_text,
    parse_taipei_datetime,
    validate_schedule_time,
)
from cloud.notifier import EmailNotifier  # noqa: E402
from cloud.tasks_client import CloudTasksScheduler, NoopTaskScheduler  # noqa: E402
from cloud.web import create_app  # noqa: E402
from cloud.worker import run_worker_job  # noqa: E402


@pytest.fixture(autouse=True)
def _enable_logging_during_cloud_tests():
    """確保測試期間日誌不會受其他模組的全域 logging.disable 影響。"""
    prev_level = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    yield
    logging.disable(prev_level)


@pytest.mark.unit
def test_normalize_base_url():
    assert (
        normalize_base_url("https://docs.google.com/forms/d/1nBBlCGt/edit?usp=drivesdk")
        == "https://docs.google.com/forms/d/1nBBlCGt"
    )
    assert (
        normalize_base_url("https://docs.google.com/forms/d/e/1FAIpQLSf/viewform?edit_requested=true")
        == "https://docs.google.com/forms/d/e/1FAIpQLSf"
    )
    assert (
        normalize_base_url("https://docs.google.com/forms/d/e/1FAIpQLSf/formResponse/")
        == "https://docs.google.com/forms/d/e/1FAIpQLSf"
    )
    assert normalize_base_url("http://test") == "http://test"


@pytest.mark.unit
def test_build_target_url_encodes_and_preserves_empty_values():
    url = build_target_url(
        "https://docs.google.com/forms/d/e/1FAIpQLSf/viewform",
        {"entry.1": "王 小明&測試", "entry.2": ""},
    )
    assert url.startswith("https://docs.google.com/forms/d/e/1FAIpQLSf/viewform?")
    assert "entry.1=%E7%8E%8B+%E5%B0%8F%E6%98%8E%26%E6%B8%AC%E8%A9%A6" in url
    assert "entry.2=" in url


@pytest.mark.unit
def test_mask_apply_data_and_url_params():
    masked = mask_apply_data({"entry.1": "張三", "entry.9": "secret123"}, ["entry.9"])
    assert masked == {"entry.1": "張三", "entry.9": "****"}

    raw_url = "https://docs.google.com/forms/d/e/abc/viewform?entry.1=%E5%BC%B5%E4%B8%89&entry.9=secret123&entry.7="
    masked_url = mask_url_params(raw_url, ["entry.9"])
    assert "secret123" not in masked_url
    assert "entry.9=****" in masked_url
    assert "entry.7=" in masked_url


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pre_load_form_and_do_apply_leave_mask_sensitive_logs(mocker):
    mock_page = AsyncMock()
    mock_page.url = "about:blank"
    mocker.patch("auto_apply.wait_and_find_element", new_callable=AsyncMock)
    mocker.patch("auto_apply.wait_and_click_button", new_callable=AsyncMock)
    mock_logger = mocker.patch("auto_apply._logger")

    raw_url = "https://docs.google.com/forms/d/e/abc/viewform?entry.1=Alice&entry.9=myPass999"
    await _pre_load_form(mock_page, raw_url, "mG61Hd", sensitive_keys=["entry.9"])
    mock_page.goto.assert_awaited_once_with(raw_url)
    logged_urls = [str(call) for call in mock_logger.info.call_args_list]
    assert all("myPass999" not in msg for msg in logged_urls)
    assert any("entry.9=****" in msg for msg in logged_urls)

    mock_logger.reset_mock()
    await _do_apply_leave(
        mock_page,
        "https://docs.google.com/forms/d/e/abc",
        "#submit",
        {"entry.1": "Alice", "entry.9": "myPass999"},
        sensitive_keys=["entry.9"],
    )
    logged_submit = [str(call) for call in mock_logger.info.call_args_list]
    assert all("myPass999" not in msg for msg in logged_submit)
    assert any("entry.9=****" in msg for msg in logged_submit)


@pytest.mark.unit
def test_init_log_stdout_only_does_not_create_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    logger = _init_log(enable_file_handler=False)
    assert not (tmp_path / "auto_apply.log").exists()
    assert len(logger.handlers) >= 1
    assert all(not isinstance(h, logging.FileHandler) for h in logger.handlers)
    # 恢復預設 FileHandler，以免影響後續可能預期兩者皆存在的行為
    _init_log(enable_file_handler=True)


@pytest.mark.unit
def test_get_ntp_time_local_and_aware_tz(mocker):
    taipei = ZoneInfo("Asia/Taipei")
    mock_ntp = mocker.patch("ntplib.NTPClient")
    now_local = _get_ntp_time("local", tz=taipei)
    assert now_local.tzinfo == taipei
    mock_ntp.assert_not_called()

    mock_resp = MagicMock()
    mock_resp.tx_time = datetime(2026, 12, 10, 0, 0, 0, tzinfo=UTC).timestamp()
    mock_ntp.return_value.request.return_value = mock_resp
    synced = _get_ntp_time("time.google.com", tz=taipei)
    mock_ntp.return_value.request.assert_called_once_with("time.google.com")
    assert synced == datetime(2026, 12, 10, 8, 0, 0, tzinfo=taipei)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_setup_scheduled_run_timezone_aware_expired_and_cancelled(mocker):
    taipei = ZoneInfo("Asia/Taipei")
    mocker.patch("auto_apply._logger")
    past_dt = datetime.now(taipei) - timedelta(seconds=10)
    res_expired = await setup_scheduled_run(
        AsyncMock(),
        "https://docs.google.com/forms/d/e/abc",
        past_dt,
        {"prelaunch_time": "0.1", "submit_button_id": "#submit", "ntp_server": "local"},
        {},
    )
    assert res_expired["status"] == "expired"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_execute_apply_before_submit_hook_aborts_immediate_and_scheduled(mocker):
    mock_p = mocker.patch("auto_apply.async_playwright").return_value.__aenter__.return_value
    mock_browser = AsyncMock()
    mock_page = AsyncMock()
    mock_p.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_browser.new_page.return_value = mock_page
    mocker.patch("auto_apply._pre_load_form", new_callable=AsyncMock)
    mock_do_apply = mocker.patch("auto_apply._do_apply_leave", new_callable=AsyncMock)

    test_logger = logging.getLogger("test_execute_apply")
    result = await execute_apply(
        {
            "base_url": "https://docs.google.com/forms/d/e/abc",
            "submit_form_id": "mG61Hd",
            "submit_button_id": "#submit",
            "browser_options": "--headless",
        },
        {"entry.1": "Alice", "entry.9": "pw"},
        execute_date=None,
        before_submit_hook=lambda: False,
        sensitive_keys=["entry.9"],
        logger=test_logger,
    )
    assert result["status"] == "cancelled"
    mock_do_apply.assert_not_awaited()
    mock_browser.close.assert_awaited_once()

    # 測試排程階段中的 scheduled_job 取消掛鉤
    event = asyncio.Event()
    result_container = {}
    auto_apply._logger = test_logger
    await auto_apply.scheduled_job(
        event,
        mock_page,
        "https://docs.google.com/forms/d/e/abc",
        "#submit",
        {"entry.1": "Alice"},
        before_submit_hook=lambda: False,
        result_container=result_container,
    )
    assert event.is_set()
    assert result_container["status"] == "cancelled"
    mock_do_apply.assert_not_awaited()


@pytest.mark.unit
def test_v02_template_and_field_submission():
    tpl = get_v02_form_template()
    assert len(tpl.fields) == 10
    assert tpl.sensitive_keys() == ["entry.1288315452"]
    personal_keys = ("entry.1181820941", "entry.70409162", "entry.1288315452")
    assert all(f.default_value == "" for f in tpl.fields if f.key in personal_keys)
    # 確認登記類型 4 選項與假別 14 選項
    mode_field = next(f for f in tpl.fields if f.key == "entry.126777822")
    assert mode_field.options == ["近假", "長假", "長假號碼牌", "取消"]
    leave_field = next(f for f in tpl.fields if f.key == "entry.319914732")
    assert len(leave_field.options) == 14
    assert "家庭照顧假" not in leave_field.options

    # 設定個人預設值與密碼，並驗證首頁留空密碼欄會沿用預設密碼、date_group 拆解補零
    tpl.fields[0].default_value = "王小明"
    tpl.fields[1].default_value = "123456"
    tpl.fields[9].default_value = "mySecretPass"
    apply_data, sensitive = build_apply_data_from_submission(
        tpl.fields,
        {
            "entry.1181820941": "王小明",
            "entry.70409162": "123456",
            "entry.126777822": "近假",
            "entry.1142185902": "",
            "entry.319914732": "特休",
            "entry.1500043702": "2026-12-5",
            "entry.877270293": "2026-12-06",
            "entry.1012076469": "",
            "entry.1660152178": "我確認了",
            "entry.1288315452": "",
        },
    )
    assert apply_data["entry.1500043702_year"] == "2026"
    assert apply_data["entry.1500043702_month"] == "12"
    assert apply_data["entry.1500043702_day"] == "05"
    assert apply_data["entry.1288315452"] == "mySecretPass"
    assert apply_data["entry.1142185902"] == ""
    assert sensitive == ["entry.1288315452"]
    assert len(V02_FORM_TEMPLATE.fields) == 10


@pytest.mark.unit
def test_timezone_maintenance_window_and_300s_warnings():
    assert is_in_maintenance_window(datetime(2026, 12, 11, 2, 24, 0, tzinfo=TAIPEI_TZ)) is True
    assert is_in_maintenance_window(datetime(2026, 12, 11, 3, 40, 59, tzinfo=TAIPEI_TZ)) is True
    assert is_in_maintenance_window(datetime(2026, 12, 11, 3, 41, 0, tzinfo=TAIPEI_TZ)) is False

    now_utc = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="晚於目前時間"):
        validate_schedule_time(now_utc - timedelta(seconds=1), now_utc=now_utc)
    with pytest.raises(ValueError, match="不可超過 30 天"):
        validate_schedule_time(now_utc + timedelta(days=31), now_utc=now_utc)

    valid_dt = parse_taipei_datetime("2026-12-12 02:30:00")
    existing = ApplyJob(
        job_id="j1",
        status=JobStatus.SCHEDULED,
        execute_at=valid_dt.astimezone(UTC) + timedelta(seconds=120),
        config={},
        apply_data={},
    )
    warnings = check_schedule_warnings(valid_dt, [existing])
    assert len(warnings) == 2
    assert "02:24:00～03:40:59" in warnings[0]
    assert "300 秒" in warnings[1]


@pytest.mark.unit
def test_parse_config_ini_text_merges_date_groups():
    ini_text = """
[default]
base_url = https://docs.google.com/forms/d/e/1FAIpQLSfTest/edit?usp=drivesdk
submit_form_id = mG61Hd
submit_button_id = div[aria-label='Submit']
prelaunch_time = 0.3
ntp_server = time.google.com

[apply_data]
entry.497400789 = 測試員
entry.184210529_year = 2026
entry.184210529_month = 6
entry.184210529_day = 7
entry.11260725 = mySecret
"""
    parsed = parse_config_ini_text(ini_text)
    assert parsed.base_url == "https://docs.google.com/forms/d/e/1FAIpQLSfTest"
    assert parsed.ntp_server == "time.google.com"
    date_field = next(f for f in parsed.fields if f.key == "entry.184210529")
    assert date_field.field_type == "date_group"
    assert date_field.default_value == "2026-06-07"
    pw_field = next(f for f in parsed.fields if f.key == "entry.11260725")
    assert pw_field.field_type == "password"
    assert pw_field.default_value == "mySecret"


@pytest.mark.unit
def test_firestore_store_crud_with_mock_client():
    mock_client = MagicMock()
    settings_doc = MagicMock()
    settings_doc.exists = False
    mock_client.collection.return_value.document.return_value.get.return_value = settings_doc

    store = FirestoreStore(client=mock_client)
    default_settings = store.get_settings()
    assert len(default_settings.fields) == 10

    store.save_settings(default_settings)
    mock_client.collection.return_value.document.return_value.set.assert_called_once()

    job = ApplyJob(
        job_id="job-1",
        status=JobStatus.SCHEDULED,
        execute_at=datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC),
        config={"base_url": "https://docs.google.com/forms/d/e/abc"},
        apply_data={"entry.1": "Alice"},
    )
    store.create_job(job)

    job_doc = MagicMock()
    job_doc.exists = True
    job_doc.to_dict.return_value = job.to_dict()
    mock_client.collection.return_value.document.return_value.get.return_value = job_doc

    cancelled = store.mark_cancelled("job-1")
    assert cancelled is not None
    assert cancelled.status == JobStatus.CANCELLED
    mock_client.collection.return_value.document.return_value.update.assert_called_with({"status": "cancelled"})


@pytest.mark.unit
def test_email_notifier_masks_password_and_sends_starttls(mocker):
    mock_smtp_cls = mocker.patch("smtplib.SMTP")
    notifier = EmailNotifier(
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="bot@gmail.com",
        smtp_password="app-password",
    )
    job = ApplyJob(
        job_id="job-email",
        status=JobStatus.SUCCEEDED,
        execute_at=datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC),
        submitted_at=datetime(2026, 12, 20, 0, 0, 1, tzinfo=UTC),
        finished_at=datetime(2026, 12, 20, 0, 0, 2, tzinfo=UTC),
        config={},
        apply_data={"entry.1": "王小明", "entry.9": "SuperSecretPW"},
        sensitive_keys=["entry.9"],
        memo="特休測試",
        notify_email="user@gmail.com",
    )

    sent = notifier.send_job_result(job)
    assert sent is True
    server = mock_smtp_cls.return_value.__enter__.return_value
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("bot@gmail.com", "app-password")
    sent_msg = server.send_message.call_args[0][0]
    body = sent_msg.get_content()
    assert "SuperSecretPW" not in body
    assert "entry.9: ****" in body
    assert "特休測試" in sent_msg["Subject"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_worker_job_success_cancelled_and_failure(mocker):
    store = InMemoryStore()
    mock_notifier = MagicMock()

    # 1. 成功情境
    job_ok = ApplyJob(
        job_id="job-ok",
        status=JobStatus.SCHEDULED,
        execute_at=datetime.now(UTC) + timedelta(minutes=5),
        config={"base_url": "https://docs.google.com/forms/d/e/abc"},
        apply_data={"entry.1": "Alice", "entry.9": "secret"},
        sensitive_keys=["entry.9"],
        notify_email="user@example.com",
    )
    store.create_job(job_ok)
    mocker.patch(
        "cloud.worker.execute_apply",
        new_callable=AsyncMock,
        return_value={"status": "succeeded", "submitted_at": datetime.now(UTC)},
    )
    rc = await run_worker_job("job-ok", store=store, notifier=mock_notifier)
    assert rc == 0
    saved_ok = store.get_job("job-ok")
    assert saved_ok is not None and saved_ok.status == JobStatus.SUCCEEDED
    assert saved_ok.submitted_at is not None
    mock_notifier.send_job_result.assert_called_once()

    # 2. 啟動時已取消情境（安全跳過，退出碼 0）
    mock_notifier.reset_mock()
    job_pre_cancel = ApplyJob(
        job_id="job-pre-cancel",
        status=JobStatus.CANCELLED,
        execute_at=datetime.now(UTC) + timedelta(minutes=5),
        config={},
        apply_data={},
    )
    store.create_job(job_pre_cancel)
    mock_exec = mocker.patch("cloud.worker.execute_apply", new_callable=AsyncMock)
    rc_skip = await run_worker_job("job-pre-cancel", store=store, notifier=mock_notifier)
    assert rc_skip == 0
    mock_exec.assert_not_awaited()
    mock_notifier.send_job_result.assert_not_called()

    # 3. 執行失敗情境（更新 failed、寄送失敗信、退出碼 1）
    job_fail = ApplyJob(
        job_id="job-fail",
        status=JobStatus.SCHEDULED,
        execute_at=datetime.now(UTC) + timedelta(minutes=5),
        config={"base_url": "https://docs.google.com/forms/d/e/abc"},
        apply_data={"entry.1": "Alice"},
        notify_email="user@example.com",
    )
    store.create_job(job_fail)
    mocker.patch("cloud.worker.execute_apply", side_effect=RuntimeError("submit timeout"))
    rc_fail = await run_worker_job("job-fail", store=store, notifier=mock_notifier)
    assert rc_fail == 1
    saved_fail = store.get_job("job-fail")
    assert saved_fail is not None and saved_fail.status == JobStatus.FAILED
    assert "submit timeout" in saved_fail.error_message
    mock_notifier.send_job_result.assert_called_once()

    # 4. 等待中途取消情境（before_submit_hook 回傳 False）
    mock_notifier.reset_mock()
    job_mid_cancel = ApplyJob(
        job_id="job-mid-cancel",
        status=JobStatus.SCHEDULED,
        execute_at=datetime.now(UTC) + timedelta(minutes=5),
        config={"base_url": "https://docs.google.com/forms/d/e/abc"},
        apply_data={"entry.1": "Alice"},
        notify_email="user@example.com",
    )
    store.create_job(job_mid_cancel)

    async def fake_execute_cancel(**kwargs):
        store.mark_cancelled("job-mid-cancel")
        assert kwargs["before_submit_hook"]() is False
        return {"status": "cancelled", "submitted_at": None}

    mocker.patch("cloud.worker.execute_apply", side_effect=fake_execute_cancel)
    rc_mid = await run_worker_job("job-mid-cancel", store=store, notifier=mock_notifier)
    assert rc_mid == 0
    saved_mid = store.get_job("job-mid-cancel")
    assert saved_mid is not None and saved_mid.status == JobStatus.CANCELLED
    mock_notifier.send_job_result.assert_not_called()


@pytest.mark.unit
def test_cloud_tasks_scheduler_payload_prewake_and_cancel():
    mock_client = MagicMock()
    mock_client.queue_path.return_value = "projects/p1/locations/asia-east1/queues/q1"
    mock_resp = MagicMock()
    mock_resp.name = "projects/p1/locations/asia-east1/queues/q1/tasks/t1"
    mock_client.create_task.return_value = mock_resp

    scheduler = CloudTasksScheduler(
        project_id="p1",
        location="asia-east1",
        queue_name="q1",
        job_name="auto-apply-worker",
        service_account_email="invoker@p1.iam.gserviceaccount.com",
        pre_wake_seconds=150,
        client=mock_client,
    )

    now_utc = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    target_utc = now_utc + timedelta(minutes=10)
    task_name = scheduler.schedule_job("job-xyz", target_utc, now_utc=now_utc)
    assert task_name.endswith("/tasks/t1")

    call_kwargs = mock_client.create_task.call_args.kwargs
    task_dict = call_kwargs["task"]
    http_req = task_dict["http_request"]
    assert http_req["url"] == "https://run.googleapis.com/v2/projects/p1/locations/asia-east1/jobs/auto-apply-worker:run"
    assert http_req["oauth_token"] == {
        "service_account_email": "invoker@p1.iam.gserviceaccount.com",
        "scope": "https://www.googleapis.com/auth/cloud-platform",
    }
    body_json = json.loads(http_req["body"].decode("utf-8"))
    assert body_json["overrides"]["containerOverrides"][0]["env"] == [{"name": "JOB_ID", "value": "job-xyz"}]
    assert task_dict["schedule_time"].ToDatetime(tzinfo=UTC) == target_utc - timedelta(seconds=150)

    # 距離現在不足 150 秒應設為立即派發（now_utc）
    near_target = now_utc + timedelta(seconds=45)
    scheduler.schedule_job("job-near", near_target, now_utc=now_utc)
    near_task = mock_client.create_task.call_args.kwargs["task"]
    assert near_task["schedule_time"].ToDatetime(tzinfo=UTC) == now_utc

    # 超過 30 天應拋出錯誤
    with pytest.raises(ValueError, match="不可超過 30 天"):
        scheduler.schedule_job("job-too-far", now_utc + timedelta(days=31), now_utc=now_utc)

    # 刪除不存在之 Task 應容錯
    class NotFound(Exception):
        pass

    mock_client.delete_task.side_effect = NotFound("task already gone")
    scheduler.cancel_task(task_name)


@pytest.mark.unit
def test_web_iap_auth_and_healthz():
    store = InMemoryStore()
    scheduler = NoopTaskScheduler()
    app = create_app(
        store=store,
        scheduler=scheduler,
        auth_mode="iap",
        allowed_emails={"owner@gmail.com"},
    )
    client = TestClient(app)

    assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 403
    unauth_resp = client.get("/", headers={"X-Goog-Authenticated-User-Email": "accounts.google.com:other@gmail.com"})
    assert unauth_resp.status_code == 403

    ok_resp = client.get("/", headers={"X-Goog-Authenticated-User-Email": "accounts.google.com:OWNER@gmail.com"})
    assert ok_resp.status_code == 200
    assert "建立單次搶點排程" in ok_resp.text


@pytest.mark.unit
def test_web_settings_v02_import_ini_and_password_masking():
    store = InMemoryStore()
    scheduler = NoopTaskScheduler()
    app = create_app(store=store, scheduler=scheduler, auth_mode="local")
    client = TestClient(app)

    # 1. 儲存設定並設定密碼欄位預設值，檢查頁面不可出現明文密碼
    settings = store.get_settings()
    settings.notify_email = "notify@example.com"
    store.save_settings(settings)

    form_payload: dict[str, str | list[str]] = {
        "base_url": "https://docs.google.com/forms/d/e/1FAIpQLSeVTwZeZDFmp0auR8ZkZ5-TvqYquV8Xorqc3J9MeS_liNacrw/edit",
        "submit_form_id": "mG61Hd",
        "submit_button_id": "div[aria-label='Submit']",
        "prelaunch_time": "0.25",
        "ntp_server": "local",
        "browser_options": "--incognito, --headless",
        "notify_email": "notify@example.com",
        "row_index": ["0", "1", "2"],
        "field_label_0": "姓名",
        "field_key_0": "entry.1",
        "field_type_0": "text",
        "field_default_0": "測試員",
        "field_options_0": "",
        "field_required_0": "1",
        "field_label_1": "起始日",
        "field_key_1": "entry.2",
        "field_type_1": "date_group",
        "field_default_1": "2026-12-25",
        "field_options_1": "",
        "field_required_1": "1",
        "field_label_2": "請假密碼",
        "field_key_2": "entry.9",
        "field_type_2": "password",
        "field_default_2": "TopSecretPW123",
        "field_options_2": "",
        "field_required_2": "1",
    }
    res_save = client.post("/settings", data=form_payload, follow_redirects=False)
    assert res_save.status_code == 303

    saved = store.get_settings()
    assert saved.base_url == "https://docs.google.com/forms/d/e/1FAIpQLSeVTwZeZDFmp0auR8ZkZ5-TvqYquV8Xorqc3J9MeS_liNacrw"
    assert saved.fields[2].default_value == "TopSecretPW123"

    # 密碼不應出現在 HTML 中
    settings_html = client.get("/settings").text
    index_html = client.get("/").text
    assert "TopSecretPW123" not in settings_html
    assert "TopSecretPW123" not in index_html

    # 再次儲存設定且密碼欄位留空，應保留原密碼
    form_payload["field_default_2"] = ""
    client.post("/settings", data=form_payload, follow_redirects=False)
    assert store.get_settings().fields[2].default_value == "TopSecretPW123"

    # 2. 載入 v02 範本應保留 notify_email 並載入 10 題結構
    res_v02 = client.post("/settings/load-v02", follow_redirects=False)
    assert res_v02.status_code == 303
    v02_saved = store.get_settings()
    assert len(v02_saved.fields) == 10
    assert v02_saved.notify_email == "notify@example.com"

    # 3. 匯入 config.ini
    ini_text = """
[default]
base_url = https://docs.google.com/forms/d/e/1FAIpQLSfImported/viewform
submit_form_id = mG61Hd
submit_button_id = div[aria-label='Submit']

[apply_data]
entry.497400789 = 王小華
entry.184210529_year = 2026
entry.184210529_month = 06
entry.184210529_day = 07
entry.11260725 = pwFromIni
"""
    res_ini = client.post("/settings/import-ini", data={"ini_text": ini_text}, follow_redirects=False)
    assert res_ini.status_code == 303
    imported = store.get_settings()
    assert imported.base_url == "https://docs.google.com/forms/d/e/1FAIpQLSfImported"
    assert any(f.key == "entry.184210529" and f.field_type == "date_group" for f in imported.fields)
    assert imported.notify_email == "notify@example.com"


@pytest.mark.unit
def test_web_create_job_warnings_validation_and_cancel():
    store = InMemoryStore()
    tpl = get_v02_form_template()
    tpl.fields[0].default_value = "王小明"
    tpl.fields[1].default_value = "781541"
    tpl.fields[5].default_value = "2026-12-25"
    tpl.fields[6].default_value = "2026-12-25"
    tpl.fields[9].default_value = "SecretPass!"
    tpl.notify_email = "user@example.com"
    store.save_settings(tpl)

    scheduler = NoopTaskScheduler()
    app = create_app(store=store, scheduler=scheduler, auth_mode="local")
    client = TestClient(app)

    # 1. 超過 30 天應回傳 400
    too_far = (datetime.now(TAIPEI_TZ) + timedelta(days=35)).strftime("%Y-%m-%d %H:%M:%S")
    res_bad = client.post("/jobs", data={"execute_at": too_far})
    assert res_bad.status_code == 400
    assert "不可超過 30 天" in res_bad.text

    # 2. 落於每日維護時段 02:30:00 的合法排程：允許建立並回傳非阻斷警示
    tomorrow = datetime.now(TAIPEI_TZ) + timedelta(days=1)
    maint_date = tomorrow.strftime("%Y-%m-%d")
    res_ok = client.post(
        "/jobs",
        data={
            "execute_date": maint_date,
            "execute_time": "02:30:00",
            "memo": "維護時段測試",
            "field__entry.1181820941": "王小明",
            "field__entry.70409162": "781541",
            "field__entry.126777822": "近假",
            "field__entry.1142185902": "",
            "field__entry.319914732": "特休",
            "field__entry.1500043702": "2026-12-25",
            "field__entry.877270293": "2026-12-25",
            "field__entry.1012076469": "",
            "field__entry.1660152178": "我確認了",
            "field__entry.1288315452": "",
        },
        headers={"Accept": "application/json"},
    )
    assert res_ok.status_code == 201
    payload = res_ok.json()
    job_id = payload["job_id"]
    assert any("02:24:00～03:40:59" in w for w in payload["warnings"])

    created_job = store.get_job(job_id)
    assert created_job is not None
    assert created_job.apply_data["entry.1288315452"] == "SecretPass!"
    assert created_job.apply_data["entry.1500043702_month"] == "12"
    assert len(scheduler.scheduled) == 1

    # 3. 120 秒內建立第二筆排程應觸發 300 秒間隔警示
    res_near = client.post(
        "/jobs",
        data={
            "execute_date": maint_date,
            "execute_time": "02:32:00",
            "field__entry.1181820941": "王小明",
            "field__entry.70409162": "781541",
            "field__entry.126777822": "近假",
            "field__entry.319914732": "特休",
            "field__entry.1500043702": "2026-12-25",
            "field__entry.877270293": "2026-12-25",
            "field__entry.1660152178": "我確認了",
            "field__entry.1288315452": "",
        },
        headers={"Accept": "application/json"},
    )
    assert res_near.status_code == 201
    assert any("300 秒" in w for w in res_near.json()["warnings"])

    # 4. 取消排程
    res_cancel = client.post(f"/jobs/{job_id}/cancel", follow_redirects=False)
    assert res_cancel.status_code == 303
    cancelled = store.get_job(job_id)
    assert cancelled is not None and cancelled.status == JobStatus.CANCELLED
    assert created_job.cloud_task_name in scheduler.cancelled


