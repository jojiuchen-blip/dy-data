"""Authenticated month-to-date evidence. Never write to a formal close directory."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from apps.api.dy_api.models import RawDouyinOrder
from apps.worker.browser_exports.active_marker import browser_export_active
from apps.worker.browser_exports.backend_aweme import resolve_playwright_cdp_url
from .batch import FILES, FIRST, bounds, digest, folder, order_rows
from .collect import ORDER_PAGE, _assert_group, download_range
from .source import SH, read_export


def discover_group() -> str:
    """Resolve the logged-in account group once during operator preflight."""
    from playwright.sync_api import sync_playwright

    with browser_export_active(), sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(resolve_playwright_cdp_url(os.environ["BROWSER_CDP_URL"]))
        if len(browser.contexts) != 1:
            raise RuntimeError("authorised browser context not unique")
        page = browser.contexts[0].new_page()
        try:
            page.goto(ORDER_PAGE, wait_until="domcontentloaded")
            page.get_by_role("button", name="导出工具", exact=True).wait_for()
            group, = parse_qs(urlsplit(page.url).query)["groupid"]
            _assert_group(page, group)
            if not group.isdecimal():
                raise ValueError("missing group")
            return group
        finally:
            page.close()


def export_root(day: date) -> Path:
    return folder(day.strftime("%Y-%m")).parent.parent / "daily-commission" / day.isoformat()


def _check_scope(session, rows, sales):
    """An initial export must overlap many independently synced historical orders."""
    for records in (rows, sales):
        ids = sorted({x.order for x in records if x.order})
        sample = ids[::max(1, len(ids) // 100)][:100]
        seen = set(session.scalars(select(RawDouyinOrder.order_id).where(RawDouyinOrder.order_id.in_(sample))))
        if len(seen) < 20 or len(seen) * 100 < 95 * len(sample):
            raise ValueError("order scope not independently established")


def capture(factory, day: date, *, bootstrap=False, refresh=False):
    month = day.strftime("%Y-%m")
    if month < FIRST or day >= datetime.now(SH).date():
        raise ValueError("not a finished business day")
    start = bounds(month)[0]
    end = datetime.combine(day + timedelta(days=1), time.min, SH)
    root = export_root(day)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = root / "receipt.json"
    group = os.getenv("LAIKE_CLOSE_GROUP_ID") or (discover_group() if bootstrap else "")
    merchant = os.getenv("LAIKE_CLOSE_MERCHANT_ID", "")
    if not group.isdecimal() or not (merchant.isdecimal() or bootstrap):
        raise ValueError("private account configuration missing")
    with TemporaryDirectory(dir=root) as tmp:
        cached = marker.is_file() and not refresh
        if cached:
            receipt = json.loads(marker.read_text(encoding="utf8"))
            if receipt["day"] != day.isoformat() or receipt["group"] != group:
                raise ValueError("daily scope changed")
            counts = receipt["counts"]
            hashes = receipt["hashes"]
            if len(hashes) != 2 or any(len(x) != 64 or not x.isalnum() for x in hashes):
                raise ValueError("invalid file reference")
            paths = [root / (x + ".xlsx") for x in hashes]
            if [digest(p) for p in paths] != hashes:
                raise ValueError("daily export changed")
        else:
            counts = download_range(Path(tmp), group, start, end)
            paths = [Path(tmp) / name for name in FILES]
            hashes = [digest(p) for p in paths]
        rows = read_export(paths[0], month)
        sales = order_rows(paths[1], month)
        if (counts != [len(rows), len(sales)] or len({s.order for s in sales}) != len(sales)
                or not rows or not sales or max(counts) > 100000
                or any(not row.at or row.at[:10] > day.isoformat() for row in rows)
                or any(s.ordered and s.ordered[:10] > day.isoformat() for s in sales)):
            raise ValueError("daily export count or cutoff failed")
        if not merchant and bootstrap:
            merchant, = {r.merchant for r in rows}
        if not merchant.isdecimal() or any(r.merchant != merchant for r in rows):
            raise ValueError("merchant mismatch")
        if bootstrap:
            with factory() as session:
                _check_scope(session, rows, sales)
        if not cached:
            for p, sha in zip(paths, hashes, strict=True):
                p.chmod(0o600)
                dest = root / (sha + ".xlsx")
                if not dest.exists():
                    os.link(p, dest)
                if digest(dest) != sha:
                    raise ValueError("daily hash mismatch")
            receipt = dict(day=day.isoformat(), group=group, merchant=merchant, counts=counts, hashes=hashes,
                           captured=datetime.now(SH).isoformat())
            with NamedTemporaryFile(dir=root, mode="w", encoding="utf8", delete=False) as f:
                json.dump(receipt, f, sort_keys=True)
            os.replace(f.name, marker)
        if receipt["merchant"] != merchant:
            raise ValueError("unexpected account change")
        return rows, sales, receipt
