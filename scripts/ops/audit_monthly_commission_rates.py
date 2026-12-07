"""Read-only, aggregate receipt for the August, September and November rate audit."""

from collections import Counter, defaultdict
from datetime import UTC, date
from decimal import Decimal
from hashlib import sha256
import json
import signal

from sqlalchemy import and_, case, func, or_, select, text

from apps.api.dy_api.dashboard_publications import commission_monthly, commission_types, fee_trial, finance
from apps.api.dy_api.dashboard_publications.lifecycle import PublicationError
from apps.api.dy_api.dashboard_publications.schema import heads, runs
from apps.api.dy_api.dashboard_publications.sources import MODULE_CONTRACT_VERSIONS, source_fingerprint
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose,
    SettlementStatement, SettlementStatementEntry, SkuFeeRule, SkuFeeRuleImportBatch, SkuFeeRuleImportRow,
)
from apps.worker.account_qualification import FIRST_MONTH
from apps.worker.collectors.orders import (
    COMMISSION_SALE_CHANNELS, ORDER_SALE_CHANNEL_PATHS, first_order_sale_channel, normalize_sale_channel,
)
from apps.worker.receipt_amounts import load_order_attributions, resolve_coupon_receipt_cent
from apps.worker.settlement import _commission_cent


AUDIT_MONTHS = ("2026-08", "2026-09", "2026-11")
LOW_RATES = (Decimal("0.005"), Decimal("0.01"))


def encode(value):
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return value.isoformat()


def collect_rows(session, statement):
    return [dict(row) for row in session.execute(statement).mappings()]


def calculate_current_rates(session):
    fee, current, rule = SettlementFeeResult, SettlementFeeResultCurrent, SkuFeeRule
    configured_rate = case((fee.fee_direction == 1, rule.promotion_service_fee_rate),
                           else_=rule.management_service_fee_rate)
    expected_base = func.greatest(fee.source_amount_cent - fee.refunded_amount_cent, 0)
    keys = (fee.original_business_month.label("month"), fee.fee_direction.label("direction"),
            fee.fee_rate.label("rate"), fee.result_status.label("status"))
    return collect_rows(session, select(
        *keys, func.count().label("entries"), func.count(func.distinct(fee.sku_id)).label("skus"),
        func.sum(fee.fee_base_cent).label("base_cent"), func.sum(fee.fee_amount_cent).label("fee_cent"),
        func.count().filter(fee.fee_base_cent != expected_base).label("base_mismatches"),
        func.count().filter(fee.fee_amount_cent != func.round(fee.fee_base_cent * fee.fee_rate)).label("fee_mismatches"),
        func.count().filter(fee.fee_rate.is_distinct_from(configured_rate)).label("selected_rule_mismatches"),
    ).select_from(fee).join(current, current.fee_result_id == fee.fee_result_id).outerjoin(
        rule, rule.rule_version == fee.rule_version,
    ).where(fee.original_business_month.in_(AUDIT_MONTHS)).group_by(*keys).order_by(*keys))


def formal_rates(session):
    statement, entry = SettlementStatement, SettlementStatementEntry
    keys = (statement.statement_month.label("month"), entry.fee_direction.label("direction"),
            entry.source_type.label("source_type"), entry.fee_rate_snapshot.label("rate"))
    positive = entry.source_type == 1
    entries = collect_rows(session, select(
        *keys, func.count().label("entries"), func.count(func.distinct(entry.sku_id_snapshot)).label("skus"),
        func.count(func.distinct(entry.statement_id)).label("statements"),
        func.sum(entry.base_amount_cent).label("base_cent"), func.sum(entry.fee_amount_cent).label("fee_cent"),
        func.count().filter(positive, entry.fee_rate_snapshot.is_not(None),
            entry.fee_amount_cent != func.round(entry.base_amount_cent * entry.fee_rate_snapshot)).label("fee_mismatches"),
    ).select_from(statement).join(entry, entry.statement_id == statement.statement_id).where(
        statement.is_current.is_(True), statement.statement_month.in_(AUDIT_MONTHS),
    ).group_by(*keys).order_by(*keys))
    months = collect_rows(session, select(
        statement.statement_month.label("month"), statement.statement_status.label("status"), func.count().label("statements"),
        func.sum(statement.promotion_net_fee_cent).label("promotion_net_cent"),
        func.sum(statement.management_net_fee_cent).label("management_net_cent"),
    ).where(statement.is_current.is_(True), statement.statement_month.in_(AUDIT_MONTHS)).group_by(
        statement.statement_month, statement.statement_status,
    ).order_by(statement.statement_month, statement.statement_status))
    return {"entries": entries, "months": months}


def imported_rates(session):
    batch, row = SkuFeeRuleImportBatch, SkuFeeRuleImportRow
    keys = (batch.file_name, batch.effective_date, batch.batch_status, row.validation_status,
            row.promotion_service_fee_rate.label("promotion_rate"),
            row.management_service_fee_rate.label("management_rate"))
    return collect_rows(session, select(
        *keys, func.count().label("rows"), func.count(row.created_rule_version).label("created_versions"),
    ).select_from(batch).join(row, row.batch_id == batch.batch_id).where(
        or_(row.promotion_service_fee_rate.in_(LOW_RATES), row.management_service_fee_rate.in_(LOW_RATES)),
    ).group_by(*keys).order_by(*keys))


def trace_lower_rate_sources(session):
    statement, entry, verify = SettlementStatement, SettlementStatementEntry, RawDouyinVerifyRecord
    result, coupon = SettlementFeeResult, RawDouyinOrderCoupon
    selected = select(
        entry.statement_entry_id, entry.order_id, statement.statement_month, entry.fee_direction,
        entry.fee_rate_snapshot, entry.base_amount_cent, entry.fee_amount_cent,
        result.source_amount_cent, result.refunded_amount_cent, verify.paid_amount_cent,
        verify.raw_payload["code"].as_string(), coupon.raw_payload["code"].as_string(),
    ).select_from(statement).join(entry, entry.statement_id == statement.statement_id).outerjoin(
        result, result.fee_result_id == entry.original_fee_result_id,
    ).outerjoin(verify, and_(verify.coupon_id == entry.coupon_id,
        or_(result.qualifying_verify_id.is_(None), verify.verify_id == result.qualifying_verify_id)),
    ).outerjoin(coupon, and_(coupon.coupon_id == entry.coupon_id, coupon.order_id == entry.order_id)).where(
        statement.is_current.is_(True), statement.statement_month.in_(AUDIT_MONTHS[:2]),
        entry.source_type == 1, entry.fee_rate_snapshot > 0, entry.fee_rate_snapshot < Decimal("0.10"),
    )
    evidence = defaultdict(set)
    for entry_id, order_id, month, direction, rate, base, fee, received, refunded, verify_amount, *codes in session.execute(selected):
        observations = evidence[entry_id]
        for code in set(codes):
            if code and len(code) == 15 and code.isdigit():
                key = sha256(f"rate-audit-20261207:{order_id}:{code}".encode()).hexdigest()
                observations.add((key, month, direction, rate, base, fee, received, refunded, verify_amount))
    return {
        "entries": len(evidence),
        "no_key": sum(not details for details in evidence.values()),
        "ambiguous_key": sum(len({row[0] for row in details}) > 1 for details in evidence.values()),
        "matched_candidates": sorted({detail for details in evidence.values()
                                      if len({row[0] for row in details}) == 1 for detail in details}, key=str),
    }


def check_order_receipts(session):
    fee, current, order, coupon = SettlementFeeResult, SettlementFeeResultCurrent, RawDouyinOrder, RawDouyinOrderCoupon
    selected = select(fee, order, coupon).select_from(fee).join(
        current, current.fee_result_id == fee.fee_result_id,
    ).outerjoin(order, order.order_id == fee.order_id).outerjoin(coupon, and_(
        coupon.coupon_id == fee.coupon_id, coupon.order_id == fee.order_id, coupon.raw_order_id == order.id,
    )).where(fee.original_business_month == "2026-11", fee.result_status == 1)
    counts = defaultdict(Counter)
    rows = session.execute(selected).all()
    for start in range(0, len(rows), 400):
        batch = rows[start:start + 400]
        attributions = load_order_attributions(session, (origin.id for _, origin, _ in batch if origin is not None))
        for result, origin, ticket in batch:
            summary = counts[result.fee_direction]
            summary.update(entries=1, stored_base_cent=result.fee_base_cent,
                           stored_source_cent=result.source_amount_cent, stored_refund_cent=result.refunded_amount_cent)
            received = None if origin is None or ticket is None else resolve_coupon_receipt_cent(
                session, origin, ticket, attribution=attributions[origin.id],
            )
            if received is None:
                summary["unresolved_source_entries"] += 1
            else:
                summary.update(recomputed_source_cent=received,
                               source_amount_mismatches=int(received != result.source_amount_cent),
                               recomputed_base_cent=max(received - result.refunded_amount_cent, 0))
    return counts


def rate_rule_history(session):
    rule = SkuFeeRule
    return [
        {"sku_hash": sha256(f"rate-audit-20261207:{sku}".encode()).hexdigest(), "effective_date": effective,
         "status": status, "promotion_rate": promo, "management_rate": management}
        for sku, effective, status, promo, management in session.execute(select(
            rule.sku_id, rule.effective_date, rule.rule_status,
            rule.promotion_service_fee_rate, rule.management_service_fee_rate,
        ).where(rule.effective_date <= date(2026, 11, 30)))
    ]


def published_authority_rates(session, publication_id, cutoff):
    _, months, _ = finance._source_context(session, cutoff)
    months = tuple(month for month in months if month >= commission_monthly.period_readiness.FORMAL_START)
    authority = commission_types.authority(months, include_origin=True)
    order = RawDouyinOrder
    channel_fields = tuple(order.raw_payload[tuple(path.split("."))].label(f"source_channel_{index}")
                           for index, path in enumerate(ORDER_SALE_CHANNEL_PATHS))
    approved = []
    for month, version_id in session.execute(select(
        SettlementMonthClose.business_month, SettlementMonthClose.qualification_version_id,
    ).where(SettlementMonthClose.business_month.in_(months))):
        if version_id:
            ids = select(SettlementFeeResult.fee_result_id).where(
                SettlementFeeResult.original_business_month == month, fee_trial._stored_trial_basis(version_id),
            )
            approved.append(and_(authority.c.month == month, authority.c.original_fee_result_id.in_(ids)))
    statement = select(
        authority.c.month, authority.c.verification_month, authority.c.source_kind, authority.c.fee_direction,
        authority.c.fee_amount_cent, authority.c.base_amount_cent, authority.c.frozen_entry_id,
        authority.c.basis_entry_id, authority.c.frozen_paid_at, authority.c.frozen_sale_channel,
        authority.c.source_fee_rate, order.pay_time, order.sale_channel_raw, order.sale_channel, *channel_fields,
    ).select_from(authority).outerjoin(order, order.order_id == authority.c.order_id).where(
        authority.c.store_id.is_not(None),
        or_(authority.c.month < FIRST_MONTH, authority.c.frozen_entry_id.is_not(None),
            authority.c.source_kind == "adjustment", *approved),
    )
    totals = defaultdict(Counter)
    fees = defaultdict(Counter)
    stats = defaultdict(Counter)
    with session.execute(statement.execution_options(yield_per=500)).mappings() as rows:
        for row in rows:
            month, direction = row["month"], row["fee_direction"]
            amount, base, rate = row["fee_amount_cent"] or 0, row["base_amount_cent"] or 0, row["source_fee_rate"]
            if row["frozen_entry_id"] is not None or row["basis_entry_id"] is not None:
                raw_channel, paid_at = row["frozen_sale_channel"], row["frozen_paid_at"]
            else:
                fields = [row[key.key] for key in channel_fields]
                raw_channel = first_order_sale_channel([*fields, row["sale_channel_raw"], row["sale_channel"]])
                paid_at = row["pay_time"]
            channel = normalize_sale_channel(raw_channel)
            counts = fees[month, direction, rate, channel, row["source_kind"]] if month in AUDIT_MONTHS else None
            if counts is not None:
                counts.update(entries=1, base_cent=base, fee_cent=amount)
                if row["source_kind"] == "result" and rate is not None and _commission_cent(base, rate) != amount:
                    counts["fee_mismatches"] += 1
            if channel not in COMMISSION_SALE_CHANNELS:
                continue
            if direction == 1:
                if paid_at is not None:
                    paid_at = paid_at if paid_at.tzinfo is not None else paid_at.replace(tzinfo=UTC)
                    paid_month = paid_at.astimezone(commission_monthly.period_readiness.SHANGHAI).strftime("%Y-%m")
                    totals[paid_month]["sales_commission_base_cent"] += base
                totals[month]["promotion_month_fee_cent"] += amount
            else:
                verify_month = row["verification_month"]
                if verify_month is None and row["source_kind"] == "result":
                    verify_month = month
                totals[verify_month]["verified_commission_base_cent"] += base
            if month in AUDIT_MONTHS:
                stats[month][f"direction_{direction}_base_cent"] += base

    ranked = {}
    for month in AUDIT_MONTHS:
        calculated = {metric: totals[month][metric] for metric in commission_monthly.METRICS}
        try:
            page = commission_monthly.read(
                session, publication_id, month=month, product_type="all", ranking_basis="VERIFIED_BASE_MONTH",
                q=None, page=1, page_size=1, scope_store_ids=None, include_calculated=True,
            )
        except PublicationError as error:
            ranked[month] = {"status": error.code, "current_authority_cent": calculated}
        else:
            ranked[month] = {
                "status": page["data_status"], "amounts_cent": page["totals"], "store_rows": page["total"],
                "current_authority_cent": calculated,
                "agrees": all(calculated[metric] == page["totals"][metric] for metric in commission_monthly.METRICS),
                "included_bases_by_direction": dict(stats[month]),
            }
    return {
        "monthly_ranking": ranked,
        "entries_by_rate": [
            dict(month=month, direction=direction, rate=rate, channel=channel,
                 used_in_ranking=channel in COMMISSION_SALE_CHANNELS, kind=kind, **counts)
            for (month, direction, rate, channel, kind), counts in sorted(fees.items(), key=lambda item: str(item[0]))
        ],
    }


def main():
    signal.alarm(150)
    with get_session_factory()() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '28s'"))
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        publication_id, cutoff, fingerprint, stats = session.execute(select(
            heads.c.publication_id, runs.c.cutoff, runs.c.source_fingerprint, runs.c.stats_json,
        ).join(runs, runs.c.id == heads.c.publication_id).where(
            heads.c.module == "settlement", runs.c.status == "success",
        )).one()
        assert stats["contract_version"] == MODULE_CONTRACT_VERSIONS["settlement"]
        audit = {
            "cutoff": cutoff,
            "publication_id": publication_id,
            "source_fingerprint_matches": source_fingerprint(session, "settlement", now=cutoff) == fingerprint,
            "current_calculation": calculate_current_rates(session),
            "formal_bills": formal_rates(session),
            "low_rate_imports": imported_rates(session),
            "authority": published_authority_rates(session, publication_id, cutoff),
            "historical_lower_rate_keys": trace_lower_rate_sources(session),
            "november_order_receipts": check_order_receipts(session),
            "rate_rule_history": rate_rule_history(session),
        }
        session.rollback()
    print(json.dumps({"commission_rate_audit": audit}, ensure_ascii=True, default=encode))
    signal.alarm(0)


if __name__ == "__main__":
    main()
