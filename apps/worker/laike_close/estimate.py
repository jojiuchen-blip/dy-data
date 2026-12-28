"""Quote a verified coupon without creating any bill, qualification freeze or fee result."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select

from apps.api.dy_api.models import (
    AccountQualificationObservation as Observation, AccountQualificationSnapshot as Snapshot,
    AccountQualificationVersion, DimSkuProductRule, DimStore, DimStorePoiMapping, DouyinRefundEvent,
    RawDouyinOrderCoupon, SettlementFeeResult, SettlementFeeResultCurrent,
)
from apps.worker import account_qualification as accounts, settlement
from apps.worker.collectors.coupon_ledgers import coupon_ledger_targets
from apps.worker.sale_identity import DAILY_ROSTER_POLICY, DAILY_ROSTER_SOURCE, _daily_roster_snapshot

from .batch import bounds
from .report import commission
from .review import REASONS, Review, local_stamp
from .source import SH


def latest_roster(session, month, now):
    """Use the latest complete, digest-verified roster in this month. Never persist a frozen version."""
    start, end = bounds(month)
    record = session.scalar(select(Observation).join(
        Snapshot, Snapshot.content_sha256 == Observation.proof_json["full_content_sha256"].as_string(),
    ).where(
        Observation.source_type == DAILY_ROSTER_SOURCE, Observation.state == "success",
        Observation.complete.is_(True), Observation.ended_at >= accounts.utc(start),
        Observation.ended_at < accounts.utc(end), Observation.ended_at <= accounts.utc(now),
        Snapshot.policy_version == DAILY_ROSTER_POLICY, Snapshot.record_count > 0,
    ).order_by(Observation.ended_at.desc(), Observation.observation_id.desc()).limit(1))
    if not record:
        raise ValueError("a complete daily roster is required")
    sha = record.proof_json["full_content_sha256"]
    snapshot = _daily_roster_snapshot(session, sha)
    if snapshot.record_count != len(snapshot.records_json):
        raise ValueError("invalid daily roster size")
    return AccountQualificationVersion(
        version_id="estimate-" + sha, business_month=month, observation_id=record.observation_id,
        cutoff_at=min(accounts.utc(now), accounts.utc(end)), policy_version=DAILY_ROSTER_POLICY,
        content_sha256=sha, frozen_at=None,
    ), local_stamp(record.ended_at)


def _refunds(session, coupon, verify_id, verified_at):
    return [event for event in settlement._resolved_refund_events(session, coupon=coupon)
            if settlement.ledger_refund_matches_verify(event, verify_id, verified_at)]


def _postings(key, store, direction, principal, rate, detail, day, refunds, start, through,
              *, opening=0, original_fee=None):
    """A partial refund changes the rounded net by the difference of two rounded fees."""
    balances = defaultdict(lambda: [0, 0])
    refunded = 0
    base = principal - opening
    fee = commission(base, rate) if original_fee is None else original_fee
    if start <= day <= through:
        balances[day] = [base, fee]
    for event in refunds:
        when = accounts.utc(event.occurred_at).astimezone(SH).date()
        if when > through or event.refund_amount_cent <= 0:
            continue
        if when < day:
            raise ValueError("refund before verification")
        refunded = principal if event.refund_type == 2 else min(principal, refunded + event.refund_amount_cent)
        after = min(base, principal - refunded)
        if after == base:
            continue
        if after and fee != commission(base, rate):
            raise ValueError("manual fee with partial refund")
        new_fee = commission(after, rate)
        if when >= start:
            balances[when][0] += after - base
            balances[when][1] += new_fee - fee
        base, fee = after, new_fee
    return [dict(coupon_id=key, direction=direction, store_id=store, day=when, base_cent=amount,
                 fee_cent=value, detail={**detail, "rate": str(rate)})
            for when, (amount, value) in balances.items() if amount or value]


def _quote(session, review, version, verify, coupon, order, through):
    key = coupon.coupon_id
    row = review.matched[key]
    day = date.fromisoformat(row.at[:10])
    rule = settlement._match_fee_rule(session, order.sku_id, day)
    if rule is None:
        return [], REASONS["sku_has_no_effective_fee_rule"]
    product = session.scalar(select(DimSkuProductRule).where(DimSkuProductRule.sku_id == order.sku_id))
    if not product or not (product.is_active_product or (
        product.product_status_normalized == "INACTIVE" and product.sync_status == "SUCCESS"
    )):
        return [], "排除·商品未启用"
    channel = review.api[key][3]
    if not product.owner_account_id or not settlement._match_scope_rule(
        session, business_month=review.month, owner_account_id=product.owner_account_id, channel=channel,
    ):
        return [], REASONS["dual_fee_missing_scope_rule"]
    identity = review.order_for_identity(coupon, order)
    if settlement._is_non_commission_owner_account(session, identity.owner_account_name):
        return [], REASONS["dual_fee_non_commission_owner"]
    try:
        match = accounts.qualified_sale_match(session, version=version, order=identity)
        review.check_identity(session, version, coupon, identity, match)
    except accounts.AccountQualificationError as exc:
        return [], REASONS.get(str(exc), "待核·" + str(exc))
    store = session.scalar(select(DimStorePoiMapping.store_id).where(DimStorePoiMapping.poi_id == verify.poi_id))
    if not store or session.get(DimStore, store) is None:
        return [], "待核·核销门店"
    refunds = _refunds(session, coupon, verify.verify_id, verify.verify_time)
    total = settlement._verified_refund_total(refunds, row.receipt)
    full = settlement._dual_order_status(order) == "refunded" or settlement._normalized(
        coupon.coupon_status_normalized or coupon.coupon_status) == "refunded"
    if ((full and total < row.receipt) or settlement._coupon_refunded_amount(coupon) > total
            or (row.status == "核销后退款" and not refunds)):
        return [], "待核·缺券级退款凭证"
    detail = dict(orderId=row.order, verifiedAt=row.at, seller=match.account_name, handle=match.douyin_id,
                  channel=row.channel, product=row.title, sku=order.sku_id, type=product.product_type or "unknown",
                  rule=rule.rule_version, row=row.number)
    result = []
    for direction, target, rate in (("promotion", match.store_id, rule.promotion_service_fee_rate),
                                    ("management", store, rule.management_service_fee_rate)):
        result.extend(_postings(key, target, direction, row.receipt, rate, detail, day, refunds,
                                through.replace(day=1), through))
    return result, "" if result else "排除·全额退款或零实收"


def _prior_refunds(session, start, end, through, current_keys, reasons):
    """Reverse only on the original store and rate. Never use today's binding for an old charge."""
    fee, current = SettlementFeeResult, SettlementFeeResultCurrent
    orders = select(DouyinRefundEvent.order_id).where(
        DouyinRefundEvent.occurred_at >= start, DouyinRefundEvent.occurred_at < end,
        DouyinRefundEvent.refund_status == settlement.SUCCESSFUL_REFUND,
    )
    query = select(fee, RawDouyinOrderCoupon).join(
        current, current.fee_result_id == fee.fee_result_id,
    ).join(RawDouyinOrderCoupon, RawDouyinOrderCoupon.coupon_id == fee.coupon_id).where(
        fee.order_id.in_(orders), fee.original_business_month < start.strftime("%Y-%m"),
    )
    for original, coupon in session.execute(query):
        if coupon.coupon_id in current_keys or settlement._has_verify_cancellation(session, original):
            continue
        refunds = _refunds(session, coupon, original.qualifying_verify_id, original.qualifying_verify_time)
        if not refunds:
            continue
        promo = original.fee_direction == 1
        target = original.sale_store_id if promo else original.verify_store_id
        context = original.sale_account_match_json or {}
        stamp = local_stamp(original.qualifying_verify_time)
        if not target or not stamp:
            reasons["待核·跨月原单"] += 1
            continue
        detail = dict(orderId=original.order_id, verifiedAt=stamp, seller=context.get("account_name") or "",
                      handle=context.get("douyin_id") or "", channel="跨月退款", product=original.sku_id,
                      sku=original.sku_id, type=original.product_type or "unknown")
        try:
            yield from _postings(
                coupon.coupon_id, target, "promotion" if promo else "management", original.source_amount_cent,
                original.fee_rate, detail, date.fromisoformat(stamp[:10]), refunds, start.date(), through,
                opening=original.refunded_amount_cent, original_fee=original.fee_amount_cent,
            )
        except ValueError:
            reasons["待核·历史退款基数"] += 1


def calculate(session, through, rows, sales, receipt, now):
    month = through.strftime("%Y-%m")
    start = bounds(month)[0]
    end = start + timedelta(days=through.day)
    version, observed = latest_roster(session, month, now)
    review = Review(month, rows, receipt["hashes"][0])
    review.sales = {sale.order: sale for sale in sales}
    candidates = {}
    duplicates = set()
    for verify, coupon, order in session.execute(coupon_ledger_targets(start, end, now=now)):
        if verify.cancel_time is not None or order.order_id not in review.by_order:
            continue
        if coupon.coupon_id in candidates:
            duplicates.add(coupon.coupon_id)
        if review.register(coupon, order, verify):
            candidates[coupon.coupon_id] = verify, coupon, order
    if not review.matched and any(not r.check() for r in rows):
        raise ValueError("no matching verification events")
    postings = []
    counted = set()
    for key, (verify, coupon, order) in candidates.items():
        row = review.matched[key]
        if len(review.claims[row.number]) != 1 or key in duplicates or key in review.rejected:
            review.reasons[row.number] = "待核·多个有效核销或券ID"
            continue
        try:
            quoted, reason = _quote(session, review, version, verify, coupon, order, through)
        except ValueError:
            quoted, reason = [], "待核·退款日期或费率异常"
        if reason:
            review.reasons[row.number] = reason
        else:
            postings.extend(quoted)
            counted.add(row.number)
    reasons = Counter(review.reasons.get(row.number) or row.check() or "待核·未匹配接口券"
                      for row in rows if row.number not in counted)
    if not counted and any(k.startswith("待核") for k in reasons):
        raise ValueError("no reconciled cohort")
    postings.extend(_prior_refunds(session, start, end, through, set(candidates), reasons))
    names = dict(session.execute(select(DimStore.store_id, DimStore.store_name)).all())
    for item in postings:
        item["detail"] = {**item["detail"], "store": names[item["store_id"]]}
    return postings, dict(through=through.isoformat(), roster_at=observed, roster_sha=version.content_sha256,
                          hashes=receipt["hashes"], counts=receipt["counts"], matched=len(counted),
                          reasons=dict(reasons), coverage_days=through.day, data_as_of=end - timedelta(seconds=1))
