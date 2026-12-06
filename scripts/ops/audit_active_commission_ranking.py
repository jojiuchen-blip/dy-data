"""Read and reconcile the published November store commission ranking."""

def reconcile_november_authority(session, cutoff, published_fingerprint, ranking_amounts):
    from collections import Counter, defaultdict
    from datetime import UTC
    from zoneinfo import ZoneInfo

    from apps.api.dy_api.dashboard_publications import commission_monthly, finance, period_readiness
    from apps.api.dy_api.dashboard_publications.sources import source_fingerprint
    from apps.worker.collectors.orders import (
        COMMISSION_SALE_CHANNELS, ORDER_SALE_CHANNEL_PATHS, first_order_sale_channel, normalize_sale_channel,
    )

    sources_match = source_fingerprint(session, "settlement", now=cutoff) == published_fingerprint

    _, months, _ = finance._source_context(session, cutoff)
    months = tuple(month for month in months if month >= period_readiness.FORMAL_START)
    zone = ZoneInfo("Asia/Shanghai")
    target = "2026-11"
    channel_amounts, store_amounts = defaultdict(Counter), defaultdict(Counter)
    eligible_rows, excluded_rows = Counter(), Counter()
    with commission_monthly._authority_rows(session, months) as facts:
        for row in facts:
            frozen = row["frozen_entry_id"] is not None or row["basis_entry_id"] is not None
            original_channel = row["frozen_sale_channel"]
            paid_at = row["frozen_paid_at"]
            if not frozen:
                channel_values = [row[f"source_channel_{index}"] for index in range(len(ORDER_SALE_CHANNEL_PATHS))]
                original_channel = first_order_sale_channel([*channel_values, row["sale_channel_raw"], row["sale_channel"]])
                paid_at = row["pay_time"]
            channel = normalize_sale_channel(original_channel)
            if paid_at is not None and paid_at.tzinfo is None:
                paid_at = paid_at.replace(tzinfo=UTC)
            paid_month = paid_at.astimezone(zone).strftime("%Y-%m") if paid_at else None
            verify_month = row["verification_month"] or (row["month"] if row["source_kind"] == "result" else None)

            november_amounts = {}
            if row["fee_direction"] == 1 and paid_month == target:
                november_amounts["sales_commission_base_cent"] = row["base_amount_cent"] or 0
            if row["fee_direction"] == 1 and row["month"] == target:
                november_amounts["promotion_month_fee_cent"] = row["fee_amount_cent"] or 0
            if row["fee_direction"] == 2 and verify_month == target:
                november_amounts["verified_commission_base_cent"] = row["base_amount_cent"] or 0
            if not november_amounts:
                continue
            if channel not in COMMISSION_SALE_CHANNELS:
                excluded_rows[channel] += 1
                continue
            eligible_rows[channel] += 1
            channel_amounts[channel].update(november_amounts)
            store_amounts[row["store_id"]].update(november_amounts)

    if store_amounts != ranking_amounts:
        assert not sources_match, "November authority amounts differ from the same-version ranking"
        changed_stores = sum(
            store_amounts.get(store_id) != ranking_amounts.get(store_id)
            for store_id in store_amounts.keys() | ranking_amounts.keys()
        )
        return {"status": "awaiting_new_publication_for_current_rows", "changed_store_rows": changed_stores}
    return {
        "status": "reconciled",
        "source_fingerprint_matches": sources_match,
        "eligible_authority_rows_by_channel": dict(eligible_rows),
        "excluded_authority_rows_by_channel": dict(excluded_rows),
        "reconciled_store_rows": len(store_amounts),
        "amounts_cent_by_channel": {
            channel: {metric: amounts[metric] for metric in commission_monthly.METRICS}
            for channel, amounts in sorted(channel_amounts.items())
        },
    }


def audit_active_commission_ranking(session):
    from collections import Counter
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from sqlalchemy import select

    from apps.api.dy_api.dashboard_publications import commission_monthly
    from apps.api.dy_api.dashboard_publications.lifecycle import PublicationError
    from apps.api.dy_api.dashboard_publications.schema import heads, runs
    from apps.api.dy_api.dashboard_publications.sources import MODULE_CONTRACT_VERSIONS
    from apps.api.dy_api.models import RawDouyinOrder, SettlementFeeResult, SettlementFeeResultCurrent
    from apps.worker.collectors.orders import COMMISSION_SALE_CHANNELS, normalize_sale_channel, order_sale_channel_source

    publication_id, stats, cutoff, published_fingerprint = session.execute(select(
        heads.c.publication_id, runs.c.stats_json, runs.c.cutoff, runs.c.source_fingerprint,
    ).join(runs, runs.c.id == heads.c.publication_id,
    ).where(heads.c.module == "settlement", runs.c.status == "success")).one()
    assert stats.get("contract_version") == MODULE_CONTRACT_VERSIONS["settlement"], "Monthly rank was not published"
    invoke = dict(product_type="all", q=None, page_size=50, scope_store_ids=None, include_calculated=True)
    breakdown = {}
    total_november = None
    ranking_amounts = None
    for basis in commission_monthly.BASIS_COLUMNS:
        first = commission_monthly.read(session, publication_id, month="2026-11", ranking_basis=basis, page=1, **invoke)
        sums, store_amounts = Counter(), {}
        previous = None
        for page in range(1, max(1, (first["total"] + 49) // 50) + 1):
            part = first if page == 1 else commission_monthly.read(session, publication_id,
                month="2026-11", ranking_basis=basis, page=page, **invoke,
            )
            assert part["totals"] == first["totals"], "Totals drifted across pages"
            for row in part["list"]:
                value = row[commission_monthly.BASIS_COLUMNS[basis]]
                assert previous is None or previous >= value, "Ranking order drifted across pages"
                previous = value
                assert row["rank"] == len(store_amounts) + 1, "Stored ranks did not match the returned pages"
                assert row["store_id"] not in store_amounts, "One store occurred more than once"
                amounts = Counter({metric: row[metric] for metric in commission_monthly.METRICS})
                store_amounts[row["store_id"]] = amounts
                sums.update(amounts)
        rows_seen = len(store_amounts)
        assert rows_seen == first["total"], "Dashboard total row count differed from all ranking pages"
        assert all(sums[key] == first["totals"][key] for key in commission_monthly.METRICS), "Amounts did not reconcile"
        if total_november is not None:
            assert first["totals"] == total_november, "Ranking sort changed totals"
            assert store_amounts == ranking_amounts, "Ranking sort changed store amounts"
        total_november = first["totals"]
        ranking_amounts = store_amounts
        breakdown[basis] = {"status": first["data_status"], "store_rows": rows_seen, "amounts_cent": first["totals"]}

    zone = ZoneInfo("Asia/Shanghai")
    start, end = datetime(2026, 10, 1, tzinfo=zone), datetime(2026, 11, 1, tzinfo=zone)
    fee, current, order = SettlementFeeResult, SettlementFeeResultCurrent, RawDouyinOrder
    sample = select(fee.coupon_id, fee.fee_base_cent, fee.fee_amount_cent, order.raw_payload,
        order.sale_channel_raw, order.sale_channel).select_from(fee).join(
        current, current.fee_result_id == fee.fee_result_id,
    ).join(order, order.order_id == fee.order_id).where(
        fee.original_business_month == "2026-11", fee.fee_direction == 1, order.pay_time >= start, order.pay_time < end,
    )
    sample_totals = Counter()
    for _coupon, base, amount, raw_payload, raw, original in session.execute(sample.execution_options(yield_per=500)):
        channel = normalize_sale_channel(order_sale_channel_source(raw_payload or {}) or raw or original)
        if channel in COMMISSION_SALE_CHANNELS:
            sample_totals.update(coupons=1, promotion_basis_cent=base or 0, promotion_fee_cent=amount or 0)

    try:
        october_result = commission_monthly.read(session, publication_id, month="2026-10",
            ranking_basis="SALES_BASE_MONTH", page=1, **invoke)
    except PublicationError as error:
        october_result = {"error_code": error.code}
    return {
        "publication_id": publication_id,
        "contract_version": stats["contract_version"],
        "monthly_commission_rows": stats.get("monthly_commission_rows"),
        "november_ranking_reconciliation": breakdown,
        "november_authority_reconciliation": reconcile_november_authority(
            session, cutoff, published_fingerprint, ranking_amounts,
        ),
        "october_paid_november_redemption_current_promotion_sample": dict(sample_totals),
        "october_ranking_status": october_result.get("data_status", october_result.get("error_code")),
        "october_amounts_cent": october_result.get("totals"),
    }
