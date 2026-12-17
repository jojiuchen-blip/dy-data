"""Private monthly deliverable. Verify the serialized workbook, not just the inputs."""
from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .source import CODE, Voucher

MONEY = '#,##0.00;[Red](#,##0.00);0.00'
PERCENT = '0.0#%'


def commission(amount: int, rate: Decimal) -> int:
    if not rate.is_finite() or not 0 <= rate <= 1:
        raise ValueError("rate outside unit interval")
    return int((amount * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class Store:
    key: str
    name: str
    code: str = ""
    sap: str = ""


@dataclass(frozen=True)
class Line:
    voucher: Voucher
    coupon: str
    handle: str
    sku: str
    sale: Store
    verify: Store
    promotion_rate: Decimal
    management_rate: Decimal
    evidence: str = ""
    order_channel: str = ""

    def fees(self):
        if self.voucher.receipt is None or self.voucher.receipt != self.voucher.base:
            raise ValueError("unverified fee basis")
        return (commission(self.voucher.receipt, self.promotion_rate),
                commission(self.voucher.receipt, self.management_rate))


@dataclass(frozen=True)
class Adjustment:
    store: Store
    order: str
    coupon: str
    direction: int
    amount: int
    origin: str
    reference: str


@dataclass
class Table:
    header: tuple
    data: list
    money: tuple = ()
    rates: tuple = ()


def yuan(value):
    return Decimal(value) / 100 if value is not None else None


def totals(lines, adjustments):
    result = defaultdict(lambda: [0, 0])
    unique = set()
    for line in lines:
        if not line.coupon or line.coupon in unique or not line.sale.key or not line.verify.key:
            raise ValueError("ambiguous coupon or missing billing store")
        unique.add(line.coupon)
        promo, management = line.fees()
        result[line.sale.key][0] += promo
        result[line.verify.key][1] += management
    for item in adjustments:
        if item.direction not in (1, 2) or not item.store.key or not item.reference or item.reference in unique:
            raise ValueError("invalid or duplicate adjustment")
        unique.add(item.reference)
        result[item.store.key][item.direction - 1] += item.amount
    return dict(result)


def _sheet(book, name, table):
    sheet = book.create_sheet(name)
    sheet.freeze_panes = "C2"
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.sheet_properties.tabColor = "097973" if name in {"门店汇总", "分佣明细"} else "416180"
    sheet.row_dimensions[1].height = 35
    for i, label in enumerate(table.header, 1):
        width = 22 if i not in (*table.money, *table.rates) else 17
        if any(s in label for s in ("门店名称", "商品名称", "原因", "依据", "说明", "服务门店", "昵称", "结论")):
            width = 39
        if "说明" in label or "备注" in label:
            width = 86
        if label in {"核对对象", "数量或金额", "工作表"}:
            width = 29
        if label in {"序号", "来源行"}:
            width = 10
        sheet.column_dimensions[get_column_letter(i)].width = width
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(table.header))}{len(table.data) + 1}"
    header = Font(name="微软雅黑", bold=True, color="FFFFFF", size=10)
    heading = PatternFill("solid", fgColor="143855")
    stripe = PatternFill("solid", fgColor="EDF5F6")
    highlight = Font(name="微软雅黑", color="006555", bold=True, size=10)
    for number, row in enumerate([table.header, *table.data]):
        if len(row) != len(table.header):
            raise ValueError(f"invalid table shape in {name}")
        cells = []
        if number and any("说明" in label or "备注" in label for label in table.header):
            sheet.row_dimensions[number + 1].height = 37
        for col, value in enumerate(row, 1):
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"  # preserve long IDs and never evaluate a platform-supplied formula
            if not number:
                cell.font, cell.fill = header, heading
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            else:
                if any(word in table.header[col - 1] for word in ("说明", "备注", "核对依据")):
                    cell.alignment = Alignment(vertical="center", wrap_text=True)
                if number % 2 == 0:
                    cell.fill = stripe
                if col in table.money:
                    cell.number_format = MONEY
                    cell.font = highlight
                if col in table.rates:
                    cell.number_format = PERCENT
            cells.append(cell)
        sheet.append(cells)


def _fen(value):
    d = Decimal(str(value)) * 100
    if d != d.to_integral_value():
        raise ValueError("unexpected precision in statement")
    return int(d)


def verify_file(path: Path, expected: dict, lines: list[Line], adjustments: list[Adjustment]):
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        read_back = {}
        by_coupon = defaultdict(lambda: [0, 0])
        for row in book["门店汇总"].iter_rows(min_row=2, values_only=True):
            if row[6] in read_back:
                raise ValueError("duplicate summary store")
            read_back[row[6]] = [_fen(row[4]), _fen(row[5])]
        detail = book["分佣明细"].iter_rows(min_row=2, values_only=True)
        for row, line in zip(detail, lines, strict=True):
            if (row[0], row[2], row[19], row[22], row[23], _fen(row[10])) != (
                line.voucher.order, line.voucher.code, line.coupon, line.sale.key,
                line.verify.key, line.voucher.receipt,
            ) or (_fen(row[15]), _fen(row[17])) != line.fees() or row[11] != (line.order_channel or line.voucher.channel):
                raise ValueError("coupon did not round-trip")
            by_coupon[row[22]][0] += _fen(row[15])
            by_coupon[row[23]][1] += _fen(row[17])
        entries = book["退款及调整"].iter_rows(min_row=2, values_only=True)
        for row, item in zip(entries, adjustments, strict=True):
            if (row[0], row[2], row[3], row[4], _fen(row[5]), row[6]) != (
                item.store.key, item.order, item.coupon, item.direction, item.amount, item.reference,
            ):
                raise ValueError("adjustment did not round-trip")
            by_coupon[item.store.key][item.direction - 1] += item.amount
        if read_back != expected or dict(by_coupon) != expected:
            raise ValueError("workbook/store statement reconciliation failed")
    finally:
        book.close()


def write_report(path: Path, month, lines, adjustments, *, expected, extra=None):
    if totals(lines, adjustments) != expected:
        raise ValueError("expected store statements differ from calculated coupon fees")
    stores = {s.key: s for line in lines for s in (line.sale, line.verify)}
    stores.update((item.store.key, item.store) for item in adjustments)
    num = int(month[-2:])
    summary = Table(("序号", "服务门店", "服务店SAP编码", "邮箱", f"{num}月推广服务费",
                     f"{num}月管理服务费", "门店ID", "服务店编码", "账期"), [], (5, 6))
    for i, key in enumerate(sorted(expected, key=lambda k: (-expected[k][0], k)), 1):
        store = stores[key]
        summary.data.append((i, store.name, store.sap, "", *map(yuan, expected[key]), key, store.code, month))
    detail = Table(("订单编号", "支付时间", CODE, "核销门店ID", "核销门店", "核销时间", "商品名称",
                    "商品类型", "商品ID", "商品售价（单价）", "订单实收", "成交渠道", "带货角色",
                    "订单归属人昵称", "SKU ID(商品ID)对应推广费及管理服务费费率", "对应推广费金额",
                    "可收推广费门店", "对应管理服务费金额", "需要支付管理服务费门店", "系统券标识",
                    "抖音号", "SKU ID", "销售店ID", "核销店ID", "管理服务费率", "来源行", "依据"),
                   [], (10, 11, 16, 18), (15, 25))
    for line in lines:
        v = line.voucher
        promo, mgmt = line.fees()
        detail.data.append((v.order, v.paid, v.code, v.poi, v.store, v.at, v.title, v.kind, v.product,
                            yuan(v.price), yuan(v.receipt), line.order_channel or v.channel, v.role, v.seller,
                            line.promotion_rate,
                            yuan(promo), line.sale.name, yuan(mgmt), line.verify.name, line.coupon, line.handle,
                            line.sku, line.sale.key, line.verify.key, line.management_rate, v.number, line.evidence))
    refunds = Table(("门店ID", "服务门店", "订单编号", "系统券标识", "方向 1推广 2管理", "调整金额",
                     "调整凭证", "原核销月"), [
                         (a.store.key, a.store.name, a.order, a.coupon, a.direction, yuan(a.amount),
                          a.reference, a.origin) for a in adjustments], (6,))
    book = Workbook(write_only=True)
    attachments = dict(extra or {})
    if "核对说明" in attachments:
        _sheet(book, "核对说明", attachments.pop("核对说明"))
    for name, table in {"门店汇总": summary, "分佣明细": detail, "退款及调整": refunds, **attachments}.items():
        _sheet(book, name, table)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".xlsx", delete=False) as stream:
        temp = Path(stream.name)
    try:
        book.save(temp)
        verify_file(temp, expected, lines, adjustments)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
