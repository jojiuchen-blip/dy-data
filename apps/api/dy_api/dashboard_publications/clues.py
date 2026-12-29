"""Versioned narrow assignment rounds for clue overview analytics."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Index, Integer,
                        String, Table, Text, and_, case, exists, false, func, insert,
                        literal, literal_column, or_, select)
from sqlalchemy.orm import Session

from .metric_scope import aggregate_tasks, report_flags
from .schema import metadata
from .verifications import self_store_verifications
from ..clue_product_scope import scope_predicate

SHANGHAI = ZoneInfo("Asia/Shanghai")
VISIBLE_START = datetime(2026, 9, 1, tzinfo=SHANGHAI)
TASK_FIELDS = ("follow_24h_numerator", "follow_any_numerator", "follow_denominator",
               "verification_numerator", "linked_verification_numerator", "verification_denominator")
rounds = Table(
    "dashboard_publication_clue_rounds", metadata,
    Column("publication_id", String(64), ForeignKey("dashboard_publication_runs.id", ondelete="CASCADE"), primary_key=True),
    Column("assignment_round_id", Text, primary_key=True), Column("order_id", Text, nullable=False),
    Column("assigned_at", DateTime(timezone=True)), Column("assigned_store_id", Text),
    Column("assigned_store_name", Text), Column("order_assigned_store_name", Text),
    Column("assigned_province", Text), Column("assigned_city", Text), Column("product_type", Text),
    Column("is_jingcheng", Boolean, nullable=False), Column("is_headquarters", Boolean, nullable=False),
    Column("lead_status", Text), Column("round_status", Text), Column("store_display_status", Text),
    Column("verified_at", DateTime(timezone=True)), Column("is_self_store_verified", Boolean),
    Column("active_clue", Integer, nullable=False), Column("followed_clue", Integer, nullable=False),
    Column("successful_follow_clue", Integer, nullable=False), Column("self_store_verified_clue", Integer, nullable=False),
    Column("pending_reassign_clue", Integer, nullable=False),
    Column("management_follow_24h", Integer, nullable=False, server_default="0"),
    *(Column(name, Integer, nullable=False, server_default="0") for name in TASK_FIELDS),
    Index("ix_pub_clues_store_date", "publication_id", "assigned_store_id", "assigned_at", "order_id"),
    Index("ix_pub_clues_date_product", "publication_id", "assigned_at", "product_type"),
    Index("ix_pub_clues_order", "publication_id", "order_id"),
)
organizations = Table(
    "dashboard_publication_clue_organizations", metadata,
    Column("publication_id", String(64), ForeignKey("dashboard_publication_runs.id", ondelete="CASCADE"), primary_key=True),
    Column("store_id", Text, primary_key=True), Column("store_name", Text),
    Column("group_name", Text), Column("service_center_name", Text), Column("district_name", Text), Column("area_name", Text),
    Index("ix_pub_clue_org_path", "publication_id", "service_center_name", "district_name", "area_name"),
)
ORG_FIELDS = {"group": ("group_name",), "service_center": ("service_center_name",),
              "district": ("service_center_name", "district_name"),
              "area": ("service_center_name", "district_name", "area_name"), "store": ("store_id",)}


def _bind_time(session, value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if session.get_bind().dialect.name == "sqlite" else value


def current_product_type_sql() -> str:
    """One indexed read expression shared by frozen builds and live queues.

    The caller aliases clue_center_orders as c. All SQL identifiers and literals
    are fixed here; user filters remain separately bound parameters.
    """
    raw_sku = "(SELECT type_order.sku_id FROM raw_douyin_orders type_order WHERE type_order.order_id = c.order_id)"
    valid_type = "LOWER(TRIM(type_rule.product_type)) NOT IN ('', 'all', 'unknown', 'keep')"
    raw_type = f"(SELECT type_rule.product_type FROM dim_sku_product_rules type_rule WHERE type_rule.sku_id = {raw_sku} AND {valid_type})"
    exact_type = f"(SELECT type_rule.product_type FROM dim_sku_product_rules type_rule WHERE type_rule.sku_id = c.product_id AND {valid_type})"
    product_type = f"""(SELECT CASE
        WHEN COUNT(DISTINCT type_rule.product_type) = 1
         AND COUNT(*) = SUM(CASE WHEN {valid_type} THEN 1 ELSE 0 END)
        THEN MIN(type_rule.product_type) END
        FROM dim_sku_product_rules type_rule
        WHERE type_rule.product_id = NULLIF(c.product_id, ''))"""
    return f"""COALESCE(CASE WHEN NULLIF({raw_sku}, '') IS NOT NULL THEN {raw_type}
        WHEN EXISTS (SELECT 1 FROM dim_sku_product_rules type_rule WHERE type_rule.sku_id = c.product_id)
        THEN {exact_type} ELSE {product_type} END, c.product_type)"""


def build(session: Session, publication_id: str, cutoff: datetime) -> dict[str, Any]:
    """Freeze formal rounds and business interpretation without phones or JSON."""
    from ..models import (ClueAssignmentRound, ClueCenterOrder, ClueMasterLead,
                          DimStore, DimStoreOrgAssignment)
    from ..ranking_schema_v1 import org_history
    from .sources import effective_organization_version
    from ..clue_task_metrics import load_clue_task_facts
    from .verifications import build as build_verifications

    from ..clue_daily import DailyRollup, publication_days
    from ..clue_task_metrics_sources import utc

    day = utc(cutoff).astimezone(SHANGHAI).date()
    rollups = publication_days(session, day, cutoff)
    source = ClueAssignmentRound.__table__
    center = ClueCenterOrder.__table__.alias("c")
    lead = ClueMasterLead.__table__
    frozen_type = literal_column(current_product_type_sql())
    membership = frozen_type == "精诚养车"
    headquarters = exists(select(1).select_from(lead).where(lead.c.order_id == source.c.order_id,
        lead.c.lifecycle_status == "active", lead.c.pool_location == "headquarters_pool",
        lead.c.routing_mode.is_(None))).correlate(source)
    current = source.c.assignment_round_id == center.c.current_assignment_round_id
    flag = lambda condition: case((condition, 1), else_=0)
    display = case(
        (center.c.lead_status == "converted", "已核销"), (center.c.lead_status == "refunded", "已退款"),
        (source.c.round_status == "expired_pending_reassign", "超期失效"),
        (source.c.follow_result == "request_store_change", "客户要求换门店"),
        (or_(source.c.round_status == "failed_pending_reassign", source.c.follow_result.in_(["lost", "failed"])), "主动战败"),
        (and_(center.c.lead_status == "active", source.c.round_status == "active_followed"), "已跟进"),
        (and_(center.c.lead_status == "active", source.c.round_status == "active_unfollowed"), "待跟进"), else_="不可跟进")
    query = select(literal(publication_id), source.c.assignment_round_id, source.c.order_id,
        source.c.assigned_at, source.c.assigned_store_id, source.c.assigned_store_name, center.c.assigned_store_name,
        center.c.assigned_province, center.c.assigned_city, frozen_type, func.coalesce(membership, False), headquarters,
        center.c.lead_status, source.c.round_status, display, source.c.verified_at, source.c.is_self_store_verified,
        flag(and_(current, source.c.round_status.in_(["active_unfollowed", "active_followed"]))),
        flag(source.c.is_followed.is_(True)), flag(source.c.is_follow_success.is_(True)),
        flag(and_(source.c.is_follow_success.is_(True), source.c.is_self_store_verified.is_(True))),
        flag(and_(current, or_(center.c.lead_status == "pending_reassign", source.c.round_status.in_(["failed_pending_reassign", "expired_pending_reassign"]))))
    ).select_from(source.outerjoin(center, source.c.order_id == center.c.order_id)).where(
        source.c.execution_mode == "formal", source.c.assigned_at >= _bind_time(session, VISIBLE_START),
        source.c.assigned_at <= _bind_time(session, cutoff), source.c.assigned_store_id.is_not(None),
        source.c.assigned_store_id != "")
    if rollups:
        query = query.add_columns(func.coalesce(source.c.first_sla_expires_at, source.c.expires_at))
    base_columns = [name for name in rounds.c.keys() if name not in TASK_FIELDS and name != "management_follow_24h"]
    row_count = 0
    for batch in session.execute(query.execution_options(yield_per=500)).partitions(500):
        values = [dict(zip(base_columns, row)) for row in batch]
        facts = load_clue_task_facts(session, {row["order_id"] for row in values}, observed_through=cutoff)
        flags = report_flags(facts)
        if rollups:
            DailyRollup.add_batch(rollups, session, values, facts,
                                  {value["assignment_round_id"]: utc(row[-1])
                                   for value, row in zip(values, batch)}, flags)
        frozen = []
        for row in values:
            fact = facts.get(row["assignment_round_id"])
            if fact is None:
                continue
            row.update({field: getattr(fact, field) for field in TASK_FIELDS})
            row.update(flags[row["assignment_round_id"]]._asdict())
            # Keep legacy columns unchanged for an already-running API during
            # prewarm. New task rates use only the independent integer facts.
            row.update(product_type=fact.product_type, is_jingcheng=fact.is_jingcheng)
            frozen.append(row)
        if frozen:
            session.execute(rounds.insert(), frozen)
            row_count += len(frozen)
    organization_mode, organization_version = effective_organization_version(session, cutoff)
    if organization_mode == "history":
        organization_source = select(org_history).where(
            org_history.c.mapping_version == organization_version if organization_version is not None else false()
        ).subquery()
        organization_join = organization_source.c.store_id == DimStore.store_id
    else:
        organization_source = select(DimStoreOrgAssignment).where(DimStoreOrgAssignment.is_active.is_(True)).subquery()
        organization_join = organization_source.c.service_store_code == DimStore.service_store_code
    store = DimStore.__table__
    session.execute(insert(organizations).from_select(list(organizations.c.keys()), select(
        literal(publication_id), store.c.store_id, store.c.store_name,
        *(func.coalesce(organization_source.c[field], "") for field in ("group_name", "service_center_name", "district_name", "area_name"))
    ).select_from(store.outerjoin(organization_source, organization_join)).where(store.c.is_active.is_(True))))
    for daily in rollups:
        # Use the roster in force at the report-day boundary even if a late day is repaired.
        mode, version = effective_organization_version(session, daily.end)
        if mode == "history":
            roster_query = select(org_history).where(
                org_history.c.mapping_version == version if version is not None else false()
            )
        else:
            # Retain the store-ID-based name as independent evidence if the code is incorrect.
            roster_query = select(organizations, store.c.service_store_code).join_from(
                organizations, store, organizations.c.store_id == store.c.store_id
            ).where(organizations.c.publication_id == publication_id)
        daily.publish(session, publication_id, session.execute(roster_query))
    verification_count = build_verifications(session, publication_id, cutoff)
    return {"row_count": row_count + verification_count, "rounds": row_count,
            "self_store_verifications": verification_count, "data_as_of": None}


def _date(value, *, end=False):
    if isinstance(value, datetime):
        return value.astimezone(SHANGHAI) if value.tzinfo else value.replace(tzinfo=SHANGHAI)
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    result = result.astimezone(SHANGHAI) if result.tzinfo else result.replace(tzinfo=SHANGHAI)
    return result + timedelta(days=1) if end and len(str(value)) == 10 else result


def _where(session, publication_id, filters, visible_product_types, current_headquarters_order_ids):
    col = rounds.c
    clauses = [col.publication_id == publication_id]
    for key, column in (("assigned_store_id", col.assigned_store_id), ("lead_status", col.lead_status),
        ("province", col.assigned_province), ("city", col.assigned_city),
        ("round_status", col.round_status), ("store_display_status", col.store_display_status)):
        value = str(filters.get(key) or "").strip()
        if value and value != "all":
            clauses.append(column == value)
    product = str(filters.get("product_type") or "").strip()
    if product and product != "all":
        clauses.append(col.product_type == product)
    clauses.append(scope_predicate(filters.get("product_scope") or "all", col.is_jingcheng))
    if visible_product_types is not None:
        clauses.append(col.product_type.in_(visible_product_types))
    status = filters.get("verification_status")
    if status == "unverified":
        clauses.append(col.verified_at.is_(None))
    elif status in ("self_store_verified", "other_store_verified"):
        clauses.extend([col.verified_at.is_not(None), col.is_self_store_verified.is_(status == "self_store_verified")])
    for key, end, operator in (("assigned_date_start", False, "start"), ("assigned_date_end", True, "end")):
        value = _date(filters.get(key), end=end)
        if value is not None:
            bound = _bind_time(session, value)
            clauses.append(col.assigned_at >= bound if operator == "start" else col.assigned_at < bound)
    query = str(filters.get("q") or "").strip().lower()
    if query:
        clauses.append(or_(func.lower(col.order_id).like(f"%{query}%"), func.lower(col.order_assigned_store_name).like(f"%{query}%")))
    for key in ("organization_store_ids", "scope_store_ids"):
        if filters.get(key) is not None:
            clauses.append(col.assigned_store_id.in_(filters[key]))
    if filters.get("scope_store_ids") is not None:
        clauses.append(col.is_headquarters.is_(False))
        if current_headquarters_order_ids is not None:
            clauses.append(col.order_id.not_in(current_headquarters_order_ids))
    return clauses


def read(session: Session, publication_id: str, filters: dict[str, Any], *,
         visible_product_types: Sequence[str] | None = None,
         current_headquarters_order_ids: Sequence[str] | None = None,
         legacy_contract: bool = False) -> dict[str, Any]:
    """Aggregate frozen rounds with current store/org/product permissions.

    Restricted callers must supply current headquarters order IDs so a pool move
    revokes access immediately, without waiting for the next analytical version.
    """
    if filters.get("scope_store_ids") is not None and current_headquarters_order_ids is None:
        raise ValueError("current_headquarters_order_ids is required for restricted clue access")
    clauses = _where(session, publication_id, filters, visible_product_types, current_headquarters_order_ids)
    names = ["active_clue", "followed_clue", "successful_follow_clue", "self_store_verified_clue", "pending_reassign_clue"]
    orders = select(rounds.c.order_id, *(func.max(rounds.c[name]).label(name) for name in names)).where(*clauses).group_by(rounds.c.order_id).subquery()
    row = session.execute(select(func.count().label("total"), *(func.coalesce(func.sum(orders.c[name]), 0).label(name) for name in names))).mappings().one()
    total = row["total"]
    if legacy_contract:
        ratio = lambda value: round(value / total, 4) if total else 0
        return {"total_clues": total, "active_clues": row["active_clue"], "follow_rate": ratio(row["followed_clue"]),
            "follow_success_rate": ratio(row["successful_follow_clue"]), "verified_count": row["self_store_verified_clue"],
            "self_store_verify_rate": ratio(row["self_store_verified_clue"]), "pending_reassign_count": row["pending_reassign_clue"],
            **dict.fromkeys((*TASK_FIELDS, "received_task_count", "follow_24h_rate", "follow_any_rate",
                            "verification_rate", "linked_verification_rate", "self_store_verification_count"), None)}
    store_view = filters.get("store_view") or filters.get("assigned_store_id") not in (None, "", "all")
    actual = self_store_verifications.c
    redeemed = select(1).select_from(self_store_verifications).where(
        actual.publication_id == publication_id, actual.order_id == rounds.c.order_id,
        func.coalesce(actual.last_verified_at, actual.verified_at) >= rounds.c.assigned_at,
    )
    for key in ("organization_store_ids", "scope_store_ids"):
        if filters.get(key) is not None:
            redeemed = redeemed.where(actual.store_id.in_(filters[key]))
    measures = aggregate_tasks(rounds.c, store=bool(store_view), verified_in_scope=redeemed.exists())
    metrics = dict(session.execute(select(*(value.label(field) for field, value in measures.items()),
        func.count().label("received_task_count")).where(*clauses)).mappings().one())
    metrics = {key: int(value) for key, value in metrics.items()}
    ratio = lambda numerator, denominator: round(numerator / denominator, 6) if denominator else None
    rates = {"follow_24h_rate": ratio(metrics["follow_24h_numerator"], metrics["follow_denominator"]),
        "follow_any_rate": ratio(metrics["follow_any_numerator"], metrics["follow_denominator"]),
        "linked_verification_rate": ratio(metrics["linked_verification_numerator"], metrics["verification_denominator"]),
        "verification_rate": ratio(metrics["verification_numerator"], metrics["verification_denominator"])}
    return {"total_clues": total, "active_clues": row["active_clue"], "follow_rate": rates["follow_any_rate"] or 0,
            "follow_success_rate": round(row["successful_follow_clue"] / total, 4) if total else 0,
            "verified_count": metrics["verification_numerator"],
            "self_store_verify_rate": rates["verification_rate"] or 0, "pending_reassign_count": row["pending_reassign_clue"],
            **metrics, **rates, "self_store_verification_count": _self_store_count(
                session, publication_id, filters, visible_product_types=visible_product_types)}


def _self_store_count(session, publication_id, filters, *, visible_product_types):
    """Use actual-store dates, independently of task assignment or existence."""
    col = self_store_verifications.c
    clauses = [col.publication_id == publication_id,
               col.business_date >= VISIBLE_START.date(),
               scope_predicate(filters.get("product_scope") or "all", col.is_jingcheng)]
    for key, column in (("assigned_store_id", col.store_id), ("province", col.province), ("city", col.city),
                        ("product_type", col.product_type)):
        value = str(filters.get(key) or "").strip()
        if value and value != "all":
            clauses.append(column == value)
    if visible_product_types is not None:
        clauses.append(col.product_type.in_(visible_product_types))
    for key in ("organization_store_ids", "scope_store_ids"):
        if filters.get(key) is not None:
            clauses.append(col.store_id.in_(filters[key]))
    for key, is_end in (("assigned_date_start", False), ("assigned_date_end", True)):
        at = _date(filters.get(key), end=is_end)
        if at is not None:
            # Keep the same exclusive-end convention as the assignment sample.
            clauses.append(col.verified_at < _bind_time(session, at) if is_end
                           else col.verified_at >= _bind_time(session, at))
    query = str(filters.get("q") or "").strip().lower()
    if query:
        clauses.append(or_(func.lower(col.order_id).like(f"%{query}%"), func.lower(col.store_name).like(f"%{query}%")))
    return int(session.scalar(select(func.count()).select_from(self_store_verifications).where(*clauses)) or 0)


def _store_options_query(publication_id, clauses, term=None):
    """Use this publication's frozen directory, keeping historical round names searchable."""
    name = func.nullif(func.trim(organizations.c.store_name), "")
    stores = select(
        organizations.c.store_id, name.label("source_name"),
        func.count().over(partition_by=name).label("name_count"),
    ).where(organizations.c.publication_id == publication_id).subquery()
    label = case(
        (stores.c.name_count > 1, stores.c.source_name + " (" + stores.c.store_id + ")"),
        else_=stores.c.source_name,
    )
    store_id = rounds.c.assigned_store_id
    query = select(
        store_id.label("store_id"),
        func.max(func.coalesce(label, func.nullif(rounds.c.assigned_store_name, ""), store_id)).label("store_name"),
    ).select_from(rounds.outerjoin(stores, stores.c.store_id == store_id)).where(*clauses)
    if term:
        query = query.where(or_(
            func.lower(rounds.c.assigned_store_name).like(term),
            func.lower(label).like(term), func.lower(store_id).like(term),
        ))
    return query.group_by(store_id).order_by("store_name", store_id)


def read_filters(session: Session, publication_id: str, scope_store_ids: Sequence[str] | None = None, *,
                 include_assigned_stores: bool = True, visible_product_types: Sequence[str] | None = None,
                 organization_store_ids: Sequence[str] | None = None,
                 current_headquarters_order_ids: Sequence[str] | None = None) -> dict[str, Any]:
    """Return clue filter options from the same publication and current scope."""
    if scope_store_ids is not None and current_headquarters_order_ids is None:
        raise ValueError("current_headquarters_order_ids is required for restricted clue access")
    clauses = _where(session, publication_id, {"scope_store_ids": scope_store_ids,
        "organization_store_ids": organization_store_ids}, visible_product_types, current_headquarters_order_ids)
    def values(column):
        return list(session.scalars(select(column).where(*clauses, column.is_not(None), column != "").distinct().order_by(column)))
    store_clauses = [*clauses, rounds.c.assigned_store_id.is_not(None), rounds.c.assigned_store_id != ""]
    assigned_stores = [dict(row) for row in session.execute(
        _store_options_query(publication_id, store_clauses)
    ).mappings()] if include_assigned_stores else []
    return {"assigned_stores": assigned_stores, "assigned_provinces": values(rounds.c.assigned_province),
        "assigned_cities": values(rounds.c.assigned_city), "product_types": values(rounds.c.product_type),
        "default_product_type": "all", "lead_statuses": values(rounds.c.lead_status),
        "product_scopes": ["all", "jingcheng", "byd"], "default_product_scope": "all",
        "round_statuses": values(rounds.c.round_status),
        "verification_statuses": ["unverified", "self_store_verified", "other_store_verified"]}


def read_store_options(session: Session, publication_id: str, *, q: str | None = None,
                       province: str | None = None, city: str | None = None,
                       selected_store_id: str | None = None, limit: int = 50,
                       scope_store_ids: Sequence[str] | None = None,
                       organization_store_ids: Sequence[str] | None = None,
                       visible_product_types: Sequence[str] | None = None,
                       current_headquarters_order_ids: Sequence[str] | None = None) -> dict[str, Any]:
    """Search version-bound store dimensions with current scope enforcement."""
    if scope_store_ids is not None and current_headquarters_order_ids is None:
        raise ValueError("current_headquarters_order_ids is required for restricted clue access")
    base = _where(session, publication_id, {"scope_store_ids": scope_store_ids,
        "organization_store_ids": organization_store_ids}, visible_product_types, current_headquarters_order_ids)
    base.extend([rounds.c.assigned_store_id.is_not(None), rounds.c.assigned_store_id != ""])
    def query(clauses, row_limit, term=None):
        statement = _store_options_query(publication_id, clauses, term).limit(row_limit)
        return [dict(row) for row in session.execute(statement).mappings()]
    bounded_limit = max(1, min(int(limit), 100))
    result = query([*base, rounds.c.assigned_store_id == selected_store_id], 1) if selected_store_id else []
    clauses = list(base)
    term = f"%{q.strip().lower()}%" if q and q.strip() else None
    if province and province.strip():
        clauses.append(rounds.c.assigned_province == province.strip())
    if city and city.strip():
        clauses.append(rounds.c.assigned_city == city.strip())
    seen = {row["store_id"] for row in result}
    for row in query(clauses, bounded_limit, term):
        if row["store_id"] not in seen:
            result.append(row)
            seen.add(row["store_id"])
        if len(result) >= bounded_limit:
            break
    return {"stores": result}


def read_organization_options(session: Session, publication_id: str, scope_store_ids: Sequence[str] | None = None, *,
                              level: str, q: str = "", selected_key: str = "", limit: int = 50) -> list[dict[str, str]]:
    """Return the frozen organization catalog inside the current account scope."""
    if level not in ORG_FIELDS:
        raise ValueError("请选择有效的组织层级")
    fields = ORG_FIELDS[level]
    columns = [organizations.c[field] for field in fields]
    if level == "store":
        columns.append(organizations.c.store_name)
    query = select(*columns).where(organizations.c.publication_id == publication_id)
    for field in fields:
        query = query.where(organizations.c[field].is_not(None), organizations.c[field] != "")
    if scope_store_ids is not None:
        query = query.where(organizations.c.store_id.in_(scope_store_ids))
    options = {}
    for row in session.execute(query.distinct()).mappings():
        path = [row[field] for field in fields]
        key = json.dumps(path, ensure_ascii=False, separators=(",", ":"))
        label = f"{row['store_name'] or ''} / {row['store_id']}" if level == "store" else " / ".join(path)
        if q.casefold() in label.casefold() or key == selected_key:
            options[key] = {"value": key, "label": label}
    bounded_limit = max(1, min(int(limit), 100))
    result = sorted(options.values(), key=lambda item: item["label"])[:bounded_limit]
    selected = options.get(selected_key)
    if selected and selected not in result:
        result = [selected, *result[:bounded_limit - 1]]
    return result


def organization_scope_store_ids(session: Session, publication_id: str, scope_store_ids: Sequence[str] | None = None, *,
                                 level: str, key: str) -> tuple[str, ...] | None:
    """Resolve a frozen organization selection intersected with live account scope."""
    if level == "all":
        if key:
            raise ValueError("全部层级不能指定组织")
        return tuple(scope_store_ids) if scope_store_ids is not None else None
    if level not in ORG_FIELDS:
        raise ValueError("请选择有效的组织层级")
    if not key:
        return tuple(scope_store_ids) if scope_store_ids is not None else None
    try:
        path = json.loads(key)
    except (TypeError, ValueError) as exc:
        raise ValueError("组织路径格式错误") from exc
    fields = ORG_FIELDS[level]
    if not isinstance(path, list) or len(path) != len(fields) or not all(isinstance(item, str) and item for item in path):
        raise ValueError("请选择完整的组织路径")
    query = select(organizations.c.store_id).where(organizations.c.publication_id == publication_id,
        *(organizations.c[field] == value for field, value in zip(fields, path)))
    if scope_store_ids is not None:
        query = query.where(organizations.c.store_id.in_(scope_store_ids))
    return tuple(session.scalars(query.order_by(organizations.c.store_id)))
