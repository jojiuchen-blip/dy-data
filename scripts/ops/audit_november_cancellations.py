"""Count exact same-month cancellations in the live collection, without writes."""
from collections import Counter
import json
import signal

from sqlalchemy import or_, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import RawDouyinVerifyRecord, SettlementFeeAdjustment, SettlementFeeResult
from apps.worker import settlement
from apps.worker.collectors.normalizers import first, source_datetime, text as source_text


def summarize(session, month):
    start, end = settlement._accounting_month_bounds(month)
    record = RawDouyinVerifyRecord
    candidates = session.scalars(select(record).where(
        record.verify_time >= start, record.verify_time < end,
        record.cancel_time >= record.verify_time, record.cancel_time < end,
    ))
    matches = Counter()
    safe = set()
    for observed in candidates:
        matches["source_cancellations"] += 1
        raw = observed.raw_payload or {}
        if (not observed.source_run_id
                or source_text(first(raw, "verify_id", "id")) != observed.verify_id
                or source_text(first(raw, "coupon_id", "certificate_id", "code")) != observed.coupon_id
                or source_datetime(raw.get("verify_time")) != settlement._as_utc(observed.verify_time)
                or source_datetime(raw.get("cancel_time")) != settlement._as_utc(observed.cancel_time)):
            continue
        matches["exact_source_cancellations"] += 1
        other = select(record.verify_id).where(
            record.coupon_id == observed.coupon_id, record.verify_id != observed.verify_id, record.verify_time < end,
        ).exists()
        fee = select(SettlementFeeResult.fee_result_id).where(SettlementFeeResult.coupon_id == observed.coupon_id).exists()
        correction = select(SettlementFeeAdjustment.adjustment_id).where(
            SettlementFeeAdjustment.coupon_id == observed.coupon_id,
        ).exists()
        if session.scalar(select(or_(other, fee, correction))):
            continue
        matches["exact_unbooked_unique_events"] += 1
        if settlement._cancelled_record_has_verified_basis(session, observed):
            matches["exact_unbooked_unique_with_verified_basis"] += 1
            safe.add(observed.coupon_id)
    matches["distinct_coupons_with_verified_basis"] = len(safe)
    return dict(matches)


if __name__ == "__main__":
    signal.alarm(150)
    factory = get_session_factory()
    with factory() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '20s'"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        print(json.dumps(summarize(session, "2026-11"), sort_keys=True))
