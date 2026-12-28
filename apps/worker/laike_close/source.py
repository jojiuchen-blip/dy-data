"""Read the unfiltered Laike verification workbook, without consulting API candidates."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

SH = ZoneInfo("Asia/Shanghai")
CUTOFF = datetime(2026, 8, 1, tzinfo=SH)
CODE = "券码（已撤销核销加密）"
OWNER = "订单归属人昵称"
REQUIRED = ("订单编号", CODE, "支付时间", "核销门店ID", "核销门店", "核销状态", "核销时间",
            "撤销核销时间", "商品名称", "商品ID", "商品类型", "购买数量", "商品售价（单价）",
            "用户实付", "订单实收", "订单实收币种", "各类服务费率基数", "成交渠道", "带货角色",
            "商品归属商户ID", OWNER)
CHANNELS = {"直播": "live", "短视频": "short_video"}
Key = tuple[str, str, str, str]


def cents(value) -> int | None:
    try:
        amount = Decimal(str(value).strip().replace(",", "")) * 100
        if amount.is_finite() and 0 <= amount < 10**14 and amount == amount.to_integral_value():
            return int(amount)
    except InvalidOperation:
        pass
    return None


def moment(value) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).strip().replace("/", "-"))
    except ValueError:
        return None
    return stamp.replace(tzinfo=SH) if stamp.tzinfo is None else stamp.astimezone(SH)


def text_id(value) -> str:
    # Numeric Excel cells may already have lost the least significant digits.
    if not isinstance(value, str) or value.strip() in {"", "-", "--"}:
        return ""
    return value.strip()


@dataclass(frozen=True)
class Voucher:
    number: int
    order: str
    code: str
    poi: str
    at: str
    paid: str
    status: str
    cancel: str
    channel: str
    role: str
    seller: str
    product: str
    title: str
    kind: str
    store: str
    price: int | None
    receipt: int | None
    base: int | None
    user_paid: int | None
    quantity: str
    currency: str
    merchant: str

    @property
    def key(self) -> Key:
        return self.order, self.code, self.at, self.poi

    def check(self, api_channel: str | None = None) -> str:
        if self.status == "已撤销核销":
            return "撤核"
        if self.status not in {"已核销", "核销后退款"} or self.cancel not in {"", "-"}:
            return "待核·核销状态"
        if not all(self.key) or not self.product or not self.merchant:
            return "待核·缺少文本标识"
        paid = moment(self.paid)
        if not paid or paid > moment(self.at):
            return "待核·支付时间"
        if paid < CUTOFF:
            return "起算日前支付"
        if self.role != "商家":
            return "职人或达人" if self.role in {"职人", "达人"} else "待核·带货角色"
        if api_channel == "live" and self.channel == "货架":
            return "待核·接口直播来客货架"
        if self.channel not in CHANNELS:
            return "非直播短视频" if self.channel not in {"", "-"} else "待核·渠道缺失"
        if self.currency not in {"人民币", "CNY"} or self.receipt is None or self.receipt != self.base:
            return "待核·实收与服务费基数"
        return ""


def read_export(path: Path, month: str) -> list[Voucher]:
    workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        if len(workbook.worksheets) != 1:
            raise ValueError("unexpected Laike workbook layout")
        sheet = workbook.worksheets[0]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(values_only=True)
        keys = [str(v).strip() for v in next(rows, ())]
        keys = [OWNER if v.startswith(OWNER) else v for v in keys]
        if any(keys.count(key) != 1 for key in REQUIRED):
            raise ValueError("missing or ambiguous Laike verification columns")
        result = []
        for number, values in enumerate(rows, 2):
            if not any(v is not None and v != "" for v in values):
                continue
            row = defaultdict(str, zip(keys, values))
            stamp = moment(row["核销时间"])
            if stamp and stamp.strftime("%Y-%m") != month:
                raise ValueError("out-of-period Laike export")
            def field(key):
                return str(row[key] or "").strip()

            result.append(Voucher(
                number, text_id(row["订单编号"]), text_id(row[CODE]), text_id(row["核销门店ID"]),
                stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else "", field("支付时间"),
                field("核销状态"), field("撤销核销时间"), field("成交渠道"), field("带货角色"),
                field(OWNER), text_id(row["商品ID"]), field("商品名称"), field("商品类型"),
                field("核销门店"), cents(row["商品售价（单价）"]), cents(row["订单实收"]),
                cents(row["各类服务费率基数"]), cents(row["用户实付"]), field("购买数量"),
                field("订单实收币种"), text_id(row["商品归属商户ID"]),
            ))
        if not result:
            raise ValueError("empty Laike verification workbook")
        return result
    finally:
        workbook.close()


def index_export(rows: list[Voucher]) -> tuple[dict[Key, Voucher], dict[int, str]]:
    """A new verification after a cancellation is a new event. Never pick an arbitrary duplicate."""
    candidates = defaultdict(list)
    reasons = {}
    index = {}
    for row in rows:
        if row.status == "已撤销核销" or not all(row.key):
            reasons[row.number] = row.check()
        else:
            candidates[row.order, row.code].append(row)
    for group in candidates.values():
        first = group[0]
        if any(row != replace(first, number=row.number) for row in group[1:]):
            reasons.update((row.number, "待核·同券多条有效记录") for row in group)
            continue
        index[first.key] = first
        reasons.update((row.number, "重复导出") for row in group[1:])
    return index, reasons
