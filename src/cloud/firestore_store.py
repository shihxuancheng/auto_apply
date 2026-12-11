from __future__ import annotations

import copy
from datetime import datetime
from typing import Any, Protocol

from cloud.models import ApplyJob, DefaultSettings, JobStatus, get_v02_form_template, to_utc


class StoreProtocol(Protocol):
    def get_settings(self) -> DefaultSettings: ...
    def save_settings(self, settings: DefaultSettings) -> None: ...
    def create_job(self, job: ApplyJob) -> ApplyJob: ...
    def get_job(self, job_id: str) -> ApplyJob | None: ...
    def list_jobs(self, limit: int = 50) -> list[ApplyJob]: ...
    def update_job(self, job_id: str, **updates: Any) -> None: ...
    def mark_cancelled(self, job_id: str) -> ApplyJob | None: ...


class FirestoreStore:
    """封裝 Firestore settings/default 與 jobs/{job_id} 讀寫與狀態轉換。"""

    def __init__(
        self,
        client: Any | None = None,
        project_id: str | None = None,
        database: str = "(default)",
    ) -> None:
        self._client = client
        self._project_id = project_id
        self._database = database

    @property
    def client(self) -> Any:
        if self._client is None:
            from google.cloud import firestore

            self._client = firestore.Client(project=self._project_id, database=self._database)
        return self._client

    def _settings_ref(self) -> Any:
        return self.client.collection("settings").document("default")

    def _jobs_col(self) -> Any:
        return self.client.collection("jobs")

    def get_settings(self) -> DefaultSettings:
        doc = self._settings_ref().get()
        if not doc.exists:
            return get_v02_form_template()
        data = doc.to_dict() or {}
        return DefaultSettings.from_dict(data)

    def save_settings(self, settings: DefaultSettings) -> None:
        self._settings_ref().set(settings.to_dict())

    def create_job(self, job: ApplyJob) -> ApplyJob:
        self._jobs_col().document(job.job_id).set(job.to_dict())
        return job

    def get_job(self, job_id: str) -> ApplyJob | None:
        doc = self._jobs_col().document(job_id).get()
        if not doc.exists:
            return None
        data = doc.to_dict() or {}
        data.setdefault("job_id", job_id)
        return ApplyJob.from_dict(data)

    def list_jobs(self, limit: int = 50) -> list[ApplyJob]:
        docs = self._jobs_col().stream()
        jobs = []
        for doc in docs:
            data = doc.to_dict() or {}
            data.setdefault("job_id", doc.id)
            jobs.append(ApplyJob.from_dict(data))
        jobs.sort(key=lambda j: j.execute_at, reverse=True)
        return jobs[:limit]

    def update_job(self, job_id: str, **updates: Any) -> None:
        payload: dict[str, Any] = {}
        for key, value in updates.items():
            if isinstance(value, JobStatus):
                payload[key] = value.value
            elif isinstance(value, datetime):
                payload[key] = to_utc(value).isoformat()
            else:
                payload[key] = value
        if payload:
            self._jobs_col().document(job_id).update(payload)

    def mark_cancelled(self, job_id: str) -> ApplyJob | None:
        job = self.get_job(job_id)
        if job is None:
            return None
        if job.status in (JobStatus.SCHEDULED, JobStatus.RUNNING):
            self.update_job(job_id, status=JobStatus.CANCELLED)
            job.status = JobStatus.CANCELLED
        return job


class InMemoryStore:
    """供本機測試、單元測試與 E2E 驗證使用的記憶體內 Store 實作。"""

    def __init__(self, initial_settings: DefaultSettings | None = None) -> None:
        self._settings: DefaultSettings = copy.deepcopy(initial_settings or get_v02_form_template())
        self._jobs: dict[str, ApplyJob] = {}

    def get_settings(self) -> DefaultSettings:
        return copy.deepcopy(self._settings)

    def save_settings(self, settings: DefaultSettings) -> None:
        self._settings = copy.deepcopy(settings)

    def create_job(self, job: ApplyJob) -> ApplyJob:
        self._jobs[job.job_id] = copy.deepcopy(job)
        return copy.deepcopy(job)

    def get_job(self, job_id: str) -> ApplyJob | None:
        job = self._jobs.get(job_id)
        return copy.deepcopy(job) if job is not None else None

    def list_jobs(self, limit: int = 50) -> list[ApplyJob]:
        jobs = [copy.deepcopy(j) for j in self._jobs.values()]
        jobs.sort(key=lambda j: j.execute_at, reverse=True)
        return jobs[:limit]

    def update_job(self, job_id: str, **updates: Any) -> None:
        if job_id not in self._jobs:
            raise KeyError(f"Job not found: {job_id}")
        job = self._jobs[job_id]
        for key, value in updates.items():
            if key == "status" and not isinstance(value, JobStatus):
                value = JobStatus(str(value))
            setattr(job, key, copy.deepcopy(value))

    def mark_cancelled(self, job_id: str) -> ApplyJob | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        if job.status in (JobStatus.SCHEDULED, JobStatus.RUNNING):
            job.status = JobStatus.CANCELLED
        return copy.deepcopy(job)
