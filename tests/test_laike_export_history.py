"""Laike task selection, fixed columns and back-pressure without a live browser account."""
from datetime import datetime, timedelta
import os

import pytest
from playwright.sync_api import sync_playwright

from apps.worker.laike_close import collect
from apps.worker.laike_close.source import SH

NOW = datetime(2026, 12, 27, 9, 2, tzinfo=SH)
TITLE = "核销明细-核销时间-2026-12-01_2026-12-26"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


@pytest.fixture
def history(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSER_EXPORT_ARTIFACT_DIR", str(tmp_path))
    ctx = browser.new_context(offline=True)
    page = ctx.new_page()
    page.set_default_timeout(1200)
    table = []
    page.route("**/*", lambda route: route.fulfill(
        content_type="text/html; charset=utf-8",
        body='<div class="byted-table-body">' + "".join(table) + "</div>"))
    clicks = []

    def save(p, row, title, path):
        row.get_by_text("下载", exact=True).click()
        clicks.append(p.locator("body").get_attribute("data-choice"))

    monkeypatch.setattr(collect, "_save_download", save)
    yield page, table, clicks
    ctx.close()


def task(ident, when=NOW, status="生成成功", *, fixed=True, title=TITLE):
    ops = f"""<span onclick="document.body.dataset.choice='{ident}'">下载</span><span>删除</span>"""
    return f"""
    <div class="byted-table-row">
      <div class="byted-table-column-visible"><div class="byted-table-column-scroller">
        <div>{title}</div><div>{when:%Y-%m-%d %H:%M:%S}</div><div>{status}</div>
        {'' if fixed else ops}
      </div></div>
      <div class="byted-table-column-fixed-right">{ops if fixed else ''}</div>
    </div>"""


@pytest.mark.parametrize("fixed", [True, False])
def test_exact_download_in_same_row(history, fixed, tmp_path):
    page, table, clicks = history
    table.extend([task(1, title=TITLE+"0"), task(2, fixed=fixed), task(3, NOW-timedelta(hours=1))])
    collect._download(page, "group", TITLE, tmp_path / "sheet.xlsx", NOW)
    assert clicks == ["2"]


def test_preflight_reuses_only_freshest_matching_export(history, tmp_path):
    page, table, clicks = history
    table.extend([task(1, NOW-timedelta(days=1)), task(2), task(3, NOW-timedelta(minutes=1))])
    assert collect._reuse(page, "group", TITLE, tmp_path / "sheet.xlsx", NOW-timedelta(hours=1))
    assert clicks == ["2"]
    assert not collect._reuse(page, "group", TITLE, tmp_path / "sheet.xlsx", NOW+timedelta(seconds=1))
    assert clicks == ["2"]


def test_pending_never_selects_old_success_or_resubmits(history, tmp_path, monkeypatch):
    page, table, clicks = history
    table.extend([task(1, NOW-timedelta(minutes=1)), task(2, status="生成中")])
    waits = []
    monkeypatch.setattr(collect, "_download", lambda *args: waits.append(args[-1]) or args[-1])
    assert collect._reuse(page, "group", TITLE, tmp_path / "sheet.xlsx", NOW-timedelta(hours=1))
    assert waits == [NOW] and not clicks


def test_ambiguous_or_different_account_is_rejected(history, tmp_path):
    page, table, clicks = history
    table.extend([task(1), task(2)])
    with pytest.raises(ValueError, match="ambiguous"):
        collect._reuse(page, "group", TITLE, tmp_path / "sheet.xlsx", NOW)
    with pytest.raises(RuntimeError, match="account"):
        collect._history_task(page, "different", TITLE, NOW)
    assert not clicks


def test_capacity_toast_interrupts_poll_and_persists_cooldown(history, tmp_path, caplog):
    page, _, _ = history
    page.set_content("<div hidden>最多仅支持100个待下载文件</div>"
                     "<div>最多仅支持100个待下载文件，超过后请将文件下载完成后再生成新的文件</div>")
    with pytest.raises(collect.ExportCapacityError):
        collect._check_submission(page)
    assert "laike_export_capacity" in caplog.text and collect.export_paused()
    marker = collect._capacity_marker()
    old = marker.stat().st_mtime - 6 * 3600 - 1
    os.utime(marker, (old, old))
    assert not collect.export_paused() and marker.is_file()
    collect._clear_capacity()
    assert not marker.exists()


def test_reuse_cutoff_cannot_cross_daily_or_monthly_boundaries():
    start = datetime(2027, 1, 1, tzinfo=SH)
    assert collect._reuse_since(start, start+timedelta(hours=2), daily=False) == start
    assert collect._reuse_since(start, start+timedelta(hours=11), daily=False) == start+timedelta(hours=10)
    assert collect._reuse_since(start, start+timedelta(hours=9), daily=True) == start+timedelta(hours=8)


def test_second_file_can_release_capacity_before_first_submission(history, tmp_path):
    page, table, clicks = history
    a, b = collect.FILES
    table.append(task(2, title="成交报表"))
    collect._capacity_marker().touch()
    available = collect._preflight(page, "group", {a: TITLE, b: "成交报表"}, tmp_path, NOW)
    assert available == {b: NOW} and clicks == ["2"]
    assert collect.export_paused()  # Only a successful submission confirms recovery.


def test_hidden_old_row_and_transient_zero_do_not_trigger_regeneration(history, tmp_path):
    page, table, clicks = history
    table.append("<div hidden>" + task(1) + "</div><span>共 0 条记录</span>")
    table.append("<template>" + task(2) + "</template><script>setTimeout(() => "
                 "document.querySelector('template').replaceWith("
                 "document.querySelector('template').content), 350)</script>")
    assert collect._reuse(page, "group", TITLE, tmp_path / "sheet.xlsx", NOW) == NOW
    assert clicks == ["2"]


@pytest.mark.parametrize("status", ["已下载", "已过期", "生成失败"])
def test_unavailable_history_task_is_not_polled_for_15_minutes(history, tmp_path, status):
    page, table, clicks = history
    table.append(task(1, status=status).replace(">下载</span>", ">查看</span>"))
    assert collect._reuse(page, "group", TITLE, tmp_path / "sheet.xlsx", NOW) is None
    assert not clicks


@pytest.mark.parametrize("index,reader", [(0, "read_export"), (1, "order_rows")])
def test_only_known_mismatch_can_replace_reused_temporary_file(tmp_path, monkeypatch, index, reader):
    file = collect.FILES[index]
    private = tmp_path / file
    private.write_bytes(b"only-test")
    monkeypatch.setattr(collect, reader, lambda *a: [1, 2])
    assert collect._matches_total(tmp_path, file, "2026-12", 2) and private.exists()
    assert not collect._matches_total(tmp_path, file, "2026-12", 3) and not private.exists()
    private.touch()
    with pytest.raises(ValueError):
        collect._matches_total(tmp_path, file, "2026-12", 0)
    assert private.exists()


def test_monthly_evidence_uses_file_time_and_probe_forces_a_new_export(tmp_path, monkeypatch):
    now = NOW.replace(month=1, year=2027)
    monkeypatch.setenv("LAIKE_CLOSE_GROUP_ID", "123")
    monkeypatch.setenv("LAIKE_CLOSE_MERCHANT_ID", "456")
    modes = []

    def run(*args, reuse):
        modes.append(reuse)
        return [1, 1], now - timedelta(minutes=20)

    monkeypatch.setattr(collect, "download_range", run)
    monkeypatch.setattr(collect, "record", lambda *a, **kw: kw["exported"])
    assert collect.export_month("2026-12", tmp_path, now=now, reuse=True) == now - timedelta(minutes=20)
    collect.export_month("2026-12", tmp_path, now=now)
    assert modes == [True, False]
