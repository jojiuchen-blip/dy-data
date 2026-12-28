"""Scheduled Laike exports in the worker's existing, authorised browser session."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from zipfile import is_zipfile

from apps.api.dy_api.models import SettlementMonthClose
from apps.worker import account_qualification as qualification
from apps.worker.browser_exports.active_marker import (
    FIXED_BROWSER_EXPORT_ACTIVE_FILE, BrowserExportActiveError, browser_export_active,
)
from apps.worker.browser_exports.backend_aweme import resolve_playwright_cdp_url
from apps.worker.month_close import previous_business_month
from apps.worker.receipt_amounts import settlement_ledger_basis_required
from src.dy_data.settlement_schedule import monthly_settlement_enabled

from .batch import FILES, bounds, enabled, folder, order_rows, proof, record, seal
from .source import SH, read_export

MAX_FILE_BYTES = 128 * 1024**2

LOG = logging.getLogger(__name__)
ORDER_PAGE = "https://life.douyin.com/p/liteapp/fulfillment-admin/order-list?admin_industry=45"
HISTORY = "https://life.douyin.com/p/fulfillsettle/export_records/10031001"
KINDS = (("核销明细", "团购券码核销后的明细", "核销时间", "核销明细-核销时间"),
         ("成交明细", "原售卖明细，支付成功后的订单", "下单时间", "订单-成交明细-下单时间"))


def _assert_group(page, group):
    parsed = urlsplit(page.url)
    if (parsed.scheme != "https" or parsed.hostname != "life.douyin.com"
            or parse_qs(parsed.query).get("groupid") != [group]):
        raise RuntimeError("Laike login or selected account unavailable")


def _range(page, start, last, *, confirm=True):
    """The sales date picker can open with the target month on the right."""
    if start.day != 1 or (start.year, start.month) != (last.year, last.month):
        raise ValueError("expected a single month starting on day one")
    panel = page.locator(".byted-date-view.byted-date-position-start:visible")
    heading = panel.locator(".byted-date-nav-center:visible")
    heading.wait_for(state="visible")
    month_pattern = re.compile(r"^\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*$")
    current = month_pattern.fullmatch(heading.inner_text())
    if not current:
        raise ValueError("unrecognized Laike calendar title")
    steps = (int(current[1]) - start.year) * 12 + int(current[2]) - start.month
    if steps == -1:
        panel = page.locator(".byted-date-view.byted-date-position-end:visible")
        heading = panel.locator(".byted-date-nav-center:visible")
        heading.filter(has_text=re.compile(
            rf"^\s*{start.year}\s*年\s*0?{start.month}\s*月\s*$"
        )).wait_for(timeout=5000)
        steps = 0
    if not 0 <= steps <= 12:
        raise ValueError("unexpected Laike calendar range")
    for step in range(steps, 0, -1):
        panel.locator(".byted-icon-left").click()
        year, month = divmod(start.year * 12 + start.month - 1 + step - 1, 12)
        heading.filter(has_text=re.compile(rf"^\s*{year}\s*年\s*0?{month + 1}\s*月\s*$")).wait_for(timeout=5000)
    cells = panel.locator(".byted-date-item:visible:not(.byted-date-grid-prev, .byted-date-grid-next, "
                          ".byted-date-grid-prev *, .byted-date-grid-next *)")
    for day in (1, last.day):
        cells.filter(has_text=re.compile(f"^{day}$")).click()
    if confirm:
        page.get_by_role("button", name="确定", exact=True).click()


def _query_count(page, label, start, last):
    page.get_by_text(label, exact=True).click()
    if label == "核销明细":
        page.get_by_role("button", name=re.compile(r"^\d{4}-\d{2}-\d{2} 00:00$")).click()
        _range(page, start, last)
        for day in (start, last):
            page.get_by_role("button", name=day.strftime("%Y-%m-%d %H:%M"), exact=True).wait_for()
        if page.get_by_role("textbox", name="核销门店", exact=True).input_value() != "全部门店":
            raise ValueError("not all verification stores selected")
    else:
        from playwright.sync_api import expect

        date_field = page.get_by_placeholder("开始日期 ~ 结束日期", exact=True)
        # The text field is read-only. Laike routes pointer events to the
        # range picker's wrapper, including its calendar icon.
        date_field.locator("..").click()
        _range(page, start, last, confirm=False)
        # The picker closes before the controlled input has committed its new value.
        values = [day.strftime("%Y/%m/%d").replace("/", r"[-/]") for day in (start, last)]
        expect(date_field).to_have_value(
            re.compile(r"^\s*" + values[0] + r"\s*[~～至]\s*" + values[1] + r"\s*$"), timeout=10000,
        )
    page.get_by_role("button", name="查询", exact=True).click()
    _count_label(page).first.wait_for()


def _count_label(page):
    return page.locator(":visible").and_(page.get_by_text(re.compile(r"^(?:订单)?数量[：:]\s*[\d,]+$")))


def _count(page):
    # The responsive page can render both a hidden and a visible copy of a counter.
    values = {int(re.sub(r"\D", "", t)) for t in _count_label(page).all_inner_texts()}
    if len(values) != 1:
        raise ValueError("ambiguous Laike result total")
    return values.pop()


def _shared_export(title, since, destination):
    """An export opened in a new tab can complete without a Playwright page event."""
    configured = os.environ.get("BROWSER_EXPORT_DOWNLOAD_DIR")
    if not configured or not Path(configured).is_absolute() or Path(title).name != title:
        return False
    root = Path(configured)
    directories = [root, root.parent] if root.name == "job-runs" else [root]
    valid = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for file in directory.iterdir():
            if (re.fullmatch(re.escape(title) + r"(?: ?\(\d+\))?\.xlsx", file.name)
                    and not file.is_symlink() and file.is_file()
                    and file.stat().st_mtime >= since and is_zipfile(file)):
                valid.append(file)
    if len(valid) > 1:
        raise ValueError("ambiguous Laike download")
    if not valid:
        return False
    with valid[0].open("rb") as src, destination.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    return True


def _save_download(page, row, title, destination):
    # The remote Chromium profile opens downloads in a new target. Its default
    # Playwright path lives in a different container. Bind one exclusive
    # browser download to a private subdirectory of the shared mount.
    configured = os.environ.get("BROWSER_EXPORT_DOWNLOAD_DIR")
    if configured and Path(configured).is_absolute():
        root = Path(configured)
        if root.name == "job-runs":
            root = root.parent
        if not root.is_dir() or root.is_symlink():
            raise RuntimeError("browser download mount missing")
        with TemporaryDirectory(prefix=".laike-", dir=root) as private:
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                owner = root.stat()
                os.chown(private, owner.st_uid, owner.st_gid)
            session = page.context.browser.new_browser_cdp_session()
            downloads = {}
            session.on("Browser.downloadWillBegin", lambda e: downloads.update({e["guid"]: e["suggestedFilename"]}))
            try:
                session.send("Browser.setDownloadBehavior", {
                    "behavior": "allowAndName", "downloadPath": private, "eventsEnabled": True,
                })
                row.get_by_text("下载", exact=True).click()
                for _ in range(90):
                    page.wait_for_timeout(1000)
                    if len(downloads) > 1:
                        raise ValueError("ambiguous browser downloads")
                    if not downloads:
                        continue
                    guid, filename = next(iter(downloads.items()))
                    if not re.fullmatch(r"[0-9a-fA-F-]{32,36}", guid) or not filename.lower().endswith(".xlsx"):
                        raise ValueError("unexpected workbook download")
                    source = Path(private) / guid
                    if source.is_file() and not source.is_symlink() and is_zipfile(source):
                        with source.open("rb") as src, destination.open("xb") as dst:
                            shutil.copyfileobj(src, dst)
                        return
                raise RuntimeError("no completed Laike download in isolated directory")
            finally:
                try:
                    session.send("Browser.setDownloadBehavior", {"behavior": "default"})
                finally:
                    session.detach()

    from playwright.sync_api import Error as BrowserError

    clicked = time.time()
    submitted = False
    try:
        with page.expect_download(timeout=30000) as download:
            row.get_by_text("下载", exact=True).click()
            submitted = True
        download.value.save_as(str(destination))
        return
    except BrowserError:
        if not submitted or destination.exists():
            raise
    for _ in range(30):
        if _shared_export(title, clicked, destination):
            return
        page.wait_for_timeout(2000)
    raise RuntimeError("no completed Laike download in shared directory")


class ExportCapacityError(RuntimeError):
    """The authenticated Laike account cannot generate more files."""


def _capacity_marker() -> Path:
    root = Path(os.environ["BROWSER_EXPORT_ARTIFACT_DIR"])
    if not root.is_absolute():
        raise ValueError("absolute private export directory required")
    return root / ".laike-export-capacity"


def export_paused() -> bool:
    """Share the quota across the daily and monthly jobs, including restarts."""
    try:
        return time.time() - _capacity_marker().stat().st_mtime < 6 * 3600
    except FileNotFoundError:
        return False


def _clear_capacity() -> None:
    _capacity_marker().unlink(missing_ok=True)


def _check_submission(page) -> None:
    from playwright.sync_api import TimeoutError as BrowserTimeout

    message = page.get_by_text(re.compile(r"最多仅?支持\s*100\s*个待下载文件"))
    message = message.and_(page.locator(":visible")).first
    try:
        message.wait_for(state="visible", timeout=3500)
    except BrowserTimeout:
        return
    LOG.error("laike_export_capacity limit=100 retry_hours=6 action=download_pending_files")
    _capacity_marker().touch(mode=0o600)
    raise ExportCapacityError("Laike pending download quota reached")


def _history_task(page, group, title, since):
    """Resolve the newest matching visible task, including its fixed action column."""
    _assert_group(page, group)
    candidates = page.locator(".byted-table-body .byted-table-row:visible").filter(
        has=page.get_by_text(title, exact=True)
    )
    stamps = []
    for displayed in candidates.all_inner_texts():
        values = re.findall(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", displayed)
        if len(values) != 1:
            raise ValueError("ambiguous Laike task timestamp")
        stamps.append(values[0])
    if not stamps:
        return None
    stamp = max(stamps)
    created = datetime.fromisoformat(stamp).replace(tzinfo=SH)
    if created < since.replace(microsecond=0):
        return None
    row = candidates.filter(has=page.get_by_text(stamp, exact=True))
    if stamps.count(stamp) != 1 or row.count() != 1:
        raise ValueError("ambiguous Laike export task")
    status = row.inner_text()
    if "生成失败" in status or "已过期" in status:
        return None
    buttons = row.get_by_text("下载", exact=True).count()
    if "已下载" in status and not buttons:
        return None
    if "生成成功" not in status:
        return created, None
    if buttons != 1:
        raise ValueError("ambiguous Laike download action")
    return created, row


def _reuse_since(end: datetime, now: datetime, *, daily: bool) -> datetime:
    # Daily estimates require today's evidence after 08:00. Monthly large exports
    # must be regenerated after 10:00, even when an earlier file has the same name.
    today = now.astimezone(SH).replace(hour=0, minute=0, second=0, microsecond=0)
    if daily:
        return max(end, today + timedelta(hours=8))
    threshold = end + timedelta(hours=10)
    return max(today, threshold if now >= threshold else end)


def _reuse(page, group, title, destination, since) -> datetime | None:
    """Do not treat an unloaded SPA or a running job as an empty export history."""
    page.goto(HISTORY + "?groupid=" + group, wait_until="domcontentloaded")
    rows = page.locator(".byted-table-body .byted-table-row:visible")
    empty = page.get_by_text(re.compile(r"^(?:暂无(?:导出)?(?:记录|数据)|共\s*0\s*条记录)$"))
    empty = empty.and_(page.locator(":visible"))
    rows.or_(empty).first.wait_for(state="visible", timeout=20000)
    if not rows.count():
        # A zero total can briefly appear before the first response.
        page.wait_for_timeout(2500)
        if not rows.count() and not empty.count():
            raise RuntimeError("Laike history still loading")
    task = _history_task(page, group, title, since)
    if task is None:
        return None
    created, row = task
    if row is None:
        return _download(page, group, title, destination, created)
    _save_download(page, row, title, destination)
    return created


def _preflight(page, group, titles, directory, since):
    # Download *both* existing reports before requesting a missing one. Even the
    # second report can be the file that frees up the last occupied quota slot.
    available = {}
    for file, title in titles.items():
        stamp = _reuse(page, group, title, directory / file, since)
        if stamp is not None:
            available[file] = stamp
    return available


def _matches_total(directory, file, month, count):
    # Only a known row-count mismatch warrants a replacement. Ambiguous or
    # unreadable workbooks must fail the job, never trigger a new submission.
    path = directory / file
    if path.is_symlink() or not 0 < path.stat().st_size <= MAX_FILE_BYTES:
        raise ValueError("Laike workbook size out of range")
    reader = read_export if file == FILES[0] else order_rows
    if len(reader(path, month)) == count:
        return True
    LOG.warning("laike_export_history_count_changed report=%s", file)
    # The caller owns this private, per-attempt TemporaryDirectory.
    path.unlink()
    return False


def _download(page, group, title, destination, since):
    from playwright.sync_api import TimeoutError as BrowserTimeout

    page.goto(HISTORY + "?groupid=" + group, wait_until="domcontentloaded")
    deadline = time.monotonic() + 15 * 60
    while time.monotonic() < deadline:
        _assert_group(page, group)
        try:
            page.get_by_text(title, exact=True).first.wait_for(state="visible", timeout=12000)
        except BrowserTimeout:
            pass
        else:
            task = _history_task(page, group, title, since)
            if task is not None:
                since, row = task
                if row is not None:
                    _save_download(page, row, title, destination)
                    return since
        page.wait_for_timeout(15000)
        page.reload(wait_until="domcontentloaded")
    raise RuntimeError("no fresh, successful Laike export task")


def export_month(month, directory, *, now, reuse=False):
    group = os.environ["LAIKE_CLOSE_GROUP_ID"]
    merchant = os.environ["LAIKE_CLOSE_MERCHANT_ID"]
    if not (group.isdecimal() and merchant.isdecimal()):
        raise ValueError("missing configured Laike account")
    start, end = bounds(month)
    if now < end:
        raise ValueError("incomplete Laike time window")
    counts, exported = download_range(directory, group, start, end, reuse=reuse)
    return record(directory, month, exported=exported, merchant=merchant,
                  expected_rows=counts[0], orders_count=counts[1])


def download_range(directory, group, start, end, *, discover=None, daily=False, reuse=True):
    """Export the month to an exclusive boundary, including all changed vouchers."""
    from playwright.sync_api import Error as BrowserError, sync_playwright

    last = end - timedelta(seconds=1)
    if ((not group.isdecimal() and discover is None) or start.day != 1 or start >= end
            or start.strftime("%Y-%m") != last.strftime("%Y-%m")
            or start.time() != datetime.min.time() or end.time() != datetime.min.time()
            or end > datetime.now(SH)):
        raise ValueError("invalid Laike export interval")
    counts = []
    generated = []
    titles = {file: f"{kind[3]}-{start:%Y-%m-%d}_{last:%Y-%m-%d}"
              for kind, file in zip(KINDS, FILES, strict=True)}
    with browser_export_active(), sync_playwright() as playwright:
        from playwright.sync_api import TimeoutError as BrowserTimeout
        for attempt in range(3):
            try:
                browser = playwright.chromium.connect_over_cdp(
                    resolve_playwright_cdp_url(os.environ["BROWSER_CDP_URL"]), timeout=30000,
                )
                break
            except BrowserTimeout:
                if attempt == 2:
                    raise
                time.sleep(2)
        if len(browser.contexts) != 1:
            raise RuntimeError("authorised browser context not unique")
        page = browser.contexts[0].new_page()
        page.set_default_timeout(30000)
        try:
            if discover is not None:
                # Operator-only first setup. Bind both files to this one live context.
                page.goto(ORDER_PAGE, wait_until="domcontentloaded")
                page.get_by_role("button", name="导出工具", exact=True).wait_for()
                group, = parse_qs(urlsplit(page.url).query)["groupid"]
                _assert_group(page, group)
                if not group.isdecimal():
                    raise ValueError("missing group")
                discover.append(group)
            available = {}
            if reuse and discover is None:
                since = _reuse_since(end, datetime.now(SH), daily=daily)
                available = _preflight(page, group, titles, directory, since)
            for (label, description, field, _), file in zip(KINDS, FILES, strict=True):
                title = titles[file]
                page.goto(ORDER_PAGE + "&groupid=" + group, wait_until="domcontentloaded")
                button = page.get_by_role("button", name="导出工具", exact=True)
                button.wait_for()
                _assert_group(page, group)
                _query_count(page, label, start, last)
                # The old total can remain visible during the query. Capture the
                # stable total before submitting, since Laike may close this tab.
                page.wait_for_timeout(3000)
                count = _count(page)
                page.wait_for_timeout(500)
                if count != _count(page):
                    raise ValueError("Laike result total still changing")
                counts.append(count)
                if file in available and _matches_total(directory, file, start.strftime("%Y-%m"), count):
                    generated.append(available[file])
                    continue
                if export_paused():
                    raise ExportCapacityError("Laike download cooldown is active")
                button.click()
                page.get_by_text(description, exact=True).click()
                page.get_by_text(re.compile(r"^\s*" + re.escape(field) + r"\s*[：:]?\s*$")).and_(
                    page.locator(":visible")
                ).first.wait_for()
                # Laike renders minute precision for some tenants and seconds for others.
                # Only accept 00:00[:00] through 23:59[:59], then verify the file and total.
                boundaries = [page.get_by_role("button", name=re.compile(
                    "^" + date.strftime("%Y/%m/%d %H:%M").replace("/", r"\/")
                    + "(?:" + date.strftime(":%S") + ")?$"
                )) for date in (start, last)]
                if not all(boundary.is_visible() for boundary in boundaries):
                    page.get_by_role("button", name=re.compile(r"^\d{4}\/\d{2}\/\d{2} 00:00(?::00)?$")).click()
                    _range(page, start, last)
                for boundary in boundaries:
                    boundary.wait_for()
                _assert_group(page, group)
                requested = datetime.now(SH)
                page.get_by_role("button", name="确认", exact=True).click()
                # Quota rejection appears as a transient toast on the submitting page.
                try:
                    _check_submission(page)
                except BrowserError:
                    if not page.is_closed():
                        raise
                if page.is_closed():
                    page = browser.contexts[0].new_page()
                    page.set_default_timeout(30000)
                generated.append(_download(page, group, title, directory / file, requested))
                _clear_capacity()
        finally:
            if not page.is_closed():
                page.close()
    return counts, min(generated)


def due(now):
    local = now.astimezone(SH)
    current = local.strftime("%Y-%m")
    if enabled(current) and local >= bounds(current)[1] - timedelta(hours=2):
        return "roster", current
    previous = previous_business_month(now)
    return ("export", previous) if enabled(previous) else None


def _needs_roster(session, month, now):
    # A normal daily job may also have taken a month-end observation. Persisted
    # evidence survives worker restarts. A daily alias index alone is insufficient.
    local = now.astimezone(SH)
    slot = local.replace(minute=local.minute // 30 * 30, second=0, microsecond=0)
    _, cutoff = qualification.month_bounds(month)
    if qualification.automatic_attempt_count(session, cutoff) >= qualification.MAX_AUTOMATIC_MONTH_ATTEMPTS:
        return False
    try:
        last = qualification.monthend_observation(session, month)
    except qualification.AccountQualificationError:
        return True
    return qualification.utc(last.started_at) < slot


def tick(factory, now):
    action = due(now)
    if not action:
        return
    kind, month = action
    if not monthly_settlement_enabled() or not settlement_ledger_basis_required():
        raise RuntimeError("Laike close requires monthly mode with verified ledgers")
    if kind == "roster":
        from apps.worker.scheduler import run_browser_export_once
        with factory() as session:
            if not _needs_roster(session, month, now):
                return
        # Avoid spending a permanent attempt on an occupied browser. The
        # exporter still acquires its exclusive marker after this precheck.
        if FIXED_BROWSER_EXPORT_ACTIVE_FILE.exists():
            raise BrowserExportActiveError()
        run_browser_export_once(factory)
        return
    with factory() as session:
        close = session.get(SettlementMonthClose, month)
        if close and close.is_complete:
            return
    root = folder(month)
    if proof(month) is not None:
        return
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as private:
        receipt = export_month(month, Path(private), now=now, reuse=True)
        seal(Path(private), receipt)
    LOG.info("laike_export_complete month=%s rows=%s orders=%s", month, receipt["rows"], receipt["orders"])


def collection_loop(factory, stop):
    from apps.ops_agent.resources import ResourceAction
    from apps.worker.resource_monitor import current_resource_decision

    previous_slot = None
    daily_slot = None
    while not stop.is_set():
        now = datetime.now(SH)
        try:
            action = due(now)
            slot = (action, now.date(), now.hour, now.minute // 30 if action and action[0] == "roster" else 0)
            if action and slot != previous_slot and current_resource_decision().action is ResourceAction.ALLOW:
                previous_slot = slot
                tick(factory, now)
        except BrowserExportActiveError:
            # No export started. Recheck on the next minute, including midnight.
            previous_slot = None
            LOG.info("laike_close_browser_busy retry=next_minute")
        except Exception as exc:
            LOG.warning("laike_close_capture_not_ready error_type=%s", type(exc).__name__)
        try:
            if os.getenv("LAIKE_DAILY_FROM"):
                from .daily import pending, target

                day = target(now)
                slot = (day, now.hour, now.minute // 10)
                if day and slot != daily_slot and current_resource_decision().action is ResourceAction.ALLOW:
                    with factory() as session:
                        required = pending(session, day)
                    if not required:
                        daily_slot = slot
                    elif not FIXED_BROWSER_EXPORT_ACTIVE_FILE.exists() and not export_paused():
                        daily_slot = slot
                        subprocess.run([sys.executable, "-m", "apps.worker.laike_close.daily"],
                                       check=True, timeout=3600)
                        LOG.info("laike_estimate_complete through=%s", day)
        except Exception as exc:
            LOG.warning("laike_estimate_not_ready error_type=%s", type(exc).__name__)
        stop.wait(max(1, 60 - time.time() % 60))
