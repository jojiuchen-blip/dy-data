"""Read finance's offline promotion evidence without creating payable invoices."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from fastapi import HTTPException


def promotion_history(periods: dict, months: tuple[str, ...]) -> tuple[str, dict]:
    """Join an optional, pinned sheet by original period, row, subject and cents."""
    path = os.getenv("STORE_PROMOTION_HISTORY_FILE")
    version = os.getenv("STORE_PROMOTION_HISTORY_SHA256")
    if not path and not version:
        return "", {}
    try:
        if not path or not version:
            raise ValueError
        raw = Path(path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != version:
            raise ValueError
        sheet = json.loads(raw)
        if sheet["fee_direction"] != "PROMOTION":
            raise ValueError
        month = sheet["statement_month"]
        if month not in months:
            return "", {}
        period = periods[month]
        if sheet["source_sha256"] != period["source_sha256"] or not sheet["invoices"]:
            raise ValueError
        owners = {}
        for store_id, store in period["stores"].items():
            for row in store["summary_rows"]:
                if row in owners:
                    raise ValueError
                owners[row] = store_id
        records = {}
        numbers = set()
        for item in sheet["invoices"]:
            row = item["source_row"]
            store_id = owners[row]
            store = period["stores"][store_id]
            key = month, store_id
            number = item["invoice_number"]
            amount = item["invoice_amount_cent"]
            issued = item["invoice_date"]
            if (
                type(row) is not int or key in records
                or hashlib.sha256(store["subject"].encode()).hexdigest() != item["subject_sha256"]
                or not re.fullmatch(r"[0-9]{20}", number) or number in numbers
                or type(amount) is not int or amount <= 0 or amount != store["promotion_cent"]
                or date.fromisoformat(issued).isoformat() != issued
            ):
                raise ValueError
            numbers.add(number)
            records[key] = {
                "invoice_number": number, "invoice_amount_cent": amount, "invoice_date": issued,
            }
        return version, records
    except (OSError, KeyError, ValueError, TypeError):
        raise HTTPException(503, detail="推广费历史发票与财务原表校验失败，请联系管理员。") from None
