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
    book.active.append(["订单编号", "下单时间"])
    book.active.append(["absent", "2026-10-31 12:00:00"])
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
    assert close.ensure_month_close_job(factory, now=NOW) == job_id
    (tmp_path / "orders.xlsx").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="digest"):
        batch.proof(MONTH)
