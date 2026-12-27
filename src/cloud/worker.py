from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime

from auto_apply import _init_log, execute_apply
from cloud.firestore_store import FirestoreStore, StoreProtocol
from cloud.models import UTC_TZ, JobStatus, to_taipei
from cloud.notifier import EmailNotifier


async def run_worker_job(
    job_id: str,
    store: StoreProtocol,
    notifier: EmailNotifier | None = None,
    logger: logging.Logger | None = None,
) -> int:
    """執行單次雲端請假任務：檢查狀態、提交表單、更新 Firestore 並寄送通知。"""
    active_logger = logger or _init_log(enable_file_handler=False)

    job = store.get_job(job_id)
    if job is None:
        active_logger.warning(f"找不到任務 {job_id}，略過執行。")
        return 0

    if job.status != JobStatus.SCHEDULED:
        active_logger.info(f"任務 {job_id} 目前狀態為 {job.status.value}（非 scheduled），安全略過。")
        return 0

    store.update_job(job_id, status=JobStatus.RUNNING, started_at=datetime.now(UTC_TZ))

    def before_submit_hook() -> bool:
        latest = store.get_job(job_id)
        if latest is None or latest.status == JobStatus.CANCELLED:
            active_logger.info(f"任務 {job_id} 於送出前已取消，中止提交。")
            return False
        return True

    exit_code = 0
    try:
        result = await execute_apply(
            default_config=job.config,
            apply_data=job.apply_data,
            execute_date=to_taipei(job.execute_at),
            before_submit_hook=before_submit_hook,
            sensitive_keys=job.sensitive_keys,
            logger=active_logger,
        )
        result_status = result.get("status")
        now_utc = datetime.now(UTC_TZ)

        if result_status == "cancelled":
            store.update_job(job_id, status=JobStatus.CANCELLED, finished_at=now_utc)
            return 0

        if result_status == "expired":
            store.update_job(
                job_id,
                status=JobStatus.FAILED,
                finished_at=now_utc,
                error_message="目標執行時間已過，未送出表單。",
            )
            exit_code = 1
        else:
            submitted_at = result.get("submitted_at") or now_utc
            store.update_job(
                job_id,
                status=JobStatus.SUCCEEDED,
                submitted_at=submitted_at,
                finished_at=now_utc,
            )
            exit_code = 0
    except Exception as exc:
        now_utc = datetime.now(UTC_TZ)
        active_logger.error(f"Worker 執行任務 {job_id} 失敗: {exc}")
        store.update_job(
            job_id,
            status=JobStatus.FAILED,
            finished_at=now_utc,
            error_message=str(exc),
        )
        exit_code = 1

    if notifier is not None:
        updated_job = store.get_job(job_id)
        if updated_job is not None and updated_job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED):
            try:
                notifier.send_job_result(updated_job)
            except Exception as notify_exc:
                active_logger.error(f"寄送結果通知信失敗: {notify_exc}")

    return exit_code


def worker_main() -> None:
    job_id = os.getenv("JOB_ID", "").strip()
    if not job_id and len(sys.argv) > 1:
        job_id = sys.argv[1].strip()

    logger = _init_log(enable_file_handler=False)
    if not job_id:
        logger.error("未設定 JOB_ID 環境變數，無法執行 Worker。")
        sys.exit(1)

    store = FirestoreStore(
        project_id=os.getenv("GCP_PROJECT_ID") or None,
        database=os.getenv("FIRESTORE_DATABASE", "(default)"),
    )
    notifier = EmailNotifier.from_env()
    exit_code = asyncio.run(run_worker_job(job_id=job_id, store=store, notifier=notifier, logger=logger))
    sys.exit(exit_code)


if __name__ == "__main__":
    worker_main()
