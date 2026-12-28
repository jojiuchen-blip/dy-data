"""One deterministic source, two independent responsible stores and no new official facts."""
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select

from apps.api.dy_api.dashboard_publications.lifecycle import resolve_publication
from apps.api.dy_api.dashboard_publications.schema import metadata, source_counters
from apps.api.dy_api.dashboard_publications.sources import SOURCE_TABLES
from apps.api.dy_api.models import (
    AccountQualificationVersion, RawDouyinOrder, RawDouyinVerifyRecord, SettlementFeeResult, SettlementStatement,
    SkuFeeRule,
)
from apps.worker.laike_close import daily
from apps.worker.laike_close.estimate import _postings, calculate
from apps.worker.laike_close.review import local_stamp
from apps.worker.laike_close.source import SH
from apps.worker.sale_identity import capture_daily_roster
from account_qualification_fixtures import binding
from test_laike_month_close import sample
from test_month_close_auto_bootstrap import MONTH, _seed, bootstrap_session  # noqa: F401
from test_monthly_sale_identity import _certified_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))
from dy_api.auth import AuthContext, get_current_user
from dy_api.main import create_app
from dy_api.routes._data import get_session_dependency


def test_daily_boundary_and_restart(monkeypatch):
    at = datetime(2026, 12, 21, 8, tzinfo=SH)
    monkeypatch.setenv("LAIKE_CLOSE_FROM", "2026-12")
    monkeypatch.delenv("LAIKE_DAILY_FROM", raising=False)
    assert daily.target(at) is None
    monkeypatch.setenv("LAIKE_DAILY_FROM", "2026-12")
    assert daily.target(at - timedelta(seconds=1)) is None
    assert daily.target(at) == daily.target(at + timedelta(hours=14)) == date(2026, 12, 20)
    assert daily.target(at.replace(day=1)) is None
    assert daily.target(datetime(2027, 1, 1, 8, tzinfo=SH)) == date(2026, 12, 31)


def test_sales_calendar_waits_for_both_dates_on_either_panel():
    from apps.worker.laike_close.collect import _query_count

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for the calendar regression")
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(5000)
        for left, right, panel in (("2026 年 11 月", "2026 年 12 月", "end"),
                                   ("2026 年 12 月", "2027 年 1 月", "start")):
            calendar = "".join(
                f"""<div class="byted-date-view byted-date-position-{side}">
                <div class="byted-date-nav-center">{heading}</div>
                <button class="byted-date-item" onclick="chosen.push('{side}-1')">1</button>
                <button class="byted-date-item" onclick="chosen.push('{side}-20')">20</button>
                </div>""" for side, heading in (("start", left), ("end", right))
            )
            page.set_content(calendar + """
                <button>成交明细</button>
                <div><input id="dates" placeholder="开始日期 ~ 结束日期" value="2026/11/22 ～ 2026/12/21" readonly></div>
                <button onclick="window.submitted=dates.value">查询</button><div>数量：300</div>
                <script>
                  window.chosen = []
                  document.addEventListener("click", () => {
                    if (chosen.length === 2) setTimeout(() => dates.value = "2026/12/01 ～ 2026/12/20", 250)
                  })
                </script>
            """)
            _query_count(page, "成交明细", datetime(2026, 12, 1), datetime(2026, 12, 20))
            assert page.evaluate("window.chosen") == [panel + "-1", panel + "-20"]
            assert page.evaluate("window.submitted") == "2026/12/01 ～ 2026/12/20"
        browser.close()


def test_full_and_partial_refund_net_by_event_day():
    day = date(2026, 12, 20)
    at = datetime(2026, 12, 20, 1, tzinfo=SH)
    events = [SimpleNamespace(occurred_at=at, refund_amount_cent=3000, refund_type=1),
              SimpleNamespace(occurred_at=at + timedelta(days=1), refund_amount_cent=13800, refund_type=2)]
    def quote(start, verified, through):
        return _postings("single", "store", "promotion", 16800, Decimal("0.005"), {},
                         verified, events, start, through)
    assert [(r["base_cent"], r["fee_cent"]) for r in quote(day, day, day)] == [(13800, 69)]
    assert [(r["base_cent"], r["fee_cent"]) for r in quote(day, day.replace(month=11), day)] == [(-3000, -15)]
    completed = quote(day, day, day + timedelta(days=1))
    assert sum(r["fee_cent"] for r in completed) == sum(r["base_cent"] for r in completed) == 0
    events[1].occurred_at = at
    assert quote(day, day, day) == []


def test_isolated_download_and_capacity(monkeypatch, tmp_path):
    from apps.worker.laike_close import collect, daily_source
    monkeypatch.setenv("BROWSER_EXPORT_DOWNLOAD_DIR", str(tmp_path))
    events = []
    class Download:
        def on(self, event, callback):
            self.begin = callback

        def send(self, command, settings):
            events.append(settings["behavior"])
            if "downloadPath" in settings:
                self.root = Path(settings["downloadPath"])

        def detach(self):
            events.append("detach")

        def click(self):
            guid = "a" * 32
            self.begin(dict(guid=guid, suggestedFilename="sample.xlsx"))
            Workbook().save(self.root / guid)

        def get_by_text(self, label, **kwargs):
            return self
    transfer = Download()
    page = SimpleNamespace(context=SimpleNamespace(browser=SimpleNamespace(new_browser_cdp_session=lambda: transfer)),
                           wait_for_timeout=lambda _: None)
    collect._save_download(page, transfer, "sample", tmp_path / "verified.xlsx")
    assert collect.is_zipfile(tmp_path / "verified.xlsx") and not transfer.root.exists()
    assert events == ["allowAndName", "default", "detach"]
    monkeypatch.setattr(daily_source.shutil, "disk_usage", lambda _: SimpleNamespace(total=100 * 1024**3, free=1))
    with pytest.raises(RuntimeError, match="capacity"):
        daily_source.check_capacity(tmp_path / "2026-12-20")


def test_daily_quotes_latest_roster_isolation_and_scoped_reads(bootstrap_session, monkeypatch):
    monkeypatch.setenv("DY_API_TEST_MODE", "true")
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    monkeypatch.setenv("SETTLEMENT_LEDGER_BASIS_REQUIRED", "true")
    db = bootstrap_session
    factory = _seed(db)
    metadata.create_all(db.bind)
    through = date(2026, 10, 20)
    now = datetime(2026, 10, 21, 8, tzinfo=SH)
    for n, poi in ((14, "poi-verify"), (21, "poi-sale")):
        at = now.replace(day=n, hour=7)
        capture_daily_roster(db, records=_certified_workbook(at, [binding(poi=poi)]),
                             source_run_id=f"daily-{n}", captured_at=at)
    for rate in db.scalars(select(SkuFeeRule).where(SkuFeeRule.sku_id == "sku-dual")):
        rate.promotion_service_fee_rate = Decimal("0.005")
        rate.management_service_fee_rate = Decimal("0.01")
    rows = []
    for n, key in enumerate(("middle", "coupon-dual"), 2):
        order = db.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-" + key))
        order.sale_role = "商家"
        verify = db.get(RawDouyinVerifyRecord, "verify-" + key)
        verify.raw_payload = {"code": key}
        stamp = local_stamp(verify.verify_time)
        verify.settlement_ledger = dict(certificate_id=key, order_id=order.order_id, verify_id=verify.verify_id,
            verify_time=datetime.fromisoformat(stamp).replace(tzinfo=SH).isoformat(), ledger_total=16800 if n == 2 else 1)
        rows.append(replace(sample(), number=n, order=order.order_id, code=key, at=stamp, paid=local_stamp(order.pay_time),
                            poi="poi-verify", channel="短视频", seller="Owner Dual", receipt=16800, base=16800))
    db.commit()
    entries, stats = calculate(db, through, rows, [], {"hashes": ["a", "b"], "counts": [2, 0]}, now)
    assert stats["matched"] == 1 and len(entries) == 2 and stats["roster_at"].startswith("2026-10-21")
    assert len(daily.revisions(db, through)) == 20
    assert {(e["store_id"], e["fee_cent"]) for e in entries} == {("store-sale", 84), ("store-verify", 168)}
    db.rollback()
    db.execute(source_counters.insert(), [dict(source_name=k, generation=0, changed_at=now) for k in SOURCE_TABLES])
    db.commit()
    calls = []
    monkeypatch.setattr(daily, "capture", lambda *a: (rows, [], {"hashes": ["a", "b"], "counts": [2, 0]}))
    monkeypatch.setattr(daily, "collect_ledgers", lambda f, d: calls.append(d))
    monkeypatch.setattr(daily, "datetime", SimpleNamespace(now=lambda tz: now))
    daily.run(factory, through)
    daily.run(factory, through)
    publication = resolve_publication(db, "daily-commission-" + MONTH)
    assert calls == [through] and publication.next_refresh_at.astimezone(SH) == now + timedelta(days=1)
    assert not daily.pending(db, through)
    from apps.worker.laike_close.audit import check_store_access
    audit = check_store_access(db, MONTH)
    assert audit["readback_ok"] == 2 and audit["no_store_account"] == 2
    assert audit["promotion_cent"] == 84 and audit["management_cent"] == 168
    assert daily.pending(db, through + timedelta(days=1))
    for model in (SettlementStatement, SettlementFeeResult, AccountQualificationVersion):
        assert not db.scalar(select(model))
    auth = AuthContext(user_id="test", username="store", display_name="test", role="store",
        store_ids=("store-sale",), auth_type="test", store_scope_mode="selected", page_keys=("B01", "B02", "B03"))
    users = [auth]
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: users[0]
    app.dependency_overrides[get_session_dependency] = lambda: db
    with TestClient(app) as client:
        path = "/api/v1/daily-commission/"
        params = dict(month=MONTH, publication_id=publication.id)
        assert client.get(path + "store", params=dict(params, storeId="store-verify")).status_code == 403
        detail = client.get(path + "store", params=dict(params, storeId="store-sale"))
        assert detail.status_code == 200, detail.text
        data = detail.json()["data"]
        assert data["totals"]["promotion"] == 84 and data["totals"]["management"] == 0
        assert data["list"][0]["handle"] == "dy-owner"
        assert data["list"][0]["feeCent"] == 84
        ranking = client.get(path + "ranking", params=params).json()["data"]
        assert ranking["totals"] == data["totals"] and ranking["list"][0]["promotion"] == 84
        assert client.get(path + "details", params=dict(params, day="2026-10-21")).status_code == 422
        users[0] = replace(auth, store_ids=("store-verify",))
        assert client.get(path + "details", params=params).json()["data"]["totals"]["management"] == 168
        users[0] = replace(auth, store_ids=())
        assert client.get(path + "details", params=params).json()["data"]["total"] == 0
        assert client.get(path + "details", params=dict(params, month="2026-11")).status_code == 410
