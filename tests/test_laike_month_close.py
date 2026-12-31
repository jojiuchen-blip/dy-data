"""Real monthly pipeline with a small private Laike workbook and a paired API fixture."""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

from apps.api.dy_api.models import (
    JobRun, RawDouyinOrder, RawDouyinVerifyRecord, SettlementStatement, SettlementStatementConfirmation, SkuFeeRule,
)
from apps.worker import month_close as close, settlement_rebuild as rebuild, monthly_ledger_collection
from apps.worker.laike_close import batch
from apps.worker.laike_close.report import Adjustment, Line, Store, commission, totals, write_report
from apps.worker.laike_close.review import Review, local_stamp, codes
from apps.worker.laike_close.source import REQUIRED, SH, Voucher, read_export, index_export
from test_month_close_auto_bootstrap import MONTH, NOW, _seed, _quiet_sqlite_progress
from test_month_close_auto_bootstrap import bootstrap_session  # noqa: F401


def sample():
    return Voucher(2, "00123456789012345678", "0000000000123456789", "poi", "2026-12-31 23:59:59",
                   "2026-10-05 14:20:30", "已核销", "", "直播", "商家", "=2+2", "prod", "title",
                   "套餐", "store", 67000, 268000, 268000, 266398, "4", "人民币", "merchant")


def test_december_boundaries(monkeypatch):
    from apps.worker.laike_close.collect import due
    monkeypatch.setenv("LAIKE_CLOSE_FROM", "2026-12")
    assert not batch.enabled("2026-11") and batch.enabled("2026-12")
    first, end = batch.bounds("2026-12")
    assert first == datetime(2026, 12, 1, tzinfo=SH) and end == datetime(2027, 1, 1, tzinfo=SH)
    assert due(first) is None
    assert due(end - timedelta(minutes=3)) == ("roster", "2026-12")
    assert due(end) == ("export", "2026-12")
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "false")
    with pytest.raises(ValueError, match="cannot fall back"):
        close.ensure_month_close_job(object(), now=end, bounded=True)
    with pytest.raises(ValueError):
        batch.validate_month("2026-12", end - timedelta(seconds=1), 50)
    with pytest.raises(ValueError):
        batch.validate_month("2026-12", end, 100001)
    assert batch.validate_month("2026-12", end + timedelta(hours=10), 100001) == (first, end)


def test_roster_status_excludes_daily_and_respects_failed_last_attempt(bootstrap_session, monkeypatch, tmp_path):
    from account_qualification_fixtures import binding, observe
    from test_monthly_sale_identity import _certified_workbook
    from apps.worker import account_qualification as qualification
    from apps.worker.laike_close.__main__ import status
    from apps.worker.sale_identity import capture_daily_roster

    db = bootstrap_session
    month = "2026-12"
    monkeypatch.setenv("LAIKE_CLOSE_FROM", month)
    monkeypatch.setenv("BROWSER_EXPORT_ARTIFACT_DIR", str(tmp_path))
    at = batch.bounds(month)[1] - timedelta(minutes=105)
    capture_daily_roster(db, records=_certified_workbook(at, [binding()]), source_run_id="daily", captured_at=at)
    db.flush()
    state, _ = status(db, month)
    assert state["latest_full_daily_at"] == at.isoformat()
    assert not state["roster_observed"] and not state["roster_frozen"]
    observe(db, month=month, offset=80)
    assert status(db, month)[0]["roster_observed"]
    assert not db.scalar(select(qualification.Version.version_id))
    observe(db, month=month, offset=25, complete=False)
    assert not status(db, month)[0]["roster_observed"]
    observe(db, month=month, offset=10, duration=5)
    qualification.freeze_month(db, month, now=batch.bounds(month)[1])
    assert status(db, month)[0]["roster_frozen"]


def test_worker_restart_reuses_same_roster_slot_only(bootstrap_session, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from account_qualification_fixtures import observe
    from apps.worker import scheduler
    from apps.worker import account_qualification as qualification
    from apps.worker.laike_close import collect

    month = "2026-12"
    monkeypatch.setenv("LAIKE_CLOSE_FROM", month)
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    monkeypatch.setenv("SETTLEMENT_LEDGER_BASIS_REQUIRED", "true")
    factory = sessionmaker(bind=bootstrap_session.get_bind())
    called = []
    monkeypatch.setattr(scheduler, "run_browser_export_once", called.append)
    end = batch.bounds(month)[1]
    observe(bootstrap_session, month=month, offset=115)
    bootstrap_session.commit()
    collect.tick(factory, end - timedelta(minutes=100))
    assert called == []
    collect.tick(factory, end - timedelta(minutes=90))
    assert called == [factory]
    monkeypatch.setattr(qualification, "MAX_AUTOMATIC_MONTH_ATTEMPTS", 1)
    qualification.begin_automatic_observation(bootstrap_session, source_run_id="scheduled",
                                              started_at=end - timedelta(minutes=88))
    bootstrap_session.commit()
    collect.tick(factory, end - timedelta(minutes=60))
    assert called == [factory]


def test_busy_browser_does_not_consume_midnight_export_slot(monkeypatch):
    from apps.ops_agent.resources import ResourceAction
    from apps.worker import resource_monitor
    from apps.worker.laike_close import collect
    from apps.worker.browser_exports.active_marker import BrowserExportActiveError

    monkeypatch.setenv("LAIKE_CLOSE_FROM", "2026-12")
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: SimpleNamespace(action=ResourceAction.ALLOW))
    end = batch.bounds("2026-12")[1]
    calls, waits = [], []
    monkeypatch.setattr(collect, "datetime", SimpleNamespace(now=lambda tz: end + timedelta(minutes=len(waits))))

    def attempt(factory, now):
        calls.append(now)
        if len(calls) == 1:
            raise BrowserExportActiveError()

    monkeypatch.setattr(collect, "tick", attempt)
    collect.collection_loop(None, SimpleNamespace(is_set=lambda: len(waits) >= 3, wait=waits.append))
    assert calls == [end, end + timedelta(minutes=1)]


def test_cancel_repeat_eligibility_and_subsidy():
    row = sample()
    repeated = [replace(row, number=i, status="已撤销核销") for i in range(3, 11)]
    index, reasons = index_export([*repeated, row, replace(row, number=11)])
    assert list(index.values()) == [row] and len(reasons) == 9 and reasons[11] == "重复导出"
    assert not index_export([row, replace(row, number=11, receipt=67000)])[0]
    assert row.check("live") == "" and commission(row.receipt, Decimal("0.035")) == 9380
    assert replace(row, channel="货架").check("live").startswith("待核")
    assert replace(row, role="职人").check() == "职人或达人"
    assert replace(row, paid="2026-07-31 23:59:59").check() == "起算日前支付"
    assert replace(row, paid="2026-08-01 00:00:00").check() == ""
    assert replace(row, base=row.user_paid).check().startswith("待核")
    assert codes({"certificate": {"code": 12345678901234567890}}) == {"12345678901234567890"}
    assert not codes({"code": 1234567890.0, "coupon_code": True})


def test_export_task_without_browser_event_only_accepts_a_new_matching_workbook(tmp_path, monkeypatch):
    from apps.worker.laike_close.collect import _shared_export
    monkeypatch.setenv("BROWSER_EXPORT_DOWNLOAD_DIR", str(tmp_path / "job-runs"))
    target = tmp_path / "requested.xlsx"
    file = tmp_path / "同名报表 (1).xlsx"
    Workbook().save(file)
    assert not _shared_export("其它账期", 0, target)
    assert not _shared_export("同名报表", file.stat().st_mtime + 2, target)
    assert _shared_export("同名报表", 0, target)
    assert batch.digest(target) == batch.digest(file)
    Workbook().save(tmp_path / "同名报表.xlsx")
    with pytest.raises(ValueError, match="ambiguous"):
        _shared_export("同名报表", 0, tmp_path / "ambiguous.xlsx")


def test_export_waits_for_new_task_even_if_older_download_is_available(tmp_path, monkeypatch):
    from apps.worker.laike_close import collect
    clock = [0]
    result = []

    class History:
        first = None

        def goto(self, url, **kwargs):
            self.url = url
            self.first = self

        def get_by_text(self, title, **kwargs):
            assert title in ("月度报表", "2027-01-01 00:00:06", "下载")
            return self

        def filter(self, **kwargs):
            return self

        def all_inner_texts(self):
            return [self.inner_text()]

        def count(self):
            return 1

        def wait_for(self, **kwargs):
            pass

        def locator(self, selector):
            return self

        def inner_text(self):
            if clock[0] < 30:
                return "月度报表 2026-12-31 23:59:59 生成成功 下载"
            status = "生成中" if clock[0] < 180 else "生成成功 下载"
            return "月度报表 2027-01-01 00:00:06 " + status

        def wait_for_timeout(self, ms):
            clock[0] += ms // 1000

        def reload(self, **kwargs):
            pass

    monkeypatch.setattr(collect, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(collect, "_save_download", lambda *args: result.append(clock[0]))
    collect._download(History(), "group", "月度报表", tmp_path / "new.xlsx", datetime(2027, 1, 1, tzinfo=SH))
    assert result == [180]


def test_order_control_total_never_repeats_whole_package_for_each_voucher(tmp_path):
    first = replace(sample(), receipt=8800, base=8800, code="0001")
    second = replace(first, number=3, receipt=16600, base=16600, code="0002")
    book = Workbook()
    book.active.append(["订单编号", "下单时间", "成交渠道", "券码", "订单实收"])
    book.active.append([first.order, "2026-10-05 12:30:00", "直播", "0001，0002", 254])
    book.save(tmp_path / "sales.xlsx")
    sale, = batch.order_rows(tmp_path / "sales.xlsx", "2026-10")
    assert sale.codes == ("0001", "0002")
    for rows, amount, held in (([first, second], 25400, False), ([first], 8800, False),
                               ([replace(first, receipt=25400)], 25400, True),
                               ([replace(first, receipt=25400), replace(second, receipt=25400)], 50800, True)):
        review = Review("2026-12", rows, "a" * 64)
        review.sales = {first.order: sale}
        _, total, reason = review.compare_sale(rows[0])
        assert total == amount and bool(reason) == held
    review = Review("2026-12", [sample()], "a" * 64)
    review.sales = {sample().order: replace(sale, codes=(sample().code,), receipt=268000)}
    assert review.compare_sale(sample()) == ("全单实收核平", 268000, "")


def test_refunded_unused_unit_does_not_replace_the_other_vouchers_receipt(tmp_path):
    row = replace(sample(), code="001", receipt=11900, base=11900, quantity="2")
    book = Workbook()
    book.active.append(["订单编号", "下单时间", "成交渠道", "券码", "订单实收",
                        "购买数量", "售后状态", "退款券数", "售后完成时间", "订单状态"])
    book.active.append([row.order, "2026-12-02 01:30:00", "直播", "001", 238, "2", "已退款",
                        "1", "2027-01-02 01:02:03", "已完成"])
    book.save(tmp_path / "sales.xlsx")
    sale, = batch.order_rows(tmp_path / "sales.xlsx", "2026-12")
    review = Review("2026-12", [row], "b" * 64)
    review.sales[row.order] = sale
    assert review.compare_sale(row)[1:] == (11900, "")
    for unknown in (replace(sale, returned_at=""), replace(sale, returned=2), replace(sale, receipt=23999)):
        review.sales[row.order] = unknown
        assert review.compare_sale(row)[2].startswith("待核")
    refunded = replace(row, status="核销后退款")
    review = Review("2026-12", [refunded], "b" * 64)
    review.sales[row.order] = sale
    assert review.compare_sale(refunded)[2].startswith("待核")


def test_report_coupon_directions_and_adjustments(tmp_path):
    sale, verify = Store("A", "店甲"), Store("B", "店乙")
    lines = [Line(replace(sample(), code=str(n), receipt=n, base=n), str(n), "handle", "sku",
                  sale, verify, Decimal("0.005"), Decimal("0.01")) for n in (8800, 16600)]
    adjustments = [Adjustment(sale, "order", "prior", 1, -15, "2026-11", "r1")]
    expected = {"A": [112, 0], "B": [0, 254]}
    assert totals(lines, adjustments) == expected
    path = tmp_path / "report.xlsx"
    write_report(path, "2026-12", lines, adjustments, expected=expected)
    wb = load_workbook(path)
    assert wb["分佣明细"]["N2"].data_type == "s"
    assert wb["分佣明细"]["A2"].value == sample().order
    wb.close()
    with pytest.raises(ValueError):
        write_report(path, "2026-12", lines, adjustments, expected={"B": [112, 254]})
    with pytest.raises(ValueError):
        totals([*lines, lines[0]], adjustments)


def test_ledger_mismatch_is_never_prorated():
    row = sample()
    review = Review("2026-12", [row], "a" * 64)
    order = SimpleNamespace(order_id=row.order, sale_role="商家", raw_payload={}, sale_channel_raw="live",
                            pay_time=datetime.fromisoformat(row.paid).replace(tzinfo=SH), sku_id="sku")
    verify = SimpleNamespace(verify_time=datetime.fromisoformat(row.at).replace(tzinfo=SH), coupon_id="c",
                             verify_id="v", poi_id=row.poi, raw_payload={"code": row.code}, sku_id="sku",
                             settlement_ledger={"verify_time": datetime.fromisoformat(row.at).replace(tzinfo=SH).isoformat(),
                                                "certificate_id": "c", "order_id": row.order, "verify_id": "v",
                                                "ledger_total": 67000})
    coupon = SimpleNamespace(coupon_id="c")
    assert not review.register(coupon, order, verify)
    assert "券级应结" in review.rejected["c"]
    verify.settlement_ledger["ledger_total"] = row.receipt
    for api, exported, accepted in (("live", "短视频", True), ("short_video", "直播", True),
                                     ("live", "货架", False), ("未知", "短视频", False)):
        order.sale_channel_raw = api
        review = Review("2026-12", [replace(row, channel=exported)], "b" * 64)
        assert review.register(coupon, order, verify) is accepted
        if exported == "货架":
            assert review.rejected["c"] == "待核·接口直播来客货架"


def test_real_monthly_job_quarantines_one_coupon_and_publishes_peers(bootstrap_session, monkeypatch, tmp_path):
    # The existing October fixture has a certified roster and two complete merchants.
    monkeypatch.setattr(batch, "FIRST", MONTH)
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    monkeypatch.setenv("LAIKE_CLOSE_FROM", MONTH)
    monkeypatch.setenv("LAIKE_CLOSE_MERCHANT_ID", "merchant")
    monkeypatch.setenv("BROWSER_EXPORT_ARTIFACT_DIR", str(tmp_path))
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    monkeypatch.setenv("SETTLEMENT_LEDGER_BASIS_REQUIRED", "true")
    monkeypatch.setattr(monthly_ledger_collection, "monthly_coupon_ledgers_collected", lambda *a: True)
    assert close.ensure_month_close_job(factory, now=NOW) is None
    book = Workbook()
    sheet = book.active
    sheet.append(REQUIRED)
    with factory.begin() as db:
        for rate in db.scalars(select(SkuFeeRule).where(SkuFeeRule.sku_id == "sku-dual")):
            rate.promotion_service_fee_rate = rate.management_service_fee_rate = Decimal("0.10")
        for name in ("middle", "coupon-dual"):
            order = db.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-" + name))
            order.sale_role = "商家"
            verify = db.get(RawDouyinVerifyRecord, "verify-" + name)
            verify.raw_payload = {"code": name}
            stamp = local_stamp(verify.verify_time)
            verify.settlement_ledger = {"certificate_id": name, "order_id": order.order_id,
                "verify_id": verify.verify_id, "verify_time": datetime.fromisoformat(stamp).replace(tzinfo=SH).isoformat(),
                "ledger_total": 16800 if name == "middle" else 1}
            row = [order.order_id, name, local_stamp(order.pay_time), "poi-verify", "乙", "已核销", stamp,
                   "", "保养", "product", "团购", "1", 168, 80, 168, "人民币", 168,
                   "短视频", "商家", "merchant", "Owner Dual"]
            sheet.append(row)
        row[0], row[1], row[6] = "absent", "absent", "2026-10-31 12:12:12"
        sheet.append(row)
    book.save(tmp_path / "verification.xlsx")
    book = Workbook()
    book.active.append(["订单编号", "下单时间", "成交渠道", "券码", "订单实收"])
    book.active.append(["absent", "2026-10-31 12:00:00", "短视频", "absent", 168])
    book.save(tmp_path / "orders.xlsx")
    with pytest.raises(ValueError):
        read_export(tmp_path / "verification.xlsx", "2026-11")
    with pytest.raises(ValueError):
        batch.record(tmp_path, MONTH, merchant="merchant", expected_rows=4, orders_count=1, exported=NOW)
    meta = batch.record(tmp_path, MONTH, merchant="merchant", expected_rows=3, orders_count=1, exported=NOW)
    batch.seal(tmp_path, meta)
    with pytest.raises(FileExistsError):
        batch.seal(tmp_path, meta)
    job_id = close.ensure_month_close_job(factory, now=NOW)
    assert job_id and rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=job_id, business_month=MONTH)
    with factory() as db:
        report = db.get(JobRun, job_id).metadata_json["laike_export"]
        assert report["paired"] == 1 and report["unmatched"] == 1
        assert {b.store_id: (b.promotion_net_fee_cent, b.management_net_fee_cent)
                for b in db.scalars(select(SettlementStatement))} == {
                    "store-sale": (1680, 0), "store-verify": (0, 1680)}
        from apps.api.dy_api.routes._data import DashboardDataStore
        store = DashboardDataStore(db)
        filters = {"_monthly_statement_ids": list(db.scalars(select(SettlementStatement.statement_id))),
                   "month": MONTH, "fee_direction": "PROMOTION", "scope_store_ids": ["store-sale"]}
        for query in ("dy-owner", "Owner Dual", "middle"):
            items, _ = store._certified_order_fee_source_rows({**filters, "q": query})
            assert [(i["coupon_id"], i["seller_nickname"], i["seller_douyin_id"]) for i in items] == [
                ("middle", "Owner Dual", "dy-owner")]
        assert not store._certified_order_fee_source_rows({**filters, "scope_store_ids": ["other"]})[0]
        assert not list(db.scalars(select(SettlementStatementConfirmation)))
        assert len(list(batch.folder(MONTH).glob("fees-*.xlsx"))) == 1
        from apps.worker.laike_close.__main__ import status
        state, path = status(db, MONTH)
        assert state["report_ready"] and state["current_statements"] == 2
        assert batch.digest(path) == report["report_sha256"]
        report_file = load_workbook(path, read_only=True, data_only=True)
        try:
            assert report_file["来客补查"]["K2"].value == "缺原订单"
            assert report_file["分佣明细"]["L2"].value == "短视频"
            assert report_file["分佣明细"]["P2"].value == report_file["分佣明细"]["R2"].value == 16.8
        finally:
            report_file.close()
        # Group delivery waits for both exact published versions and uses the certified source only.
        from io import BytesIO
        from apps.api.dy_api.models import SettlementStatementVisibility
        from apps.worker.laike_close.finance_delivery import certified, TABS
        statements = list(db.scalars(select(SettlementStatement)))
        for bill in statements:
            assert certified(db, MONTH) is None
            db.add(SettlementStatementVisibility(
                statement_id=bill.statement_id, publication_id="test-publication", first_visible_at=NOW))
            db.flush()
        version, attachment = certified(db, MONTH)
        assert version == statements[0].monthly_close_input_sha256
        finance = load_workbook(BytesIO(attachment))
        assert tuple(finance.sheetnames) == TABS
        assert finance["符合政策订单"].max_row == 2
        assert finance["符合政策订单"]["Z2"].value == finance["符合政策订单"]["AB2"].value == 16.8
        assert finance["汇总"].max_row == 3
        finance.close()
        statements[0].promotion_original_fee_cent += 1
        statements[0].promotion_net_fee_cent += 1
        db.flush()
        with pytest.raises(ValueError, match="per-store"):
            certified(db, MONTH)
        db.rollback()
    assert close.ensure_month_close_job(factory, now=NOW) == job_id
    (tmp_path / "orders.xlsx").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="digest"):
        batch.proof(MONTH)
