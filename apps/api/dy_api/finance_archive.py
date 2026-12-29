"""Finance projections of the immutable version already used by store settlement."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from fastapi import HTTPException

from apps.api.dy_api.financial_history import registered_history
from apps.api.dy_api.promotion_history import promotion_history

MONTHS = ("2026-08", "2026-09", "2026-10", "2026-11")


@dataclass(frozen=True)
class ArchiveQuery:
    month: str
    direction: str
    scope: str
    q: str
    store_ids: tuple[str, ...] | None

    def read(self, *, page: int = 1, page_size: int = 50, export_version: str | None = None) -> dict:
        digest, periods = registered_history()
        if not digest:
            if export_version:
                raise HTTPException(409, detail="财务原表版本已变化，请刷新页面。")
            return {"available": False}
        months = (self.month,) if self.scope == "MONTH" else MONTHS[:MONTHS.index(self.month) + 1]
        needle = self.q.strip().casefold()
        allowed = None if self.store_ids is None else frozenset(self.store_ids)
        # Bind downloads to the displayed snapshot, filters and current authorization.
        key = [digest, self.direction, self.scope, months, needle, None if allowed is None else sorted(allowed)]
        proof_version, invoices = promotion_history(periods, months) if self.direction == "PROMOTION" else ("", {})
        if proof_version:
            key.append(proof_version)
        version = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
        if export_version is not None and export_version != version:
            raise HTTPException(409, detail="财务原表、筛选或门店权限已变化，请刷新后导出。")
        field = {"PROMOTION": "promotion_cent", "MANAGEMENT": "management_cent"}[self.direction]
        rows = []
        for month in months:
            stores = periods.get(month, {}).get("stores")
            if not stores:
                raise HTTPException(503, detail=f"{month} 财务原表暂不可用，请稍后重试。")
            for store_id, item in sorted(stores.items(), key=lambda pair: pair[1]["summary_rows"][0]):
                if allowed is not None and store_id not in allowed:
                    continue
                proof = invoices.get((month, store_id), {})
                if needle and not any(needle in part.casefold() for part in (
                    store_id, item["store_name"], item["subject"], proof.get("invoice_number", "")
                )):
                    continue
                rows.append({
                    "store_id": store_id, "store_name": item["store_name"], "subject": item["subject"],
                    "statement_month": month, "source_rows": "、".join(map(str, item["summary_rows"])),
                    "amount_cent": item[field],
                    **proof,
                })
        start = (page - 1) * page_size
        summary = {}
        if proof_version:
            summary = {
                "invoice_count": sum("invoice_number" in row for row in rows),
                "invoice_amount_cent": sum(row.get("invoice_amount_cent", 0) for row in rows),
            }
        return {
            **summary,
            "available": True, "source": "STORE_HISTORY", "version": version, "month": self.month,
            "fee_direction": self.direction, "metric_scope": self.scope, "q": self.q.strip(),
            "total": len(rows), "amount_cent": sum(row["amount_cent"] or 0 for row in rows),
            "list": rows if export_version is not None else rows[start:start + page_size],
            "page": page, "page_size": page_size,
        }
