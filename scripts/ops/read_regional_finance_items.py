"""Prepare the unresolved November regional attribution rows for finance review."""
from datetime import datetime, timezone
import json
import signal

from sqlalchemy import select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import DataQualityIssue, RawDouyinOrderCoupon, SettlementMonthClose
from apps.worker import account_qualification, settlement
from apps.worker.monthly_close_scope import _exact_issue_stores, _is_confirmed_exclusion
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month


MONTH = "2026-11"
UNMAPPED = "qualification_name_store_unmapped"


def read_finance_items(session):
    close = session.get(SettlementMonthClose, MONTH)
    version = account_qualification.frozen_version(session, MONTH)
    if close is None or close.qualification_version_id != version.version_id:
        raise ValueError("November does not have its expected frozen settlement receipt")
    if standalone_close_month(session, version.version_id) == MONTH:
        session.info[APPROVAL_KEY] = MONTH

    issues = session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == close.source_job_id,
        DataQualityIssue.severity == "error",
        DataQualityIssue.issue_type == "dual_fee_monthend_account_qualification",
    ).order_by(DataQualityIssue.coupon_id))
    results = {}
    for issue in issues:
        details = issue.raw_context_json or {}
        direction = details.get("fee_direction")
        if details.get("reason_code") != UNMAPPED or direction not in (1, 2) or _is_confirmed_exclusion(issue):
            continue
        key = (issue.coupon_id, direction)
        if not issue.coupon_id or key in results:
            continue
        if _exact_issue_stores(session, issue.coupon_id, direction, month=MONTH, verify_id=details.get("verify_id")):
            continue

        coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == issue.coupon_id))
        order = settlement._raw_order_for_coupon(session, coupon) if coupon is not None else None
        verify, unresolved_verify = settlement._monthly_verify_for_close(session, issue.coupon_id, MONTH)
        if (order is None or verify is None or unresolved_verify is not None or not verify.verify_time
                or (details.get("verify_id") and details["verify_id"] != verify.verify_id)):
            raise ValueError("The finance item does not have a verified matching November order")

        rows, _, _, _ = account_qualification._qualified_sale_source(session, version=version, order=order)
        handles = {row["douyin_id"] for row in rows if row.get("douyin_id")}
        if len(handles) != 1:
            raise ValueError("The finance item does not have a unique frozen seller handle")
        results[key] = {
            "seller_handle": handles.pop(),
            "coupon_id": str(coupon.coupon_id),
            "order_id": str(order.order_id),
            "sku_id": str(order.sku_id or ""),
            "verify_id": str(verify.verify_id),
            "verify_poi_id": str(verify.poi_id or ""),
            "verified_at": settlement._as_utc(verify.verify_time).astimezone(settlement.SHANGHAI).isoformat(),
            "direction": direction,
        }
    return {
        "month": MONTH,
        "source_job": close.source_job_id,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "finance_items": list(results.values()),
    }


if __name__ == "__main__":
    signal.alarm(90)
    with get_session_factory()() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '15s'"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        print(json.dumps(read_finance_items(session), sort_keys=True))
