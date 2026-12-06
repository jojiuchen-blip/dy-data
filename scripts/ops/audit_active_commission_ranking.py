"""Read and reconcile the published November store commission ranking."""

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

    publication_id, stats = session.execute(select(heads.c.publication_id, runs.c.stats_json).join(
        runs, runs.c.id == heads.c.publication_id,
    ).where(heads.c.module == "settlement", runs.c.status == "success")).one()
    assert stats.get("contract_version") == MODULE_CONTRACT_VERSIONS["settlement"], "Monthly rank was not published"
    invoke = dict(product_type="all", q=None, page_size=50, scope_store_ids=None, include_calculated=True)
    breakdown = {}
    total_november = None
    for basis in commission_monthly.BASIS_COLUMNS:
        first = commission_monthly.read(session, publication_id, month="2026-11", ranking_basis=basis, page=1, **invoke)
        sums, rows_seen = Counter(), 0
        previous = None
        for page in range(1, max(1, (first["total"] + 49) // 50) + 1):
            part = first if page == 1 else commission_monthly.read(session, publication_id,
                month="2026-11", ranking_basis=basis, page=page, **invoke,
            )
            assert part["totals"] == first["totals"], "Totals drifted across pages"
            for row in part["list"]:
                order = (-row[commission_monthly.BASIS_COLUMNS[basis]], row["store_id"])
                assert previous is None or previous <= order, "Ranking order drifted across pages"
                previous = order
                assert row["rank"] == rows_seen + 1, "Stored ranks did not match the returned pages"
                rows_seen += 1
                sums.update({metric: row[metric] for metric in commission_monthly.METRICS})
        assert rows_seen == first["total"], "Dashboard total row count differed from all ranking pages"
        assert all(sums[key] == first["totals"][key] for key in commission_monthly.METRICS), "Amounts did not reconcile"
        if total_november is not None:
            assert first["totals"] == total_november, "Ranking sort changed totals"
        total_november = first["totals"]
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
        "october_paid_november_redemption_current_promotion_sample": dict(sample_totals),
        "october_ranking_status": october_result.get("data_status", october_result.get("error_code")),
        "october_amounts_cent": october_result.get("totals"),
    }
