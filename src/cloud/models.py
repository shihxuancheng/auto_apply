from __future__ import annotations

import configparser
import copy
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from typing import Any, Literal
from zoneinfo import ZoneInfo

from auto_apply import normalize_base_url

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
UTC_TZ = UTC

FieldType = Literal["text", "textarea", "select", "date_group", "password"]
VALID_FIELD_TYPES: tuple[FieldType, ...] = ("text", "textarea", "select", "date_group", "password")

MAINTENANCE_START = time(2, 24, 0)
MAINTENANCE_END = time(3, 40, 59)
MAX_SCHEDULE_DAYS = 30
MIN_JOB_INTERVAL_SECONDS = 300

V02_BASE_URL = "https://docs.google.com/forms/d/e/1FAIpQLSeVTwZeZDFmp0auR8ZkZ5-TvqYquV8Xorqc3J9MeS_liNacrw"

KNOWN_PASSWORD_ENTRY_KEYS = {"entry.1288315452", "entry.11260725"}


class JobStatus(StrEnum):
    SCHEDULED = "scheduled"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class FieldDefinition:
    key: str
    label: str
    field_type: FieldType = "text"
    default_value: str = ""
    options: list[str] = field(default_factory=list)
    required: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "field_type": self.field_type,
            "default_value": self.default_value,
            "options": list(self.options),
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FieldDefinition:
        raw_type = data.get("field_type", "text")
        field_type: FieldType = raw_type if raw_type in VALID_FIELD_TYPES else "text"
        raw_options = data.get("options") or []
        if isinstance(raw_options, str):
            options = [opt.strip() for opt in raw_options.splitlines() if opt.strip()]
        else:
            options = [str(opt).strip() for opt in raw_options if str(opt).strip()]
        return cls(
            key=str(data.get("key", "")).strip(),
            label=str(data.get("label", "")).strip(),
            field_type=field_type,
            default_value=str(data.get("default_value", "")),
            options=options,
            required=bool(data.get("required", False)),
        )


@dataclass
class DefaultSettings:
    base_url: str = V02_BASE_URL
    submit_form_id: str = "mG61Hd"
    submit_button_id: str = "div[aria-label='Submit'], div[aria-label='提交']"
    prelaunch_time: float = 0.2
    ntp_server: str = "local"
    browser_options: str = "--incognito, --headless"
    notify_email: str = ""
    fields: list[FieldDefinition] = field(default_factory=list)

    def to_execution_config(self) -> dict[str, str]:
        return {
            "base_url": normalize_base_url(self.base_url),
            "submit_form_id": self.submit_form_id.strip(),
            "submit_button_id": self.submit_button_id.strip(),
            "prelaunch_time": str(self.prelaunch_time),
            "ntp_server": self.ntp_server.strip(),
            "browser_options": self.browser_options.strip(),
        }

    def sensitive_keys(self) -> list[str]:
        return [f.key for f in self.fields if f.field_type == "password" and f.key]

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_url": normalize_base_url(self.base_url),
            "submit_form_id": self.submit_form_id,
            "submit_button_id": self.submit_button_id,
            "prelaunch_time": float(self.prelaunch_time),
            "ntp_server": self.ntp_server,
            "browser_options": self.browser_options,
            "notify_email": self.notify_email,
            "fields": [f.to_dict() for f in self.fields],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DefaultSettings:
        fields = [FieldDefinition.from_dict(item) for item in (data.get("fields") or [])]
        return cls(
            base_url=normalize_base_url(str(data.get("base_url", V02_BASE_URL))),
            submit_form_id=str(data.get("submit_form_id", "mG61Hd")).strip() or "mG61Hd",
            submit_button_id=str(
                data.get("submit_button_id", "div[aria-label='Submit'], div[aria-label='提交']")
            ).strip()
            or "div[aria-label='Submit'], div[aria-label='提交']",
            prelaunch_time=float(data.get("prelaunch_time", 0.2)),
            ntp_server=str(data.get("ntp_server", "local")),
            browser_options=str(data.get("browser_options", "--incognito, --headless")),
            notify_email=str(data.get("notify_email", "")).strip(),
            fields=fields,
        )


def get_v02_form_template() -> DefaultSettings:
    """回傳正式目標表單（ㄊㄞ線上請假登記系統v02版）10 題結構範本（不含個資）。"""
    return DefaultSettings(
        base_url=V02_BASE_URL,
        submit_form_id="mG61Hd",
        submit_button_id="div[aria-label='Submit'], div[aria-label='提交']",
        prelaunch_time=0.2,
        ntp_server="local",
        browser_options="--incognito, --headless",
        notify_email="",
        fields=[
            FieldDefinition(
                key="entry.1181820941",
                label="1. 姓名",
                field_type="text",
                default_value="",
                required=True,
            ),
            FieldDefinition(
                key="entry.70409162",
                label="2. 員工代號",
                field_type="text",
                default_value="",
                required=True,
            ),
            FieldDefinition(
                key="entry.126777822",
                label="6→3. 近假/長假/長假號碼牌/線上取消登記",
                field_type="select",
                default_value="近假",
                options=["近假", "長假", "長假號碼牌", "取消"],
                required=True,
            ),
            FieldDefinition(
                key="entry.1142185902",
                label="3.5. 依長假號碼牌填寫長假 或 線上取消登記（5位數序號）",
                field_type="text",
                default_value="",
                required=False,
            ),
            FieldDefinition(
                key="entry.319914732",
                label="3→4. 假別",
                field_type="select",
                default_value="特休",
                options=[
                    "補休",
                    "特休",
                    "事假",
                    "病假",
                    "生理假",
                    "婚假",
                    "產前假",
                    "娩假",
                    "流產假",
                    "陪產檢及陪產假",
                    "喪假",
                    "公假",
                    "公出",
                    "其他",
                ],
                required=True,
            ),
            FieldDefinition(
                key="entry.1500043702",
                label="4→5. 請假起點日期 (西元紀年)",
                field_type="date_group",
                default_value="",
                required=True,
            ),
            FieldDefinition(
                key="entry.877270293",
                label="5→6. 請假終點日期 (西元紀年)",
                field_type="date_group",
                default_value="",
                required=True,
            ),
            FieldDefinition(
                key="entry.1012076469",
                label="7. 其他補充事項",
                field_type="textarea",
                default_value="",
                required=False,
            ),
            FieldDefinition(
                key="entry.1660152178",
                label="8. 請再次確認填寫內容正確",
                field_type="select",
                default_value="我確認了",
                options=["我確認了"],
                required=True,
            ),
            FieldDefinition(
                key="entry.1288315452",
                label="9. 請假密碼",
                field_type="password",
                default_value="",
                required=True,
            ),
        ],
    )


V02_FORM_TEMPLATE = get_v02_form_template()


def _serialize_dt(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return to_utc(dt).isoformat()


def _deserialize_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return to_utc(value)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        return to_utc(parsed)
    raise ValueError(f"不支援的時間欄位型別: {type(value)}")


@dataclass
class ApplyJob:
    job_id: str
    status: JobStatus
    execute_at: datetime
    config: dict[str, str]
    apply_data: dict[str, str]
    sensitive_keys: list[str] = field(default_factory=list)
    memo: str = ""
    notify_email: str = ""
    cloud_task_name: str = ""
    created_by: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC_TZ))
    started_at: datetime | None = None
    submitted_at: datetime | None = None
    finished_at: datetime | None = None
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status.value if isinstance(self.status, JobStatus) else str(self.status),
            "execute_at": _serialize_dt(self.execute_at),
            "config": dict(self.config),
            "apply_data": dict(self.apply_data),
            "sensitive_keys": list(self.sensitive_keys),
            "memo": self.memo,
            "notify_email": self.notify_email,
            "cloud_task_name": self.cloud_task_name,
            "created_by": self.created_by,
            "created_at": _serialize_dt(self.created_at),
            "started_at": _serialize_dt(self.started_at),
            "submitted_at": _serialize_dt(self.submitted_at),
            "finished_at": _serialize_dt(self.finished_at),
            "error_message": self.error_message,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApplyJob:
        return cls(
            job_id=str(data["job_id"]),
            status=JobStatus(str(data["status"])),
            execute_at=_deserialize_dt(data["execute_at"]) or datetime.now(UTC_TZ),
            config={str(k): str(v) for k, v in (data.get("config") or {}).items()},
            apply_data={str(k): str(v) for k, v in (data.get("apply_data") or {}).items()},
            sensitive_keys=[str(k) for k in (data.get("sensitive_keys") or [])],
            memo=str(data.get("memo", "")),
            notify_email=str(data.get("notify_email", "")),
            cloud_task_name=str(data.get("cloud_task_name", "")),
            created_by=str(data.get("created_by", "")),
            created_at=_deserialize_dt(data.get("created_at")) or datetime.now(UTC_TZ),
            started_at=_deserialize_dt(data.get("started_at")),
            submitted_at=_deserialize_dt(data.get("submitted_at")),
            finished_at=_deserialize_dt(data.get("finished_at")),
            error_message=str(data.get("error_message", "")),
        )


def to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TAIPEI_TZ).astimezone(UTC_TZ)
    return dt.astimezone(UTC_TZ)


def to_taipei(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TAIPEI_TZ)
    return dt.astimezone(TAIPEI_TZ)


def format_taipei(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    return to_taipei(dt).strftime("%Y-%m-%d %H:%M:%S")


def parse_taipei_datetime(value: str) -> datetime:
    """解析使用者輸入的台灣時間字串並回傳具 Asia/Taipei 時區的 datetime。"""
    cleaned = value.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            naive = datetime.strptime(cleaned, fmt)
            return naive.replace(tzinfo=TAIPEI_TZ)
        except ValueError:
            continue
    raise ValueError(f"無效的台灣時間格式: '{value}'，請使用 YYYY-MM-DD HH:MM:SS")


def validate_schedule_time(execute_at: datetime, now_utc: datetime | None = None) -> datetime:
    """驗證排程時間必須位於未來且不超過 30 天，回傳 UTC datetime。"""
    reference_now = to_utc(now_utc) if now_utc is not None else datetime.now(UTC_TZ)
    target_utc = to_utc(execute_at)
    if target_utc <= reference_now:
        raise ValueError("目標執行時間必須晚於目前時間。")
    if target_utc > reference_now + timedelta(days=MAX_SCHEDULE_DAYS):
        raise ValueError(f"目標執行時間不可超過 {MAX_SCHEDULE_DAYS} 天（Cloud Tasks 單次排程上限）。")
    return target_utc


def is_in_maintenance_window(dt: datetime) -> bool:
    """檢查指定時間是否落在每日系統維護時段（台灣時間 02:24:00 ~ 03:40:59）。"""
    local_time = to_taipei(dt).time().replace(microsecond=0)
    return MAINTENANCE_START <= local_time <= MAINTENANCE_END


def check_schedule_warnings(execute_at: datetime, existing_jobs: list[ApplyJob]) -> list[str]:
    """檢查維護時段與 300 秒排程間隔，回傳非阻斷式提醒訊息清單。"""
    warnings: list[str] = []
    if is_in_maintenance_window(execute_at):
        warnings.append(
            "注意：目標時間落在表單每日系統維護時段（02:24:00～03:40:59 台灣時間），屆時表單系統可能拒絕受理或延遲。"
        )

    target_utc = to_utc(execute_at)
    for job in existing_jobs:
        if job.status != JobStatus.SCHEDULED:
            continue
        diff_seconds = abs((target_utc - to_utc(job.execute_at)).total_seconds())
        if diff_seconds < MIN_JOB_INTERVAL_SECONDS:
            warnings.append(
                f"注意：目標時間與既有待執行排程（{format_taipei(job.execute_at)}）間隔僅 {int(diff_seconds)} 秒，"
                "可能觸發目標表單 300 秒重複提交限制。"
            )
            break

    return warnings


def _split_date_string(date_str: str) -> tuple[str, str, str]:
    cleaned = date_str.strip()
    if not cleaned:
        return "", "", ""
    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", cleaned)
    if not match:
        raise ValueError(f"無效的日期格式 '{date_str}'，請使用 YYYY-MM-DD")
    year, month, day = match.groups()
    return year, f"{int(month):02d}", f"{int(day):02d}"


def build_apply_data_from_submission(
    fields: list[FieldDefinition],
    form_values: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """依欄位定義組裝 apply_data 與 sensitive_keys（保留空值選填欄位、拆解 date_group）。"""
    apply_data: dict[str, str] = {}
    sensitive_keys: list[str] = []

    for field_def in fields:
        key = field_def.key.strip()
        if not key:
            continue
        raw_val = form_values.get(key)
        val = raw_val if raw_val is not None else field_def.default_value

        if field_def.field_type == "date_group":
            date_input = (val or field_def.default_value).strip()
            if not date_input and field_def.required:
                raise ValueError(f"必填日期欄位「{field_def.label or key}」不可為空。")
            year, month, day = _split_date_string(date_input)
            apply_data[f"{key}_year"] = year
            apply_data[f"{key}_month"] = month
            apply_data[f"{key}_day"] = day
        elif field_def.field_type == "password":
            resolved = val if val != "" else field_def.default_value
            if resolved == "" and field_def.required:
                raise ValueError(f"必填密碼欄位「{field_def.label or key}」尚未設定值。")
            apply_data[key] = resolved
            sensitive_keys.append(key)
        else:
            resolved = val
            if resolved.strip() == "" and field_def.required:
                raise ValueError(f"必填欄位「{field_def.label or key}」不可為空。")
            apply_data[key] = resolved

    return apply_data, sensitive_keys


def parse_config_ini_text(ini_text: str) -> DefaultSettings:
    """解析 config.ini 文字內容，並自動合併同前綴的 _year/_month/_day 為 date_group。"""
    parser = configparser.ConfigParser()
    parser.read_string(ini_text)
    if not parser.has_section("default") or not parser.has_section("apply_data"):
        raise ValueError("config.ini 必須同時包含 [default] 與 [apply_data] 區段。")

    default_sec = dict(parser.items("default"))
    apply_sec = dict(parser.items("apply_data"))

    # 先找出完整的日期群組
    date_parts: dict[str, dict[str, str]] = {}
    for key, val in apply_sec.items():
        for suffix in ("_year", "_month", "_day"):
            if key.endswith(suffix):
                prefix = key[: -len(suffix)]
                date_parts.setdefault(prefix, {})[suffix[1:]] = val.strip()
                break

    fields: list[FieldDefinition] = []
    seen_prefixes: set[str] = set()
    for key, val in apply_sec.items():
        matched_prefix = None
        for suffix in ("_year", "_month", "_day"):
            if key.endswith(suffix):
                matched_prefix = key[: -len(suffix)]
                break

        if matched_prefix is not None and {"year", "month", "day"}.issubset(date_parts.get(matched_prefix, {})):
            if matched_prefix in seen_prefixes:
                continue
            seen_prefixes.add(matched_prefix)
            parts = date_parts[matched_prefix]
            default_date = ""
            if parts["year"] and parts["month"] and parts["day"]:
                default_date = f"{parts['year'].zfill(4)}-{int(parts['month']):02d}-{int(parts['day']):02d}"
            fields.append(
                FieldDefinition(
                    key=matched_prefix,
                    label=matched_prefix,
                    field_type="date_group",
                    default_value=default_date,
                    required=True,
                )
            )
            continue

        field_type: FieldType = "password" if key in KNOWN_PASSWORD_ENTRY_KEYS else "text"
        fields.append(
            FieldDefinition(
                key=key,
                label=key,
                field_type=field_type,
                default_value=val.strip(),
                required=False,
            )
        )

    return DefaultSettings(
        base_url=normalize_base_url(default_sec.get("base_url", V02_BASE_URL)),
        submit_form_id=default_sec.get("submit_form_id", "mG61Hd").strip() or "mG61Hd",
        submit_button_id=default_sec.get(
            "submit_button_id", "div[aria-label='Submit'], div[aria-label='提交']"
        ).strip(),
        prelaunch_time=float(default_sec.get("prelaunch_time", "0.2") or "0.2"),
        ntp_server=default_sec.get("ntp_server", "").strip() or "local",
        browser_options=default_sec.get("browser_options", "--incognito, --headless").strip(),
        notify_email=default_sec.get("notify_email", "").strip(),
        fields=fields,
    )


def clone_settings(settings: DefaultSettings) -> DefaultSettings:
    return copy.deepcopy(settings)
