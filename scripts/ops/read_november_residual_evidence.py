"""Read exact source identifiers only as hashes for a local Laike workbook comparison."""
from hashlib import sha256
import json
import signal

from sqlalchemy import func, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DataQualityIssue, RawDouyinOrderCoupon, RawDouyinVerifyRecord, SettlementFeeAdjustment, SettlementFeeResult,
    SettlementMonthClose, SettlementStatementEntry,
)
from apps.worker import settlement
from apps.worker.account_qualification import _frozen_roster_index, frozen_version
from apps.worker.collectors.normalizers import first, source_datetime, text as source_text
from apps.worker.monthly_close_scope import _exact_issue_stores, _is_confirmed_exclusion


MONTH = "2026-11"
KNOWN_CHANNEL_LABELS = {"live", "short_video", "other", "unknown", "线下扫码", "offline_scan", "线下"}


def fingerprint(*parts):
    return sha256("\x1f".join(str(part or "") for part in parts).encode()).hexdigest()


def laike_time(value):
    return settlement._as_utc(value).astimezone(settlement.SHANGHAI).strftime("%Y-%m-%d %H:%M:%S") if value else ""


def workbooks_record(order, verify):
    raw = verify.raw_payload or {}
    timestamp = settlement._as_utc(verify.verify_time) if verify.verify_time is not None else None
    cancelled = settlement._as_utc(verify.cancel_time) if verify.cancel_time is not None else None
    return {
        "row_key": fingerprint(order.order_id, verify.poi_id, laike_time(verify.verify_time), laike_time(verify.cancel_time)),
        "same_business_month": timestamp is not None and settlement._business_month(timestamp) == MONTH,
        "has_cancellation": cancelled is not None,
        "cancelled_in_order": (timestamp is not None and cancelled is not None and timestamp <= cancelled
                               and settlement._business_month(timestamp) == settlement._business_month(cancelled)),
        "normalized_status": settlement._normalized(verify.verify_status),
        "raw_source_matches": bool(verify.source_run_id
            and source_text(first(raw, "verify_id", "id")) == verify.verify_id
            and source_text(first(raw, "coupon_id", "certificate_id", "code")) == verify.coupon_id
            and source_datetime(raw.get("verify_time")) == timestamp and source_datetime(raw.get("cancel_time")) == cancelled),
    }


def read(session):
    close = session.get(SettlementMonthClose, MONTH)
    version = frozen_version(session, MONTH)
    frozen_handles = _frozen_roster_index(session, version)[3]
    issues = session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == close.source_job_id,
        DataQualityIssue.severity == "error",
        DataQualityIssue.issue_type.in_(("dual_fee_monthend_account_qualification", "dual_fee_cancelled_verify_event_unproven")),
    ))
    output = {"source_job": close.source_job_id, "unscoped": close.unscoped_issue_count, "seller": [], "cancellation": []}
    visited = set()
    for issue in issues:
        if _is_confirmed_exclusion(issue):
            continue
        detail = issue.raw_context_json or {}
        direction = detail.get("fee_direction")
        key = (issue.coupon_id, direction, issue.issue_type)
        if key in visited or issue.coupon_id is None or direction not in (1, 2):
            continue
        visited.add(key)
        if _exact_issue_stores(session, issue.coupon_id, direction, month=MONTH, verify_id=detail.get("verify_id")):
            continue
        coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == issue.coupon_id))
        order = settlement._raw_order_for_coupon(session, coupon) if coupon is not None else None
        if order is None:
            continue
        if issue.issue_type == "dual_fee_monthend_account_qualification":
            raw = order.raw_payload or {}
            raw_channel = source_text(first(raw, "sale_channel", "sale_info.channel", "order_sale_info.sale_channel"))
            source_sales_info = raw.get("order_sale_info") or raw.get("sale_info") or {}
            source_code = source_sales_info.get("order_source") if isinstance(source_sales_info, dict) else None
            output["seller"].append({
                "order_key":fingerprint(order.order_id), "source_role":order.sale_role,
                "owner_uid":fingerprint(order.owner_account_id) if order.owner_account_id else None,
                "source_douyin_number_present":bool(order.owner_douyin_uid),
                "source_douyin_number_in_frozen_version":bool(order.owner_douyin_uid in frozen_handles),
                "source_room_present":source_text(raw.get("room_id")) not in (None, "0"),
                "source_anchor_present":source_text(raw.get("anchor_id")) not in (None, "0"),
                "source_content_present":source_text(first(raw, "sale_info.aweme_id", "order_sale_info.aweme_id")) not in (None, "0"),
                "source_channel": order.sale_channel_normalized,
                "raw_sale_channel": raw_channel if raw_channel in KNOWN_CHANNEL_LABELS else None,
                "raw_sale_channel_present": bool(raw_channel),
                "raw_sale_channel_equals_stored": raw_channel == order.sale_channel,
                "order_source_code": source_code if isinstance(source_code, int) else None,
                "reason":detail.get("reason_code"),
            })
        else:
            all_events = session.scalars(select(RawDouyinVerifyRecord).where(
                RawDouyinVerifyRecord.coupon_id == issue.coupon_id,
            ).order_by(RawDouyinVerifyRecord.verify_time, RawDouyinVerifyRecord.verify_id)).all()
            output["cancellation"].append({
                "direction": direction,
                "events": [workbooks_record(order, event) | {"reported": event.verify_id == detail["verify_id"]}
                           for event in all_events],
                "financial_rows": {
                    model.__tablename__: session.scalar(select(func.count()).select_from(model).where(model.coupon_id == issue.coupon_id))
                    for model in (SettlementFeeResult, SettlementFeeAdjustment, SettlementStatementEntry)
                },
            })
    return output


if __name__ == "__main__":
    signal.alarm(80)
    with get_session_factory()() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '18s'"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        print(json.dumps(read(session), sort_keys=True))
