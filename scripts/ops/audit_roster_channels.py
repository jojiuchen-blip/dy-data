"""Compare the candidate channel classifier with November sources and current fees."""

def audit_roster_channels(session, candidate_source):
    from collections import Counter
    from datetime import datetime
    from types import ModuleType
    from zoneinfo import ZoneInfo

    from sqlalchemy import func, select

    from apps.api.dy_api.models import (
        RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord, SettlementFeeResult, SettlementFeeResultCurrent,
    )
    from apps.worker.settlement import VALID_VERIFY_STATUSES

    candidate = ModuleType("dydata_candidate_channels")
    candidate.__package__ = "apps.worker.collectors"
    exec(compile(candidate_source, "candidate_order_channels.py", "exec"), candidate.__dict__)

    def category(raw_payload, original_column, old_original_column):
        raw = candidate.order_sale_channel_source(raw_payload or {})
        if raw is None:
            raw = next((value.strip() for value in (original_column, old_original_column) if value and value.strip()), None)
        return candidate.normalize_sale_channel(raw)

    zone = ZoneInfo("Asia/Shanghai")
    start, end = datetime(2026, 11, 1, tzinfo=zone), datetime(2026, 12, 1, tzinfo=zone)
    order, coupon, verify = RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord
    certified_coupons = select(verify.coupon_id).where(
        verify.verify_time >= start, verify.verify_time < end, verify.cancel_time.is_(None),
        func.lower(func.trim(verify.verify_status)).in_(VALID_VERIFY_STATUSES),
    ).distinct().subquery()
    details = select(
        certified_coupons.c.coupon_id, order.raw_payload, order.sale_channel_raw,
        order.sale_channel, order.sale_channel_normalized, order.id,
    ).select_from(certified_coupons).outerjoin(coupon, coupon.coupon_id == certified_coupons.c.coupon_id).outerjoin(
        order, (order.id == coupon.raw_order_id) & (order.order_id == coupon.order_id),
    )
    by_channel, old_projection_transitions, without_order = Counter(), Counter(), 0
    for _coupon_id, payload, original, old_original, old_projection, order_pk in session.execute(
        details.execution_options(yield_per=500),
    ):
        if order_pk is None:
            without_order += 1
            continue
        source = category(payload, original, old_original)
        by_channel[source] += 1
        old = candidate.normalize_sale_channel(old_projection)
        if old != source:
            old_projection_transitions[old + "->" + source] += 1

    fee, current = SettlementFeeResult, SettlementFeeResultCurrent
    current_scope = select(
        fee.fee_direction, fee.fee_base_cent, fee.fee_amount_cent, order.raw_payload, order.sale_channel_raw,
        order.sale_channel, order.id,
    ).select_from(fee).join(current, current.fee_result_id == fee.fee_result_id).outerjoin(
        order, order.order_id == fee.order_id,
    ).where(fee.original_business_month == "2026-11")
    amounts = {}
    for direction, base, amount, payload, original, old_original, order_pk in session.execute(
        current_scope.execution_options(yield_per=500),
    ):
        channel = category(payload, original, old_original) if order_pk is not None else "order_missing"
        key = str(direction) + ":" + channel
        totals = amounts.setdefault(key, Counter())
        totals.update(count=1, fee_base_cent=base or 0, fee_amount_cent=amount or 0)
    return {
        "source_valid_redemptions_by_original_channel": dict(by_channel),
        "source_valid_redemptions_without_joined_order": without_order,
        "stored_channel_disagreements": dict(old_projection_transitions),
        "current_fee_rows_by_direction_and_original_channel": amounts,
    }
