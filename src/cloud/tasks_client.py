from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta
from typing import Any, Protocol

from cloud.models import UTC_TZ, to_utc, validate_schedule_time


class SchedulerProtocol(Protocol):
    def schedule_job(self, job_id: str, execute_at_utc: datetime) -> str: ...
    def cancel_task(self, task_name: str | None) -> None: ...


class CloudTasksScheduler:
    """透過 Cloud Tasks 排入單次延遲任務，於執行前 150 秒以 OAuth 觸發 Cloud Run Job。"""

    def __init__(
        self,
        project_id: str,
        location: str,
        queue_name: str,
        job_name: str,
        service_account_email: str,
        pre_wake_seconds: int = 150,
        client: Any | None = None,
    ) -> None:
        self.project_id = project_id.strip()
        self.location = location.strip()
        self.queue_name = queue_name.strip()
        self.job_name = job_name.strip()
        self.service_account_email = service_account_email.strip()
        self.pre_wake_seconds = int(pre_wake_seconds)
        self._client = client

    @classmethod
    def from_env(cls) -> CloudTasksScheduler:
        return cls(
            project_id=os.getenv("GCP_PROJECT_ID", ""),
            location=os.getenv("GCP_REGION", "asia-east1"),
            queue_name=os.getenv("CLOUD_TASKS_QUEUE", "auto-apply-queue"),
            job_name=os.getenv("WORKER_JOB_NAME", "auto-apply-worker"),
            service_account_email=os.getenv("TASKS_INVOKER_SA", ""),
            pre_wake_seconds=int(os.getenv("PRE_WAKE_SECONDS", "150")),
        )

    @property
    def client(self) -> Any:
        if self._client is None:
            from google.cloud import tasks_v2

            self._client = tasks_v2.CloudTasksClient()
        return self._client

    def schedule_job(
        self,
        job_id: str,
        execute_at_utc: datetime,
        now_utc: datetime | None = None,
    ) -> str:
        from google.cloud import tasks_v2
        from google.protobuf import timestamp_pb2

        reference_now = to_utc(now_utc) if now_utc is not None else datetime.now(UTC_TZ)
        target_utc = validate_schedule_time(execute_at_utc, now_utc=reference_now)
        wake_time = max(reference_now, target_utc - timedelta(seconds=self.pre_wake_seconds))

        run_url = (
            f"https://run.googleapis.com/v2/projects/{self.project_id}"
            f"/locations/{self.location}/jobs/{self.job_name}:run"
        )
        payload = {
            "overrides": {
                "containerOverrides": [
                    {
                        "env": [
                            {"name": "JOB_ID", "value": job_id},
                        ]
                    }
                ]
            }
        }
        timestamp = timestamp_pb2.Timestamp()
        timestamp.FromDatetime(wake_time)

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": run_url,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps(payload).encode("utf-8"),
                "oauth_token": {
                    "service_account_email": self.service_account_email,
                    "scope": "https://www.googleapis.com/auth/cloud-platform",
                },
            },
            "schedule_time": timestamp,
        }

        parent = self.client.queue_path(self.project_id, self.location, self.queue_name)
        response = self.client.create_task(parent=parent, task=task)
        return str(response.name)

    def cancel_task(self, task_name: str | None) -> None:
        if not task_name:
            return
        try:
            self.client.delete_task(name=task_name)
        except Exception as exc:
            # 若任務已被派發執行或不存在於佇列，容錯忽略 NotFound
            if type(exc).__name__ == "NotFound" or "not found" in str(exc).lower():
                return
            raise


class NoopTaskScheduler:
    """供本機測試與驗證使用的無操作排程器。"""

    def __init__(self) -> None:
        self.scheduled: list[tuple[str, datetime]] = []
        self.cancelled: list[str] = []

    def schedule_job(self, job_id: str, execute_at_utc: datetime) -> str:
        validate_schedule_time(execute_at_utc)
        self.scheduled.append((job_id, execute_at_utc))
        return f"local-task-{job_id}-{uuid.uuid4().hex[:8]}"

    def cancel_task(self, task_name: str | None) -> None:
        if task_name:
            self.cancelled.append(task_name)
