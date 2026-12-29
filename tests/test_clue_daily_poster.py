"""Synthetic V33 preview, offline layout and dedicated renderer regressions."""
from datetime import date
from hashlib import sha256
from struct import unpack
from unittest.mock import MagicMock

import pytest
from playwright import sync_api

from apps.api.dy_api import clue_daily_poster as poster
from apps.worker.browser_exports import active_marker

_DAY = date(2031, 1, 4)
_EAST = "甲服务中心"
_WEST = "乙服务中心"
_FIRST = _EAST + " / 同名大区"
_SECOND = _WEST + " / 同名大区"
_EMPTY = _WEST + " / 零单大区"


def _edition() -> dict:
    # Both displayed follow-up rates round to 50.0%. The lower exact rate must still be red.
    left, right = dict(leads=10000, followed=5000), dict(leads=10000, followed=5001)
    first = dict(total=10000, verified=4999, open=4001, refunded=1000)
    second = dict(total=10000, verified=5001, open=3000, refunded=1999)
    return {
        "snapshot_at": "2031-01-04T08:43:21+08:00",
        "total": dict(eligible=41, activated=5, assigned=255, asof_followed=110),
        "centers": [
            dict(region=_EAST, eligible=20, activated=1), dict(region=_WEST, eligible=20, activated=4),
            dict(region="", eligible=1, activated=0),
        ],
        "districts": [dict(region=_FIRST, eligible=20, activated=1), dict(region=_SECOND, eligible=20, activated=4)],
        "wecom_v33": {
            "window_start": "2030-12-05", "window_end": "2031-01-03",
            "orders_30d": dict(total=20001, verified=10000, open=7002, refunded=2999),
            "metric_scope": 3,
            "linked_orders_30d": dict(total=dict(total=18000, verified=8000, open=7000, refunded=3000),
                centers={_EAST: first, _WEST: second}, districts={_FIRST: first, _SECOND: second}),
            "orders_30d_unmapped": dict(total=1, verified=0, open=1, refunded=0),
            "orders_30d_centers": {_EAST: first, _WEST: second},
            "orders_30d_districts": {_FIRST: first, _SECOND: second},
            "total": dict(leads=20000, followed=10001),
            "centers": {_EAST: left, _WEST: right},
            "districts": {_FIRST: left, _SECOND: right},
            "ranks": {"centers": {_EAST: 2, _WEST: 1}, "districts": {_FIRST: 2, _SECOND: 1, _EMPTY: 3}},
            "previous_ranks": {"centers": {}, "districts": {}},
        },
    }


def _render(content: dict, part: int, *, target="live", correction=False, fingerprint=False) -> str:
    return poster.render_wecom_html(
        content, revision=3, report_date=_DAY, target=target, correction=correction,
        part=part, fingerprint=fingerprint,
    )


@pytest.mark.parametrize(("part", "count"), [(1, 2), (2, 3)])
def test_first_day_assets_fingerprint_and_clean_titles(part, count):
    content = _edition()
    full = _render(content, part)
    compact = _render(content, part, fingerprint=True)
    assert full.count("data:font/woff2;base64,") == 4
    assert full.count("data:image/svg+xml;base64,") == 2
    assert 'id="jcyc-icon-sprite"' in full
    assert all(text not in full for text in ("<script", "https://", "http://", "file://"))
    replaced = full
    for asset in poster._assets().values():
        replaced = replaced.replace(asset, sha256(asset.encode("utf-8")).hexdigest())
    assert replaced == compact
    assert len(compact) < len(full) // 10
    assert 'data-revision="3"' in compact
    assert 'data-report-date="2031-01-04"' in compact
    assert f"图 {part} / 2" in compact and "Powered by SPACE AI Native" in compact
    assert "数据快照 2031.01.04 08:43" in compact and "统计周期 12.05–01.03" in compact
    assert "全部线索关联订单的去向分布" in compact
    assert "未生成线索" not in compact and "未入池订单" not in compact
    if part == 1:
        assert "近 30 天全部已支付订单去向" in compact
        assert "共 18,000 单" in compact and "共 20,001 单" in compact
    else:
        assert "按线索核销率降序" in compact and "按订单核销率降序" not in compact
    assert compact.count('data-icon="minus"') == compact.count('aria-label="暂无昨日对比"') == count
    assert all(text not in compact for text in ("24h", "模拟", "历史", "回算", "试发", "更正", "达标", "低于均线"))
    name = "中心总览" if part == 1 else "大区明细"
    versions = set()
    for target in ("test", "live"):
        for correction in (False, True):
            doc = _render(content, part, target=target, correction=correction, fingerprint=True)
            assert "试发" not in doc and "更正" not in doc
            assert f"<title>精诚养车 · 抖音线索经营日报（{name}）" in doc
            assert f'">{name} · ' in doc
            assert doc.split("<head>", 1)[1] == compact.split("<head>", 1)[1]
            versions.add(doc)
    assert len(versions) == 4
    content["total"]["activated"] += 1
    assert _render(content, part, fingerprint=True) != compact


def test_missing_snapshot_invalid_part_and_escaped_region():
    content = _edition()
    with pytest.raises(ValueError, match="序号"):
        _render(content, 3)
    content["wecom_v33"]["ranks"]["centers"] = {'<img src="x">&服务中心': 1}
    document = _render(content, 1, fingerprint=True)
    assert '&lt;img src=&quot;x&quot;&gt;&amp;' in document
    assert '<img src="x">' not in document
    del content["snapshot_at"]
    with pytest.raises(ValueError, match="快照"):
        _render(content, 1)


def test_both_layouts_use_frozen_full_path_ranks_and_real_png():
    content = _edition()
    for level in ("centers", "districts"):
        for row in content[level]:
            if row["region"]:
                orders = content["wecom_v33"]["linked_orders_30d"][level][row["region"]]
                row.update(received=orders["total"], verified=1000, linked_verified=orders["verified"])
    content["wecom_v33"]["previous_ranks"] = {
        "centers": {_EAST: 1, _WEST: 2}, "districts": {_FIRST: 2, _SECOND: 3, _EMPTY: 1},
    }
    with sync_api.sync_playwright() as playwright, playwright.chromium.launch() as browser:
        page = browser.new_page(offline=True, java_script_enabled=False, locale="zh-CN")
        requests = []
        page.on("request", lambda request: requests.append(request.url.split(":", 1)[0]))
        for part in (1, 2):
            source = _render(content, part)
            page.set_content(source)
            page.evaluate("document.fonts.ready")
            assert page.locator("h1").inner_text() == "抖音线索经营日报"
            assert page.locator(".sec-legend").inner_text() == "低于全国"
            assert page.locator(".sec-legend i.sw-alert").count() == 1
            assert page.locator(".rate-val.below").all_text_contents() == ["50.0%"]
            assert page.locator(".rate-val.above").all_text_contents() == ["50.0%"]
            assert page.locator(".num-low").all_text_contents() == ["5.0%"]
            assert page.locator("tfoot .rank-change").count() == 0
            if part == 1:
                assert page.locator(".cname").all_text_contents() == ["乙", "甲"]
                assert page.locator(".kpi-val").all_text_contents() == ["50.0%", "7,002单", "50.0%"]
                assert page.locator(".sub-pill-val").all_text_contents() == ["12.2%", "255"]
                assert "截至 08:43 已跟 110 条" in page.inner_text("body")
                assert "正式分到各中心" in page.inner_text("body")
                assert "全国 2 个服务中心" in page.inner_text("body")
                assert page.locator(".rank-change").all_text_contents() == ["1", "1"]
            else:
                assert page.locator(".ctag-sm").all_text_contents() == ["乙", "甲", "乙"]
                assert page.locator(".bench-val").all_text_contents() == ["50.0%", "7,002", "50.0%", "12.2%"]
                assert page.locator(".rank-change").all_text_contents() == ["2", "", "2"]
                assert page.locator('[aria-label="较昨日持平"] [data-icon="minus"]').count() == 1
                assert page.locator(".rate-val.empty").all_text_contents() == ["—"]
            assert page.locator('[data-direction="up"] [data-icon="arrow-up"]').count() == 1
            assert page.locator('[data-direction="down"] [data-icon="arrow-down"]').count() == 1
            for width in (820, 390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                assert not page.evaluate(poster._LAYOUT_CHECK)
                assert page.locator(".lead-rates").count() == 2
                assert page.locator(".lead-rate").count() == 0
                assert page.locator(".lead-rates").evaluate_all("""rows => rows.every(row => {
                    const local = row.querySelector(".local-rate b");
                    const segment = row.parentElement.querySelector(".tile.is-ver span,.sn-ver span");
                    return local && segment && row.children.length === 1 &&
                        Math.abs(row.getBoundingClientRect().right - local.getBoundingClientRect().right) < 1 &&
                        local.getBoundingClientRect().bottom <= segment.getBoundingClientRect().top;
                })""")
                assert page.evaluate("""() => {
                    const box = selector => document.querySelector(selector).getBoundingClientRect();
                    const head = box('.sec-head'), legend = box('.sec-legend'), title = box('.sec-title-wrap');
                    const color = selector => getComputedStyle(document.querySelector(selector)).backgroundColor;
                    return color('.sw-alert') === color('.bar-fill.below') &&
                        Math.abs(head.right - legend.right) < 1 && title.right + 4 < legend.left &&
                        Math.abs(title.y + title.height / 2 - legend.y - legend.height / 2) < 1;
                }""")
            png = poster._screenshot(browser, source)
            assert png.startswith(b"\x89PNG\r\n\x1a\n") and unpack(">I", png[16:20])[0] == 1640
            assert len(png) <= poster.WECOM_IMAGE_MAX_BYTES
            assert len(browser.contexts) == 1 and not page.is_closed()
        assert not ({"http", "https", "file"} & set(requests))
        with pytest.raises(RuntimeError, match="溢出"):
            poster._screenshot(browser, '<div class="sheet" style="width:2000px">超宽</div>')
        assert len(browser.contexts) == 1


@pytest.fixture()
def marker(tmp_path, monkeypatch):
    path = tmp_path / "browser-export.active"
    monkeypatch.setattr(active_marker, "FIXED_BROWSER_EXPORT_ACTIVE_FILE", path)
    monkeypatch.setenv("BROWSER_EXPORT_ACTIVE_FILE", str(path))
    return path


def test_isolated_renderer_ignores_export_and_filters_environment(marker, monkeypatch):
    marker.write_text("foreign", encoding="ascii")
    monkeypatch.setenv("DY_CLUE_DAILY_CHROMIUM_PATH", "/usr/bin/chromium")
    monkeypatch.setenv("DY_CLUE_DAILY_SECRET", "never-in-child")
    monkeypatch.setenv("DATABASE_URL", "never-in-child")
    manager = MagicMock()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: manager)
    chromium = manager.__enter__.return_value.chromium
    monkeypatch.setattr(poster, "_screenshot", lambda browser, doc: b"offline")
    assert poster.render_poster_png("synthetic") == b"offline"
    chromium.connect_over_cdp.assert_not_called()
    opts = chromium.launch.call_args.kwargs
    assert opts["executable_path"] == "/usr/bin/chromium" and opts["headless"]
    assert not {"DY_CLUE_DAILY_SECRET", "DATABASE_URL", "BROWSER_CDP_URL"} & opts["env"].keys()
    chromium.launch.return_value.close.assert_called_once_with()
    assert marker.read_text(encoding="ascii") == "foreign"


def test_only_startup_timeout_is_retryable(marker, monkeypatch):
    manager = MagicMock()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: manager)
    chromium = manager.__enter__.return_value.chromium
    chromium.launch.side_effect = sync_api.TimeoutError("cold launch")
    with pytest.raises(poster.BrowserBusyError):
        poster.render_poster_png("ignored")
    chromium.launch.side_effect = None
    page = chromium.launch.return_value.new_context.return_value.new_page.return_value
    page.evaluate.return_value = ""
    page.screenshot.side_effect = sync_api.TimeoutError("render failed")
    with pytest.raises(sync_api.TimeoutError, match="render failed"):
        poster.render_poster_png("ignored")
    chromium.connect_over_cdp.assert_not_called()
    chromium.launch.return_value.close.assert_called_once_with()
    assert not marker.exists()


@pytest.mark.parametrize("too_large", [False, True])
def test_local_scale_fallback_and_cleanup(marker, monkeypatch, too_large):
    manager = MagicMock()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: manager)
    browser = manager.__enter__.return_value.chromium.launch.return_value
    contexts = []
    limit = poster.WECOM_IMAGE_MAX_BYTES

    def new_context(**options):
        assert not marker.exists() and options["offline"] and not options["java_script_enabled"]
        assert options["service_workers"] == "block"
        context = MagicMock()
        contexts.append(context)
        page = context.new_page.return_value
        page.evaluate.return_value = ""
        oversize = too_large or options["device_scale_factor"] > 1.5
        page.screenshot.return_value = bytes(limit + int(oversize))
        return context

    browser.new_context.side_effect = new_context
    if too_large:
        with pytest.raises(RuntimeError, match="2 MiB"):
            poster.render_poster_png("synthetic")
    else:
        assert len(poster.render_poster_png("synthetic")) == limit
    scales = [call.kwargs["device_scale_factor"] for call in browser.new_context.call_args_list]
    assert scales == ([2, 1.75, 1.5, 1.25, 1] if too_large else [2, 1.75, 1.5])
    for context in contexts:
        context.close.assert_called_once_with()
    browser.close.assert_called_once_with()
    assert not marker.exists()

@pytest.mark.parametrize("part", [1, 2])
def test_linked_table_and_archived_sales_are_distinct(part):
    content = _edition()
    report = content["wecom_v33"]
    for level, path in (("centers", _EAST), ("districts", _FIRST)):
        report["linked_orders_30d"][level][path] = dict(total=47, verified=9, open=27, refunded=11)
        next(row for row in content[level] if row["region"] == path).update(
            received=47, verified=3, linked_verified=9)
    doc = _render(content, part, fingerprint=True)
    assert "共 47 单" in doc and "27单" in doc and "全部线索关联订单的去向分布" in doc
    assert "7,002" in doc and "50.0%" in doc
    assert "（考核）" not in doc and "（参考）" not in doc
    assert 'class="lead-rate"' not in doc and "线索核销率 <b>" not in doc
    assert "线索自店核销率 <b>6.4%" in doc
    assert doc.count("<span>19.1%</span><span>9单</span>") == 1
    assert "绿色已核销部分的占比即线索核销率" in doc
    report["metric_scope"] = 2
    del report["linked_orders_30d"]
    doc = _render(content, part, fingerprint=True)
    assert 'class="lead-rates"' not in doc
    assert "共 47 单" not in doc and "全部订单去向分布" in doc
