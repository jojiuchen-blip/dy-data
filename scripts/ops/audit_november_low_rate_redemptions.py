"""Trace November verification events for the historical 5% SKU rules without writes."""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import signal

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import aliased

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DataQualityIssue, DimSkuProductRule, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement,
    SettlementStatementEntry, SkuFeeRule,
)
from apps.worker import settlement
from apps.worker.collectors.orders import normalize_sale_channel, order_sale_channel_source
from apps.worker.missing_fee_repair import NewFeeQuote, NewFeeQuoteError
from apps.worker.month_close import published_days_revisions
from apps.worker.monthly_close_scope import _is_confirmed_exclusion
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month


MONTH = "2026-11"
BASELINE_DATE = date(2026, 8, 1)
HISTORICAL_RATE = Decimal("0.05")


def rate_info(rule):
    if rule is None:
        return None
    return {
        "promotion": str(rule.promotion_service_fee_rate),
        "management": str(rule.management_service_fee_rate),
        "effective_date": rule.effective_date.isoformat(),
    }


def sku_cohort(session):
    baseline = session.scalars(select(SkuFeeRule).where(
        SkuFeeRule.effective_date == BASELINE_DATE,
        SkuFeeRule.promotion_service_fee_rate == HISTORICAL_RATE,
        SkuFeeRule.management_service_fee_rate == HISTORICAL_RATE,
    ).order_by(SkuFeeRule.sku_id)).all()
    output = {}
    for row in baseline:
        sku_id = row.sku_id
        product = session.scalar(select(DimSkuProductRule).where(DimSkuProductRule.sku_id == sku_id))
        output[sku_id] = {
            "sku_id": sku_id,
            "source_key": sha256(f"rate-audit-20261207:{sku_id}".encode()).hexdigest(),
            "name": (product.sku_name or product.product_name) if product is not None else row.sku_name_snapshot,
            "catalog_status": product.product_status_normalized if product is not None else None,
            "first_of_month_rate": rate_info(settlement._match_fee_rule(session, sku_id, date(2026, 11, 1))),
            "last_of_month_rate": rate_info(settlement._match_fee_rule(session, sku_id, date(2026, 11, 30))),
            "raw_events": 0,
            "raw_coupons": 0,
            "outcomes": Counter(),
            "effective_channels": Counter(),
        }
    return output


def source_events(session, sku_ids, start, end):
    verify, coupon, order = RawDouyinVerifyRecord, RawDouyinOrderCoupon, RawDouyinOrder
    from_verify = aliased(RawDouyinOrder, name="order_referenced_in_verification")
    raw_order_id = verify.raw_payload["order_id"].as_string()
    sku_sources = {
        "verify_sku": verify.sku_id,
        "verify_payload_sku": verify.raw_payload["sku_id"].as_string(),
        "verify_item_sku": verify.raw_payload[("sku", "sku_id")].as_string(),
        "linked_order_sku": order.sku_id,
        "linked_order_payload_sku": order.raw_payload[("sku_info", "sku_id")].as_string(),
        "linked_coupon_sku": coupon.raw_payload["sku_id"].as_string(),
        "linked_coupon_item_sku": coupon.raw_payload[("sku", "sku_id")].as_string(),
        "verify_order_reference_sku": from_verify.sku_id,
    }
    source = select(verify.verify_id).select_from(verify).outerjoin(
        coupon, coupon.coupon_id == verify.coupon_id,
    ).outerjoin(order, and_(order.id == coupon.raw_order_id, order.order_id == coupon.order_id),
    ).outerjoin(from_verify, from_verify.order_id == raw_order_id).where(
        verify.verify_time >= start, verify.verify_time < end,
    )
    local_day = func.date(func.timezone("Asia/Shanghai", verify.verify_time))
    source_metrics = session.execute(source.with_only_columns(
        func.count().label("events"), func.count(func.distinct(verify.coupon_id)).label("coupons"),
        func.count(func.distinct(local_day)).label("verification_days"), func.min(local_day).label("first_day"),
        func.max(local_day).label("last_day"),
        func.count().filter(verify.coupon_id.is_(None)).label("missing_coupon_id"),
        func.count().filter(order.id.is_(None)).label("missing_linked_order"),
        func.count().filter(and_(*(func.nullif(field, "").is_(None) for field in sku_sources.values())),
                            ).label("missing_sku_on_available_sources"),
    )).mappings().one()

    statement = source.with_only_columns(
        verify.verify_id, verify.coupon_id, verify.verify_status, verify.cancel_time,
        *(field.label(label) for label, field in sku_sources.items()),
    ).where(or_(*(field.in_(sku_ids) for field in sku_sources.values())))
    event_rows = {item["verify_id"]: dict(item) for item in session.execute(statement).mappings()}
    # A multi-item order can put the exact SKU only on the item bound to the coupon.
    # Inspect the collector's item collections without assigning other items to this coupon.
    item_paths = ("order_items", "items", "sub_order_list")
    item_arrays = tuple(order.raw_payload[key].label(key) for key in item_paths)
    item_rows = source.with_only_columns(
        verify.verify_id, verify.coupon_id, verify.verify_status, verify.cancel_time,
        coupon.order_item_id, *item_arrays,
    ).where(coupon.order_item_id.is_not(None), or_(*(item.is_not(None) for item in item_arrays)))
    for row in session.execute(item_rows).mappings():
        matches = set()
        for key in item_paths:
            items = row[key]
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict) or str(item.get("order_item_id") or item.get("item_id")) != row["order_item_id"]:
                    continue
                nested_sku = item.get("sku") or item.get("sku_info") or {}
                value = item.get("sku_id") or (nested_sku.get("sku_id") if isinstance(nested_sku, dict) else None)
                if value is not None and str(value) in sku_ids:
                    matches.add(str(value))
        if matches:
            record = event_rows.setdefault(row["verify_id"], {key: row[key] for key in (
                "verify_id", "coupon_id", "verify_status", "cancel_time",
            )})
            record["order_item_matches"] = sorted(matches)

    known_sku_keys = tuple(sku_sources)
    events = []
    for row in event_rows.values():
        paths = {key: row[key] for key in known_sku_keys if row.get(key) in sku_ids}
        matched = set(paths.values()) | set(row.get("order_item_matches", ()))
        events.append((row, matched, sorted(paths) + (["coupon_linked_order_item"] if row.get("order_item_matches") else [])))
    return dict(source_metrics), events


def month_end_verification(session, coupon_id, start, end):
    verify, unproven = settlement._monthly_verify_for_close(session, coupon_id, MONTH)
    if verify is None:
        if unproven is not None and unproven.cancel_time is not None and start <= unproven.cancel_time < end:
            return None, "withdrawn_in_november"
        return None, "unproven_cancellation" if unproven is not None else "no_qualifying_event"
    if not start <= verify.verify_time < end:
        return None, "effective_verification_outside_november"
    if verify.cancel_time is not None and verify.cancel_time < end:
        return None, "withdrawn_in_november"
    if verify.cancel_time is None and settlement._normalized(verify.verify_status) in settlement.CANCELLED_VERIFY_STATUSES:
        return None, "unproven_cancellation"
    return verify, "effective"


def quote_direction(session, order, coupon, direction):
    try:
        quote = settlement._materialize_dual_fee_direction(
            session, order=order, coupon=coupon, direction=direction, calculation_run_id="read-only-sku-audit",
            current=None, quote_only=True, accounting_month=MONTH,
        )
    except NewFeeQuoteError as exc:
        return {"quote_stop": str(exc)}
    assert isinstance(quote, NewFeeQuote)
    return {
        "quote_base_cent": quote.fee_base_cent, "quote_fee_cent": quote.fee_amount_cent, "quote_rate": str(quote.fee_rate),
    }


def directions_for_coupon(session, order, coupon, close):
    result, current = SettlementFeeResult, SettlementFeeResultCurrent
    fee_rows = {item.fee_direction: item for item in session.scalars(select(result).join(
        current, current.fee_result_id == result.fee_result_id,
    ).where(result.coupon_id == coupon.coupon_id, result.original_business_month == MONTH))}
    statement, entry = SettlementStatement, SettlementStatementEntry
    bill_rows = list(session.execute(select(entry.fee_direction, entry.fee_rate_snapshot, entry.fee_amount_cent).join(
        statement, statement.statement_id == entry.statement_id,
    ).where(statement.statement_month == MONTH, statement.is_current.is_(True),
            entry.coupon_id == coupon.coupon_id, entry.source_type == 1)))
    issue_rows = list(session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.coupon_id == coupon.coupon_id, DataQualityIssue.source_run_id == close.source_job_id,
    ))) if close is not None else []
    output = {}
    for direction in (settlement.PROMOTION_FEE, settlement.MANAGEMENT_FEE):
        fee = fee_rows.get(direction)
        issues = [i for i in issue_rows if (i.raw_context_json or {}).get("fee_direction") in (None, direction)]
        row = {
            "issues": sorted({i.issue_type for i in issues}),
            "issue_reasons": sorted({str(i.raw_context_json.get("reason_code")) for i in issues
                                     if i.raw_context_json and i.raw_context_json.get("reason_code")}),
            "confirmed_exclusions": sorted({i.issue_type for i in issues if _is_confirmed_exclusion(i)}),
            "current_bill_entries": [[str(rate), amount] for d, rate, amount in bill_rows if d == direction],
        }
        if fee is not None:
            row["current_fee"] = {"status": fee.result_status, "fee_cent": fee.fee_amount_cent,
                                  "base_cent": fee.fee_base_cent, "rate": str(fee.fee_rate), "sku": fee.sku_id}
        elif not row["current_bill_entries"] and close is not None:
            row.update(quote_direction(session, order, coupon, direction))
        output[direction] = row
    return output


def decision(channel, payments, candidate):
    promotion = candidate["directions"][settlement.PROMOTION_FEE]
    if promotion.get("current_fee") or promotion["current_bill_entries"]:
        return "already_calculated"
    if promotion.get("quote_fee_cent", 0) > 0:
        return "eligible_fee_missing"
    if "quote_fee_cent" in promotion:
        return "eligible_zero_fee"
    if channel == "other":
        return "excluded_channel"
    if payments is not None and payments < BASELINE_DATE:
        return "excluded_before_start"
    if promotion["confirmed_exclusions"]:
        return "confirmed_rule_exclusion"
    if (candidate["matched_rate"] is None
            and promotion.get("quote_stop") == settlement.MISSING_SKU_FEE_RULE_ISSUE):
        return "excluded_no_effective_fee_rate"
    return "unresolved_qualification_or_evidence"


def audit(session):
    start, end = settlement._accounting_month_bounds(MONTH)
    cohort = sku_cohort(session)
    assert cohort, "The historical 5% rule cohort is empty"
    source_metrics, events = source_events(session, set(cohort), start, end)
    close = session.get(SettlementMonthClose, MONTH)
    if close and standalone_close_month(session, close.qualification_version_id) == MONTH:
        session.info[APPROVAL_KEY] = MONTH

    by_coupon = defaultdict(list)
    for event, matches, paths in events:
        coupon_id = event["coupon_id"]
        for sku in matches:
            cohort[sku]["raw_events"] += 1
        if coupon_id:
            by_coupon[coupon_id].append((event, matches, paths))
        else:
            for sku in matches:
                cohort[sku]["outcomes"]["missing_coupon_id"] += 1

    results = []
    for coupon_id, linked_events in by_coupon.items():
        matches = sorted(set().union(*(row[1] for row in linked_events)))
        coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == coupon_id))
        order = settlement._raw_order_for_coupon(session, coupon) if coupon is not None else None
        verify, verification_status = month_end_verification(session, coupon_id, start, end)
        item = {
            "sku_matches": matches,
            "raw_events": len(linked_events),
            "id_sources": sorted(set().union(*(row[2] for row in linked_events))),
            "verification": verification_status,
            "verify_sku": verify.sku_id if verify is not None else None,
            "order_sku": order.sku_id if order is not None else None,
        }
        if verify is None:
            outcome = verification_status
        elif order is None:
            outcome = "missing_original_order_link"
        else:
            source_channel = order_sale_channel_source(order.raw_payload or {}) or settlement._first_text(
                order.sale_channel_raw, order.sale_channel,
            )
            channel = normalize_sale_channel(source_channel)
            payment_day = settlement._business_date(settlement._first_datetime(order.pay_time, order.sale_time))
            verify_day = settlement._business_date(verify.verify_time)
            rule = settlement._match_fee_rule(session, order.sku_id, verify_day) if order.sku_id else None
            item.update(channel=channel, verification_day=verify_day, payment_day=payment_day, matched_rate=rate_info(rule),
                        directions=directions_for_coupon(session, order, coupon, close))
            outcome = decision(channel, payment_day, item)
        item["outcome"] = outcome
        results.append(item)
        for sku in matches:
            cohort[sku]["raw_coupons"] += 1
            cohort[sku]["outcomes"][outcome] += 1
            if verify is not None:
                cohort[sku]["effective_channels"][item.get("channel", "unlinked_order")] += 1
    return {
        "month": MONTH,
        "all_november_verification_source": source_metrics,
        "all_daily_finalizes_present": published_days_revisions(session, MONTH) is not None,
        "month_close_present": close is not None,
        "sku_totals": list(cohort.values()),
        "coupon_audit": results,
    }


def main():
    signal.alarm(150)
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '28s'"))
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        report = audit(session)
        assert not (session.new or session.dirty or session.deleted)
        session.rollback()
    print(json.dumps({"november_low_rate_redemptions": report}, ensure_ascii=True, default=lambda value: value.isoformat()))
    signal.alarm(0)


if __name__ == "__main__":
    main()
