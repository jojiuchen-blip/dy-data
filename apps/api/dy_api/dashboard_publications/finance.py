"""Immutable settlement and finance display projections.

Builders alone calculate operating facts from the pinned settlement lineage.
Finance readers retain published bill scope/amounts and join current legal
document states. Write eligibility remains checked against current facts.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from itertools import groupby
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import (
    JSON, BigInteger, Boolean, Column, ForeignKey, Index, Integer, String,
    Table, Text, and_, case, func, insert, literal, or_, select, text,
)
from sqlalchemy.orm import Session

from .schema import metadata
from . import commission_monthly, commission_types, fee_trial, period_readiness


FORMAL_START = "2026-08"
RANK_METRICS = (
    "sales_order_count", "sales_amount_cent", "verified_order_count",
    "verified_amount_cent", "promotion_net_fee_cent", "management_net_fee_cent",
    "net_settlement_reference_cent",
)
MONTH_METRICS = RANK_METRICS[:-3] + (
    "promotion_base_cent", "promotion_original_fee_cent",
    "promotion_adjustment_fee_cent", "promotion_net_fee_cent",
    "management_base_cent", "management_original_fee_cent",
    "management_adjustment_fee_cent", "management_net_fee_cent",
    "net_settlement_reference_cent",
)
SUMMARY_METRICS = (
    "statement_total_cent", "confirmed_amount_cent", "pending_invoice_amount_cent",
    "issued_amount_cent", "settled_or_deducted_amount_cent",
)
COMMON_SOURCE_TABLES = frozenset({
    "historical_sale_attribution_decisions",
    "account_qualification_version",
    "dim_stores", "dim_sku_product_rules", "clue_center_orders", "raw_douyin_orders",
    "raw_douyin_verify_records", "settlement_order_details", "agg_store_ranking",
    "agg_store_monthly_settlement", "settlement_ranking_overlay", "settlement_monthly_overlay",
    "settlement_projection_active", "settlement_projection_generation",
    "settlement_projection_partition_manifest", "settlement_projection_compaction_closure",
    "settlement_statement",
})
SETTLEMENT_SOURCE_TABLES = COMMON_SOURCE_TABLES | {
    "settlement_statement_line", "settlement_statement_entry", "settlement_fee_result",
    "settlement_fee_result_current", "settlement_fee_adjustment",
}
FINANCE_SOURCE_TABLES = COMMON_SOURCE_TABLES | {
    "settlement_statement_confirmation", "promotion_invoice", "promotion_invoice_allocation",
    "invoice_record", "invoice_status_event", "store_finance_profile",
    "management_carryforward_application", "sap_suggestion", "finance_operation_audit",
    "finance_import_batch",
}


def _publication_column():
    return Column("publication_id", String(64), ForeignKey(
        "dashboard_publication_runs.id", ondelete="CASCADE"), primary_key=True)


ranking = Table(
    "dashboard_publication_settlement_ranking", metadata,
    _publication_column(), Column("period_type", Integer, primary_key=True),
    Column("period_key", String(7), primary_key=True),
    Column("store_id", String(128), primary_key=True),
    Column("product_scope", String(128), primary_key=True),
    Column("product_type", String(128), primary_key=True),
    Column("store_name", String(255), nullable=False),
    *(Column(key, BigInteger, nullable=False) for key in RANK_METRICS),
)
monthly = Table(
    "dashboard_publication_settlement_monthly", metadata,
    _publication_column(), Column("month", String(7), primary_key=True),
    Column("store_id", String(128), primary_key=True),
    Column("product_scope", String(128), primary_key=True),
    Column("product_type", String(128), primary_key=True),
    *(Column(key, BigInteger, nullable=False) for key in MONTH_METRICS),
    Column("statement", JSON), Column("lines", JSON, nullable=False),
)
dimensions = Table(
    "dashboard_publication_finance_dimensions", metadata,
    _publication_column(), Column("kind", String(32), primary_key=True),
    Column("key", String(128), primary_key=True), Column("value", JSON, nullable=False),
)
statements = Table(
    "dashboard_publication_finance_statements", metadata,
    _publication_column(), Column("statement_id", String(128), primary_key=True),
    Column("fee_direction", String(16), primary_key=True),
    Column("store_id", String(128), nullable=False),
    Column("month", String(7), nullable=False),
    Column("amount_cent", BigInteger, nullable=False),
    Column("confirmed_cent", BigInteger, nullable=False),
    Column("issued_cent", BigInteger, nullable=False),
    Column("settled_cent", BigInteger, nullable=False),
)
invoices = Table(
    "dashboard_publication_finance_invoices", metadata,
    _publication_column(), Column("position", Integer, primary_key=True),
    Column("fee_direction", String(16), nullable=False),
    Column("store_id", String(128), nullable=False),
    Column("month", String(7), nullable=False),
    Column("statement_id", String(128)),
    Column("status_code", Integer), Column("confirmed", Boolean, nullable=False),
    Column("is_history", Boolean, nullable=False),
    Column("is_projection", Boolean, nullable=False),
    Column("search_text", Text, nullable=False),
    Column("amount_cent", BigInteger, nullable=False),
    Column("item", JSON, nullable=False),
)
pending = Table(
    "dashboard_publication_finance_pending", metadata,
    _publication_column(), Column("position", Integer, primary_key=True),
    Column("fee_direction", String(16), nullable=False),
    Column("store_id", String(128), nullable=False),
    Column("as_of_month", String(7), nullable=False),
    Column("month", String(7)), Column("amount_cent", BigInteger, nullable=False),
)
pending_members = Table(
    "dashboard_publication_finance_pending_members", metadata,
    _publication_column(), Column("position", Integer, primary_key=True),
    Column("statement_id", String(128), primary_key=True),
)
Index("ix_pub_finance_invoice_filter", invoices.c.publication_id,
      invoices.c.fee_direction, invoices.c.month, invoices.c.store_id)
Index("ix_pub_finance_statement_filter", statements.c.publication_id,
      statements.c.fee_direction, statements.c.month, statements.c.store_id)
Index("ix_pub_finance_pending_filter", pending.c.publication_id,
      pending.c.fee_direction, pending.c.as_of_month, pending.c.month)


def _json_value(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def _write(session, table, rows):
    for offset in range(0, len(rows), 500):
        session.execute(insert(table), rows[offset:offset + 500])


def _months_through(months, cutoff):
    # Include empty months through publication time so carry-forward can be
    # selected for an empty display month without a source read at request time.
    last = max([cutoff.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m"), *months])
    first = min([FORMAL_START, *months])
    start_year, start_month = map(int, first.split("-"))
    end_year, end_month = map(int, last.split("-"))
    return [f"{number // 12:04d}-{number % 12 + 1:02d}" for number in range(
        start_year * 12 + start_month - 1, end_year * 12 + end_month)]


def _source_context(session, cutoff):
    # Deferred imports avoid the route -> publication -> route import cycle.
    from ..routes._data import DashboardDataStore

    store = DashboardDataStore(session)
    store._pinned_aggregate_generation()
    # Formal statements may already exist for a month with no computed rows.
    # Ranking-only partitions must also survive independently of monthly data.
    from ..models import SettlementStatement, AggStoreRanking, SettlementRankingOverlay
    from apps.worker.month_close import previous_business_month

    source_months = set(store.list_statement_months())
    month_keys = set(source_months)
    selectable_months = source_months | {previous_business_month(cutoff)}
    for month, is_current in session.execute(select(
        SettlementStatement.statement_month, SettlementStatement.is_current)):
        month_keys.add(month)
        if is_current:
            selectable_months.add(month)
    month_keys.update(session.scalars(select(AggStoreRanking.period_key)))
    month_keys.update(session.scalars(select(SettlementRankingOverlay.period_key)))
    months = _months_through({key for key in month_keys if key}, cutoff)
    return store, months, sorted(selectable_months, reverse=True)


def _build_dimensions(session, publication_id, store, statement_months, cutoff, *, product_types=None, readiness=None):
    rows = [{"publication_id": publication_id, "kind": "store",
             "key": item["store_id"], "value": item}
            for item in store.list_stores(scope_store_ids=None)]
    values = {
        "product_scopes": ["all"],
        "product_scope_type_map": {},
        "product_types": store.list_product_types() if product_types is None else product_types,
        "default_product_type": store.default_product_type(),
        "sale_months": store.list_sale_months(),
        "verify_months": store.list_verify_months(),
        # The internal carry-forward horizon includes the unfinished current
        # month. Selectors retain actual source periods plus the last completed
        # Shanghai month, so an empty current month cannot become the default.
        "statement_months": sorted(statement_months, reverse=True),
        "period_types": ["MONTHLY", "CUMULATIVE"],
        "fee_directions": ["PROMOTION", "MANAGEMENT"],
        "formal_period_start_month": FORMAL_START, "timezone": "Asia/Shanghai",
    }
    rows.append({"publication_id": publication_id, "kind": "filters", "key": "all",
                 "value": values})
    rows.append({"publication_id": publication_id, "kind": "source", "key": "settlement",
                 "value": {"has_generation": store._pinned_aggregate_generation() is not None}})
    if readiness is None:
        readiness = period_readiness.capture(session, cutoff)
    rows.append({"publication_id": publication_id, "kind": "period_readiness", "key": "v1",
                 "value": readiness})
    _write(session, dimensions, rows)
    ready = sum(item["ready"] is True for item in readiness["months"].values())
    return len(rows), {"ready_periods": ready, "incomplete_periods": len(readiness["months"]) - ready}


def _monthly_lines(session, store, month):
    """Freeze lines from the same protected/current authority as sparse aggregates."""
    from ..models import SettlementStatement, SettlementStatementLine, SettlementStatementEntry
    from apps.worker.protected_billing_authority import protected_statement_condition, validate_protected_authority
    from apps.worker.settlement import _sparse_authority_relation

    validate_protected_authority(session, (month,))
    formal = list(session.scalars(select(SettlementStatement).where(
        SettlementStatement.is_current.is_(True), SettlementStatement.statement_month == month)))
    headers = {row.store_id: {
        "statement_id": row.statement_id,
        "statement_status": {1: "GENERATING", 2: "PENDING_CONFIRMATION", 3: "CONFIRMED", 4: "LOCKED"}[row.statement_status],
        "confirmed_at": row.confirmed_at, "locked_at": row.locked_at, "lock_version": row.lock_version,
    } for row in formal}
    protected = dict(session.execute(select(SettlementStatement.statement_id, SettlementStatement.store_id).where(
        SettlementStatement.is_current.is_(True), SettlementStatement.statement_month == month,
        protected_statement_condition(SettlementStatement),
    )).all())
    source = _sparse_authority_relation((month,))
    # The relation also supplies all/type/scope rollups. Lines use exactly one
    # original source dimension; counting those rollups would multiply money.
    exact = and_(source.c.product_scope == source.c.source_product_scope,
                 source.c.product_type == source.c.source_product_type)
    is_original = source.c.source_kind == "result"
    is_adjustment = source.c.source_kind == "adjustment"
    original_base = func.sum(case((is_original, source.c.base_amount_cent), else_=0))
    adjustment_base = func.sum(case((is_adjustment, source.c.base_amount_cent), else_=0))
    original_fee = func.sum(case((is_original, source.c.fee_amount_cent), else_=0))
    adjustment_fee = func.sum(case((is_adjustment, source.c.fee_amount_cent), else_=0))
    preview = session.execute(select(
        source.c.store_id, literal(None).label("statement_line_id"), source.c.fee_direction,
        source.c.product_scope, source.c.product_type,
        func.sum(case((is_original, 1), else_=0)).label("original_entry_count"),
        func.sum(case((is_adjustment, 1), else_=0)).label("adjustment_entry_count"),
        original_base.label("original_base_cent"), adjustment_base.label("adjustment_base_cent"),
        (original_base + adjustment_base).label("net_base_cent"),
        original_fee.label("original_fee_cent"), adjustment_fee.label("adjustment_fee_cent"),
        (original_fee + adjustment_fee).label("net_fee_cent"),
    ).where(exact).group_by(source.c.store_id, source.c.fee_direction, source.c.product_scope, source.c.product_type)).mappings()
    fields = ("statement_line_id", "fee_direction", "product_scope", "product_type",
              "original_entry_count", "adjustment_entry_count", "original_base_cent",
              "adjustment_base_cent", "net_base_cent", "original_fee_cent", "adjustment_fee_cent", "net_fee_cent")
    frozen_lines = [] if not protected else session.execute(select(
        SettlementStatementLine.statement_id, *(getattr(SettlementStatementLine, key) for key in fields)
    ).where(SettlementStatementLine.statement_id.in_(protected))).mappings()
    line_entry = SettlementStatementEntry.__table__.alias("authority_rate_entry")
    rates_query = select(
        source.c.store_id, source.c.fee_direction, source.c.product_scope, source.c.product_type,
        source.c.source_fee_rate, source.c.source_rule_version,
        line_entry.c.statement_line_id,
    ).outerjoin(line_entry, line_entry.c.statement_entry_id == source.c.frozen_entry_id).where(exact).distinct()
    rate_groups = {}
    for row in session.execute(rates_query).mappings():
        key = (row["store_id"], row["fee_direction"], row["product_scope"], row["product_type"], row["statement_line_id"])
        rates, versions = rate_groups.setdefault(key, (set(), set()))
        if row["source_fee_rate"] is not None:
            rates.add(store._format_rate(row["source_fee_rate"]))
        if row["source_rule_version"]:
            versions.add(str(row["source_rule_version"]))
    lines_by_store = {}
    for row in preview:
        if row["store_id"] and row["store_id"] not in set(protected.values()):
            lines_by_store.setdefault(row["store_id"], []).append(dict(row))
    for raw in frozen_lines:
        row = dict(raw)
        row["store_id"] = protected[row.pop("statement_id")]
        lines_by_store.setdefault(row["store_id"], []).append(row)
    for store_id, lines in lines_by_store.items():
        for line in lines:
            key = (store_id, line["fee_direction"], line["product_scope"], line["product_type"], line["statement_line_id"])
            rates, versions = rate_groups.get(key, (set(), set()))
            line.update(min_fee_rate=min(rates) if rates else None, max_fee_rate=max(rates) if rates else None,
                rule_version_count=len(versions), fee_rates=sorted(rates), rule_versions=sorted(versions))
            line["fee_direction"] = "PROMOTION" if line["fee_direction"] == 1 else "MANAGEMENT"
            line.pop("store_id", None)
        lines.sort(key=lambda line: (line["fee_direction"] == "MANAGEMENT", line["product_scope"], line["product_type"]))
    return headers, lines_by_store

def build_settlement(session: Session, publication_id: str, cutoff: datetime) -> dict:
    """Freeze resolved ranking partitions and monthly display facts; never commit."""
    store, months, selectable_months = _source_context(session, cutoff)
    readiness = period_readiness.capture(session, cutoff)
    ranking_count = monthly_count = 0
    uncovered_ranking_rows = uncovered_monthly_rows = 0
    preserved_store_months = 0
    preserve_cumulative: set[str] = set()
    classify_types = commission_types.has_changes(session, months)
    store_names = {row["store_id"]: row["store_name"] for row in store.list_stores(scope_store_ids=None)} if classify_types else {}
    for month in months:
        close_entry = period_readiness.monthly_close_entry(readiness, month)
        published_stores = set(close_entry["published_store_ids"]) if close_entry is not None else None
        if store._pinned_aggregate_generation() is None:
            source, condition, params = ("agg_store_monthly_settlement AS source",
                "source.month = :month", {"month": month})
        else:
            source, condition, params = store._monthly_source_spec(month=month)
        source_rows = {} if source is None else {
            (row["store_id"], row["product_scope"], row["product_type"]): dict(row)
            for row in session.execute(text("SELECT source.* "
                f"FROM {source} WHERE {condition}"), params).mappings()}
        classify_month = classify_types and close_entry is None
        monthly_classified = commission_types.partitions(session, (month,)) if classify_month else []
        if published_stores is not None:
            source_rows = {key: value for key, value in source_rows.items() if key[0] in published_stores}
            monthly_classified = [row for row in monthly_classified if row["store_id"] in published_stores]
        monthly_totals = _commission_totals_by_store(monthly_classified)
        # A known SKU on one row does not establish complete store coverage.
        # Keep the whole original partition when the exact rows cannot explain
        # its totals. For cumulative ranks, every contributing month must pass.
        preserve_month = {store_id for store_id, _, _ in source_rows
            if not _same_commission_totals(source_rows.get((store_id, "all", "all")),
            monthly_totals.get(store_id), MONTH_METRICS[:-1])} if classify_month else set()
        if month >= FORMAL_START:
            preserve_cumulative.update(preserve_month)
        for period_type in (1, 2):
            if store._pinned_aggregate_generation() is None:
                source, condition, params = ("agg_store_ranking AS source",
                    "source.period_type = :type AND source.period_key = :month",
                    {"type": period_type, "month": month})
            else:
                source, condition, params = store._ranking_source_spec(
                    period_type=period_type, period_key=month)
            if source is None:
                continue
            if period_type == 1:
                classified, totals, preserve = monthly_classified, monthly_totals, preserve_month
            else:
                selected_months = tuple(key for key in months if FORMAL_START <= key <= month)
                classified = commission_types.partitions(session, selected_months) if classify_types else []
                totals, preserve = _commission_totals_by_store(classified), preserve_cumulative
            classified_stores = totals.keys() - preserve
            columns = ("store_id", "store_name", "product_scope", "product_type", *RANK_METRICS)
            order = " ORDER BY source.store_id" if classify_types else ""
            rows = session.execute(text(
                f"SELECT {', '.join('source.' + key for key in columns)} "
                f"FROM {source} WHERE {condition}{order}"), params).mappings()
            batch = []
            for store_id, group in groupby(rows, key=lambda row: row["store_id"]):
                old_rows = list(group)
                if period_type == 1 and published_stores is not None and store_id not in published_stores:
                    continue
                if classify_types:
                    baseline = next((row for row in old_rows
                        if (row["product_scope"], row["product_type"]) == ("all", "all")), None)
                    if store_id in classified_stores and _same_commission_totals(
                        baseline, totals[store_id], RANK_METRICS,
                    ):
                        continue
                    classified_stores.discard(store_id)
                    if period_type == 1:
                        preserve_month.add(store_id)
                        if month >= FORMAL_START:
                            preserve_cumulative.add(store_id)
                    uncovered_ranking_rows += len(old_rows)
                for row in old_rows:
                    batch.append({"publication_id": publication_id, "period_type": period_type,
                                  "period_key": month, **dict(row)})
                    if len(batch) == 500:
                        _write(session, ranking, batch)
                        ranking_count += len(batch)
                        batch = []
            _write(session, ranking, batch)
            ranking_count += len(batch)
            if classify_types:
                typed_rows = [{"publication_id": publication_id, "period_type": period_type,
                    "period_key": month, "store_id": row["store_id"],
                    "store_name": store_names.get(row["store_id"], row["store_id"]),
                    "product_scope": row["product_scope"], "product_type": row["product_type"],
                    **{key: int(row[key]) for key in RANK_METRICS}}
                    for row in classified if row["store_id"] in classified_stores]
                _write(session, ranking, typed_rows)
                ranking_count += len(typed_rows)
        classified_stores = monthly_totals.keys() - preserve_month
        if classify_types:
            source_rows = {key: value for key, value in source_rows.items() if key[0] not in classified_stores}
            uncovered_monthly_rows += len(source_rows)
            preserved_store_months += len(preserve_month)
            source_rows.update({(row["store_id"], row["product_scope"], row["product_type"]): dict(row)
                for row in monthly_classified if row["store_id"] in classified_stores})
        keys = set(source_rows)
        headers, lines_by_store = _monthly_lines(session, store, month)
        if classified_stores:
            lines_by_store.update({store_id: lines
                for store_id, lines in commission_types.lines(session, month, store).items()
                if store_id in classified_stores})
        if published_stores is not None:
            headers = {key: value for key, value in headers.items() if key in published_stores}
            lines_by_store = {key: value for key, value in lines_by_store.items() if key in published_stores}
        from apps.worker.protected_billing_authority import protected_statement_condition
        from ..models import SettlementStatement
        protected_statement_ids = set(session.scalars(select(SettlementStatement.statement_id).where(
            SettlementStatement.is_current.is_(True), SettlementStatement.statement_month == month, protected_statement_condition(SettlementStatement),
        )))
        keys.update((store_id, "all", "all") for store_id in headers)
        for store_id, lines in lines_by_store.items():
            for line in lines:
                keys.update((store_id, scope, product_type)
                    for scope in {"all", line["product_scope"]}
                    for product_type in {"all", line["product_type"]})
        batch = []
        for store_id, product_scope, product_type in sorted(keys):
            statement = headers.get(store_id)
            lines = [line for line in lines_by_store.get(store_id, [])
                if (product_scope == "all" or line["product_scope"] == product_scope)
                and (product_type == "all" or line["product_type"] == product_type)]
            values = source_rows.get((store_id, product_scope, product_type), {})
            metrics = {key: int(values.get(key) or 0) for key in MONTH_METRICS}
            if statement and statement["statement_id"] in protected_statement_ids:
                for direction in ("PROMOTION", "MANAGEMENT"):
                    selected = [line for line in lines if line["fee_direction"] == direction]
                    for target, field in (("base_cent", "net_base_cent"),
                            ("original_fee_cent", "original_fee_cent"),
                            ("adjustment_fee_cent", "adjustment_fee_cent"),
                            ("net_fee_cent", "net_fee_cent")):
                        metrics[f"{direction.lower()}_{target}"] = sum(line[field] for line in selected)
            metrics["net_settlement_reference_cent"] = metrics["promotion_net_fee_cent"] - metrics["management_net_fee_cent"]
            batch.append({"publication_id": publication_id, "month": month,
                "store_id": store_id, "product_scope": product_scope,
                "product_type": product_type,
                **metrics,
                "statement": _json_value(statement),
                "lines": _json_value(lines)})
        _write(session, monthly, batch)
        monthly_count += len(batch)
    reporting_types = None
    if classify_types:
        reporting_types = ["all", *sorted(set(session.scalars(select(monthly.c.product_type).where(
            monthly.c.publication_id == publication_id, monthly.c.product_type != "all"))))]
    dimension_count, period_stats = _build_dimensions(session, publication_id, store, selectable_months, cutoff,
        product_types=reporting_types, readiness=readiness)
    trial_rows = fee_trial.build(session, publication_id, months, readiness)
    commission_rows = commission_monthly.build(session, publication_id, months, readiness)
    return {"row_count": ranking_count + monthly_count + dimension_count + trial_rows + commission_rows,
            "trial_rows": trial_rows, "monthly_commission_rows": commission_rows,
            "commission_types_reclassified": classify_types,
            "commission_type_coverage": commission_types.coverage(session, months),
            "commission_type_preserved_store_months": preserved_store_months,
            "legacy_uncovered_ranking_rows": uncovered_ranking_rows,
            "legacy_uncovered_monthly_rows": uncovered_monthly_rows,
            "ranking_rows": ranking_count, "monthly_rows": monthly_count,
            "source_generation_id": store._pinned_aggregate_generation(), "data_as_of": None, **period_stats}


def _commission_totals_by_store(rows):
    return {row["store_id"]: row for row in rows
        if row["store_id"] and (row["product_scope"], row["product_type"]) == ("all", "all")}


def _same_commission_totals(baseline, classified, metrics) -> bool:
    return baseline is not None and classified is not None and all(
        int(baseline.get(key) or 0) == int(classified[key]) for key in metrics)


def _finance_display_context(session, *, store_ids=None, invoice_ids=None):
    from ..models import DimStore, InvoiceStatusEvent, StoreFinanceProfile

    names_query = select(DimStore.store_id, DimStore.store_name)
    profiles_query = select(StoreFinanceProfile).where(StoreFinanceProfile.is_current.is_(True))
    if store_ids is not None:
        names_query = names_query.where(DimStore.store_id.in_(store_ids))
        profiles_query = profiles_query.where(StoreFinanceProfile.store_id.in_(store_ids))
    names = dict(session.execute(names_query).all())
    profiles = list(session.scalars(profiles_query))
    saps, effective, candidates = {}, {}, {}
    for profile in profiles:
        if not profile.is_tombstone:
            saps.setdefault(profile.store_id, []).append(profile.sap_code)
        if profile.profile_type == 1:
            effective[profile.store_id] = None if profile.is_tombstone else profile.sap_code
        elif not profile.is_tombstone and profile.sap_code is not None:
            candidates.setdefault(profile.store_id, []).append(profile)
    for store_id, rows in candidates.items():
        if store_id not in effective:
            effective[store_id] = max(rows, key=lambda row: (row.version_no, row.updated_at)).sap_code
    rejection_reasons = {}
    rejections_query = select(InvoiceStatusEvent.invoice_id, InvoiceStatusEvent.result_reason).where(
        InvoiceStatusEvent.to_status == 4)
    if invoice_ids is not None:
        rejections_query = rejections_query.where(InvoiceStatusEvent.invoice_id.in_(invoice_ids))
    for row in session.execute(rejections_query.order_by(
        InvoiceStatusEvent.occurred_at.desc(), InvoiceStatusEvent.event_id.desc())):
        rejection_reasons.setdefault(row.invoice_id, row.result_reason)
    return {"names": names, "search_saps": saps, "effective_saps": effective, "rejections": rejection_reasons}


def _search_text(context, statement, item):
    return "\n".join(str(value or "").lower() for value in (
        statement.store_id, statement.store_name_snapshot, statement.sap_code_snapshot,
        item.get("invoice_number"), context["names"].get(statement.store_id),
        *context["search_saps"].get(statement.store_id, [])))


def _formal_invoice_item(source, direction, invoice, allocation, statement, confirmations, context,
                         *, invoice_ready=False):
    code = 1 if direction == "PROMOTION" else 2
    confirmation = confirmations.get((statement.statement_id, code))
    confirmed = confirmation is not None
    if invoice is not None:
        item = source._promotion_invoice_item(invoice, allocation) if code == 1 else {
            **source._management_invoice_item(invoice), "status": "APPROVED_SETTLED"}
    else:
        item = {"invoice_id": None, "store_id": statement.store_id,
            "statement_id": statement.statement_id, "statement_month": statement.statement_month,
            "fee_direction": direction, "version_no": None, "is_current": None,
            "invoice_number": None, "invoice_date": None, "invoice_amount_cent": None,
            "status": "PENDING_INVOICE", "registered_at": None}
        item.update({"settlement_batch_month": None, "allocated_amount_cent": 0} if code == 1 else {
            "source_type": None, "import_batch_id": None, "factory_deduction_date": None,
            "factory_deduction_amount_cent": None, "settled_at": None})
    item.update(processing_status="SUBMITTED" if invoice is not None else
        "PENDING_SUBMISSION" if invoice_ready else "NOT_INVOICEABLE",
        store_name=statement.store_name_snapshot,
        effective_sap_code=context["effective_saps"].get(statement.store_id),
        statement_amount_cent=getattr(statement, f"{direction.lower()}_net_fee_cent"),
        confirmed_amount_cent=confirmation.confirmed_amount_cent if confirmed else None)
    if code == 1:
        item["rejection_reason"] = context["rejections"].get(invoice.invoice_id) if invoice else None
    return item


def build_finance(session: Session, publication_id: str, cutoff: datetime) -> dict:
    """Freeze finance display rows and pre-evaluated carry-forward amounts."""
    from ..models import (
        InvoiceRecord, PromotionInvoice, PromotionInvoiceAllocation,
        SettlementStatement, SettlementStatementConfirmation, SettlementStatementVisibility,
    )
    from ..routes import dashboard as source

    store, months, selectable_months = _source_context(session, cutoff)
    readiness = period_readiness.capture(session, cutoff)
    final_month = months[-1]
    statement_rows = list(session.scalars(select(SettlementStatement).where(
        SettlementStatement.is_current.is_(True))))
    close_statements = {row.statement_id for row in statement_rows
        if period_readiness.monthly_close_entry(readiness, row.statement_month) is not None}
    if close_statements:
        visible = set(session.scalars(select(SettlementStatement.statement_id).where(
            SettlementStatement.statement_id.in_(close_statements),
            or_(period_readiness.signed_legacy_statement_condition(SettlementStatement),
                and_(SettlementStatement.monthly_close_input_sha256.is_not(None),
                     select(SettlementStatementVisibility.statement_id).where(
                         SettlementStatementVisibility.statement_id == SettlementStatement.statement_id,
                     ).exists())),
        )))
        statement_rows = [row for row in statement_rows
            if row.statement_id not in close_statements or row.statement_id in visible]
    visible_current_ids = {row.statement_id for row in statement_rows}

    def approved_visible(statement_id, month):
        return period_readiness.monthly_close_entry(readiness, month) is None or statement_id in visible_current_ids
    confirmations = {(row.statement_id, row.fee_direction): row for row in session.scalars(
        select(SettlementStatementConfirmation).where(
            SettlementStatementConfirmation.confirmation_status == 1))}
    display_context = _finance_display_context(session)
    totals = {}
    for statement in statement_rows:
        for direction, code in (("PROMOTION", 1), ("MANAGEMENT", 2)):
            confirmation = confirmations.get((statement.statement_id, code))
            totals[statement.statement_id, direction] = {
                "publication_id": publication_id, "statement_id": statement.statement_id,
                "fee_direction": direction, "store_id": statement.store_id,
                "month": statement.statement_month,
                "amount_cent": int(getattr(statement, f"{direction.lower()}_net_fee_cent") or 0),
                "confirmed_cent": int(confirmation.confirmed_amount_cent or 0) if confirmation else 0,
                "issued_cent": 0, "settled_cent": 0,
            }
    allocations = session.execute(select(PromotionInvoiceAllocation, PromotionInvoice).join(
        PromotionInvoice, PromotionInvoice.invoice_id == PromotionInvoiceAllocation.invoice_id
    ).where(PromotionInvoiceAllocation.is_current.is_(True),
            PromotionInvoice.is_current.is_(True), PromotionInvoice.is_tombstone.is_(False)))
    for allocation, invoice in allocations:
        if invoice.invoice_status in (2, 3) and approved_visible(allocation.statement_id, allocation.statement_month):
            # An effective store/month allocation can outlive the statement
            # version it references. Retain that identity for row-filter parity,
            # while current statements alone contribute statement/confirmed fees.
            values = totals.setdefault((allocation.statement_id, "PROMOTION"), {
                "publication_id": publication_id, "statement_id": allocation.statement_id,
                "fee_direction": "PROMOTION", "store_id": allocation.store_id,
                "month": allocation.statement_month, "amount_cent": 0, "confirmed_cent": 0,
                "issued_cent": 0, "settled_cent": 0,
            })
            values["issued_cent"] += int(allocation.allocated_amount_cent)
            if invoice.invoice_status == 3:
                values["settled_cent"] += int(allocation.allocated_amount_cent)
    for invoice in session.scalars(select(InvoiceRecord).where(
        InvoiceRecord.is_current.is_(True), InvoiceRecord.is_tombstone.is_(False),
        InvoiceRecord.fee_direction == 2, InvoiceRecord.invoice_status == 3)):
        values = totals.get((invoice.statement_id, "MANAGEMENT"))
        if values is not None:
            values["issued_cent"] += int(invoice.invoice_amount_cent)
            values["settled_cent"] += int(invoice.invoice_amount_cent)
    _write(session, statements, list(totals.values()))
    collection_rows = []
    position = 0
    for direction in ("PROMOTION", "MANAGEMENT"):
        query = source._finance_unbilled_projection_query(store, month=final_month,
            metric_scope="CUMULATIVE", store_id=None, q=None,
            invoice_status=None, scope_store_ids=None)
        for row in session.execute(query):
            if period_readiness.monthly_close_entry(readiness, row.month) is not None:
                continue
            item = {"invoice_id": None, "statement_id": None, "store_id": row.store_id,
                "store_name": row.store_name or row.store_id, "statement_month": row.month,
                "fee_direction": direction, "processing_status": "PENDING_STATEMENT",
                "status": "PENDING_INVOICE", "invoice_number": None, "invoice_date": None,
                "invoice_amount_cent": None, "confirmed_amount_cent": None, "registered_at": None,
                "settlement_batch_month": None, "rejection_reason": None,
                "effective_sap_code": display_context["effective_saps"].get(row.store_id),
                "statement_amount_cent": int(getattr(row, f"{direction.lower()}_net_fee_cent") or 0)}
            position += 1
            collection_rows.append({"publication_id": publication_id, "position": position,
                "fee_direction": direction, "store_id": row.store_id, "month": row.month,
                "statement_id": None, "status_code": None, "confirmed": False,
                "is_history": False, "is_projection": True,
                "search_text": "\n".join(str(value or "").lower() for value in (
                    row.store_id, row.store_name, *display_context["search_saps"].get(row.store_id, []))),
                "amount_cent": item["statement_amount_cent"], "item": _json_value(item)})
        # Cumulative excludes test history, while an explicit monthly lookup
        # retains its existing pre-formal statement contract.
        periods = [("CUMULATIVE", final_month), *[("MONTH", month) for month in months if month < FORMAL_START]]
        queries = [(False, source._promotion_finance_collection_query(session, month=month,
            metric_scope=metric_scope, store_id=None, q=None, invoice_status=None))
            for metric_scope, month in periods] if direction == "PROMOTION" else [
                (history, source._management_invoice_collection_query(session, month=month,
                    metric_scope=metric_scope, store_id=None, q=None, invoice_status=None,
                    include_history=history)) for history in (False, True) for metric_scope, month in periods]
        for history, query in queries:
            for row in session.execute(query):
                if direction == "PROMOTION":
                    invoice, allocation, statement = row
                else:
                    invoice, statement = row
                    allocation = None
                if not approved_visible(statement.statement_id, statement.statement_month):
                    continue
                item = _formal_invoice_item(source, direction, invoice, allocation, statement,
                    confirmations, display_context)
                position += 1
                collection_rows.append({"publication_id": publication_id, "position": position,
                    "fee_direction": direction, "store_id": statement.store_id,
                    "month": statement.statement_month, "statement_id": statement.statement_id,
                    "status_code": invoice.invoice_status if invoice else None,
                    "confirmed": (statement.statement_id, 1 if direction == "PROMOTION" else 2) in confirmations,
                    "is_history": history, "is_projection": False,
                    "search_text": _search_text(display_context, statement, item),
                    "amount_cent": item["statement_amount_cent"], "item": _json_value(item)})
    _write(session, invoices, collection_rows)
    pending_rows, member_rows = [], []
    _, groups = source._promotion_invoice_carryforward_projection(session)
    for group in groups:
        if (period_readiness.monthly_close_entry(readiness, group["closing_month"]) is not None
                and not set(group["required_statement_ids"]).issubset(visible_current_ids)):
            continue
        position += 1
        pending_rows.append({"publication_id": publication_id, "position": position,
            "fee_direction": "PROMOTION", "store_id": group["store_id"],
            "as_of_month": "", "month": group["closing_month"],
            "amount_cent": int(group["invoiceable_amount_cent"])})
        member_rows.extend({"publication_id": publication_id, "position": position,
            "statement_id": statement_id} for statement_id in group["required_statement_ids"])
    for month in months:
        periods, _ = source._management_invoiceable_projection(session, through_month=month)
        for period in periods:
            if not approved_visible(period["statement_id"], period["statement_month"]):
                continue
            position += 1
            pending_rows.append({"publication_id": publication_id, "position": position,
                "fee_direction": "MANAGEMENT", "store_id": period["store_id"],
                "as_of_month": month, "month": period["statement_month"],
                "amount_cent": int(period["invoiceable_amount_cent"])})
            member_rows.append({"publication_id": publication_id, "position": position,
                "statement_id": period["statement_id"]})
    _write(session, pending, pending_rows)
    _write(session, pending_members, member_rows)
    dimension_count, period_stats = _build_dimensions(session, publication_id, store, selectable_months, cutoff,
        readiness=readiness)
    return {"row_count": len(totals) + len(collection_rows) + len(pending_rows) + dimension_count,
            "invoice_rows": len(collection_rows), "statement_rows": len(totals),
            "pending_rows": len(pending_rows), "data_as_of": None, **period_stats}


def build(session: Session, publication_id: str, cutoff: datetime) -> dict:
    """Compatibility alias for settlement; modules have separate publication IDs."""
    return build_settlement(session, publication_id, cutoff)


def _scope(table, scope_store_ids):
    return [] if scope_store_ids is None else [table.c.store_id.in_(tuple(scope_store_ids))]


def _period_snapshot(session, publication_id):
    return session.scalar(select(dimensions.c.value).where(
        dimensions.c.publication_id == publication_id,
        dimensions.c.kind == "period_readiness", dimensions.c.key == "v1"))


def _require_period(session, publication_id, month, *, cumulative=False, store_id=None, scope_store_ids=None):
    return period_readiness.require(_period_snapshot(session, publication_id), month, cumulative=cumulative,
                                    store_id=store_id, scope_store_ids=scope_store_ids)


def monthly_detail_statement_ids(session, publication_id: str, month: str, *,
                                  store_id: str | None, scope_store_ids: tuple[str, ...] | None) -> tuple[str, ...]:
    """Pin all detail/export rows to the same certified bill versions as amounts."""
    _require_period(session, publication_id, month, store_id=store_id, scope_store_ids=scope_store_ids)
    statement_id = monthly.c.statement["statement_id"].as_string()
    conditions = [monthly.c.publication_id == publication_id, monthly.c.month == month,
        monthly.c.product_scope == "all", monthly.c.product_type == "all",
        statement_id.is_not(None), *_scope(monthly, scope_store_ids)]
    if store_id is not None:
        conditions.append(monthly.c.store_id == store_id)
    return tuple(session.scalars(select(statement_id).where(*conditions).order_by(statement_id)))


def read_filters(session: Session, publication_id: str, module: str = "settlement",
                 *, scope_store_ids: tuple[str, ...] | None = None,
                 include_calculated: bool = False) -> dict:
    """Read frozen selector dimensions, filtered by current store authorization."""
    values = session.scalar(select(dimensions.c.value).where(
        dimensions.c.publication_id == publication_id,
        dimensions.c.kind == "filters", dimensions.c.key == "all")) or {}
    conditions = [dimensions.c.publication_id == publication_id, dimensions.c.kind == "store"]
    if scope_store_ids is not None:
        conditions.append(dimensions.c.key.in_(scope_store_ids))
    stores = list(session.scalars(select(dimensions.c.value).where(*conditions)))
    readiness = _period_snapshot(session, publication_id)
    product_types = _published_product_types(
        session, publication_id, values.get("product_types", []), scope_store_ids=scope_store_ids)
    if include_calculated:
        facts = fee_trial.rows
        options = session.execute(select(facts.c.month, facts.c.product_type).where(
            *_calculated_promotion_conditions(publication_id, scope_store_ids),
        ).distinct()).all()
        calculated_months = {month for month, _ in options}
        values = {
            **values,
            "statement_months": sorted(set(values.get("statement_months", [])) | calculated_months, reverse=True),
            "calculated_promotion_months": sorted(calculated_months, reverse=True),
        }
        product_types = ["all", *sorted((set(product_types) | {kind for _, kind in options if kind}) - {"all"})]
    return {**values, "product_scopes": ["all"], "product_scope_type_map": {},
        "product_types": product_types,
        "period_readiness": period_readiness.public_period_snapshot(readiness, scope_store_ids),
        "stores": sorted(stores, key=lambda item: (item["store_name"], item["store_id"]))}


def _published_product_types(session, publication_id, available_types, *, scope_store_ids=None):
    """Keep historical types selectable using only this publication's facts."""
    # Catalog choices are global. Restricted callers must derive their options
    # entirely from facts in their current store scope, including an empty one.
    types = set(available_types or ()) if scope_store_ids is None else set()
    if scope_store_ids is not None and not scope_store_ids:
        return ["all"]
    for table in (ranking, monthly):
        types.update(session.scalars(select(table.c.product_type).where(
            table.c.publication_id == publication_id, *_scope(table, scope_store_ids)).distinct()))
    return ["all", *sorted(value for value in types if value and value != "all")]


def _ranking_conditions(publication_id, filters):
    conditions = [ranking.c.publication_id == publication_id,
        ranking.c.product_scope == "all",
        ranking.c.product_type == (filters.get("product_type") or "all")]
    # Scope applies even if a caller accidentally labels this GLOBAL.
    conditions += _scope(ranking, filters.get("scope_store_ids"))
    if (filters.get("q") or "").strip():
        conditions.append(func.lower(ranking.c.store_name).contains(filters["q"].strip().lower()))
    return conditions


def _has_source_generation(session, publication_id):
    value = session.scalar(select(dimensions.c.value).where(
        dimensions.c.publication_id == publication_id,
        dimensions.c.kind == "source", dimensions.c.key == "settlement")) or {}
    return value.get("has_generation", False)


def read_store_ranking(session: Session, publication_id: str, filters: dict[str, Any]) -> dict:
    """Filter, sum and sort frozen ranking rows within the caller's current scope."""
    period_type = filters.get("period_type", "MONTHLY")
    month = filters["period_key"]
    basis = filters.get("ranking_basis")
    availability = _require_period(session, publication_id, month,
        cumulative=period_type == "CUMULATIVE" or basis in {
            "SALES_AMOUNT_CUMULATIVE", "VERIFIED_AMOUNT_CUMULATIVE", "PROMOTION_FEE_CUMULATIVE"},
        scope_store_ids=filters.get("scope_store_ids"))
    conditions = _ranking_conditions(publication_id, filters)
    page, page_size = filters.get("page", 1), filters.get("page_size", 20)
    extra = {}
    unavailable_metrics = set()
    metric_columns = {key: func.coalesce(func.sum(ranking.c[key]), 0).label(key)
                      for key in RANK_METRICS}
    if basis:
        extra = {"ranking_basis": basis}
        conditions += [ranking.c.period_key == month, month >= FORMAL_START]
        specs = {
            "sales_order_count_cumulative": (2, "sales_order_count"),
            "sales_amount_cumulative_cent": (2, "sales_amount_cent"),
            "verified_order_count_cumulative": (2, "verified_order_count"),
            "verified_amount_cumulative_cent": (2, "verified_amount_cent"),
            "promotion_month_fee_cent": (1, "promotion_net_fee_cent"),
            "promotion_cumulative_fee_cent": (2, "promotion_net_fee_cent"),
            "management_month_fee_cent": (1, "management_net_fee_cent"),
            "management_cumulative_fee_cent": (2, "management_net_fee_cent"),
            "net_settlement_reference_month_cent": (1, "net_settlement_reference_cent"),
            "net_settlement_reference_cumulative_cent": (2, "net_settlement_reference_cent"),
        }
        metric_columns = {key: func.coalesce(func.sum(case(
            (ranking.c.period_type == period, ranking.c[column]), else_=0)), 0).label(key)
            for key, (period, column) in specs.items()}
        aliases = {
            "sales_order_count": "sales_order_count_cumulative",
            "sales_amount_cent": "sales_amount_cumulative_cent",
            "verified_order_count": "verified_order_count_cumulative",
            "verified_amount_cent": "verified_amount_cumulative_cent",
            **{key: prefix + ("cumulative" if period_type == "CUMULATIVE" else "month") + suffix
               for key, prefix, suffix in (
                   ("promotion_net_fee_cent", "promotion_", "_fee_cent"),
                   ("management_net_fee_cent", "management_", "_fee_cent"),
                   ("net_settlement_reference_cent", "net_settlement_reference_", "_cent"))},
        }
        metric_columns.update({key: metric_columns[value].label(key) for key, value in aliases.items()})
        if not availability["cumulative_ready"]:
            conditions.append(ranking.c.period_type == 1)
            # Cumulative sales/verified compatibility aliases are unavailable
            # too; only actual monthly fees may remain numeric in this shape.
            unavailable_metrics = {key for key, (period, _) in specs.items() if period == 2}
            unavailable_metrics.update(key for key, value in aliases.items() if value in unavailable_metrics)
        sort_key = {"SALES_AMOUNT_CUMULATIVE": "sales_amount_cumulative_cent",
            "VERIFIED_AMOUNT_CUMULATIVE": "verified_amount_cumulative_cent",
            "PROMOTION_FEE_MONTH": "promotion_month_fee_cent",
            "PROMOTION_FEE_CUMULATIVE": "promotion_cumulative_fee_cent"}[basis]
    else:
        conditions.append(ranking.c.period_type == (2 if period_type == "CUMULATIVE" else 1))
        read_month = month
        if period_type == "CUMULATIVE" and _has_source_generation(session, publication_id):
            read_month = session.scalar(select(func.max(ranking.c.period_key)).where(
                *conditions, ranking.c.period_key >= FORMAL_START, ranking.c.period_key <= month))
        conditions.append(ranking.c.period_key == read_month)
        sort_key = {"SALES_AMOUNT": "sales_amount_cent", "VERIFIED_AMOUNT": "verified_amount_cent",
            "PROMOTION_FEE": "promotion_net_fee_cent", "MANAGEMENT_FEE": "management_net_fee_cent",
            "NET_SETTLEMENT_REFERENCE": "net_settlement_reference_cent"}[filters.get("sort_by", "NET_SETTLEMENT_REFERENCE")]
    grouped = select(ranking.c.store_id, func.max(ranking.c.store_name).label("store_name"),
        *metric_columns.values()).where(*conditions).group_by(ranking.c.store_id).subquery()
    totals = session.execute(select(func.count().label("total"), *(
        func.coalesce(func.sum(grouped.c[key]), 0).label(key) for key in metric_columns
    )).select_from(grouped)).mappings().one()
    order = grouped.c[sort_key].asc() if filters.get("sort_order") == "ASC" else grouped.c[sort_key].desc()
    rows = session.execute(select(grouped).order_by(order, grouped.c.store_id).offset(
        (page - 1) * page_size).limit(page_size)).mappings()

    def metric_value(values, key):
        return None if key in unavailable_metrics else int(values[key])

    return {"period_type": period_type, "period_key": month, **extra,
        "period_availability": availability,
        "product_scope": "all",
        "product_type": filters.get("product_type") or "all",
        "formal_period_start_month": FORMAL_START,
        "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
        "totals": {key: metric_value(totals, key) for key in metric_columns},
        "list": [{"rank": (page - 1) * page_size + index + 1,
                  "store_id": row["store_id"], "store_name": row["store_name"],
                  **{key: metric_value(row, key) for key in metric_columns}}
                 for index, row in enumerate(rows)],
        "total": totals["total"], "page": page, "page_size": page_size}


def _calculated_promotion_conditions(publication_id, scope_store_ids):
    facts = fee_trial.rows
    return [
        facts.c.publication_id == publication_id,
        facts.c.fee_direction == 1,
        facts.c.record_status == "CALCULATED",
        facts.c.store_id.is_not(None),
        facts.c.fee_amount_cent.is_not(None),
        *_scope(facts, scope_store_ids),
    ]


def read_calculated_store_ranking(session: Session, publication_id: str, filters: dict[str, Any]) -> dict | None:
    """Rank known promotion fees from the same publication while formal bills are pending."""
    month = filters["period_key"]
    snapshot = _period_snapshot(session, publication_id)
    close = period_readiness.monthly_close_entry(snapshot, month)
    if close and close["published_store_ids"]:
        return None
    marker = session.scalar(select(dimensions.c.value).where(
        dimensions.c.publication_id == publication_id, dimensions.c.kind == "fee_trial",
        dimensions.c.key == month))
    if not marker or marker.get("schema_version") != 1:
        return None

    scope = filters.get("scope_store_ids")
    product_type = filters.get("product_type") or "all"
    facts = fee_trial.rows
    conditions = [*_calculated_promotion_conditions(publication_id, scope), facts.c.month == month]
    if product_type != "all":
        conditions.append(facts.c.product_type == product_type)
    if filters.get("q"):
        conditions.append(func.lower(facts.c.store_name).contains(filters["q"].lower()))
    grouped = select(
        facts.c.store_id, func.max(facts.c.store_name).label("store_name"),
        func.sum(facts.c.fee_amount_cent).label("promotion_fee_cent"),
    ).where(*conditions).group_by(facts.c.store_id).subquery()
    count, amount = session.execute(select(
        func.count(), func.sum(grouped.c.promotion_fee_cent),
    ).select_from(grouped)).one()
    page, page_size = filters["page"], filters["page_size"]
    offset = (page - 1) * page_size
    order = grouped.c.promotion_fee_cent
    order = order.asc() if filters.get("sort_order") == "ASC" else order.desc()
    store_rows = session.execute(select(grouped).order_by(
        order, grouped.c.store_id,
    ).offset(offset).limit(page_size)).mappings()
    unknown = dict.fromkeys((*RANK_METRICS,
        "sales_order_count_cumulative", "sales_amount_cumulative_cent",
        "verified_order_count_cumulative", "verified_amount_cumulative_cent",
        "promotion_cumulative_fee_cent", "management_month_fee_cent",
        "management_cumulative_fee_cent", "net_settlement_reference_month_cent",
        "net_settlement_reference_cumulative_cent"))

    def known_promotion(value):
        fee = int(value) if value is not None else None
        return {**unknown, "promotion_month_fee_cent": fee, "promotion_net_fee_cent": fee}

    return {
        "period_type": "MONTHLY", "period_key": month,
        "ranking_basis": "PROMOTION_FEE_MONTH", "fee_source": "CALCULATED",
        "period_availability": period_readiness.availability(snapshot, month, scope_store_ids=scope),
        "product_scope": "all", "product_type": product_type,
        "formal_period_start_month": FORMAL_START, "scope_mode": "AUTHORIZED",
        "totals": known_promotion(amount),
        "list": [
            {"rank": offset + index, "store_id": row["store_id"],
             "store_name": row["store_name"] or row["store_id"],
             **known_promotion(row["promotion_fee_cent"])}
            for index, row in enumerate(store_rows, start=1)
        ],
        "total": count, "page": page, "page_size": page_size,
    }


def read_monthly_settlement(session: Session, publication_id: str, filters: dict[str, Any]) -> dict:
    """Return frozen operating amounts; routes populate the live statement head."""
    store_id, month = filters["store_id"], filters["month"]
    scope = filters.get("scope_store_ids")
    availability = _require_period(session, publication_id, month, store_id=store_id, scope_store_ids=scope)
    allowed = scope is None or store_id in scope
    row = session.execute(select(monthly).where(monthly.c.publication_id == publication_id,
        monthly.c.store_id == store_id, monthly.c.month == month,
        monthly.c.product_scope == "all",
        monthly.c.product_type == (filters.get("product_type") or "all"), allowed)).mappings().first()
    store = session.scalar(select(dimensions.c.value).where(
        dimensions.c.publication_id == publication_id, dimensions.c.kind == "store",
        dimensions.c.key == store_id, allowed)) or {"store_id": store_id, "store_name": store_id}
    # Cumulative country/region ranking still requires a published full prefix.
    rank_availability = period_readiness.availability(_period_snapshot(session, publication_id), month)
    availability["cumulative_ready"] = rank_availability["cumulative_ready"]
    availability["incomplete_months"] = sorted(set(availability["incomplete_months"])
                                               | set(rank_availability["incomplete_months"]))
    cumulative = read_store_ranking(session, publication_id, {**filters,
        "period_type": "CUMULATIVE", "period_key": month,
        "scope_store_ids": (store_id,) if allowed else ()}) if rank_availability["cumulative_ready"] else None
    has_generation = _has_source_generation(session, publication_id)
    return {"store": store, "month": month, "period_availability": availability,
        "product_scope": "all",
        "product_type": filters.get("product_type") or "all",
        "is_formal_period": month >= FORMAL_START, "statement": None,
        "publication_statement": row["statement"] if row else None,
        "metrics": {key: int(row[key]) if row else 0 for key in MONTH_METRICS},
        "computed_cumulative": {key: (cumulative["totals"][key] if has_generation else 0)
            if cumulative is not None else None
            for key in ("promotion_net_fee_cent", "management_net_fee_cent")},
        "lines": row["lines"] if row else []}


def _period(column, month, metric_scope):
    return and_(column >= FORMAL_START, column <= month) if metric_scope == "CUMULATIVE" else column == month


def read_finance_invoices(session: Session, publication_id: str, *, page: int = 1,
                          page_size: int = 20, **filters: Any) -> dict:
    """Page published bill amounts with current legal finance state."""
    from .finance_live import invoice_query, invoice_items
    _require_period(session, publication_id, filters["month"],
        cumulative=filters.get("metric_scope", "MONTH") == "CUMULATIVE",
        store_id=filters.get("store_id"), scope_store_ids=filters.get("scope_store_ids"))
    query = invoice_query(session, publication_id, **filters)
    total = session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    rows = session.execute(query.offset((page - 1) * page_size).limit(page_size)).mappings()
    items = invoice_items(session, list(rows), filters["fee_direction"])
    return {"list": items, "total": total, "page": page, "page_size": page_size}


def export_finance_invoices(session: Session, publication_id: str, *,
                            limit: int | None = None, **filters: Any) -> list[dict]:
    """Use the same bill universe and current state filters as the list."""
    from .finance_live import invoice_query, invoice_items
    _require_period(session, publication_id, filters["month"],
        cumulative=filters.get("metric_scope", "MONTH") == "CUMULATIVE",
        store_id=filters.get("store_id"), scope_store_ids=filters.get("scope_store_ids"))
    query = invoice_query(session, publication_id, **filters)
    if limit is not None:
        query = query.limit(limit)
    return invoice_items(session, list(session.execute(query).mappings()), filters["fee_direction"])


def read_finance_summary(session: Session, publication_id: str, *, month: str,
                         fee_direction: str, metric_scope: str,
                         store_id: str | None = None, q: str | None = None,
                         invoice_status: int | None = None,
                         scope_store_ids: tuple[str, ...] | None = None) -> dict:
    """Keep published fee amounts while applying current confirmations/invoices."""
    from .finance_live import summary_metrics
    _require_period(session, publication_id, month, cumulative=metric_scope == "CUMULATIVE",
                    store_id=store_id, scope_store_ids=scope_store_ids)
    return summary_metrics(session, publication_id, month=month, fee_direction=fee_direction,
        metric_scope=metric_scope, store_id=store_id, q=q, invoice_status=invoice_status,
        scope_store_ids=scope_store_ids)
