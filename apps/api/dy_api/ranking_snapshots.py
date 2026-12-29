"""Recalculable ranking evidence and immutable dashboard snapshots.

This engine consumes existing raw/round tables. It never fabricates missing
business events or mutates settlement/allocation state. Business publication
uses bounded period queries; historical snapshots remain immutable.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from typing import Any

from sqlalchemy import select, func, and_, or_
from sqlalchemy.orm import Session, load_only

from apps.api.dy_api.models import (
    ClueAssignmentRound, ClueCenterOrder, DimAwemeAccount,
    DimStorePoiMapping, DimSkuProductRule, RawAwemeBinding,
    RawDouyinOrder, RawDouyinClue, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
)
from apps.api.dy_api.ranking_schema_v1 import (
    org_history, eligibility, lead_bindings, runs, samples, snapshots,
)
from apps.api.dy_api.ranking_identity import OrderAttributionIndex
from apps.api.dy_api.ranking_history import load_confirmed_aliases, restore_missing_poi
from apps.api.dy_api.clue_product_scope import PRODUCT_SCOPE_LABELS, scope_predicate, validate_product_scope
from apps.api.dy_api.clue_task_metrics import load_clue_task_facts, load_self_store_verifications
from apps.api.dy_api.ranking_legacy_followup import LEGACY_DEFINITIONS, bulk_evaluate_legacy_ranking_followup

from .dashboard_publications.metric_scope import SCOPE_DEFINITIONS, Coverage, report_flags, verified_stores
from .clue_task_metrics_sources import load_effective_verifications


METRIC_VERSION = "douyin-ranking-clue-task-v3-scope-v2"



def metric_version(product_scope: str) -> str:
    validate_product_scope(product_scope)
    return METRIC_VERSION if product_scope == "jingcheng" else f"{METRIC_VERSION}:{product_scope}"


MAX_DIMENSION_ROWS = 50000
MAX_ORG_HISTORY_ROWS = 250000
MAX_REPORT_ROWS = 250000
MAX_INLINE_SOURCE_IDENTIFIERS = 16
MAX_SHARED_SOURCE_BYTES = 16 * 1024 * 1024
LEVEL_FIELDS = {
    "group": ("group_key", "group_name"),
    "service_center": ("service_center_key", "service_center_name"),
    "district": ("district_key", "district_name"),
    "area": ("area_key", "area_name"),
    "store": ("store_id", "store_name"),
}
DEFINITIONS = {
    "order_count": "全渠道精诚养车订单，门店及有明确绑定的职人归属，订单ID去重；组织归属固定为统计开始日",
    "order_average": "订单量÷统计开始日适用名单中的精诚养车门店数（含零销量店）",
    "follow_24h_rate": "本店正式接收任务中，正式分配后固定24小时内首次有效人工提交的任务数÷跟进任务分母；24小时内全额退款或失效且结束前无有效提交时排除，核销不视为跟进",
    "follow_any_rate": "本轮有效期间有过有效人工提交的任务数÷跟进任务分母；与24小时跟进率共用分母，每任务最多计一次",
    "follow_action_rate": LEGACY_DEFINITIONS["follow_action_rate"],
    "terminal_evidence": "有效核销、全额退款和订单失效按实际业务发生时间认定；提前核销仍保留跟进分母",
    "verification_rate": "按实际核销时间匹配有效承接轮次的本店核销任务数÷本店实际接收任务数；跨店核销不回补前轮，整体关单后可补计实际核销店曾承接的原轮次",
    "self_store_verification_count": "实际核销店按订单全期去重的有效核销量，归入该店首次有效核销业务日期（北京时间）；包含未生成或未分配线索的订单",
}


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _key(*parts: str) -> str:
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def _lead(round_: ClueAssignmentRound) -> str:
    return round_.lead_key or "order:" + round_.order_id


def _limited_rows(session: Session, statement, limit: int, *, scalar=False, mappings=False):
    result = session.scalars(statement.limit(limit + 1)) if scalar else session.execute(statement.limit(limit + 1))
    rows = list(result.mappings() if mappings else result)
    if len(rows) > limit:
        raise ValueError("指标维度或汇总数据量超过处理上限，请联系管理员分批处理")
    return rows


def calculate_snapshot(
    session: Session, *, run_id: str, period_start: datetime, period_end: datetime,
    observed_through: datetime, roster_at: datetime, eligibility_version: str,
    data_mode: str = "synthetic", max_period_rows: int | None = None,
    product_scope: str = "jingcheng",
) -> str:
    """Publish one complete batch atomically; reruns require a new run ID.

    The caller commits the transaction. Reusing an identical run ID is a no-op;
    late-arriving or corrected evidence uses a new ID, retaining old results.
    """
    version_key = metric_version(product_scope)
    start, end, cutoff, roster = map(utc, (period_start, period_end, observed_through, roster_at))
    if start >= end or cutoff < start or roster > cutoff:
        raise ValueError("invalid period, observation cutoff or roster date")
    if data_mode not in {"synthetic", "business"}:
        raise ValueError("invalid data mode")

    def bounded(statement, *, scalar=True):
        if max_period_rows is not None:
            statement = statement.limit(max_period_rows + 1)
        result = list(session.scalars(statement) if scalar else session.execute(statement))
        if max_period_rows is not None and len(result) > max_period_rows:
            raise ValueError("所选期间数据量超过单批计算上限，请缩短时间范围")
        return result
    previous = session.execute(select(runs).where(runs.c.run_id == run_id)).mappings().first()
    if previous:
        same = all(utc(previous[k]) == v for k, v in {
            "period_start": start, "period_end": end, "observed_through": cutoff, "roster_at": roster,
        }.items()) and previous["eligibility_version"] == eligibility_version and previous["data_mode"] == data_mode
        if not same or previous["status"] != "success" or previous["metric_version"] != version_key:
            raise ValueError("run ID already used with another configuration")
        return run_id

    from .ranking_area_corrections import effective_roster
    history = _limited_rows(session, select(effective_roster(session, cutoff)), MAX_ORG_HISTORY_ROWS, mappings=True)
    timeline: dict[str, datetime] = {}
    by_org = {}
    for row in history:
        version, effective = row["mapping_version"], utc(row["effective_from"])
        if version in timeline and timeline[version] != effective:
            raise ValueError("mapping version has inconsistent effective dates")
        timeline[version] = effective
        by_org[(version, row["store_id"])] = row
    if len(set(timeline.values())) != len(timeline):
        raise ValueError("mapping versions have ambiguous effective dates")

    def version_at(at: datetime) -> str | None:
        candidates = [(dt, ver) for ver, dt in timeline.items() if dt <= at]
        return max(candidates)[1] if candidates else None

    roster_version = version_at(roster)
    if not roster_version:
        raise ValueError("no mapping version at roster date")
    eligible_rows = _limited_rows(session, select(eligibility).where(
        eligibility.c.eligibility_version == eligibility_version,
        eligibility.c.product_scope == "精诚养车",
    ), MAX_DIMENSION_ROWS, mappings=True)
    if not eligible_rows or any(utc(row["effective_from"]) > roster for row in eligible_rows):
        raise ValueError("eligibility version missing or not effective at roster date")
    eligible_codes = {row["service_store_code"] for row in eligible_rows}
    roster_rows = [row for row in history if row["mapping_version"] == roster_version]
    eligible_roster = [row for row in roster_rows if row["service_store_code"] in eligible_codes]
    if len({row["service_store_code"] for row in eligible_roster}) != len(eligible_roster):
        raise ValueError("multiple store IDs for one eligible service store in roster")
    if eligible_codes - {row["service_store_code"] for row in roster_rows}:
        raise ValueError("eligible stores are missing organization records")

    pending: list[dict[str, Any]] = []
    quality: defaultdict[str, int] = defaultdict(int)
    source_groups: dict[tuple[str, ...], str] = {}
    shared_source_bytes = 0

    def attribution_evidence(identifiers: tuple[str, ...]) -> dict[str, Any]:
        """Store large immutable source groups once per run, not once per order."""
        nonlocal shared_source_bytes
        if len(identifiers) <= MAX_INLINE_SOURCE_IDENTIFIERS:
            return {"source_identifiers": list(identifiers)}
        group_key = source_groups.get(identifiers)
        if group_key is None:
            payload = json.dumps(identifiers, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            shared_source_bytes += len(payload)
            if shared_source_bytes > MAX_SHARED_SOURCE_BYTES:
                raise ValueError("指标归属证据超过单批上限，请缩短日期范围或核对账号绑定")
            group_key = "sources:" + sha256(payload).hexdigest()
            source_groups[identifiers] = group_key
            pending.append(dict(run_id=run_id, metric_key="order_attribution_sources",
                sample_key=group_key, store_id=None, mapping_version=None, sample_time=None,
                numerator=0, denominator=0, status="excluded", reason_code="shared_source_evidence",
                evidence_json={"source_identifiers": list(identifiers), "source_identifier_count": len(identifiers)}))
        return {"source_identifiers": list(identifiers[:MAX_INLINE_SOURCE_IDENTIFIERS]),
                "source_group_key": group_key, "source_identifier_count": len(identifiers),
                "source_identifiers_truncated": True}

    def add(metric: str, key: str, store: str | None, version: str | None,
            at: datetime | None, numerator: int, denominator: int, evidence: dict,
            reason: str | None = None) -> None:
        if not reason and (version, store) not in by_org:
            reason = "missing_historical_store_mapping"
        if reason:
            quality[reason] += 1
        pending.append(dict(run_id=run_id, metric_key=metric, sample_key=key,
                            store_id=store, mapping_version=version, sample_time=at,
                            numerator=numerator, denominator=denominator,
                            status="unresolved" if reason else "included",
                            reason_code=reason, evidence_json=evidence))

    for row in roster_rows:
        if row["service_store_code"] in eligible_codes:
            add("eligible_store", row["service_store_code"], row["store_id"], roster_version,
                roster, 1, 1, {"eligibility_version": eligibility_version})

    sku_rules = _limited_rows(session, select(DimSkuProductRule).where(
        DimSkuProductRule.product_scope == "精诚养车"), MAX_DIMENSION_ROWS, scalar=True)
    skus = {row.sku_id for row in sku_rules}
    products = {row.product_id for row in sku_rules if row.product_id}
    # Correlate membership to each period candidate. Independent IN subqueries
    # under OR can repeatedly materialize historical product sets on PostgreSQL.
    # Keep LIMIT after membership so unrelated brands do not consume the budget.
    known_orders = select(RawDouyinOrder.order_id).where(
        RawDouyinOrder.order_id == ClueAssignmentRound.order_id,
        RawDouyinOrder.sku_id.in_(skus)).correlate(ClueAssignmentRound).exists()
    known_raw_clues = select(RawDouyinClue.order_id).where(
        RawDouyinClue.order_id == ClueAssignmentRound.order_id,
        RawDouyinClue.product_id.in_(products | skus), RawDouyinClue.order_id.is_not(None)
    ).correlate(ClueAssignmentRound).exists()
    known_center_clues = select(ClueCenterOrder.order_id).where(
        ClueCenterOrder.order_id == ClueAssignmentRound.order_id,
        ClueCenterOrder.product_id.in_(products | skus)).correlate(ClueAssignmentRound).exists()
    selected = bounded(select(ClueAssignmentRound).where(
        ClueAssignmentRound.execution_mode == "formal",
        ClueAssignmentRound.assigned_store_id.is_not(None), ClueAssignmentRound.assigned_store_id != "",
        ClueAssignmentRound.assigned_at >= start, ClueAssignmentRound.assigned_at < end,
        ClueAssignmentRound.assigned_at <= cutoff,
        scope_predicate(product_scope, or_(known_orders, known_raw_clues, known_center_clues)),
    ))
    sale_window = or_(
        and_(RawDouyinOrder.sale_time >= start, RawDouyinOrder.sale_time < end,
             RawDouyinOrder.sale_time <= cutoff),
        and_(RawDouyinOrder.sale_time.is_(None), RawDouyinOrder.pay_time >= start,
             RawDouyinOrder.pay_time < end, RawDouyinOrder.pay_time <= cutoff),
    )
    orders = bounded(select(RawDouyinOrder).where(
        scope_predicate(product_scope, func.coalesce(RawDouyinOrder.sku_id.in_(skus), False)), sale_window).options(load_only(
            RawDouyinOrder.order_id, RawDouyinOrder.sku_id,
            RawDouyinOrder.sale_time, RawDouyinOrder.pay_time,
            RawDouyinOrder.owner_account_id, RawDouyinOrder.owner_douyin_uid,
            RawDouyinOrder.owner_account_name, RawDouyinOrder.sale_role, RawDouyinOrder.sale_channel)))
    poi_rows = _limited_rows(session, select(DimStorePoiMapping.poi_id, DimStorePoiMapping.store_id), MAX_DIMENSION_ROWS)
    poi_candidates: defaultdict[str, set[str]] = defaultdict(set)
    for poi, store in poi_rows:
        poi_candidates[poi].add(store)
    poi_stores = {poi: next(iter(stores)) for poi, stores in poi_candidates.items() if len(stores) == 1}
    accounts = _limited_rows(session, select(DimAwemeAccount), MAX_DIMENSION_ROWS, scalar=True)
    bindings = _limited_rows(session, select(RawAwemeBinding), MAX_DIMENSION_ROWS, scalar=True)
    owner_index = OrderAttributionIndex(accounts=accounts, bindings=bindings, poi_to_store=poi_rows)
    confirmed = load_confirmed_aliases(session, accounts, bindings, poi_rows, MAX_DIMENSION_ROWS, cutoff)
    verified = load_effective_verifications(session, [order.order_id for order in orders], observed_through=cutoff)
    for order in orders:
        at = order.sale_time or order.pay_time
        if not at or not start <= utc(at) < end or utc(at) > cutoff:
            continue
        at = utc(at)
        owner = owner_index.resolve(occurred_at=at, owner_account_id=order.owner_account_id,
            owner_douyin_uid=order.owner_douyin_uid, owner_account_name=order.owner_account_name)
        owner = restore_missing_poi(owner, confirmed, order)
        store = owner.store_id
        # Sales and their eligible-store denominator use the same period-start
        # organization. Lead responsibility remains pinned independently below.
        version = roster_version
        reason = None if store else owner.reason
        if owner.historical_period_unverified:
            quality["orders_historical_binding_unverified"] += 1
        add("order_count", order.order_id, store, version, at, 1, 0,
            {"order_id": order.order_id, "verified": bool(verified.get(order.order_id)), "owner_account_id": order.owner_account_id,
             "sale_role": order.sale_role, "sale_channel": order.sale_channel,
             "sku_id": order.sku_id, "attribution_reason": owner.reason,
             **attribution_evidence(owner.source_identifiers),
             "historical_period_unverified": owner.historical_period_unverified}, reason)
        if store and (version, store) in by_org and by_org[(version, store)]["service_store_code"] not in eligible_codes:
            quality["orders_outside_eligibility"] += 1

    formal = bounded(select(ClueAssignmentRound).where(
        ClueAssignmentRound.execution_mode == "formal",
        or_(ClueAssignmentRound.lead_key.in_({row.lead_key for row in selected if row.lead_key}),
            ClueAssignmentRound.order_id.in_({row.order_id for row in selected if not row.lead_key})),
        ClueAssignmentRound.assigned_at.is_not(None),
        ClueAssignmentRound.assigned_at <= cutoff,
    ))
    first_by_lead: dict[str, datetime] = {}
    for row in formal:
        key, at = _lead(row), utc(row.assigned_at)
        first_by_lead[key] = min(first_by_lead.get(key, at), at)
    bindings = {row["lead_key"]: row for row in _limited_rows(session, select(lead_bindings).where(
        lead_bindings.c.lead_key.in_(first_by_lead)), MAX_DIMENSION_ROWS, mappings=True)}
    new_bindings = []
    versions = {}
    for key, at in first_by_lead.items():
        pinned = bindings.get(key)
        if pinned:
            versions[key] = pinned["mapping_version"]
            if utc(pinned["first_assigned_at"]) != at:
                quality["first_assignment_changed_requires_review"] += 1
        else:
            versions[key] = version_at(at)
            if versions[key]:
                new_bindings.append(dict(lead_key=key, first_assigned_at=at, mapping_version=versions[key]))

    task_metrics = load_clue_task_facts(session, {row.order_id for row in selected}, observed_through=cutoff)
    flags = report_flags(task_metrics)
    legacy_actions = bulk_evaluate_legacy_ranking_followup(session, {row.order_id for row in selected},
        round_rows=selected, observed_through=cutoff)
    responsibility_versions = defaultdict(set)
    for row in selected:
        at, version = utc(row.assigned_at), versions.get(_lead(row))
        metric = task_metrics.get(row.assignment_round_id)
        if metric is None:
            continue
        responsibility_versions[(row.order_id, row.assigned_store_id)].add(version)
        if metric.reason_code == "terminal_time_unknown":
            quality["terminal_time_unknown"] += 1
        evidence = list(metric.follow_record_ids)
        add("follow_24h", row.assignment_round_id, row.assigned_store_id, version, at,
            metric.follow_24h_numerator, metric.follow_denominator, {"order_id": row.order_id, "lead_key": _lead(row),
                                   "round_id": row.assignment_round_id,
                                   "management_follow_24h": flags[row.assignment_round_id].management_follow_24h,
                                   "follow_record_ids": evidence,
                                   # Keep the time-driven cache boundary with
                                   # the immutable evidence.  Lifecycle policy
                                   # may expire this run when the 24h window
                                   # matures even if no source row is written.
                                   "deadline": metric.deadline.isoformat() if metric.deadline else None,
                                   "reason_code": metric.reason_code,
                                   "terminal_kind": metric.terminal_kind,
                                   "terminal_at": metric.terminal_at.isoformat() if metric.terminal_at else None})
        any_evidence = list(metric.follow_any_record_ids)
        add("follow_any", row.assignment_round_id, row.assigned_store_id, version, at,
            metric.follow_any_numerator, metric.follow_denominator,
            {"order_id": row.order_id, "follow_record_ids": any_evidence,
             "reason_code": metric.reason_code,
             "terminal_kind": metric.terminal_kind,
             "terminal_at": metric.terminal_at.isoformat() if metric.terminal_at else None})
        add("follow_action", row.assignment_round_id, row.assigned_store_id, version, at,
            legacy_actions[row.assignment_round_id].follow_action_numerator,
            legacy_actions[row.assignment_round_id].follow_action_denominator,
            {"order_id": row.order_id,
             "follow_record_ids": list(legacy_actions[row.assignment_round_id].follow_action_record_ids)})
        if metric.under_observation:
            quality["follow_rounds_under_observation"] += 1
        add("self_verification", row.assignment_round_id, row.assigned_store_id, version, at,
            flags[row.assignment_round_id].verification_numerator, metric.verification_denominator,
            {"order_id": row.order_id, "round_ids": [row.assignment_round_id],
             "linked": metric.linked_verification_numerator,
             "redeeming_stores": sorted(verified_stores(metric))})
    conflicts = sum(len(versions) > 1 for versions in responsibility_versions.values())
    if conflicts:
        quality["conflicting_responsibility_versions"] += conflicts

    # Select candidate orders by a verification in this window, then evaluate
    # their complete history. Date filtering before first-fact selection would
    # count a multi-coupon order again on its later verification date.
    verification_orders = bounded(select(RawDouyinOrderCoupon.order_id).join(RawDouyinVerifyRecord,
        RawDouyinVerifyRecord.coupon_id == RawDouyinOrderCoupon.coupon_id).where(
        RawDouyinVerifyRecord.verify_time >= start, RawDouyinVerifyRecord.verify_time < end,
        RawDouyinVerifyRecord.verify_time <= cutoff).distinct())
    for fact in load_self_store_verifications(session, verification_orders, observed_through=cutoff):
        if not start <= fact.verified_at < end:
            continue
        if product_scope != "all" and fact.is_jingcheng != (product_scope == "jingcheng"):
            continue
        add("self_store_verification_count", _key(fact.order_id, fact.store_id), fact.store_id, roster_version,
            fact.verified_at, 1, 0, {"order_id": fact.order_id, "verify_id": fact.verify_id,
                                  "business_date": fact.business_date.isoformat()})

    counters: defaultdict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0, 0])
    for item in pending:
        if item["status"] == "included":
            key = (item["store_id"], item["mapping_version"], item["metric_key"])
            counters[key][0] += item["numerator"]
            counters[key][1] += item["denominator"]
            if item["metric_key"] == "order_count":
                counters[(*key[:2], "order_verified")][0] += int(item["evidence_json"]["verified"])
    # One savepoint prevents partially published evidence/bindings on failure.
    with session.begin_nested():
        session.execute(runs.insert().values(
            run_id=run_id, period_start=start, period_end=end, observed_through=cutoff,
            roster_at=roster, eligibility_version=eligibility_version, metric_version=version_key,
            data_mode=data_mode, status="building", quality_json=dict(quality), created_at=datetime.now(timezone.utc)))
        # Bound DB-driver parameter/JSON adaptation memory. All chunks remain
        # inside the same savepoint, so a failed chunk publishes nothing.
        for offset in range(0, len(new_bindings), 500):
            session.execute(lead_bindings.insert(), new_bindings[offset:offset + 500])
        for offset in range(0, len(pending), 500):
            session.execute(samples.insert(), pending[offset:offset + 500])
        summary_rows = [dict(run_id=run_id, store_id=store,
                mapping_version=version, metric_key=metric, numerator=counts[0], denominator=counts[1])
                for (store, version, metric), counts in counters.items()]
        for offset in range(0, len(summary_rows), 500):
            session.execute(snapshots.insert(), summary_rows[offset:offset + 500])
        session.execute(runs.update().where(runs.c.run_id == run_id).values(status="success"))
    return run_id


def national_sales_scope(scope_store_ids, group_name, service_center_name, district_name, area_name, store_id):
    """A restricted or filtered view never inherits unassigned national sales."""
    return scope_store_ids is None and not any((group_name, service_center_name, district_name, area_name, store_id))


def apply_national_sales(totals, sold, verified):
    # Store productivity is computed on attributed rows, independently of this KPI.
    totals["order_count"] = totals["order_verification_denominator"] = int(sold)
    totals["order_verification_numerator"] = int(verified)
    totals["order_verification_rate"] = round(int(verified) / int(sold), 6) if sold else None


def read_snapshot_report(
    session: Session, *, period_start: datetime, period_end: datetime, level: str = "group",
    scope_store_ids: tuple[str, ...] | None = None, group_name: str | None = None,
    service_center_name: str | None = None, district_name: str | None = None,
    area_name: str | None = None, store_id: str | None = None,
    page: int = 1, page_size: int | None = 50, sort_by: str = "order_count", sort_order: str = "DESC",
    run_id: str | None = None, data_mode: str | None = None, product_scope: str = "jingcheng",
) -> dict[str, Any]:
    """Aggregate only authorized frozen store fragments, then rank and paginate."""
    if level not in LEVEL_FIELDS or sort_by not in {"order_count", "order_average", "follow_24h_rate",
            "follow_any_rate", "verification_rate", "linked_verification_rate", "order_verification_rate", "self_store_verification_count"}:
        raise ValueError("invalid level or sort")
    query = select(runs).where(runs.c.metric_version == metric_version(product_scope), runs.c.status == "success", runs.c.period_start == utc(period_start),
                               runs.c.period_end == utc(period_end))
    if data_mode is not None:
        if data_mode not in {"synthetic", "business"}:
            raise ValueError("invalid data mode")
        query = query.where(runs.c.data_mode == data_mode)
    if run_id:
        query = query.where(runs.c.run_id == run_id)
    run = session.execute(query.order_by(runs.c.created_at.desc(), runs.c.run_id.desc()).limit(1)).mappings().first()
    if not run:
        raise ValueError("该期间尚未生成指标快照，请等待数据处理完成或调整日期范围")
    from .ranking_area_corrections import effective_roster
    roster = effective_roster(session, run["observed_through"])
    # Store summaries remain sufficient for sales and activity. For coverage,
    # project only the two small frozen evidence fields needed to merge orders.
    from sqlalchemy import literal, union_all
    lead_metrics = ("follow_any", "follow_24h", "self_verification")
    keys = ("mapping_version", "store_id", "metric_key", "numerator", "denominator")
    facts = union_all(
        select(*(snapshots.c[k] for k in keys), literal(None).label("order_id"), literal(0).label("timely"),
               literal(None).label("redeeming_stores"), literal(0).label("linked"))
        .where(snapshots.c.run_id == run["run_id"], snapshots.c.metric_key.not_in(lead_metrics)),
        select(*(samples.c[k] for k in keys), samples.c.evidence_json["order_id"].as_string(),
               samples.c.evidence_json["management_follow_24h"].as_integer(),
               samples.c.evidence_json["redeeming_stores"].as_string(), samples.c.evidence_json["linked"].as_integer())
        .select_from(samples.join(snapshots, and_(
            samples.c.run_id == snapshots.c.run_id, samples.c.mapping_version == snapshots.c.mapping_version,
            samples.c.store_id == snapshots.c.store_id, samples.c.metric_key == snapshots.c.metric_key)))
        .where(samples.c.run_id == run["run_id"], samples.c.status == "included",
               samples.c.metric_key.in_(lead_metrics)),
    ).subquery()
    query = select(facts, roster).join(roster,
        (facts.c.mapping_version == roster.c.mapping_version) & (facts.c.store_id == roster.c.store_id))
    key_field, name_field = LEVEL_FIELDS[level]
    # The frozen redeeming store need not have received a lead or made a sale.
    versions = select(snapshots.c.mapping_version).where(snapshots.c.run_id == run["run_id"]).distinct()
    members = select(roster.c.mapping_version, roster.c.store_id, roster.c[key_field].label("scope_key")).where(
        roster.c.mapping_version.in_(versions))
    if scope_store_ids is not None:
        query = query.where(facts.c.store_id.in_(scope_store_ids))
        members = members.where(roster.c.store_id.in_(scope_store_ids))
    for column, value in [(roster.c.group_name, group_name), (roster.c.service_center_name, service_center_name),
                          (roster.c.district_name, district_name), (roster.c.area_name, area_name),
                          (roster.c.store_id, store_id)]:
        if value:
            query = query.where(column == value)
            members = members.where(column == value)
    scope_keys = {(r.mapping_version, r.store_id): r.scope_key
                  for r in _limited_rows(session, members, MAX_ORG_HISTORY_ROWS)}
    grouped = {}
    fields = ("order_count", "order_verification_numerator", "follow_numerator", "follow_denominator", "follow_any_numerator", "follow_any_denominator", "follow_action_numerator", "follow_action_denominator", "verification_numerator", "linked_verification_numerator", "verification_denominator", "self_store_verification_count")

    def empty(key: str, name: str) -> dict:
        return {"key": key, "name": name, "_stores": set(), "_coverage": Coverage(), "_has_follow_any": False, **dict.fromkeys(fields, 0)}

    totals = empty("all", "合计")
    for row in _limited_rows(session, query, MAX_REPORT_ROWS, mappings=True):
        key = row[key_field] or "unmapped:" + level
        item = grouped.setdefault(key, empty(key, row[name_field] or "未映射组织"))
        for target in (item, totals):
            metric = row["metric_key"]
            if metric == "follow_any":
                target["_has_follow_any"] = True
            if (target is totals or level != "store") and metric in ("follow_24h", "follow_any", "self_verification"):
                coverage = target["_coverage"]
                order_id = row["order_id"]
                if metric == "self_verification":
                    if row["denominator"]:
                        coverage.received.add(order_id)
                        if row["linked"]:
                            coverage.linked.add(order_id)
                    stores = json.loads(row["redeeming_stores"] or "[]")
                    for actual_id in stores:
                        identity = (row["mapping_version"], actual_id)
                        if identity in scope_keys and (target is totals or scope_keys[identity] == key):
                            coverage.verified.add(order_id)
                            break
                elif metric == "follow_24h":
                    if row["denominator"]:
                        coverage.eligible.add(order_id)
                    if row["timely"]:
                        coverage.timely.add(order_id)
                elif row["numerator"]:
                    coverage.followed.add(order_id)
                continue
            if metric == "eligible_store":
                target["_stores"].add(row["service_store_code"])
            elif metric == "order_count":
                target["order_count"] += row["numerator"]
            elif metric == "order_verified":
                target["order_verification_numerator"] += row["numerator"]
            elif metric == "follow_24h":
                target["follow_numerator"] += row["numerator"]
                target["follow_denominator"] += row["denominator"]
            elif metric == "follow_any":
                target["follow_any_numerator"] += row["numerator"]
                target["follow_any_denominator"] += row["denominator"]
            elif metric == "follow_action":
                target["follow_action_numerator"] += row["numerator"]
                target["follow_action_denominator"] += row["denominator"]
            elif metric == "self_verification":
                target["linked_verification_numerator"] += int(row["linked"] or 0)
                target["verification_numerator"] += row["numerator"]
                target["verification_denominator"] += row["denominator"]
            elif metric == "self_store_verification_count":
                target["self_store_verification_count"] += row["numerator"]

    def finish(item: dict) -> dict:
        coverage = item.pop("_coverage")
        if item is totals or level != "store":
            item.update(coverage.counts())
        if not item.pop("_has_follow_any"):
            item["follow_any_denominator"] = 0
        item["order_verification_denominator"] = item["order_count"]
        item["store_count"] = len(item.pop("_stores"))
        for result, num, den in [("order_average", "order_count", "store_count"),
                                 ("order_verification_rate", "order_verification_numerator", "order_count"),
                                 ("follow_rate", "follow_any_numerator", "follow_any_denominator"),
                                 ("follow_any_rate", "follow_any_numerator", "follow_any_denominator"),
                                 ("follow_action_rate", "follow_action_numerator", "follow_action_denominator"),
                                 ("follow_24h_rate", "follow_numerator", "follow_denominator"),
                                 ("linked_verification_rate", "linked_verification_numerator", "verification_denominator"),
                                 ("verification_rate", "verification_numerator", "verification_denominator")]:
            item[result] = round(item[num] / item[den], 6) if item[den] else None
        return item

    rows = sort_ranking_rows([finish(item) for item in grouped.values()], sort_by, sort_order)
    totals = finish(totals)
    if national_sales_scope(scope_store_ids, group_name, service_center_name, district_name, area_name, store_id):
        # Frozen sample rows exist even where the sales owner could not be resolved.
        missing, used = session.execute(select(func.count(), func.count().filter(
            samples.c.evidence_json["verified"].as_boolean().is_(True))).where(
            samples.c.run_id == run["run_id"], samples.c.metric_key == "order_count",
            samples.c.status == "unresolved")).one()
        apply_national_sales(totals, totals["order_count"] + missing,
                             totals["order_verification_numerator"] + used)
    return dict(period_start=period_start, period_end=period_end - timedelta(days=1), level=level,
        total=len(rows), page=page, page_size=page_size,
        rows=rows if page_size is None else rows[(page - 1)*page_size:page*page_size],
        totals=totals, latest_observed_at=run["observed_through"],
        product_scope=product_scope, metric_definitions={**DEFINITIONS, **SCOPE_DEFINITIONS,
            "order_count": DEFINITIONS["order_count"].replace("精诚养车", PRODUCT_SCOPE_LABELS[product_scope])},
        data_mode=run["data_mode"], snapshot_id=run["run_id"], eligibility_version=run["eligibility_version"],
        quality_json=run["quality_json"] if scope_store_ids is None else {},
        preview_note=("虚拟测试数据，仅用于验证计算逻辑；有效门店数为测试名单，不是实际1531家。"
                      if run["data_mode"] == "synthetic" else ""))


def sort_ranking_rows(rows: list[dict], sort_by: str, sort_order: str = "DESC") -> list[dict]:
    """Shared board/export competition ranking; null samples always come last."""
    rows = sorted((dict(row) for row in rows), key=lambda row: row["name"])
    non_null = [row for row in rows if row[sort_by] is not None]
    non_null.sort(key=lambda row: row[sort_by], reverse=sort_order.upper() != "ASC")
    rows = non_null + [row for row in rows if row[sort_by] is None]
    rank, previous = 0, object()
    for index, row in enumerate(rows, 1):
        if row[sort_by] != previous:
            rank, previous = index, row[sort_by]
        row["rank"] = rank if row[sort_by] is not None else None
    return rows
