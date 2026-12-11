from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage

from auto_apply import mask_apply_data
from cloud.models import ApplyJob, JobStatus, format_taipei


class EmailNotifier:
    """透過 Gmail SMTP (STARTTLS 587) 寄送執行結果通知，自動遮蔽敏感欄位。"""

    def __init__(
        self,
        smtp_host: str = "smtp.gmail.com",
        smtp_port: int = 587,
        smtp_user: str = "",
        smtp_password: str = "",
        from_email: str = "",
    ) -> None:
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.smtp_user = smtp_user.strip()
        self.smtp_password = smtp_password
        self.from_email = from_email.strip() or self.smtp_user

    @classmethod
    def from_env(cls) -> EmailNotifier:
        return cls(
            smtp_host=os.getenv("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com",
            smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_user=os.getenv("SMTP_USER", ""),
            smtp_password=os.getenv("SMTP_PASSWORD", ""),
            from_email=os.getenv("SMTP_FROM", ""),
        )

    def is_configured(self) -> bool:
        return bool(self.smtp_user and self.smtp_password and self.from_email)

    def build_message(self, job: ApplyJob, recipient: str) -> EmailMessage:
        succeeded = job.status == JobStatus.SUCCEEDED
        status_label = "成功" if succeeded else "失敗"
        memo_part = f" ({job.memo})" if job.memo else ""

        msg = EmailMessage()
        msg["Subject"] = f"[AutoApply] 請假申請{status_label}{memo_part} - {format_taipei(job.execute_at)}"
        msg["From"] = self.from_email
        msg["To"] = recipient

        masked_data = mask_apply_data(job.apply_data, job.sensitive_keys)
        params_text = "\n".join(f"  - {k}: {v}" for k, v in masked_data.items())

        lines = [
            f"任務編號：{job.job_id}",
            f"任務備註：{job.memo or '(無)'}",
            f"執行狀態：{status_label} ({job.status.value})",
            f"目標執行時間 (台灣時間)：{format_taipei(job.execute_at)}",
            f"實際送出時間 (台灣時間)：{format_taipei(job.submitted_at)}",
            f"結束時間 (台灣時間)：{format_taipei(job.finished_at)}",
        ]
        if job.error_message:
            lines.append(f"錯誤訊息：{job.error_message}")
            lines.append("排查建議：請至 GCP Console Cloud Logging 查看 auto-apply-worker 執行日誌。")
        lines.append("")
        lines.append("提交欄位摘要（敏感密碼已遮蔽）：")
        lines.append(params_text)

        msg.set_content("\n".join(lines), charset="utf-8")
        return msg

    def send_job_result(self, job: ApplyJob) -> bool:
        recipient = job.notify_email.strip()
        if not recipient or not self.is_configured():
            return False

        msg = self.build_message(job, recipient)
        with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(self.smtp_user, self.smtp_password)
            server.send_message(msg)
        return True
