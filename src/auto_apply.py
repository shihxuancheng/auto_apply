import ast
import asyncio
import configparser
import inspect
import logging
import os
import sys
import traceback
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta, tzinfo
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import ntplib
import typer
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger
from playwright.async_api import Browser, Page, Playwright, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

_logger = None

# 常數
WAIT_TIMEOUT = 10000  # Playwright 使用毫秒
MASK_PLACEHOLDER = "****"


def normalize_base_url(base_url: str) -> str:
    """正規化表單基礎網址，移除結尾 /edit、/viewform、/formResponse 與查詢參數。"""
    cleaned = base_url.strip()
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    path = parts.path.rstrip("/")
    for suffix in ("/viewform", "/formResponse", "/edit"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    path = path.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def build_target_url(base_url: str, apply_data: dict[str, str]) -> str:
    """組裝預填 Google 表單網址並使用標準 URL 編碼（保留所有傳入鍵值）。"""
    normalized = normalize_base_url(base_url)
    if not apply_data:
        return f"{normalized}/viewform"
    return f"{normalized}/viewform?{urlencode(apply_data)}"


def mask_apply_data(apply_data: dict[str, str], sensitive_keys: Iterable[str] | None = None) -> dict[str, str]:
    """回傳將敏感欄位值替換為遮罩字元的淺拷貝字典。"""
    keys = set(sensitive_keys or ())
    if not keys:
        return dict(apply_data)
    return {k: (MASK_PLACEHOLDER if k in keys else v) for k, v in apply_data.items()}


def mask_url_params(url: str, sensitive_keys: Iterable[str] | None = None) -> str:
    """將網址查詢字串中指定敏感欄位的值替換為遮罩字元。"""
    keys = set(sensitive_keys or ())
    if not keys or "?" not in url:
        return url
    parts = urlsplit(url)
    if not parts.query:
        return url
    masked_params = [
        (k, MASK_PLACEHOLDER if k in keys else v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(masked_params, safe="*"), parts.fragment))


def parse_browser_options(default_config: dict) -> dict:
    """將設定檔中的 browser_options 字串解析為 Playwright launch 參數字典。"""
    browser_options: dict = {}
    browser_args: list[str] = []
    if "browser_options" in default_config and str(default_config["browser_options"]).strip():
        browser_options["headless"] = False
        for option in str(default_config["browser_options"]).split(","):
            option = option.strip()
            if not option:
                continue
            if option == "--headless":
                browser_options["headless"] = True
            elif option == "--no-sandbox":
                # Playwright does not need this option
                pass
            elif "=" in option:
                key, value = option.split("=", 1)
                browser_options[key.strip()] = ast.literal_eval(value.strip())
            else:
                browser_args.append(option)
        browser_options["args"] = browser_args
    return browser_options


async def _invoke_before_submit_hook(before_submit_hook: Callable | None) -> bool:
    """執行送出前檢查掛鉤（支援同步與非同步函式），回傳 False 表示應中止送出。"""
    if before_submit_hook is None:
        return True
    result = before_submit_hook()
    if inspect.isawaitable(result):
        result = await result
    return bool(result)


async def wait_and_find_element(page: Page, selector: str, timeout: int = WAIT_TIMEOUT):
    """等待並找到一個元素"""
    return await page.wait_for_selector(selector, timeout=timeout)


async def wait_and_click_button(page: Page, selector: str, timeout: int = WAIT_TIMEOUT):
    """等待並點擊一個按鈕"""
    button = await page.wait_for_selector(selector, state="visible", timeout=timeout)
    await button.click()


def _init_log(enable_file_handler: bool = True) -> logging.Logger:
    # 設定日誌格式
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

    # 建立 logger
    logger = logging.getLogger(__name__)
    logger.setLevel(logging.INFO)

    if not enable_file_handler:
        for handler in list(logger.handlers):
            if isinstance(handler, logging.FileHandler):
                logger.removeHandler(handler)
                handler.close()
        has_stream = any(
            isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers
        )
        if not has_stream:
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setFormatter(formatter)
            logger.addHandler(console_handler)
        return logger

    has_file = any(isinstance(h, logging.FileHandler) for h in logger.handlers)
    has_stream = any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers
    )
    if not has_file:
        # 建立檔案處理器
        log_path = os.path.join(os.path.curdir, "auto_apply.log")
        file_handler = logging.FileHandler(log_path)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    if not has_stream:
        # 建立控制台處理器
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    return logger


def _load_config(config_file: str) -> tuple:
    """
    載入設定檔並返回設定資料。
    """
    try:
        _logger.info(f"載入設定檔: {config_file}")
        config = configparser.ConfigParser()
        config.read(config_file, encoding="utf-8")
        default_config = dict(config.items("default"))
        apply_data = dict(config.items("apply_data"))
        return default_config, apply_data
    except (configparser.NoSectionError, configparser.NoOptionError) as e:
        _logger.error(f"讀取設定檔錯誤: {e}")
        sys.exit(1)
    except Exception as e:
        _logger.error(f"發生錯誤: {e}")
        _logger.error(traceback.format_exc())
        raise


async def _verify_playwright() -> None:
    """
    驗證 Playwright 是否安裝正確。
    """
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            await browser.close()
        _logger.info("Playwright 安裝正確。")
    except Exception as e:
        _logger.error(f"發生錯誤: {e}")
        _logger.error(traceback.format_exc())
        raise


async def _pre_load_form(
    page: Page, target_url: str, submit_form_id: str, sensitive_keys: Iterable[str] | None = None
) -> None:
    """預先載入表單頁面"""
    try:
        current_url = page.url
        if current_url != target_url:
            _logger.info(f"目前網址: {mask_url_params(current_url, sensitive_keys)}")
            _logger.info(f"導覽至: {mask_url_params(target_url, sensitive_keys)}")
            await page.goto(target_url)

        # 確認表單已載入
        await wait_and_find_element(page, f"#{submit_form_id}")
        _logger.info("表單預載成功")

    except PlaywrightTimeoutError:
        _logger.error("等待元素超時")
        raise
    except Exception as e:
        _logger.error(f"預載表單錯誤: {e}")
        _logger.error(traceback.format_exc())
        raise


async def _do_apply_leave(
    page: Page,
    base_url: str,
    submit_button_id: str,
    apply_data: dict,
    sensitive_keys: Iterable[str] | None = None,
) -> None:
    """執行請假申請提交"""
    try:
        # 點擊提交按鈕
        _logger.info(f"等待點擊提交按鈕: {submit_button_id}")
        await wait_and_click_button(page, f"{submit_button_id}")
        _logger.info("已點擊提交按鈕，等待頁面導覽...")

        # 等待頁面導覽
        await page.wait_for_url(lambda url: "formResponse" in url, timeout=WAIT_TIMEOUT)

        # 記錄成功訊息（敏感欄位遮罩為 ****）
        masked_data = mask_apply_data(apply_data, sensitive_keys)
        params = "\n".join([f"{key}={value}" for key, value in masked_data.items()])
        _logger.info(f"請假申請提交成功，參數:\n{params}")

        await asyncio.sleep(1)  # 延遲以確保表單提交被處理

    except PlaywrightTimeoutError as e:
        _logger.error(f"等待超時: {e}")
        _logger.error(traceback.format_exc())
        raise
    except Exception as e:
        _logger.error(f"提交表單錯誤: {e}")
        _logger.error(traceback.format_exc())
        raise


def _valid_date(s: str) -> datetime | None:
    if s is None:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise typer.BadParameter(f"不是有效的日期: '{s}'. 格式必須為 'YYYY-MM-DD HH:MM:SS'")


def _get_ntp_time(ntp_server: str | None = None, tz: tzinfo | None = None) -> datetime:
    """
    取得對時時間；當 ntp_server 為 'local' 時直接採用系統（雲端主機）時鐘。
    """
    server_value = ntp_server.strip() if isinstance(ntp_server, str) else ""
    if server_value.lower() == "local":
        return datetime.now(tz) if tz is not None else datetime.now()

    try:
        client = ntplib.NTPClient()
        ntp_server_addr = server_value or "pool.ntp.org"
        response = client.request(ntp_server_addr)
        if tz is not None:
            return datetime.fromtimestamp(response.tx_time, tz=tz)
        return datetime.fromtimestamp(response.tx_time)
    except Exception as e:
        _logger.error(f"取得 NTP 時間失敗: {e}")
        _logger.error(traceback.format_exc())
        return datetime.now(tz) if tz is not None else datetime.now()


async def scheduled_job(
    job_done_event: asyncio.Event,
    page: Page,
    target_url: str,
    submit_button_id: str,
    apply_data: dict,
    error_container: list | None = None,
    before_submit_hook: Callable | None = None,
    sensitive_keys: Iterable[str] | None = None,
    result_container: dict | None = None,
):
    """由排程器呼叫的作業，執行前先檢查掛鉤再執行提交動作。"""
    try:
        if not await _invoke_before_submit_hook(before_submit_hook):
            _logger.info("送出前檢查回報任務已取消，中止表單提交。")
            if result_container is not None:
                result_container["status"] = "cancelled"
            return

        if sensitive_keys:
            await _do_apply_leave(page, target_url, submit_button_id, apply_data, sensitive_keys=sensitive_keys)
        else:
            await _do_apply_leave(page, target_url, submit_button_id, apply_data)

        if result_container is not None:
            result_container["status"] = "succeeded"
            result_container["submitted_at"] = datetime.now(UTC)
    except Exception as e:
        _logger.error(f"排程工作期間發生錯誤: {e}")
        _logger.error(traceback.format_exc())
        if error_container is not None:
            error_container.append(e)
    finally:
        job_done_event.set()


async def setup_scheduled_run(
    page: Page,
    target_url: str,
    execute_date: datetime,
    default_config: dict,
    apply_data: dict,
    before_submit_hook: Callable | None = None,
    sensitive_keys: Iterable[str] | None = None,
) -> dict:
    """
    設定 APScheduler 在指定的對時時間執行任務。
    """
    pre_launch_time = float(default_config.get("prelaunch_time", 0.1))
    target_tz = execute_date.tzinfo

    # 取得目前對時時間（相容無時區 naive mock 與具時區 aware 執行）
    if target_tz is not None:
        current_ntp_time = _get_ntp_time(default_config.get("ntp_server"), tz=target_tz)
        if current_ntp_time.tzinfo is None:
            current_ntp_time = current_ntp_time.replace(tzinfo=target_tz)
        local_time = datetime.now(target_tz)
    else:
        current_ntp_time = _get_ntp_time(default_config.get("ntp_server"))
        local_time = datetime.now()

    _logger.info(f"目標執行時間: {execute_date}")
    _logger.info(f"目前 NTP 時間: {current_ntp_time}")

    # 檢查時間是否已過
    if current_ntp_time > execute_date:
        _logger.error("指定的執行時間已過。")
        return {"status": "expired", "submitted_at": None}

    # 計算對時時間與本地時間的差異
    ntp_local_diff = (current_ntp_time - local_time).total_seconds()
    _logger.info(f"時間差異 (NTP - 本地): {ntp_local_diff:.3f} 秒")

    # 考慮差異調整執行時間
    adjusted_execute_date = execute_date - timedelta(seconds=ntp_local_diff) - timedelta(seconds=pre_launch_time)

    job_done_event = asyncio.Event()
    scheduler = AsyncIOScheduler()
    error_container: list[Exception] = []
    result_container: dict = {"status": "pending", "submitted_at": None}

    trigger = (
        DateTrigger(run_date=adjusted_execute_date, timezone=target_tz)
        if target_tz is not None
        else DateTrigger(run_date=adjusted_execute_date)
    )
    scheduler.add_job(
        scheduled_job,
        trigger=trigger,
        id="apply_leave_job",
        args=[
            job_done_event,
            page,
            target_url,
            default_config["submit_button_id"],
            apply_data,
            error_container,
            before_submit_hook,
            list(sensitive_keys) if sensitive_keys else None,
            result_container,
        ],
    )

    scheduler.start()
    _logger.info(f"任務已排程，預先啟動: {pre_launch_time} 秒，將於 {adjusted_execute_date} 執行。等待任務完成...")

    try:
        await job_done_event.wait()
        _logger.info("排程任務已執行完畢。")
        if error_container:
            raise error_container[0]
        return result_container
    except (KeyboardInterrupt, SystemExit):
        _logger.info("收到中斷訊號，取消任務排程。")
        return {"status": "cancelled", "submitted_at": None}
    finally:
        scheduler.shutdown()
        _logger.info("排程器已關閉。")


async def _pre_load_browser(playwright: Playwright, browser_options: dict) -> Browser:
    """
    使用預設設定載入瀏覽器。
    """
    _logger.info("預先載入瀏覽器。")
    try:
        browser = await playwright.chromium.launch(**browser_options)
    except Exception as e:
        _logger.error(f"初始化瀏覽器時發生錯誤: {e}")
        _logger.error(traceback.format_exc())
        raise

    return browser


async def execute_apply(
    default_config: dict,
    apply_data: dict,
    execute_date: datetime | None = None,
    before_submit_hook: Callable | None = None,
    sensitive_keys: Iterable[str] | None = None,
    logger: logging.Logger | None = None,
) -> dict:
    """共用的瀏覽器預載、排程等待與表單提交核心流程。"""
    global _logger
    if logger is not None:
        _logger = logger
    elif _logger is None:
        _logger = _init_log()

    browser_options = parse_browser_options(default_config)
    base_url = default_config["base_url"]
    target_url = build_target_url(base_url, apply_data)

    async with async_playwright() as p:
        browser = await _pre_load_browser(p, browser_options)
        page = await browser.new_page()
        try:
            # 無論何種模式，都先載入頁面
            if sensitive_keys:
                await _pre_load_form(page, target_url, default_config["submit_form_id"], sensitive_keys=sensitive_keys)
            else:
                await _pre_load_form(page, target_url, default_config["submit_form_id"])

            if execute_date:
                # 對於排程執行，傳入已載入的 page 物件
                return await setup_scheduled_run(
                    page,
                    base_url,
                    execute_date,
                    default_config,
                    apply_data,
                    before_submit_hook=before_submit_hook,
                    sensitive_keys=sensitive_keys,
                )

            # 對於立即執行，先檢查取消掛鉤再直接提交
            if not await _invoke_before_submit_hook(before_submit_hook):
                _logger.info("送出前檢查回報任務已取消，中止表單提交。")
                return {"status": "cancelled", "submitted_at": None}

            _logger.info("未指定執行時間，立即執行。")
            if sensitive_keys:
                await _do_apply_leave(
                    page, base_url, default_config["submit_button_id"], apply_data, sensitive_keys=sensitive_keys
                )
            else:
                await _do_apply_leave(page, base_url, default_config["submit_button_id"], apply_data)
            return {"status": "succeeded", "submitted_at": datetime.now(UTC)}
        finally:
            _logger.info("所有任務完成，關閉瀏覽器。")
            await browser.close()


async def async_main(dry_run: bool, config: str | None, execute_date: datetime | None):
    global _logger
    _logger = _init_log()

    config_path = config or os.path.join(os.path.curdir, "config.ini")
    if not os.path.exists(config_path):
        _logger.error(f"Config file not found at: {config_path}")
        sys.exit(1)
    default_config, apply_data = _load_config(config_path)

    if dry_run:
        _logger.info("Dry run mode is enabled.")
        await _verify_playwright()
        sys.exit(0)

    try:
        await execute_apply(default_config, apply_data, execute_date=execute_date, logger=_logger)
    except Exception as e:
        _logger.error(f"執行期間發生錯誤: {e}")
        _logger.error(traceback.format_exc())
        sys.exit(1)


def version_callback(value: bool):
    if value:
        print("AutoApply version 0.0.8")
        raise typer.Exit()


app = typer.Typer(add_completion=False)


@app.command()
def main(
    dry_run: bool = typer.Option(False, "--dry-run", help="Dry run mode"),
    config: str | None = typer.Option(None, "--config", "-c", help="Path to the configuration file"),
    execute_date: str | None = typer.Option(
        None,
        "--execute_date",
        "-d",
        callback=_valid_date,
        help="Date in 'YYYY-MM-DD HH:MM:SS' format",
    ),
    version: bool | None = typer.Option(
        None,
        "--version",
        "-v",
        callback=version_callback,
        is_eager=True,
        help="Show version information",
    ),
):
    asyncio.run(async_main(dry_run, config, execute_date))


def cli_main():
    """Synchronous entry point for the console script."""
    app()


if __name__ == "__main__":
    cli_main()
