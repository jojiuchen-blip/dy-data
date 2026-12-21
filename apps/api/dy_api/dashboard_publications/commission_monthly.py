"""Publish and read monthly amounts for commission-eligible coupon evidence."""
from __future__ import annotations

from datetime import UTC
from typing import Any

from sqlalchemy import BigInteger, Boolean, Column, ForeignKey, String, Table, and_, case, func, insert, or_, select
from sqlalchemy.orm import Session

from apps.worker.account_qualification import FIRST_MONTH
from apps.worker.collectors.orders import (
    COMMISSION_SALE_CHANNELS, ORDER_SALE_CHANNEL_PATHS, first_order_sale_channel, normalize_sale_channel,
)

from ..models import DimStore, RawDouyinOrder, SettlementFeeResult, SettlementMonthClose
from . import commission_types, fee_trial, period_readiness
from .lifecycle import PublicationError
from .schema import metadata, runs


METRICS = ("sales_commission_base_cent", "verified_commission_base_cent", "promotion_month_fee_cent")
BASIS_COLUMNS = {
    "SALES_BASE_MONTH": "sales_commission_base_cent",
    "VERIFIED_BASE_MONTH": "verified_commission_base_cent",
    "PROMOTION_FEE_MONTH": "promotion_month_fee_cent",
}

rows = Table(
    "dashboard_publication_commission_monthly", metadata,
    Column("publication_id", String(64), ForeignKey("dashboard_publication_runs.id", ondelete="CASCADE"), primary_key=True),
    Column("month", String(7), primary_key=True),
    Column("store_id", String(128), primary_key=True),
    Column("product_type", String(128), primary_key=True),
    Column("is_formal", Boolean, primary_key=True),
    Column("store_name", String(255), nullable=False),
    *(Column(metric, BigInteger, nullable=False) for metric in METRICS),
)


def _authority_rows(session: Session, months: tuple[str, ...]):
    amounts = commission_types.authority(months, include_origin=True)
    order = RawDouyinOrder
    channel_sources = tuple(
        order.raw_payload[tuple(path.split("."))].label(f"source_channel_{index}")
        for index, path in enumerate(ORDER_SALE_CHANNEL_PATHS)
    )
    approved = []
    for month, version_id in session.execute(select(
        SettlementMonthClose.business_month, SettlementMonthClose.qualification_version_id,
    ).where(SettlementMonthClose.business_month.in_(months))):
        if version_id:
            ids = select(SettlementFeeResult.fee_result_id).where(
                SettlementFeeResult.original_business_month == month, fee_trial._stored_trial_basis(version_id),
            )
            approved.append(and_(amounts.c.month == month, amounts.c.original_fee_result_id.in_(ids)))
    statement = select(
        amounts.c.month, amounts.c.verification_month, amounts.c.source_kind, amounts.c.store_id,
        amounts.c.product_type,
        amounts.c.fee_direction, amounts.c.fee_amount_cent, amounts.c.base_amount_cent, amounts.c.frozen_entry_id,
        amounts.c.basis_entry_id, amounts.c.frozen_paid_at, amounts.c.frozen_sale_channel,
        order.pay_time, order.sale_channel_raw, order.sale_channel, *channel_sources,
    ).select_from(amounts).outerjoin(order, order.order_id == amounts.c.order_id).where(
        amounts.c.store_id.is_not(None),
        or_(amounts.c.month < FIRST_MONTH, amounts.c.frozen_entry_id.is_not(None),
            amounts.c.source_kind == "adjustment", *approved),
    )
    return session.execute(statement.execution_options(yield_per=500)).mappings()


def build(session: Session, publication_id: str, months: tuple[str, ...], readiness: dict) -> int:
    """Freeze small store/month/type totals from the existing fee authority."""
    months = tuple(month for month in months if month >= period_readiness.FORMAL_START)
    if not months:
        return 0

    names = dict(session.execute(select(DimStore.store_id, DimStore.store_name)).all())
    close_by_month = {month: period_readiness.monthly_close_entry(readiness, month) for month in months}
    totals: dict[tuple, dict] = {}

    def add_amount(month, row, is_formal, metric, amount):
        if month is None or month < period_readiness.FORMAL_START:
            return
        key = (month, row["store_id"], row["product_type"] or "unknown", is_formal)
        if key not in totals:
            totals[key] = dict(publication_id=publication_id, month=month, store_id=key[1],
                store_name=names.get(key[1]) or key[1], product_type=key[2], is_formal=is_formal,
                **dict.fromkeys(METRICS, 0))
        totals[key][metric] += int(amount or 0)

    with _authority_rows(session, months) as source:
        for row in source:
            if row["frozen_entry_id"] is not None or row["basis_entry_id"] is not None:
                channel = row["frozen_sale_channel"]
                paid_at = row["frozen_paid_at"]
            else:
                channel = first_order_sale_channel(
                    row[f"source_channel_{index}"] for index in range(len(ORDER_SALE_CHANNEL_PATHS))
                )
                if channel is None:
                    channel = first_order_sale_channel((row["sale_channel_raw"], row["sale_channel"]))
                paid_at = row["pay_time"]
            if normalize_sale_channel(channel) not in COMMISSION_SALE_CHANNELS:
                continue
            month = row["month"]
            close = close_by_month[month]
            is_formal = (
                row["frozen_entry_id"] is not None
                or (close is None and (readiness.get("months", {}).get(month) or {}).get("ready") is True)
                or (close is not None and row["store_id"] in close["published_store_ids"])
            )
            if row["fee_direction"] == 1:
                if month >= "2026-12":
                    add_amount(month, row, is_formal, "sales_commission_base_cent", row["base_amount_cent"])
                elif paid_at is not None:
                    paid_at = paid_at if paid_at.tzinfo is not None else paid_at.replace(tzinfo=UTC)
                    paid_month = paid_at.astimezone(period_readiness.SHANGHAI).strftime("%Y-%m")
                    add_amount(paid_month, row, is_formal, "sales_commission_base_cent", row["base_amount_cent"])
                add_amount(month, row, is_formal, "promotion_month_fee_cent", row["fee_amount_cent"])
            elif row["fee_direction"] == 2:
                verify_month = month if month >= "2026-12" else row["verification_month"]
                if verify_month is None and row["source_kind"] == "result":
                    verify_month = month
                add_amount(verify_month, row, is_formal, "verified_commission_base_cent", row["base_amount_cent"])

    batch = list(totals.values())
    for offset in range(0, len(batch), 500):
        session.execute(insert(rows), batch[offset:offset + 500])
    return len(batch)


def _scope(publication_id, scope_store_ids, include_calculated):
    conditions = [rows.c.publication_id == publication_id]
    if scope_store_ids is not None:
        conditions.append(rows.c.store_id.in_(tuple(scope_store_ids)))
    if not include_calculated:
        conditions.append(rows.c.is_formal.is_(True))
    return conditions


def choices(session: Session, publication_id: str, *, scope_store_ids, include_calculated: bool) -> dict[str, list[str]]:
    options = session.execute(select(rows.c.month, rows.c.product_type).where(
        *_scope(publication_id, scope_store_ids, include_calculated),
    ).distinct()).all()
    return {
        "commission_ranking_months": sorted({month for month, _ in options}, reverse=True),
        "commission_ranking_product_types": ["all", *sorted({kind for _, kind in options} - {"all"})],
    }


def read(session: Session, publication_id: str, *, month: str, product_type: str,
         ranking_basis: str, q: str | None, page: int, page_size: int,
         scope_store_ids: tuple[str, ...] | None, include_calculated: bool) -> dict[str, Any]:
    """Sort and filter the frozen projection without reading any business facts."""
    from .finance import _period_snapshot

    build_rows = session.scalar(select(runs.c.stats_json["monthly_commission_rows"].as_integer()).where(
        runs.c.id == publication_id,
    ))
    if build_rows is None:
        raise PublicationError("PUBLICATION_EXPIRED", "所选版本缺少月榜读数，请刷新榜单。", 410)

    snapshot = _period_snapshot(session, publication_id)
    month_facts = ((snapshot or {}).get("months") or {}).get(month) or {}
    close = period_readiness.monthly_close_entry(snapshot, month)
    complete = month_facts.get("ready") is True and (close is None or close["status"] == "complete")
    scoped_month = [*_scope(publication_id, scope_store_ids, True), rows.c.month == month]
    conditions = list(scoped_month)
    has_unpublished = False
    if not include_calculated:
        conditions.append(rows.c.is_formal.is_(True))
        has_unpublished = session.scalar(select(rows.c.store_id).where(
            *scoped_month, rows.c.is_formal.is_(False),
        ).limit(1)) is not None
    if (not complete or has_unpublished) and session.scalar(select(rows.c.store_id).where(*conditions).limit(1)) is None:
        raise PublicationError("PUBLICATION_PERIOD_NOT_READY", f"{month}账期的分佣数据尚未准备完成。", 503)
    if product_type != "all":
        conditions.append(rows.c.product_type == product_type)
    if q:
        conditions.append(func.lower(rows.c.store_name).contains(q.lower(), autoescape=True))
    stores = select(
        rows.c.store_id, func.max(rows.c.store_name).label("store_name"),
        *(func.sum(rows.c[metric]).label(metric) for metric in METRICS),
        func.max(case((rows.c.is_formal.is_(False), 1), else_=0)).label("includes_calculated"),
    ).where(*conditions).group_by(rows.c.store_id).subquery()
    count, includes_calculated, *amounts = session.execute(select(
        func.count(), func.max(stores.c.includes_calculated), *(func.sum(stores.c[metric]) for metric in METRICS),
    ).select_from(stores)).one()
    offset = (page - 1) * page_size
    sort = stores.c[BASIS_COLUMNS[ranking_basis]]
    store_rows = session.execute(select(stores).order_by(sort.desc(), stores.c.store_id)
                                 .offset(offset).limit(page_size)).mappings()
    return {
        "period_key": month, "product_type": product_type, "ranking_basis": ranking_basis,
        "data_status": "READY" if complete and not (has_unpublished or includes_calculated) else "PARTIAL", "scope_mode": "AUTHORIZED",
        "total": count, "page": page, "page_size": page_size,
        "totals": {key: int(value or 0) for key, value in zip(METRICS, amounts)},
        "list": [
            {"rank": offset + index, "store_id": row["store_id"], "store_name": row["store_name"],
             **{metric: int(row[metric] or 0) for metric in METRICS}}
            for index, row in enumerate(store_rows, start=1)
        ],
    }
