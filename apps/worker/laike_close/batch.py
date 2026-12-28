"""Private, immutable files for an opted-in, closed business month."""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from openpyxl import load_workbook

from .source import SH, cents, read_export, moment, text_id

FIRST = "2026-12"
MONTH = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])")
FILES = ("verification.xlsx", "orders.xlsx")


def enabled(month: str) -> bool:
    start = os.getenv("LAIKE_CLOSE_FROM", "").strip()
    if start and (not MONTH.fullmatch(start) or start < FIRST):
        raise ValueError("invalid Laike start month")
    return bool(start and month >= start)


def folder(month: str) -> Path:
    if not MONTH.fullmatch(month):
        raise ValueError("invalid Laike month")
    root = Path(os.environ["BROWSER_EXPORT_ARTIFACT_DIR"])
    if not root.is_absolute():
        raise ValueError("absolute private export directory required")
    return root / "monthly-close" / month


def digest(path: Path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def bounds(month: str):
    first = datetime.fromisoformat(month + "-01").replace(tzinfo=SH)
    end = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, end


def validate_month(month: str, exported: datetime, row_count: int):
    start, end = bounds(month)
    if exported.tzinfo is None or exported < end or row_count <= 0:
        raise ValueError("incomplete Laike time window")
    if row_count > 100_000 and exported < end + timedelta(hours=10):
        raise ValueError("large Laike file requires a fresh export after 10:00")
    return start, end


@dataclass(frozen=True)
class Sale:
    number: int
    order: str
    channel: str
    codes: tuple[str, ...]
    receipt: int | None
    quantity: int | None = None
    returned: int | None = None
    returned_at: str = ""
    status: str = ""
    ordered: str = ""


def _units(value):
    raw = str(value or "").strip()
    return int(raw) if re.fullmatch(r"[0-9]{1,8}", raw) else None


def order_rows(path: Path, month: str) -> list[Sale]:
    workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        if len(workbook.worksheets) != 1:
            raise ValueError("unexpected Laike sales workbook")
        sheet = workbook.worksheets[0]
        sheet.reset_dimensions()
        data = sheet.iter_rows(values_only=True)
        header = next(data, ())
        if any(header.count(label) != 1 for label in ("订单编号", "下单时间", "成交渠道", "券码", "订单实收")):
            raise ValueError("Laike order columns missing")
        seen = []
        for number, values in enumerate(data, 2):
            if all(v in ("", None) for v in values):
                continue
            row = dict(zip(header, values))
            at = moment(row.get("下单时间"))
            if not at or at.strftime("%Y-%m") != month or not text_id(row.get("订单编号")):
                raise ValueError("incorrect Laike order period or truncated ID")
            codes = tuple(code.strip() for code in re.split("[，,]", text_id(row.get("券码"))) if code.strip())
            returned_at = moment(row.get("售后完成时间")) if row.get("售后状态") == "已退款" else None
            seen.append(Sale(number, row["订单编号"].strip(), str(row.get("成交渠道") or "").strip(),
                             codes, cents(row.get("订单实收")), _units(row.get("购买数量")),
                             _units(row.get("退款券数")) if returned_at else None,
                             returned_at.isoformat() if returned_at else "", str(row.get("订单状态") or ""),
                             at.isoformat()))
        return seen
    finally:
        workbook.close()


def record(directory: Path, month: str, *, exported: datetime, merchant: str,
           expected_rows: int, orders_count: int):
    start, end = validate_month(month, exported, expected_rows)
    validate_month(month, exported, orders_count)
    rows = read_export(directory / FILES[0], month)
    orders = order_rows(directory / FILES[1], month)
    if len(orders) != orders_count or len({sale.order for sale in orders}) != orders_count:
        raise ValueError("Laike order count mismatch")
    if (not merchant or len(rows) != expected_rows or {r.merchant for r in rows if r.merchant} != {merchant}
            or not any(v.at.startswith((end - timedelta(days=1)).date().isoformat()) for v in rows)):
        raise ValueError("Laike file scope, count or last day not established")
    return {
        "month": month, "exported": exported.isoformat(), "rows": expected_rows,
        "orders": orders_count, "merchant": merchant,
        "start": start.isoformat(), "end_exclusive": end.isoformat(),
        "files": {file: digest(directory / file) for file in FILES},
    }


def seal(directory: Path, receipt: dict):
    dest = folder(receipt["month"])
    dest.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Only the winner of the hard-link operation owns this month. Other concurrent
    # attempts cannot replace a prior file or silently change its interpretation.
    for name, sha in receipt["files"].items():
        source = directory / name
        if sha != digest(source):
            raise ValueError("Laike source drift before seal")
        source.chmod(0o600)
        target = dest / f"{sha}.xlsx"
        try:
            os.link(source, target)
        except FileExistsError:
            if digest(target) != sha:
                raise ValueError("invalid previously archived source")
    with NamedTemporaryFile(dir=dest, mode="w", encoding="utf8", delete=False) as stream:
        json.dump(receipt, stream, sort_keys=True)
    manifest = Path(stream.name)
    try:
        os.link(manifest, dest / "complete.json")
    finally:
        manifest.unlink(missing_ok=True)


def proof(month: str):
    if not enabled(month):
        return None
    root = folder(month)
    manifest = root / "complete.json"
    if not manifest.is_file():
        return None
    content = manifest.read_bytes()
    receipt = json.loads(content)
    if (month != receipt["month"] or not receipt["merchant"]
            or receipt["merchant"] != os.environ["LAIKE_CLOSE_MERCHANT_ID"]
            or set(receipt["files"]) != set(FILES)):
        raise ValueError("Laike account or month mismatch")
    for key in ("rows", "orders"):
        validate_month(month, datetime.fromisoformat(receipt["exported"]), receipt[key])
    for checksum in receipt["files"].values():
        if not re.fullmatch("[0-9a-f]{64}", checksum) or digest(root / f"{checksum}.xlsx") != checksum:
            raise ValueError("Laike workbook digest mismatch")
    return receipt, hashlib.sha256(content).hexdigest()
