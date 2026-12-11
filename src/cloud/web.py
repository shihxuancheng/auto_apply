from __future__ import annotations

import configparser
import os
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from auto_apply import normalize_base_url
from cloud.firestore_store import FirestoreStore, InMemoryStore, StoreProtocol
from cloud.models import (
    TAIPEI_TZ,
    UTC_TZ,
    VALID_FIELD_TYPES,
    ApplyJob,
    DefaultSettings,
    FieldDefinition,
    JobStatus,
    build_apply_data_from_submission,
    check_schedule_warnings,
    format_taipei,
    get_v02_form_template,
    parse_config_ini_text,
    parse_taipei_datetime,
    to_utc,
    validate_schedule_time,
)
from cloud.tasks_client import CloudTasksScheduler, NoopTaskScheduler, SchedulerProtocol

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def _parse_allowed_emails(raw_value: str | None) -> set[str]:
    if not raw_value:
        return set()
    return {item.strip().lower() for item in raw_value.split(",") if item.strip()}


def extract_iap_email(raw_header: str | None) -> str:
    if not raw_header:
        return ""
    cleaned = raw_header.strip()
    if ":" in cleaned:
        _, cleaned = cleaned.split(":", 1)
    return cleaned.strip().lower()


def _build_redirect_url(path: str, **params: str | list[str]) -> str:
    pairs: list[tuple[str, str]] = []
    for k, v in params.items():
        if isinstance(v, list):
            for item in v:
                if item:
                    pairs.append((k, item))
        elif v:
            pairs.append((k, v))
    if not pairs:
        return path
    return f"{path}?{urlencode(pairs)}"


def create_app(
    store: StoreProtocol | None = None,
    scheduler: SchedulerProtocol | None = None,
    auth_mode: str | None = None,
    allowed_emails: set[str] | None = None,
) -> FastAPI:
    app = FastAPI(title="Auto Apply Web UI")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    resolved_auth_mode = (auth_mode or os.getenv("AUTH_MODE", "iap")).strip().lower()
    resolved_allowed = (
        {e.strip().lower() for e in allowed_emails if e.strip()}
        if allowed_emails is not None
        else _parse_allowed_emails(os.getenv("ALLOWED_EMAILS", ""))
    )

    if store is None:
        store_mode = os.getenv("STORE_MODE", "firestore").strip().lower()
        if store_mode == "memory":
            store = InMemoryStore()
        else:
            store = FirestoreStore(
                project_id=os.getenv("GCP_PROJECT_ID") or None,
                database=os.getenv("FIRESTORE_DATABASE", "(default)"),
            )

    if scheduler is None:
        scheduler_mode = os.getenv("SCHEDULER_MODE", "cloud_tasks").strip().lower()
        if scheduler_mode == "noop":
            scheduler = NoopTaskScheduler()
        else:
            scheduler = CloudTasksScheduler.from_env()

    app.state.store = store
    app.state.scheduler = scheduler

    def require_user(request: Request) -> str:
        if resolved_auth_mode == "local":
            return os.getenv("LOCAL_USER_EMAIL", "dev@local").strip()
        email = extract_iap_email(request.headers.get("X-Goog-Authenticated-User-Email"))
        if not email or email not in resolved_allowed:
            raise HTTPException(status_code=403, detail="未經授權的存取：請透過允許的 Google 帳號登入。")
        return email

    def render_index(
        request: Request,
        user_email: str,
        *,
        status_code: int = 200,
        message: str = "",
        error: str = "",
        warnings: list[str] | None = None,
        submitted_values: dict[str, str] | None = None,
        form_memo: str = "",
        default_execute_date: str | None = None,
        default_execute_time: str | None = None,
    ) -> HTMLResponse:
        settings = store.get_settings()
        all_jobs = store.list_jobs(limit=50)
        upcoming_jobs = sorted(
            [j for j in all_jobs if j.status in (JobStatus.SCHEDULED, JobStatus.RUNNING)],
            key=lambda j: j.execute_at,
        )
        history_jobs = [j for j in all_jobs if j.status not in (JobStatus.SCHEDULED, JobStatus.RUNNING)]

        now_taipei = datetime.now(TAIPEI_TZ)
        exec_date_val = default_execute_date or now_taipei.strftime("%Y-%m-%d")
        exec_time_val = default_execute_time or "08:00:00"

        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "active_page": "index",
                "user_email": user_email,
                "settings": settings,
                "upcoming_jobs": upcoming_jobs,
                "history_jobs": history_jobs,
                "scheduled_iso_list": [to_utc(j.execute_at).isoformat() for j in upcoming_jobs],
                "format_taipei": format_taipei,
                "default_execute_date": exec_date_val,
                "default_execute_time": exec_time_val,
                "message": message,
                "error": error,
                "warnings": warnings or [],
                "submitted_values": submitted_values or {},
                "form_memo": form_memo,
            },
            status_code=status_code,
        )

    def render_settings(
        request: Request,
        user_email: str,
        *,
        settings: DefaultSettings | None = None,
        status_code: int = 200,
        message: str = "",
        error: str = "",
    ) -> HTMLResponse:
        current_settings = settings or store.get_settings()
        return templates.TemplateResponse(
            request=request,
            name="settings.html",
            context={
                "active_page": "settings",
                "user_email": user_email,
                "settings": current_settings,
                "valid_field_types": VALID_FIELD_TYPES,
                "message": message,
                "error": error,
            },
            status_code=status_code,
        )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    async def index_page(request: Request):
        user_email = require_user(request)
        return render_index(
            request,
            user_email,
            message=request.query_params.get("msg", ""),
            error=request.query_params.get("err", ""),
            warnings=request.query_params.getlist("warn"),
        )

    @app.post("/jobs")
    async def create_job_endpoint(request: Request):
        user_email = require_user(request)
        settings = store.get_settings()
        form = await request.form()

        raw_execute_at = str(form.get("execute_at") or "").strip()
        raw_date = str(form.get("execute_date") or "").strip()
        raw_time = str(form.get("execute_time") or "").strip()
        memo = str(form.get("memo") or "").strip()

        submitted_values: dict[str, str] = {}
        for f in settings.fields:
            if f"field__{f.key}" in form:
                submitted_values[f.key] = str(form.get(f"field__{f.key}") or "")
            elif f.key in form:
                submitted_values[f.key] = str(form.get(f.key) or "")

        wants_json = "application/json" in request.headers.get("accept", "")

        try:
            if raw_execute_at:
                execute_taipei = parse_taipei_datetime(raw_execute_at)
            elif raw_date and raw_time:
                execute_taipei = parse_taipei_datetime(f"{raw_date} {raw_time}")
            else:
                raise ValueError("請完整輸入目標執行日期與時間。")

            execute_utc = validate_schedule_time(execute_taipei)
            apply_data, sensitive_keys = build_apply_data_from_submission(settings.fields, submitted_values)
        except ValueError as exc:
            if wants_json:
                return JSONResponse({"error": str(exc)}, status_code=400)
            return render_index(
                request,
                user_email,
                status_code=400,
                error=str(exc),
                submitted_values=submitted_values,
                form_memo=memo,
                default_execute_date=raw_date or None,
                default_execute_time=raw_time or None,
            )

        exec_config = settings.to_execution_config()
        override_prelaunch = str(form.get("override_prelaunch_time") or "").strip()
        if override_prelaunch:
            try:
                exec_config["prelaunch_time"] = str(float(override_prelaunch))
            except ValueError:
                err_msg = "提前點擊秒數必須為有效數字。"
                if wants_json:
                    return JSONResponse({"error": err_msg}, status_code=400)
                return render_index(request, user_email, status_code=400, error=err_msg)

        override_email = str(form.get("override_notify_email") or "").strip()
        notify_email = override_email or settings.notify_email

        existing_jobs = store.list_jobs(limit=50)
        warnings = check_schedule_warnings(execute_taipei, existing_jobs)

        job_id = uuid.uuid4().hex[:12]
        job = ApplyJob(
            job_id=job_id,
            status=JobStatus.SCHEDULED,
            execute_at=execute_utc,
            config=exec_config,
            apply_data=apply_data,
            sensitive_keys=sensitive_keys,
            memo=memo,
            notify_email=notify_email,
            created_by=user_email,
            created_at=datetime.now(UTC_TZ),
        )
        store.create_job(job)

        try:
            task_name = scheduler.schedule_job(job_id, execute_utc)
            store.update_job(job_id, cloud_task_name=task_name)
        except Exception as exc:
            store.update_job(job_id, status=JobStatus.FAILED, error_message=f"建立雲端排程失敗: {exc}")
            err_msg = f"建立雲端排程失敗：{exc}"
            if wants_json:
                return JSONResponse({"error": err_msg}, status_code=500)
            return render_index(
                request,
                user_email,
                status_code=500,
                error=err_msg,
                submitted_values=submitted_values,
                form_memo=memo,
            )

        if wants_json:
            return JSONResponse({"job_id": job_id, "status": "scheduled", "warnings": warnings}, status_code=201)

        redirect_url = _build_redirect_url(
            "/",
            msg=f"已成功預約排程（{format_taipei(execute_utc)} 台灣時間，編號 {job_id}）",
            warn=warnings,
        )
        return RedirectResponse(url=redirect_url, status_code=303)

    @app.post("/jobs/{job_id}/cancel")
    async def cancel_job_endpoint(request: Request, job_id: str):
        require_user(request)
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="找不到指定排程。")
        store.mark_cancelled(job_id)
        scheduler.cancel_task(job.cloud_task_name)
        return RedirectResponse(url=_build_redirect_url("/", msg=f"已取消排程 {job_id}"), status_code=303)

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(request: Request):
        user_email = require_user(request)
        return render_settings(
            request,
            user_email,
            message=request.query_params.get("msg", ""),
            error=request.query_params.get("err", ""),
        )

    @app.post("/settings")
    async def save_settings_endpoint(request: Request):
        user_email = require_user(request)
        existing = store.get_settings()
        existing_passwords = {
            f.key: f.default_value for f in existing.fields if f.field_type == "password" and f.key
        }

        form = await request.form()
        row_indices = [str(x) for x in form.getlist("row_index")]

        new_fields: list[FieldDefinition] = []
        if row_indices:
            for idx in row_indices:
                key = str(form.get(f"field_key_{idx}") or "").strip()
                if not key:
                    continue
                label = str(form.get(f"field_label_{idx}") or key).strip()
                raw_type = str(form.get(f"field_type_{idx}") or "text").strip()
                field_type = raw_type if raw_type in VALID_FIELD_TYPES else "text"
                raw_default = str(form.get(f"field_default_{idx}") or "")
                if field_type == "password" and raw_default == "":
                    raw_default = existing_passwords.get(key, "")
                raw_options = str(form.get(f"field_options_{idx}") or "")
                options = [opt.strip() for opt in raw_options.splitlines() if opt.strip()]
                required = str(form.get(f"field_required_{idx}") or "") in ("1", "true", "on", "yes")
                new_fields.append(
                    FieldDefinition(
                        key=key,
                        label=label,
                        field_type=field_type,  # type: ignore[arg-type]
                        default_value=raw_default,
                        options=options,
                        required=required,
                    )
                )
        else:
            new_fields = existing.fields

        try:
            prelaunch_val = float(str(form.get("prelaunch_time") or existing.prelaunch_time))
        except ValueError:
            return render_settings(
                request,
                user_email,
                settings=existing,
                status_code=400,
                error="提前點擊秒數格式錯誤。",
            )

        updated = DefaultSettings(
            base_url=normalize_base_url(str(form.get("base_url") or existing.base_url)),
            submit_form_id=str(form.get("submit_form_id") or existing.submit_form_id).strip(),
            submit_button_id=str(form.get("submit_button_id") or existing.submit_button_id).strip(),
            prelaunch_time=prelaunch_val,
            ntp_server=str(form.get("ntp_server") or existing.ntp_server).strip() or "local",
            browser_options=str(form.get("browser_options") or existing.browser_options).strip(),
            notify_email=str(form.get("notify_email") or "").strip(),
            fields=new_fields,
        )
        store.save_settings(updated)
        return RedirectResponse(url=_build_redirect_url("/settings", msg="設定已儲存。"), status_code=303)

    @app.post("/settings/load-v02")
    async def load_v02_template_endpoint(request: Request):
        require_user(request)
        existing = store.get_settings()
        tpl = get_v02_form_template()
        tpl.notify_email = existing.notify_email
        store.save_settings(tpl)
        return RedirectResponse(
            url=_build_redirect_url("/settings", msg="已載入 v02 正式表單欄位範本（請補填姓名、員工代號與請假密碼）。"),
            status_code=303,
        )

    @app.post("/settings/import-ini")
    async def import_ini_endpoint(request: Request):
        user_email = require_user(request)
        existing = store.get_settings()
        form = await request.form()
        ini_text = str(form.get("ini_text") or "")
        try:
            parsed = parse_config_ini_text(ini_text)
        except (ValueError, configparser.Error) as exc:
            return render_settings(
                request,
                user_email,
                settings=existing,
                status_code=400,
                error=f"匯入失敗：{exc}",
            )

        if not parsed.notify_email:
            parsed.notify_email = existing.notify_email
        store.save_settings(parsed)
        return RedirectResponse(
            url=_build_redirect_url("/settings", msg="已成功從 config.ini 匯入設定與欄位！"),
            status_code=303,
        )

    return app


def web_main() -> None:
    port = int(os.getenv("PORT", "8080"))
    uvicorn.run(create_app(), host="0.0.0.0", port=port)


if __name__ == "__main__":
    web_main()
