"""Read a pinned, immutable finance register without creating accounts payable.

The offline publisher validates the original table against both voucher legs.
Only masked references are served. A registration never authorizes invoice actions.
"""
from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

from fastapi import HTTPException


def _total(rows: list, index: int) -> int | None:
    values = [row[index] for row in rows if row[index] is not None]
    if any(type(x) is not int for x in values):
        raise ValueError("Expected integer cents")
    return sum(values) if values else None


def publish(source: dict, assignments: dict, names: dict) -> bytes:
    """Freeze a checked (month, original subject) -> store mapping offline."""
    periods = {}
    for month, group in source.items():
        stores = {}
        periods[month] = {"stores": stores, "source_sha256": group["sha"]}
        source_rows: set[int] = set()
        entries: dict[int, list] = {}
        for subject, original in group["rows"].items():
            store_id = assignments[month, subject]
            if not store_id or store_id in stores or not names.get(store_id):
                raise ValueError("Missing or ambiguous store assignment")
            rows, lines = original["source"], original["lines"]
            for row in rows:
                if row[0] in source_rows:
                    raise ValueError("Duplicate financial row")
                source_rows.add(row[0])
            if not rows:
                raise ValueError("Missing summary")
            promotion = _total(rows, 1)
            management = _total(rows, 2)
            if (promotion or 0, management or 0) != (_total(lines, 7) or 0, _total(lines, 8) or 0):
                raise ValueError("Voucher total differs from original summary")
            details = []
            for number, order, code, at, product, channel, state, sale, cost in lines:
                if len(order) > 6 or len(code) > 6 or not at.startswith(month + "-"):
                    raise ValueError("Unmasked reference or wrong period")
                identity = (order, code, at, product, channel, state)
                entry = entries.setdefault(number, [identity, 0, 0])
                if identity != entry[0] or sale is None and cost is None:
                    raise ValueError("Invalid voucher identity")
                entry[1] += int(sale is not None)
                entry[2] += int(cost is not None)
                details.append({
                    "source_row": number, "order_tail": order, "voucher_tail": code,
                    "verified_at": at, "product": product, "channel": channel, "status": state,
                    "promotion_cent": sale, "management_cent": cost,
                })
            stores[store_id] = {
                "store_name": names[store_id], "subject": subject,
                "summary_rows": [row[0] for row in rows],
                "promotion_cent": promotion, "management_cent": management,
                "lines": details,
            }
        if not stores or len(entries) != group["coupons"] or any(v[1:] != [1, 1] for v in entries.values()):
            raise ValueError("Expected a unique promotion and management leg per voucher")
    if not periods:
        raise ValueError("Empty financial registration")
    return json.dumps(periods, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


@lru_cache(maxsize=1)
def _load(path: str, version: str) -> dict:
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != version:
        raise ValueError("Unverified register")
    return json.loads(raw)


def registered_history() -> tuple[str, dict]:
    path = os.getenv("STORE_FEE_HISTORY_FILE")
    version = os.getenv("STORE_FEE_HISTORY_SHA256")
    if not path and not version:
        return "", {}
    try:
        if path and version:
            return version, _load(path, version)
    except (OSError, ValueError):
        pass
    raise HTTPException(503, detail="财务原表暂不可用，请稍后重试。")


def history_choices(scope: tuple[str, ...] | None, stores: list[dict]) -> dict:
    """Expose only authorized options, including archived stores absent from live facts."""
    version, periods = registered_history()
    if not version:
        return {}
    known = {s["store_id"] for s in stores}
    allowed = None if scope is None else set(scope)
    additions = {}
    choices = []
    for month, group in sorted(periods.items(), reverse=True):
        first = None
        for sid, record in group["stores"].items():
            if allowed is not None and sid not in allowed:
                continue
            if sid not in known:
                additions[sid] = {"store_id": sid, "store_name": record["store_name"]}
            if not first and record["lines"]:
                first = sid
        choices.append({"month": month, "default_store_id": first})
    return {"store_history": {"version": version, "periods": choices,
                              "additional_stores": list(additions.values())}}


def read_history(store_id: str, month: str, requested_version: str) -> dict:
    version, periods = registered_history()
    if not version or requested_version != version or month not in periods:
        raise HTTPException(409, detail="财务原表版本已变化，请刷新页面。")
    return {"month": month, "store_id": store_id, "history_version": version,
            "registration": periods[month]["stores"].get(store_id)}
