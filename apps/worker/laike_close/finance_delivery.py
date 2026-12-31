"""Project the certified Laike close into the four worksheets used by finance."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import re
import sys

from openpyxl import Workbook, load_workbook
from apps.worker.laike_close.report import Table, _fen, _sheet
from apps.worker.laike_close.source import CODE, moment, read_export

TABS = ("汇总", "符合政策订单", "核实跨月是否分佣", "商品ID对应费率")
DETAIL = (
    "订单编号", "支付时间", CODE, "核销门店ID", "核销门店", "核销状态", "核销时间", "撤销核销时间",
    "商品名称", "商品类型", "商品ID", "商品售价（单价）", "订单实收", "成交渠道", "带货角色",
    "订单归属人昵称(字段如果获取不到就默认展示商家，如对账以账单为主)", "是否符合政策付款时间",
    "是否符合政策带货角色", "是否付符合政策成交渠道", "是否符合政策中的SKU ID", "是否符合商家子机构经营号且认证成功",
    "是否未撤销核销或核销后退款", "结论---是否涉及推广服务费和软件服务费", "销售带货抖音号昵称对应门店POI",
    "SKU ID(商品ID)对应推广费及管理服务费费率", "可收推广服务费", "可收推广费门店", "需要支付管理服务费",
    "需要支付管理服务费门店", "备注",
)
CROSS = ("订单编号", "券码或券标识", "支付月", "原核销月", "本期账期", "服务门店", "费用类型", "本期调整金额", "核对结论")
RATES = ("商品名称（仅供参考，名称可能有变动调整）", "商品ID", "SKU ID", "推广服务费率", "管理服务费率", "产品线", "是否符合分佣")


def _render(month, version, tables):
    out = BytesIO()
    book = Workbook(write_only=True)
    book.properties.title = f"{month} 月结明细"
    book.properties.identifier = version
    for name, table in zip(TABS, tables, strict=True):
        _sheet(book, name, table)
    book.save(out)
    check = load_workbook(out, read_only=True, data_only=False, keep_links=False)
    try:
        if tuple(check.sheetnames) != TABS or check.properties.identifier != version:
            raise ValueError("workbook identity")
        for sheet, table in zip(check, tables, strict=True):
            sheet.reset_dimensions()
            for row, expected in zip(sheet.rows, [table.header, *table.data], strict=True):
                for cell, value in zip(row, expected, strict=True):
                    if cell.data_type == "f" or cell.value != (None if value == "" else value):
                        raise ValueError("export readback")
    finally:
        check.close()
    return out.getvalue()


def _rates(book, month, applied, scopes):
    # Certified report rows are ordered by SKU, effective date and rule ID.
    last = {}
    for sku, product, name, start, state, p, m, _ in book["商品费率历史"].iter_rows(min_row=2, values_only=True):
        if start[:7] <= month:
            last[sku] = (name, product, sku, p, m, scopes.get(sku, ""), "是" if state == 1 else "否")
    rows = list(last.values())
    for key, name in applied.items():
        sku, product, p, m = key
        if sku not in last or last[sku][1:5] != (product, sku, p, m) or last[sku][-1] != "是":
            rows.append((name, product, sku, p, m, scopes.get(sku, ""), "是（当期实际计费）"))
    return Table(RATES, rows, rates=(4, 5))


def finance_book(month, version, source, expected, vouchers, pois, scopes):
    """Match by immutable store and coupon IDs before projecting the finance columns."""
    num = int(month[-2:])
    summary = Table(("序号", "服务门店", "服务店SAP编码", "邮箱", f"{num}月推广服务费",
                     f"{num}月管理服务费"), [], money=(5, 6))
    details = Table(DETAIL, [], money=(12, 13, 26, 28), rates=(25,))
    cross = Table(CROSS, [], money=(8,))
    totals, applied, seen, sources = {}, {}, set(), set()
    counted = defaultdict(lambda: [0, 0])
    book = load_workbook(source, read_only=True, data_only=True, keep_links=False)
    try:
        for row in book["门店汇总"].iter_rows(min_row=2, values_only=True):
            store = row[6]
            if not store or store in totals or row[8] != month:
                raise ValueError("summary scope")
            totals[store] = [_fen(row[4]), _fen(row[5])]
            summary.data.append(row[:6])
        for row in book["分佣明细"].iter_rows(min_row=2, values_only=True):
            coupon = row[19]
            v = vouchers.get(row[25])
            if (not coupon or coupon in seen or not v or v.number in sources
                    or v.key != (row[0], row[2], row[5], row[3]) or v.at[:7] != month
                    or v.check() or v.receipt != _fen(row[10]) or v.product != row[8]):
                raise ValueError("voucher evidence")
            seen.add(coupon)
            sources.add(v.number)
            counted[row[22]][0] += _fen(row[15])
            counted[row[23]][1] += _fen(row[17])
            applied[row[21], row[8], row[14], row[24]] = row[6]
            paid = moment(v.paid).strftime("%Y-%m")
            if paid != month:
                cross.data.append((v.order, v.code, paid, month, month, row[16], "跨月核销", None,
                                   "按核销月计入符合政策订单，此处不重复计费"))
            # Only entries certified in both directions reach this projection.
            details.data.append((*row[:5], v.status, row[5], v.cancel, *row[6:14],
                                 "是", "是", "是", "是", "是", "是" if v.status == "已核销" else "否",
                                 "是", pois.get(coupon, ""), *row[14:19], f"{num}月推广服务费，需开票来结算"))
        for store, name, order, coupon, direction, amount, ref, origin in book["退款及调整"].iter_rows(
                min_row=2, values_only=True):
            if not ref or ref in seen or direction not in (1, 2):
                raise ValueError("adjustment evidence")
            seen.add(ref)
            counted[store][direction - 1] += _fen(amount)
            cross.data.append((order, coupon, "", origin, month, name, "推广服务费" if direction == 1 else "管理服务费",
                               amount, "已计入本期汇总，按正式账单调整"))
        # A carried balance without current entries is absent from the fee workbook.
        active = {k: list(v) for k, v in expected.items() if k in counted or any(v)}
        if not totals or totals != active or totals != dict(counted):
            raise ValueError("per-store fees differ from published statements")
        rates = _rates(book, month, applied, scopes)
    finally:
        book.close()
    return _render(month, version, [summary, details, cross, rates])


def certified(session, month):
    from sqlalchemy import select
    from apps.api.dy_api.models import (
        SettlementMonthClose, SettlementStatement as Bill, SettlementStatementEntry as Entry,
        SettlementFeeResult as Fee,
    )
    from apps.worker.laike_close.__main__ import status
    from apps.worker.laike_close.batch import FILES, folder, proof

    close = session.get(SettlementMonthClose, month)
    if not close or not close.is_complete:
        return None
    ready, path = status(session, month)
    if (not all(ready[k] for k in ("configured", "monthly_mode", "ledger_mode", "month_complete",
                                   "report_ready", "roster_frozen", "current_statements"))
            or ready["current_statements"] != ready["visible_statements"]):
        return None
    version = close.source_input_sha256
    bills = session.scalars(select(Bill).where(Bill.statement_month == month, Bill.is_current.is_(True))).all()
    if (not re.fullmatch("[0-9a-f]{64}", version) or len(bills) != ready["current_statements"]
            or any(b.monthly_close_input_sha256 != version or b.statement_status not in (2, 3, 4) for b in bills)):
        raise ValueError("unpublished statement version")
    expected = {b.store_id: [b.promotion_net_fee_cent, b.management_net_fee_cent] for b in bills}
    if len(expected) != len(bills):
        raise ValueError("duplicate billing store")
    entries = select(Entry.coupon_id, Fee.sku_id, Fee.product_scope, Fee.sale_account_match_json).join(
        Fee, Fee.fee_result_id == Entry.original_fee_result_id,
    ).where(Entry.statement_id.in_([b.statement_id for b in bills]), Entry.source_type != 2, Entry.fee_direction == 1)
    pois, scopes = {}, {}
    for coupon, sku, scope, context in session.execute(entries):
        ids = (context or {}).get("poi_ids") or []
        if len(ids) == 1:
            pois[coupon] = str(ids[0])
        if scope:
            scopes[sku] = scope
    report = path.read_bytes()
    if sha256(report).hexdigest() != ready["report_sha256"]:
        raise ValueError("report changed")
    receipt = proof(month)[0]
    export = folder(month) / (receipt["files"][FILES[0]] + ".xlsx")
    vouchers = {v.number: v for v in read_export(export, month)}
    return version, finance_book(month, version, BytesIO(report), expected, vouchers, pois, scopes)


def main(month):
    from sqlalchemy import text
    from apps.api.dy_api.db import get_session_factory

    if not re.fullmatch(r"\d{4}-(0[1-9]|1[012])", month):
        raise ValueError("billing month")
    with get_session_factory()() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        result = certified(session, month)
    if not result:
        print("DY152 WAIT")
        return
    version, data = result
    sys.stdout.buffer.write(f"DY152 {version} {sha256(data).hexdigest()}\n".encode() + data)


if __name__ == "__main__":
    main(sys.argv[1])
