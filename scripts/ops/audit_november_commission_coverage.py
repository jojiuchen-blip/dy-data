"""Read-only coverage audit from November verification events to the active monthly ranking."""

from collections import Counter, defaultdict
from datetime import UTC, date
from functools import lru_cache
from hashlib import sha256
from itertools import islice
import json
import signal

from sqlalchemy import and_, func, or_, select, text

from apps.api.dy_api.dashboard_publications import commission_monthly, commission_types, fee_trial, finance
from apps.api.dy_api.dashboard_publications.schema import heads, runs
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DataQualityIssue, DimNonCommissionOwnerAccount, DimSkuProductRule, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementCarryforwardApplication, SettlementCarryforwardSource, SettlementFeeAdjustment,
    SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement, SettlementStatementEntry, SkuFeeRule,
)
from apps.api.dy_api.settlement_scope import resolve_settlement_scope_rule
from apps.worker import settlement
from apps.worker.account_qualification import (
    AccountQualificationError, FIRST_MONTH, SELLER_ABSENT_FROM_FROZEN_MONTH,
    _qualified_sale_source, frozen_version, qualified_sale_match,
)
from apps.worker.collectors.orders import COMMISSION_SALE_CHANNELS, ORDER_SALE_CHANNEL_PATHS, first_order_sale_channel, normalize_sale_channel
from apps.worker.missing_fee_repair import NewFeeQuote, NewFeeQuoteError
from apps.worker.month_close import published_days_revisions
from apps.worker.monthly_close_scope import _is_confirmed_exclusion
from apps.worker.monthly_personal_exclusions import (
    PersonalCouponExclusionError, load_reviewed_coupon_exclusions, validate_personal_coupon_exclusion,
)
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month


MONTH = "2026-11"
DIRECTIONS = (settlement.PROMOTION_FEE, settlement.MANAGEMENT_FEE)


def batches(values, size=300):
    iterator = iter(values)
    while part := tuple(islice(iterator, size)):
        yield part


def month_end_cohort(session):
    start, end = settlement._accounting_month_bounds(MONTH)
    verify = RawDouyinVerifyRecord
    rows = session.execute(select(
        verify.verify_id, verify.coupon_id, verify.verify_time, verify.verify_status, verify.cancel_time, verify.sku_id,
    ).where(verify.verify_time >= start, verify.verify_time < end).order_by(
        verify.verify_time.desc(), verify.verify_id.desc(),
    )).all()
    coupon_ids = {row.coupon_id for row in rows if row.coupon_id}
    days = {settlement._business_date(row.verify_time).isoformat() for row in rows}
    totals = Counter(events=len(rows), distinct_coupons=len(coupon_ids), days_with_verifications=len(days))
    latest = {}
    for row in rows:
        if not row.coupon_id:
            totals["events_without_coupon_id"] += 1
            continue
        status = settlement._normalized(row.verify_status)
        if status in settlement.VALID_VERIFY_STATUSES | settlement.CANCELLED_VERIFY_STATUSES or row.cancel_time is not None:
            latest.setdefault(row.coupon_id, row)

    effective = {}
    for coupon_id, row in latest.items():
        is_valid = settlement._normalized(row.verify_status) in settlement.VALID_VERIFY_STATUSES
        if is_valid and row.cancel_time is None:
            effective[coupon_id] = (row.verify_id, row.verify_time, row.sku_id)
            continue
        chosen, unproven = settlement._monthly_verify_for_close(session, coupon_id, MONTH)
        candidate = chosen or unproven
        if candidate is not None and candidate.cancel_time is not None and start <= candidate.cancel_time < end:
            totals["withdrawn_in_november"] += 1
        elif chosen is not None and chosen.verify_time is not None and start <= chosen.verify_time < end:
            if chosen.cancel_time is not None and chosen.cancel_time >= end:
                effective[coupon_id] = (chosen.verify_id, chosen.verify_time, chosen.sku_id)
                totals["effective_at_month_end_later_cancelled"] += 1
            else:
                totals["cancellation_not_proven"] += 1
        else:
            totals["cancellation_not_proven"] += 1
    totals["without_qualifying_verification"] = len(coupon_ids) - len(latest)
    totals["effective_coupons"] = len(effective)
    assert totals["distinct_coupons"] == sum(totals[key] for key in (
        "effective_coupons", "without_qualifying_verification", "withdrawn_in_november", "cancellation_not_proven",
    ))
    return effective, dict(totals)


def ranking_cohort(session):
    publication, cutoff = session.execute(select(
        heads.c.publication_id, runs.c.cutoff,
    ).join(runs, runs.c.id == heads.c.publication_id).where(
        heads.c.module == "settlement", runs.c.status == "success",
    )).one()
    _, months, _ = finance._source_context(session, cutoff)
    months = tuple(month for month in months if month >= commission_monthly.period_readiness.FORMAL_START)
    amounts = commission_types.authority(months, include_origin=True)
    order, result, entry = RawDouyinOrder, SettlementFeeResult, SettlementStatementEntry
    sale_channels = tuple(order.raw_payload[tuple(path.split("."))].label(f"channel_{index}")
                          for index, path in enumerate(ORDER_SALE_CHANNEL_PATHS))
    approved = []
    for month, version_id in session.execute(select(
        SettlementMonthClose.business_month, SettlementMonthClose.qualification_version_id,
    ).where(SettlementMonthClose.business_month.in_(months))):
        if version_id:
            ids = select(result.fee_result_id).where(
                result.original_business_month == month, fee_trial._stored_trial_basis(version_id),
            )
            approved.append(and_(amounts.c.month == month, amounts.c.original_fee_result_id.in_(ids)))
    statement = select(
        amounts.c.month, amounts.c.verification_month, amounts.c.source_kind, amounts.c.store_id, amounts.c.fee_direction,
        amounts.c.fee_amount_cent, amounts.c.base_amount_cent, amounts.c.frozen_entry_id, amounts.c.basis_entry_id,
        amounts.c.frozen_paid_at, amounts.c.frozen_sale_channel,
        func.coalesce(result.coupon_id, entry.coupon_id).label("coupon_id"),
        order.pay_time, order.sale_channel_raw, order.sale_channel, *sale_channels,
    ).select_from(amounts).outerjoin(order, order.order_id == amounts.c.order_id).outerjoin(
        result, result.fee_result_id == amounts.c.original_fee_result_id,
    ).outerjoin(entry, entry.statement_entry_id == amounts.c.frozen_entry_id).where(
        amounts.c.store_id.is_not(None),
        or_(amounts.c.month < FIRST_MONTH, amounts.c.frozen_entry_id.is_not(None),
            amounts.c.source_kind == "adjustment", *approved),
    )
    displayed = commission_monthly.rows
    metrics = commission_monthly.METRICS
    expected = {
        store: tuple(int(amount or 0) for amount in values)
        for store, *values in session.execute(select(displayed.c.store_id, *(func.sum(displayed.c[key]) for key in metrics)).where(
            displayed.c.publication_id == publication, displayed.c.month == MONTH,
        ).group_by(displayed.c.store_id))
    }
    for_store = defaultdict(Counter)
    included = {direction: set() for direction in DIRECTIONS}
    unidentified = Counter()
    with session.execute(statement.execution_options(yield_per=500)).mappings() as rows:
        for row in rows:
            if row["frozen_entry_id"] is not None or row["basis_entry_id"] is not None:
                raw_channel, paid_at = row["frozen_sale_channel"], row["frozen_paid_at"]
            else:
                raw_channel = first_order_sale_channel([*(row[field.key] for field in sale_channels),
                                                       row["sale_channel_raw"], row["sale_channel"]])
                paid_at = row["pay_time"]
            if normalize_sale_channel(raw_channel) not in COMMISSION_SALE_CHANNELS:
                continue
            direction = row["fee_direction"]
            coupon = row["coupon_id"]
            positive_kind = row["source_kind"] == "result"
            store = row["store_id"]
            if direction == settlement.PROMOTION_FEE:
                if paid_at is not None:
                    paid_at = paid_at if paid_at.tzinfo is not None else paid_at.replace(tzinfo=UTC)
                    if paid_at.astimezone(commission_monthly.period_readiness.SHANGHAI).strftime("%Y-%m") == MONTH:
                        for_store[store][metrics[0]] += row["base_amount_cent"] or 0
                if row["month"] != MONTH:
                    continue
                for_store[store][metrics[2]] += row["fee_amount_cent"] or 0
            else:
                verify_month = row["verification_month"] or (row["month"] if positive_kind else None)
                if verify_month != MONTH:
                    continue
                for_store[store][metrics[1]] += row["base_amount_cent"] or 0
            if positive_kind:
                if coupon:
                    included[direction].add(coupon)
                else:
                    unidentified[direction] += 1
    from_facts = {store: tuple(amounts[key] for key in metrics) for store, amounts in for_store.items()}
    return included, {
        "cutoff": cutoff.isoformat(),
        "publication_id": publication,
        "stores": len(expected),
        "store_amounts_match": from_facts == expected,
        "different_stores": sum(from_facts.get(store) != expected.get(store) for store in from_facts.keys() | expected.keys()),
        "amounts": {metric: sum(values[index] for values in expected.values()) for index, metric in enumerate(metrics)},
        "unidentified_original_coupon_rows": dict(unidentified),
        "promotion_coupons": len(included[settlement.PROMOTION_FEE]),
        "management_coupons": len(included[settlement.MANAGEMENT_FEE]),
    }


def month_fee_coverage(session):
    fee, current, statement, entry = SettlementFeeResult, SettlementFeeResultCurrent, SettlementStatement, SettlementStatementEntry
    calculated = defaultdict(set)
    for coupon_id, direction in session.execute(select(fee.coupon_id, fee.fee_direction).join(
        current, current.fee_result_id == fee.fee_result_id,
    ).where(fee.original_business_month == MONTH, fee.result_status == settlement.ACTIVE_FEE_RESULT)):
        calculated[coupon_id].add(direction)
    for coupon_id, direction in session.execute(select(entry.coupon_id, entry.fee_direction).join(
        statement, statement.statement_id == entry.statement_id,
    ).where(statement.statement_month == MONTH, statement.is_current.is_(True),
            entry.source_type == 1, entry.original_business_month == MONTH)):
        calculated[coupon_id].add(direction)
    return calculated


def quote_absent_directions(session, order, coupon):
    quotes, stops = {}, {}
    for direction in DIRECTIONS:
        try:
            result = settlement._materialize_dual_fee_direction(
                session, order=order, coupon=coupon, direction=direction, calculation_run_id="read-only-coverage-audit",
                current=None, quote_only=True, accounting_month=MONTH,
            )
        except NewFeeQuoteError as exc:
            stops[direction] = str(exc)
        else:
            assert isinstance(result, NewFeeQuote)
            quotes[direction] = (result.fee_base_cent, result.fee_amount_cent)
    return quotes, stops


def trace_historical_coupon(session, coupon, order, verify, issues, stops):
    original, current, adjustment = SettlementFeeResult, SettlementFeeResultCurrent, SettlementFeeAdjustment
    entry, statement = SettlementStatementEntry, SettlementStatement
    carry, applied = SettlementCarryforwardSource, SettlementCarryforwardApplication
    event = RawDouyinVerifyRecord
    coupon_id = coupon.coupon_id
    results = []
    for basis, is_current in session.execute(select(original, current.fee_result_id.is_not(None)).outerjoin(
        current, current.fee_result_id == original.fee_result_id,
    ).where(original.coupon_id == coupon_id)):
        _, net_adjustment = settlement._effective_adjustment_totals(session, original_fee_result_id=basis.fee_result_id)
        results.append({
            "month": basis.original_business_month, "direction": basis.fee_direction, "current": is_current,
            "status": basis.result_status, "fee_cent": basis.fee_amount_cent,
            "fee_with_adjustments_cent": basis.fee_amount_cent + net_adjustment,
            "historical_verified_day": (settlement._business_date(basis.qualifying_verify_time).isoformat()
                                        if basis.qualifying_verify_time else None),
            "has_proven_cancellation": settlement._has_verify_cancellation(session, basis),
            "matches_november_event": settlement._same_qualifying_verification(basis, verify),
        })
    statements = session.execute(select(
        statement.statement_month, statement.is_current, statement.statement_status, entry.source_type,
        entry.fee_direction, entry.fee_amount_cent,
    ).join(statement, statement.statement_id == entry.statement_id).where(entry.coupon_id == coupon_id)).all()
    movements = session.execute(select(
        adjustment.adjustment_posting_month, adjustment.fee_direction, adjustment.adjustment_type, adjustment.adjustment_fee_cent,
    ).where(adjustment.coupon_id == coupon_id)).all()
    carried = session.execute(select(
        carry.event_month, carry.fee_direction, carry.adjustment_type, carry.adjustment_fee_cent,
        applied.target_posting_month,
    ).outerjoin(applied, and_(applied.carryforward_source_id == carry.carryforward_source_id, applied.is_current.is_(True)),
    ).where(carry.coupon_id == coupon_id)).all()
    verifications = session.execute(select(event.verify_time, event.cancel_time, event.verify_status).where(
        event.coupon_id == coupon_id,
    ).order_by(event.verify_time)).all()
    refunds = settlement._resolved_refund_events(session, coupon=coupon)
    received = settlement._direction_source_amount(session, order, coupon, verify)
    return {
        "order_status": settlement._dual_order_status(order), "received_cent": received,
        "recorded_refund_cent": settlement._coupon_refunded_amount(coupon),
        "refund_event_count": len(refunds),
        "verified_refund_cent": settlement._verified_refund_total(refunds, received) if received is not None else None,
        "current_issues": sorted({(issue.issue_type, str((issue.raw_context_json or {}).get("fee_direction")),
                                  (issue.raw_context_json or {}).get("reason_code", "")) for issue in issues}, key=str),
        "quote_stops": stops, "fee_results": results, "statements": [list(row) for row in statements],
        "adjustments": [list(row) for row in movements], "carryforward": [list(row) for row in carried],
        "verification_events": [[day.isoformat() if day else None, cancel.isoformat() if cancel else None, status]
                                for day, cancel, status in verifications],
    }


def audit_missing(session, effective, included):
    close = session.get(SettlementMonthClose, MONTH)
    assert close is not None, "Current monthly close receipt is missing"
    version = frozen_version(session, MONTH)
    assert close.qualification_version_id == version.version_id
    if standalone_close_month(session, version.version_id) == MONTH:
        session.info[APPROVAL_KEY] = MONTH
    approved_reviews = load_reviewed_coupon_exclusions(session, MONTH)
    calculated = month_fee_coverage(session)
    owner = DimNonCommissionOwnerAccount
    excluded_owners = set(session.scalars(select(owner.normalized_owner_account_name).where(owner.is_active.is_(True))))
    rule_versions = defaultdict(list)
    for rule in session.scalars(select(SkuFeeRule).where(SkuFeeRule.effective_date <= date(2026, 11, 30)).order_by(
        SkuFeeRule.effective_date.desc(), SkuFeeRule.id.desc(),
    )):
        rule_versions[rule.sku_id].append(rule)
    dq = defaultdict(list)
    for issue in session.scalars(select(DataQualityIssue).where(DataQualityIssue.source_run_id == close.source_job_id)):
        if issue.coupon_id:
            dq[issue.coupon_id].append(issue)

    @lru_cache(maxsize=None)
    def rules(sku_id, day):
        rule = next((version for version in rule_versions.get(sku_id, ()) if version.effective_date <= day), None)
        return rule if rule is not None and rule.rule_status == settlement.ACTIVE_FEE_RULE else None

    @lru_cache(maxsize=None)
    def catalog(sku_id):
        return session.scalar(select(DimSkuProductRule).where(DimSkuProductRule.sku_id == sku_id))

    @lru_cache(maxsize=None)
    def scopes(owner_id, channel):
        return resolve_settlement_scope_rule(session, business_month=MONTH, owner_account_id=owner_id, channel=channel)

    @lru_cache(maxsize=None)
    def account_diagnosis(order):
        try:
            qualified_sale_match(session, version=version, order=order)
        except AccountQualificationError as exc:
            return str(exc)
        return None

    outcome_counts = defaultdict(Counter)
    channels_by_outcome = defaultdict(Counter)
    issue_evidence = defaultdict(Counter)
    excluded_without_month_close_reason = Counter()
    account_store_groups = Counter()
    quotes_cent = Counter()
    quote_proven_missing = []
    traced_history = []
    rank_union = included[DIRECTIONS[0]] | included[DIRECTIONS[1]]
    unranked = sorted(effective.keys() - rank_union)

    def record(coupon_id, outcome, reason, channel):
        outcome_counts[outcome][reason] += 1
        channels_by_outcome[outcome][channel] += 1
        latest = dq.get(coupon_id, ())
        matches = sorted({str(issue.raw_context_json.get("reason_code") or issue.issue_type)
                          for issue in latest if issue.raw_context_json is not None})
        issue_evidence[outcome]["with_recorded_month_close_reason"] += bool(matches)
        issue_evidence[outcome]["with_confirmed_month_close_exclusion"] += any(_is_confirmed_exclusion(issue) for issue in latest)
        if outcome == "excluded" and not matches:
            excluded_without_month_close_reason[reason] += 1

    def classify(coupon_id, source, channel):
        if source is None or source.order_pk is None:
            return "unresolved", "missing_original_order_link"
        payment = settlement._business_date(settlement._first_datetime(source.pay_time, source.sale_time))
        if payment is not None and payment < settlement.FORMAL_SETTLEMENT_START:
            return "excluded", "payment_before_start"
        if channel == "other":
            return "excluded", "noncommission_channel"
        if settlement.normalize_owner_account_name(source.owner_account_name) in excluded_owners:
            return "excluded", "noncommission_owner"
        verify_id, verify_time, verify_sku = effective[coupon_id]
        evaluation_day = settlement._business_date(verify_time)
        product = catalog(source.sku_id) if source.sku_id in rule_versions else None
        owner_id = (product.owner_account_id or "").strip() if product is not None else ""
        scope = scopes(owner_id, channel) if owner_id else None
        if scope is not None and not scope.is_active:
            return "excluded", "settlement_scope_disabled"
        matched_rule = rules(source.sku_id, evaluation_day)
        if source.sku_id and source.sku_id.strip() and matched_rule is None:
            if not verify_sku or source.sku_id == verify_sku or rules(verify_sku, evaluation_day) is None:
                return "excluded", "sku_has_no_effective_fee_rule"
            return "unresolved", "order_and_verification_sku_conflict"
        review = approved_reviews.get(coupon_id)
        if review is not None:
            try:
                if validate_personal_coupon_exclusion(
                    session, review, coupon=session.get(RawDouyinOrderCoupon, source.coupon_pk),
                    order=session.get(RawDouyinOrder, source.order_pk),
                    verify=session.get(RawDouyinVerifyRecord, verify_id), business_month=MONTH,
                ):
                    return "excluded", review.issue_type
            except PersonalCouponExclusionError as exc:
                return "unresolved", str(exc)
        if not source.sku_id or not source.sku_id.strip():
            return "unresolved", "missing_order_sku"
        if channel not in COMMISSION_SALE_CHANNELS:
            return "unresolved", "unknown_original_channel"
        if payment is None:
            return "unresolved", "missing_payment_time"
        if product is None or not (product.is_active_product
                                   or (product.product_status_normalized == "INACTIVE" and product.sync_status == "SUCCESS")):
            return "unresolved", "unverified_sku_catalog"
        if not owner_id:
            return "unresolved", "missing_product_owner"
        order = session.get(RawDouyinOrder, source.order_pk)
        reason = account_diagnosis(order)
        if reason in {SELLER_ABSENT_FROM_FROZEN_MONTH, "account_not_qualified_in_frozen_month"}:
            return "excluded", reason
        if reason is not None:
            if reason == "qualification_name_store_unmapped":
                rows, _, _, _ = _qualified_sale_source(session, version=version, order=order)
                key = tuple(sorted({(str(row.get("account_type")), str(row.get("douyin_id"))) for row in rows}))
                account_store_groups[key] += 1
            return "unresolved", reason
        coupon = session.get(RawDouyinOrderCoupon, source.coupon_pk)
        quotes, stops = quote_absent_directions(session, order, coupon)
        if any(amount > 0 for _base, amount in quotes.values()):
            for direction, (base, amount) in quotes.items():
                quotes_cent[(direction, "base")] += base
                quotes_cent[(direction, "fee")] += amount
            quote_proven_missing.append({
                "coupon_key_sha256": sha256(f"november-coverage-20261207:{coupon_id}".encode()).hexdigest(),
                "fee_directions": quotes, "other_direction_stops": stops,
            })
            return "potential_missing_fee", "positive_quote_no_stored_november_result"
        if quotes:
            return "zero_fee", "validated_calculation_zero"
        reason = stops.get(settlement.PROMOTION_FEE) or next(iter(stops.values()), "quote_unavailable")
        if any(stop.startswith("quote requires no") for stop in stops.values()):
            traced_history.append(trace_historical_coupon(
                session, coupon, order, session.get(RawDouyinVerifyRecord, verify_id), dq.get(coupon_id, ()), stops,
            ))
        return "unresolved", reason

    order, coupon = RawDouyinOrder, RawDouyinOrderCoupon
    raw_channels = tuple(order.raw_payload[tuple(path.split("."))].label(f"source_channel_{index}")
                         for index, path in enumerate(ORDER_SALE_CHANNEL_PATHS))
    join = select(
        coupon.coupon_id, coupon.id.label("coupon_pk"), order.id.label("order_pk"),
        order.pay_time, order.sale_time, order.sku_id, order.owner_account_name,
        order.sale_channel_raw, order.sale_channel, *raw_channels,
    ).select_from(coupon).outerjoin(order, and_(order.id == coupon.raw_order_id, order.order_id == coupon.order_id))
    for batch in batches(unranked):
        linkage = {row.coupon_id: row for row in session.execute(join.where(coupon.coupon_id.in_(batch)))}
        # Use thin source metadata for all rows and load full payloads only where the verdict needs them.
        for coupon_id in batch:
            source = linkage.get(coupon_id)
            channels = () if source is None else (*(getattr(source, field.key) for field in raw_channels),
                                                   source.sale_channel_raw, source.sale_channel)
            channel = normalize_sale_channel(first_order_sale_channel(channels))
            if coupon_id in calculated:
                record(coupon_id, "calculated_not_in_ranking", "current_calculation_or_formal_entry", channel)
                continue
            outcome, reason = classify(coupon_id, source, channel)
            record(coupon_id, outcome, reason, channel)
    assert sum(sum(counts.values()) for counts in outcome_counts.values()) == len(unranked)

    return {
        "effective_ranked": len(effective.keys() & rank_union),
        "ranked_outside_effective_cohort": len(rank_union - effective.keys()),
        "effective_unranked": len(unranked),
        "ranked_direction_sets_agree": included[DIRECTIONS[0]] == included[DIRECTIONS[1]],
        "reasons": dict(outcome_counts),
        "outcomes_by_channel": dict(channels_by_outcome),
        "saved_exclusion_evidence": dict(issue_evidence),
        "excluded_without_month_close_reason": excluded_without_month_close_reason,
        "qualified_accounts_missing_store": [
            {"account_types": sorted({typ for typ, _handle in key}), "coupons": count}
            for key, count in sorted(account_store_groups.items())
        ],
        "positive_quote_count": len(quote_proven_missing),
        "positive_quotes": quote_proven_missing,
        "quote_amounts_cent": {f"{direction}_{field}": amount for (direction, field), amount in quotes_cent.items()},
        "history_blocked_traces": traced_history,
        "month_close_recorded_at": close.updated_at.isoformat(),
    }


def main():
    signal.alarm(300)
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '40s'"))
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        effective, source = month_end_cohort(session)
        included, ranking = ranking_cohort(session)
        report = {
            "raw_source": source,
            "all_daily_finalizes_present": published_days_revisions(session, MONTH) is not None,
            "ranking": ranking,
            "coverage": audit_missing(session, effective, included),
        }
        assert not (session.new or session.dirty or session.deleted), "The audit must remain read-only"
        session.rollback()
    print(json.dumps({"november_commission_coverage": report}, ensure_ascii=True))
    signal.alarm(0)


if __name__ == "__main__":
    main()
