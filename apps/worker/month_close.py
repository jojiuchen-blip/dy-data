"""Natural-month close planner (Asia/Shanghai), watermark-versioned.

Dispatch is keyed by a *verifiable* collection-completion watermark, not by a
raw impact counter: a month is only billable once every business date in that
month has a successful ``finalize`` job row (``job_runs.job_kind='finalize'``,
``status='success'``, ``business_date`` inside the month).  That is the same
durable signal the daily scheduler uses to call a day complete.

Consequences:

* the job id embeds the watermark fingerprint, so a month that gains late
  source after a successful close produces a *new* stable versioned job;
* an unchanged watermark is idempotent (the same id already exists);
* October onward dispatches calculation from complete frozen inputs, even
  before eligible fees exist; public publication readiness stays strict;
* an incomplete month is **fail-closed**: nothing is dispatched;
* a locked month (``statement_status = 4``) is refused outright.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Text, and_, any_, bindparam, func, or_, select, text, union
from sqlalchemy.dialects.postgresql import ARRAY, insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dy_api.db import session_scope
from apps.api.dy_api.rule_utils import normalize_owner_account_name
from apps.api.dy_api.models import (
    DataQualityIssue, FinanceOperationAudit,
    InvoiceRecord, JobImpact, JobRun, ManagementCarryforwardApplication, PromotionInvoice, PromotionInvoiceAllocation,
    SettlementCarryforwardSource, SettlementFeeAdjustment,
    SettlementFeeResult,
    SettlementFeeResultCurrent,
    SettlementStatement, SettlementMonthClose,
    AccountQualificationObservation, AccountQualificationSnapshot, AccountQualificationVersion,
    DimAwemeAccount, DimNonCommissionOwnerAccount, DimSkuProductRule,
    DimStore, DimStorePoiMapping, DouyinRefundEvent, HistoricalSaleAttributionDecision,
    RawAwemeBinding, RawDouyinClue, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementScopeRule, SkuFeeRule,
)
from apps.worker.historical_sale_attribution import month_decision_digest
from apps.worker.account_qualification import (
    FIRST_MONTH, ROSTER_NAME_FIELDS, SALE_IDENTITY_MATCH_POLICY, SALE_NAME_PATHS,
    AccountQualificationError, freeze_month, frozen_version,
    month_bounds, _store_evidence,
)
from apps.worker.collectors.orders import (
    COMMISSION_SALE_CHANNELS, ORDER_DOUYIN_ID_PATHS, ORDER_SALE_CHANNEL_PATHS, ORDER_SALE_ROLE_PATHS,
)
from apps.worker.priority_scheduler import _day_state, _priority_rows_for_day
from apps.worker.repositories import upsert_data_quality_issue
from apps.worker.sale_identity import (
    DAILY_ROSTER_SOURCE, TRANSFER_UID_PATHS,
    daily_roster_id, daily_roster_names, paired_order_scope, shanghai_day,
)
from apps.worker.settlement import (
    FORMAL_SETTLEMENT_START,
    _canonical_fingerprint_value, _moved_verification_impact_condition,
)
from apps.worker.settlement_rebuild import (
    SETTLEMENT_REBUILD_JOB_NAME,
    settlement_month_scope_metadata,
)
from apps.worker.standalone_month_close import (
    APPROVED_MONTH, VERIFIED_AMOUNTS_APPROVAL_KEY, VERIFIED_AMOUNTS_AUDIT_PREFIX, VERIFIED_AMOUNTS_OPERATION,
    standalone_close_month, verified_amounts_close_receipt,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
LOCKED_STATEMENT_STATUS = 4

# Automatic month close is enabled.  Every per-month guard stays in force:
# fail-closed completeness (every Shanghai business day published), lock
# refusal and serialization against other rebuilds. October qualification
# bootstraps calculation; positive/all-pinned current results gate publication.
MONTH_CLOSE_ENABLED = True
MONTH_CLOSE_DISCOVERY_SECONDS = 15 * 60
MONTH_CLOSE_PREPARE_SECONDS = 60
SELLER_PAIRING_OWNER_BATCH_SIZE = 64
# Separate from qualification/evidence and daily writer admission locks.
_MONTH_CLOSE_DISCOVERY_LOCK = 7462180073
_DiscoveryPhase = Literal["synchronous", "prepare", "snapshot"]

WATERMARK_INCOMPLETE = "watermark_incomplete"
NO_CURRENT_RESULTS = "no_current_results"
LOCKED = "locked"
ACTIVE_REBUILD = "active_rebuild"
READY = "ready"
QUALIFICATION_NOT_READY = "account_qualification_not_ready"
STORE_EVIDENCE_NOT_READY = "store_evidence_not_ready"
COUPON_LEDGER_NOT_READY = "coupon_ledger_not_ready"
LAIKE_NOT_READY = "laike_export_not_ready"
CALCULATION_READY = "calculation_ready"
CALCULATION_INPUT_PROTOCOL = "month-close-calculation-v1"
MONTHLY_CLOSE_POLICY = "monthly-billing-sale-name-v3"

# Operator-visible readiness alert type.  One row per (business_month, state),
# removed again as soon as the month becomes dispatchable.
READINESS_ISSUE_TYPE = "month_close_source_not_ready"
_NOT_READY_STATES = (
    WATERMARK_INCOMPLETE, NO_CURRENT_RESULTS, LOCKED, QUALIFICATION_NOT_READY,
    STORE_EVIDENCE_NOT_READY, COUPON_LEDGER_NOT_READY, LAIKE_NOT_READY,
)

_logger = logging.getLogger("apps.worker.month_close")


def readiness_issue_id(business_month: str, state: str) -> str:
    """Stable dedupe key for a month's readiness alert."""

    return f"month-close-readiness:{business_month}:{state}"


def _in_formal_window(business_month: str) -> bool:
    return business_month >= FORMAL_SETTLEMENT_START.strftime("%Y-%m")


def previous_business_month(now: datetime | None = None) -> str:
    """The last fully completed Shanghai calendar month (``YYYY-MM``)."""

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local = current.astimezone(SHANGHAI)
    return (local.date().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def month_business_dates(business_month: str) -> tuple[date, ...]:
    """Every calendar date of one ``YYYY-MM`` month."""

    start = date.fromisoformat(f"{business_month}-01")
    next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return tuple(
        start + timedelta(days=offset)
        for offset in range((next_month - start).days)
    )


def month_current_results_fingerprint(
    session: Session, business_month: str
) -> tuple[str, int]:
    """Fingerprint of the month's *current* commission results.

    Ordered by ``(coupon_id, fee_direction, fee_result_id)`` so the value is
    stable for one result set and changes the moment late source adds or
    replaces a current result.
    """

    rows = session.execute(
        select(
            SettlementFeeResult.coupon_id,
            SettlementFeeResult.fee_direction,
            SettlementFeeResult.fee_result_id,
        )
        .join(
            SettlementFeeResultCurrent,
            SettlementFeeResultCurrent.fee_result_id
            == SettlementFeeResult.fee_result_id,
        )
        .where(SettlementFeeResult.original_business_month == business_month)
        .order_by(
            SettlementFeeResult.coupon_id,
            SettlementFeeResult.fee_direction,
            SettlementFeeResult.fee_result_id,
        )
        .execution_options(yield_per=500)
    )
    digest = hashlib.sha256()
    count = 0
    try:
        for coupon, direction, result in rows:
            if count:
                digest.update(b";")
            digest.update(f"{coupon}|{direction}|{result}".encode("utf-8"))
            count += 1
    finally:
        rows.close()
    return digest.hexdigest()[:12], count


def published_days_revisions(
    session: Session, business_month: str
) -> list[str] | None:
    """Per-day finalize revisions, or ``None`` when any day is unpublished."""

    revisions: list[str] = []
    for day in month_business_dates(business_month):
        state = _day_state(day, _priority_rows_for_day(session, day))
        if state.state != "success":
            return None
        finalize_rows = [row for row in state.rows if row.job_kind == "finalize"]
        if len(finalize_rows) != 1:
            return None
        revisions.append(f"{day.isoformat()}@{finalize_rows[0].job_id}")
    return revisions


def month_source_watermark(session: Session, business_month: str) -> str | None:
    """Fingerprint of the month's billable source, or ``None`` when not ready.

    Readiness requires **both**:

    1. every Shanghai business day of the month is *published* — the real
       priority-scheduler condition (``_day_state`` over
       ``_priority_rows_for_day``), because production does not write a per-day
       ``business_date`` on ``finalize`` rows; and
    2. at least one current commission result exists for the month, so a month
       whose rules/account mapping are not yet in place can never reach
       statement or projection generation.

    The revision per day is that day's finalize ``job_id`` and the result set is
    fingerprinted by ``(coupon, direction, fee_result_id)``, so late source
    advances the watermark while older or failed rows never do.  Anything
    unknown or missing returns ``None``: fail closed.
    """

    qualification = _qualification_digest(session, business_month)
    if business_month >= FIRST_MONTH and qualification is None:
        return None
    revisions = published_days_revisions(session, business_month)
    if revisions is None:
        return None
    results_fingerprint, result_count = month_current_results_fingerprint(
        session, business_month
    )
    if result_count == 0:
        # Zero commission results must never reach statement generation.
        return None
    return _watermark_from(revisions, results_fingerprint, month_decision_digest(session, business_month), qualification)


def _watermark_from(revisions: list[str], results_fingerprint: str, decision_digest: str | None = None, qualification_digest: str | None = None) -> str:
    payload = ",".join(revisions) + "||" + results_fingerprint
    if decision_digest is not None:
        payload += "||historical-sale-attribution:" + decision_digest
    if qualification_digest is not None:
        payload += "||account-qualification:" + qualification_digest
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def month_close_preflight(session: Session, business_month: str) -> tuple[str, str | None]:
    """Return ``(state, watermark)`` for one month without changing anything.

    The states are deliberately distinguishable so an operator alert can say
    *why* a month cannot close: unpublished days, no billable result, or a
    locked statement.
    """

    if not _in_formal_window(business_month):
        return WATERMARK_INCOMPLETE, None
    locked = session.scalar(
        select(SettlementStatement.statement_id)
        .where(
            SettlementStatement.statement_month == business_month,
            SettlementStatement.statement_status == LOCKED_STATEMENT_STATUS,
        )
        .limit(1)
    )
    if locked is not None:
        return LOCKED, None
    qualification = _qualification_digest(session, business_month)
    if business_month >= FIRST_MONTH and qualification is None:
        return QUALIFICATION_NOT_READY, None
    revisions = published_days_revisions(session, business_month)
    if revisions is None:
        return WATERMARK_INCOMPLETE, None
    results_fingerprint, result_count = month_current_results_fingerprint(
        session, business_month
    )
    if result_count == 0:
        return NO_CURRENT_RESULTS, None
    watermark = _watermark_from(revisions, results_fingerprint, month_decision_digest(session, business_month), qualification)
    if _active_rebuild_exists(session):
        return ACTIVE_REBUILD, watermark
    return READY, watermark


def _qualification_digest(session: Session, business_month: str) -> str | None:
    if business_month < FIRST_MONTH:
        return None
    try:
        version = require_current_month_qualification(session, business_month)
        evidence = _store_evidence(session, version)
    except AccountQualificationError:
        return None
    mapping_digest = ":" + evidence.content_sha256 if evidence is not None else ""
    return version.version_id + ":" + version.content_sha256 + mapping_digest


def require_current_month_qualification(session: Session, business_month: str) -> AccountQualificationVersion | None:
    """Require the frozen month version on every current fee, never change fees."""
    if business_month < FIRST_MONTH:
        return None
    version = frozen_version(session, business_month)
    from apps.worker.monthly_close_scope import monthly_fee_evidence_condition

    # Existing old/unpinned results may not pass a month-end preflight merely
    # because at least one other result uses the new basis.
    mismatch = session.scalar(select(SettlementFeeResult.fee_result_id).join(
        SettlementFeeResultCurrent,
        SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
    ).where(
        SettlementFeeResult.original_business_month == business_month,
        (SettlementFeeResult.account_qualification_version_id.is_(None)
         | (SettlementFeeResult.account_qualification_version_id != version.version_id)),
    ).limit(1))
    if mismatch is not None:
        raise AccountQualificationError("current_fee_qualification_version_mismatch")
    unproven_sale = session.scalar(select(SettlementFeeResult.fee_result_id).join(
        SettlementFeeResultCurrent,
        SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
    ).where(
        SettlementFeeResult.original_business_month == business_month,
        ~monthly_fee_evidence_condition(
            version, store_evidence_version_id=session.info.get("monthly_store_evidence_version_id"),
            preserve_frozen_store_evidence=True,
        ),
    ).limit(1))
    if unproven_sale is not None:
        raise AccountQualificationError("current_fee_sale_name_basis_mismatch")
    return version


def _calculation_inputs_digest(
    session: Session, business_month: str, revisions: list[str], *, monthly: bool = False,
) -> str:
    """Stream only the month's source graph; fee outputs never advance this key."""
    from apps.worker.monthly_personal_exclusions import load_reviewed_coupon_exclusions
    from apps.worker.receipt_amounts import settlement_ledger_basis_required
    from apps.worker.standalone_month_close import standalone_close_month

    version = frozen_version(session, business_month)
    standalone = monthly and standalone_close_month(session, version.version_id) == business_month
    store_evidence = _store_evidence(session, version)
    _, end = month_bounds(business_month)
    start = datetime.fromisoformat(f"{business_month}-01").replace(tzinfo=SHANGHAI).astimezone(timezone.utc)
    postgres = session.get_bind().dialect.name == "postgresql"

    def in_ids(column, values):
        keys = sorted(values)
        if postgres:
            return column == any_(bindparam(None, value=keys, type_=ARRAY(Text())))
        return column.in_(keys)

    # Historical fee keys are source addresses only. Keep them after a current
    # pointer retires, so calculation output cannot shrink its own input scope.
    historical_coupons = select(SettlementFeeResult.coupon_id).where(
        SettlementFeeResult.original_business_month == business_month)
    current_verifies = select(RawDouyinVerifyRecord.coupon_id).where(
        RawDouyinVerifyRecord.verify_time >= start, RawDouyinVerifyRecord.verify_time < end,
    )
    if monthly:
        from apps.worker.settlement import _monthly_cancellation_condition
        candidates = union(historical_coupons, current_verifies, select(RawDouyinVerifyRecord.coupon_id).where(
            _monthly_cancellation_condition(business_month, standalone=standalone),
        )).subquery("month_close_candidates")
    else:
        candidates = union(historical_coupons, current_verifies).subquery("month_close_candidates")
    # Read the addresses once in the calculation snapshot. Inlining the full
    # cohort union into every cursor makes PostgreSQL repeatedly plan joins
    # against all historical verification and impact rows.
    month_coupons = set(session.scalars(select(candidates.c.coupon_id).where(candidates.c.coupon_id.is_not(None))))
    order_sources = [
        select(RawDouyinOrderCoupon.order_id).where(in_ids(RawDouyinOrderCoupon.coupon_id, month_coupons)),
        select(SettlementFeeResult.order_id).where(SettlementFeeResult.original_business_month == business_month),
    ]
    if monthly:
        from apps.worker.monthly_fee_corrections import approved_month_correction_condition

        # A refund can belong to this close even though the original coupon
        # was verified and billed in a previous month.
        refund_start = DouyinRefundEvent.occurred_at >= start
        if not standalone:
            refund_start = or_(refund_start, DouyinRefundEvent.successful_observed_at >= start)
        refund_orders = select(DouyinRefundEvent.order_id).where(
            DouyinRefundEvent.occurred_at < end,
            refund_start,
        )
        order_sources.append(refund_orders)
    order_scope = union(*order_sources).subquery("month_close_orders")
    orders = set(session.scalars(select(order_scope.c.order_id).where(order_scope.c.order_id.is_not(None))))
    all_coupons = month_coupons.union(session.scalars(select(RawDouyinOrderCoupon.coupon_id).where(
        in_ids(RawDouyinOrderCoupon.order_id, orders), RawDouyinOrderCoupon.coupon_id.is_not(None),
    )))
    order_scope_condition = in_ids(RawDouyinOrder.order_id, orders)
    verify_scope_condition = in_ids(RawDouyinVerifyRecord.coupon_id, all_coupons)
    skus, owners, names, relevant_handles, sale_dates = set(), set(), set(), set(), set()
    for sku_id, owner, name, handle, paid_at in session.execute(select(
        RawDouyinOrder.sku_id, RawDouyinOrder.owner_account_id, RawDouyinOrder.owner_account_name,
        RawDouyinOrder.owner_douyin_uid, func.coalesce(RawDouyinOrder.pay_time, RawDouyinOrder.sale_time),
    ).where(order_scope_condition).execution_options(yield_per=500)):
        if sku_id is not None:
            skus.add(sku_id)
        if owner is not None:
            owners.add(owner)
        if name is not None:
            names.add(name)
        if handle:
            relevant_handles.add(handle.strip())
        if paid_at is not None:
            sale_dates.add(shanghai_day(paid_at))
    verify_ids, verify_pois = set(), set()
    for verify_id, poi_id, sku_id in session.execute(select(
        RawDouyinVerifyRecord.verify_id, RawDouyinVerifyRecord.poi_id, RawDouyinVerifyRecord.sku_id,
    ).where(verify_scope_condition).execution_options(yield_per=500)):
        verify_ids.add(verify_id)
        if poi_id is not None:
            verify_pois.add(poi_id)
        if sku_id is not None:
            skus.add(sku_id)
    relevant_names = {name.strip() for name in names if name}
    clue = RawDouyinClue
    clue_handle = clue.raw_payload["author_douyin_id"].as_string()
    clue_scope = and_(in_ids(clue.order_id, orders), in_ids(clue.author_nickname, names),
                      clue.create_time_detail < end, clue.source_run_id.is_not(None),
                      clue.source_file.is_(None), clue_handle.is_not(None))
    relevant_handles.update(value.strip() for value in session.scalars(select(clue_handle).where(clue_scope).distinct())
                            if isinstance(value, str) and value)
    # Fetch the cohort's owners once. Small predicates let the pairing reads
    # use the owner index, including when projecting the original JSON fields.
    pairing_owner_ids = sorted(owner for owner in owners if owner)
    pairing_scopes = [
        and_(RawDouyinOrder.owner_account_id.in_(pairing_owner_ids[offset:offset + SELLER_PAIRING_OWNER_BATCH_SIZE]),
             paired_order_scope(end))
        for offset in range(0, len(pairing_owner_ids), SELLER_PAIRING_OWNER_BATCH_SIZE)
    ]
    for pairing_scope in pairing_scopes:
        relevant_handles.update(session.scalars(select(RawDouyinOrder.owner_douyin_uid).where(pairing_scope).distinct()))
    observation = AccountQualificationObservation
    daily_rosters = list(session.scalars(select(observation).where(
        observation.observation_id.in_(sorted(daily_roster_id(day) for day in sale_dates)),
        observation.source_type == DAILY_ROSTER_SOURCE, observation.state == "success",
        observation.complete.is_(True), observation.ended_at < end,
        observation.content_sha256.is_not(None),
    ).order_by(observation.observation_id)))
    for roster in daily_rosters:
        observed_names = daily_roster_names(session, roster.content_sha256)
        relevant_handles.update(handle for name in relevant_names & observed_names.keys()
                                for handle in observed_names[name] if handle)
    snapshot = session.get(AccountQualificationSnapshot, version.content_sha256)
    if snapshot is None:
        raise AccountQualificationError("qualification_snapshot_missing")
    alias_identities = ({identity for name in relevant_names for identity in store_evidence.alias_identities(name)}
                        if store_evidence is not None else set())
    frozen_pois, frozen_stores = set(), set()
    for record in snapshot.records_json:
        payload = record.get("raw_payload") or {}
        record_names = {str(payload[key]).strip() for key in ROSTER_NAME_FIELDS if payload.get(key)}
        if record.get("douyin_nickname"):
            record_names.add(str(record["douyin_nickname"]).strip())
        if (record_names & relevant_names or record.get("douyin_id") in relevant_handles
                or (record.get("account_id"), record.get("douyin_id")) in alias_identities):
            if record.get("poi_id"):
                frozen_pois.add(str(record["poi_id"]).strip())
            if store_evidence is not None:
                frozen_stores.update(store_evidence.account_store_ids(record.get("account_id")))
                frozen_stores.update(store_evidence.poi_store_ids(record.get("poi_id")))
            elif record.get("store_id"):
                frozen_stores.add(str(record["store_id"]).strip())
    digest = hashlib.sha256(json.dumps({"protocol": MONTHLY_CLOSE_POLICY if monthly else CALCULATION_INPUT_PROTOCOL,
        "sale_account_match_policy": SALE_IDENTITY_MATCH_POLICY,
        "month": business_month,
        "days": revisions, "qualification": [version.version_id, version.content_sha256],
        "decisions": month_decision_digest(session, business_month)}, sort_keys=True).encode())
    if monthly:
        # Recalculate an open month when the cancellation rule changes even if
        # the source records and the frozen billing contract are identical.
        digest.update(b"\0unbooked_cancellation_rule_v2")
        digest.update(json.dumps(
            {"commission_sale_channels": sorted(COMMISSION_SALE_CHANNELS),
             "excluded_sale_role": "职人"}, separators=(",", ":"),
        ).encode())
    if store_evidence is not None:
        digest.update(json.dumps(store_evidence.as_context(), sort_keys=True).encode())
    if daily_rosters:
        digest.update(json.dumps([(row.observation_id, row.content_sha256) for row in daily_rosters],
                                 separators=(",", ":")).encode())
    exclusions = load_reviewed_coupon_exclusions(session, business_month)
    if exclusions:
        approval_digests = sorted({approval.approval_sha256 for approval in exclusions.values()})
        digest.update(json.dumps({"personal_coupon_exclusions": approval_digests}, separators=(",", ":")).encode())
    def feed(model, condition, fields, paths=(), extra=()):
        # JSON paths retain type/presence (missing != null != zero), while
        # excluding unrelated large payloads and collector processing times.
        columns = [getattr(model, field) for field in fields]
        columns.extend(extra)
        for path in paths:
            expression = model.raw_payload
            for key in path:
                expression = expression[key]
            kind = (func.jsonb_typeof(expression) if postgres
                    else func.json_type(model.raw_payload, "$." + ".".join(json.dumps(key, ensure_ascii=False) for key in path)))
            columns.extend((expression, kind))
        digest.update(model.__tablename__.encode())
        rows = session.execute(select(*columns).where(condition).order_by(*[getattr(model, field) for field in fields[:1]])
                               .execution_options(yield_per=500))
        try:
            for row in rows:
                digest.update(json.dumps(list(row), ensure_ascii=False, sort_keys=True,
                                         default=_canonical_fingerprint_value, separators=(",", ":")).encode())
                digest.update(b"\n")
        finally:
            rows.close()

    feed(RawDouyinOrder, order_scope_condition,
         ("order_id", "order_status", "order_status_normalized", "sku_id", "pay_time", "sale_time", "owner_account_id", "owner_douyin_uid", "owner_account_name", "sale_channel", "sale_channel_raw", "sale_role"),
         (("receipt_amount",), ("sub_order_amount_infos",), ("count",), ("owner_account_id",), ("owner_douyin_uid",),
          ("sale_info", "transfer_uid"), ("sale_info", "account_id"), ("sale_info", "transfer_douyin_uid"),
          ("order_sale_info", "transfer_uid"), ("order_sale_info", "transfer_douyin_uid"),
          *(tuple(path.split(".")) for path in (*SALE_NAME_PATHS, *ORDER_SALE_ROLE_PATHS, *ORDER_SALE_CHANNEL_PATHS))))
    feed(RawDouyinOrderCoupon, in_ids(RawDouyinOrderCoupon.order_id, orders),
         ("coupon_id", "order_id", "raw_order_id", "order_item_id", "coupon_status", "coupon_status_normalized", "coupon_refunded_cent", "coupon_refunded_amount_cent", "coupon_refund_time", "latest_refund_at"), (("receipt_amount",),))
    verify_digest_fields = (func.coalesce(RawDouyinVerifyRecord.source_run_id, "") != "",)
    if settlement_ledger_basis_required():
        digest.update(b"\0coupon_verified_ledger_total_v2")
        verify_digest_fields += (RawDouyinVerifyRecord.settlement_ledger,)
    feed(RawDouyinVerifyRecord, verify_scope_condition,
         ("verify_id", "coupon_id", "verify_status", "verify_time", "poi_id", "sku_id", "cancel_time"),
         tuple((key,) for key in ("verify_id", "id", "coupon_id", "certificate_id", "code", "verify_time", "cancel_time")),
         extra=verify_digest_fields)
    feed(clue, clue_scope, ("clue_row_key", "order_id", "author_nickname", "create_time_detail"),
         (("order_id",), ("author_nickname",), ("author_douyin_id",)))
    pairing_fields = tuple(tuple(path.split(".")) for path in ("owner_account_id", "sale_info.account_id",
                                                                 *TRANSFER_UID_PATHS, *ORDER_DOUYIN_ID_PATHS))
    for pairing_scope in pairing_scopes:
        feed(RawDouyinOrder, pairing_scope, ("order_id", "owner_account_id", "owner_douyin_uid"), pairing_fields)
    feed(DouyinRefundEvent, in_ids(DouyinRefundEvent.order_id, orders),
         ("refund_event_id", "order_id", "coupon_id", "refund_type", "refund_status", "refund_amount_cent", "occurred_at"),
         (("ledger_refund_evidence", "verify_id"), ("ledger_refund_evidence", "verify_time")),
         extra=(func.coalesce(DouyinRefundEvent.successful_observed_at, DouyinRefundEvent.created_at),))
    sku_scope = in_ids(DimSkuProductRule.sku_id, skus)
    feed(DimSkuProductRule, sku_scope,
         ("sku_id", "product_scope", "product_type", "owner_account_id", "owner_account_name", "is_active_product", "product_status_normalized", "sync_status"))
    feed(SkuFeeRule, in_ids(SkuFeeRule.sku_id, skus) & (SkuFeeRule.effective_date <= end.date()),
         ("rule_version", "sku_id", "promotion_service_fee_rate", "management_service_fee_rate", "effective_date", "effective_at", "rule_status"))
    feed(SettlementScopeRule, SettlementScopeRule.owner_account_id.in_(
         select(DimSkuProductRule.owner_account_id).where(sku_scope)) & (SettlementScopeRule.effective_month <= business_month),
         ("scope_rule_version", "effective_month", "owner_account_id", "sale_channel_normalized", "is_active"))
    mapping_pois, effective_stores = set(verify_pois), set(frozen_stores)
    if store_evidence is None:
        bindings = or_(in_ids(RawAwemeBinding.account_id, owners), in_ids(RawAwemeBinding.douyin_nickname, names))
        binding_owners, binding_pois = set(), set()
        for account_id, poi_id in session.execute(select(RawAwemeBinding.account_id, RawAwemeBinding.poi_id)
                                                  .where(bindings).distinct()):
            if account_id is not None:
                binding_owners.add(account_id)
            if poi_id is not None:
                binding_pois.add(poi_id)
        account_scope = in_ids(DimAwemeAccount.account_id, owners | binding_owners)
        feed(DimAwemeAccount, account_scope,
             ("account_id", "store_id", "binding_status", "valid_from", "valid_to"))
        feed(RawAwemeBinding, bindings,
             ("binding_key", "account_id", "douyin_id", "douyin_nickname", "poi_id", "binding_status"),
             tuple((key,) for key in ("账号类型", "account_type", "craftsman_uid", "account_id_for_settlement", "bind_status", "bind_start_time", "bind_end_time", "poi_id")))
        mapping_pois.update(binding_pois | frozen_pois)
        effective_stores.update(binding_owners)
        effective_stores.update(store for store in session.scalars(select(DimAwemeAccount.store_id)
                                                                  .where(account_scope).distinct()) if store is not None)
        effective_stores.update(session.scalars(select(HistoricalSaleAttributionDecision.store_id).where(
            HistoricalSaleAttributionDecision.business_month == business_month,
        ).distinct()))
    mapping_scope = in_ids(DimStorePoiMapping.poi_id, mapping_pois)
    feed(DimStorePoiMapping, mapping_scope, ("poi_id", "store_id"))
    effective_stores.update(session.scalars(select(DimStorePoiMapping.store_id).where(mapping_scope).distinct()))
    feed(DimStore, in_ids(DimStore.store_id, effective_stores), ("store_id", "is_active"))
    # The policy normalizes Unicode, whitespace and dash aliases. Evaluate
    # only distinct related names, then query their exact configuration keys.
    normalized_names = sorted({normalize_owner_account_name(name) for name in names if name})
    for offset in range(0, len(normalized_names), 500):
        feed(DimNonCommissionOwnerAccount,
             DimNonCommissionOwnerAccount.normalized_owner_account_name.in_(normalized_names[offset:offset + 500]),
             ("normalized_owner_account_name", "owner_account_name", "is_active"))
    if monthly:
        if not standalone:
            previous = previous_business_month(start)
            prior = session.get(SettlementMonthClose, previous)
            if prior is not None:
                digest.update(json.dumps([prior.source_input_sha256, prior.is_complete,
                    prior.blocked_store_ids, prior.unscoped_issue_count], separators=(",", ":")).encode())
        feed(JobImpact, (JobImpact.entity_type == "verify") & in_ids(JobImpact.entity_key, verify_ids),
            ("id", "entity_key", "old_values_json", "new_values_json"))
        feed(JobImpact, _moved_verification_impact_condition(start, end),
            ("id", "entity_key", "old_values_json", "new_values_json"))
        feed(SettlementFeeAdjustment, (SettlementFeeAdjustment.adjustment_posting_month == business_month)
             & approved_month_correction_condition(SettlementFeeAdjustment.adjustment_id),
             ("adjustment_id", "original_fee_result_id", "coupon_id", "fee_direction",
              "adjustment_fee_cent", "rule_version"))
    if standalone:
        # A November reversal may use a prior fee as evidence without waiting
        # for the prior close. Include changes to that basis, but no new
        # November results or postings written by this calculation.
        prior_fees = and_(SettlementFeeResult.original_business_month < business_month,
                          in_ids(SettlementFeeResult.coupon_id, all_coupons))
        prior_fee_ids = select(SettlementFeeResult.fee_result_id).where(prior_fees)
        has_pointer = select(SettlementFeeResultCurrent.fee_result_id).where(
            SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
        ).exists()
        feed(SettlementFeeResult, prior_fees,
             ("fee_result_id", "coupon_id", "fee_direction", "qualifying_verify_id", "qualifying_verify_time",
              "source_amount_cent", "refunded_amount_cent", "fee_base_cent", "fee_amount_cent",
              "fee_rate", "calculated_at", "rule_version", "sale_store_id", "verify_store_id",
              "reverification_anchor_id", "result_version"), extra=(has_pointer,))
        feed(SettlementFeeAdjustment, SettlementFeeAdjustment.original_fee_result_id.in_(prior_fee_ids)
             & or_(SettlementFeeAdjustment.adjustment_posting_month < business_month,
                   SettlementFeeAdjustment.occurred_at < start),
             ("adjustment_id", "refund_event_id", "adjustment_type", "adjustment_base_cent",
              "adjustment_fee_cent", "adjustment_posting_month"))
        feed(SettlementCarryforwardSource, SettlementCarryforwardSource.original_fee_result_id.in_(prior_fee_ids)
             & (SettlementCarryforwardSource.event_month < business_month),
             ("carryforward_source_id", "source_event_key", "adjustment_base_cent", "adjustment_fee_cent"))
    if monthly and not standalone:
        legacy_credits = select(SettlementStatement.statement_id).where(
            SettlementStatement.statement_month < FIRST_MONTH, SettlementStatement.is_current.is_(True),
            or_(SettlementStatement.promotion_net_fee_cent < 0, SettlementStatement.management_net_fee_cent < 0),
        )
        allocated = PromotionInvoiceAllocation.statement_id.in_(legacy_credits)
        carried = ManagementCarryforwardApplication.source_statement_id.in_(legacy_credits)
        feed(PromotionInvoiceAllocation, allocated,
             ("allocation_id", "statement_id", "invoice_id", "allocated_amount_cent", "is_current"))
        feed(PromotionInvoice, PromotionInvoice.invoice_id.in_(
             select(PromotionInvoiceAllocation.invoice_id).where(allocated)),
             ("invoice_id", "invoice_status", "is_current", "is_tombstone"))
        feed(ManagementCarryforwardApplication, carried,
             ("id", "source_statement_id", "invoice_id", "applied_amount_cent", "is_current"))
        feed(InvoiceRecord, InvoiceRecord.invoice_id.in_(
             select(ManagementCarryforwardApplication.invoice_id).where(carried)),
             ("invoice_id", "invoice_status", "invoice_amount_cent", "is_current", "is_tombstone"))
    if monthly:
        from apps.worker.laike_close.batch import enabled, proof

        if enabled(business_month):
            receipt = proof(business_month)
            if receipt is None:
                raise ValueError("missing Laike source during close")
            digest.update(b"laike-monthly-v1:" + receipt[1].encode())
    return digest.hexdigest()


def _calculation_preflight(session: Session, business_month: str) -> tuple[str, str | None]:
    """A complete frozen source may start calculation before any fee is pinned."""
    if session.scalar(select(SettlementStatement.id).where(
        SettlementStatement.statement_month == business_month,
        SettlementStatement.statement_status == LOCKED_STATEMENT_STATUS,
    ).limit(1)) is not None:
        return LOCKED, None
    revisions = published_days_revisions(session, business_month)
    if revisions is None:
        return WATERMARK_INCOMPLETE, None
    watermark = _calculation_inputs_digest(session, business_month, revisions)
    return (ACTIVE_REBUILD if _active_rebuild_exists(session) else CALCULATION_READY), watermark


def _sync_readiness_issue(
    session: Session, business_month: str, state: str
) -> str | None:
    """Keep exactly one alert per (month, state); clear it once ready.

    Never touches commission results or statements.
    """

    rows = list(
        session.scalars(
            select(DataQualityIssue).where(
                DataQualityIssue.issue_type == READINESS_ISSUE_TYPE
            )
        )
    )
    mine = [
        row
        for row in rows
        if (row.raw_context_json or {}).get("business_month") == business_month
    ]
    if state not in _NOT_READY_STATES:
        for row in mine:
            session.delete(row)
        return None
    keep = readiness_issue_id(business_month, state)
    for row in mine:
        if row.issue_id != keep:
            session.delete(row)
    upsert_data_quality_issue(
        session,
        keep,
        issue_type=READINESS_ISSUE_TYPE,
        message=(
            f"{business_month} 月结未派发：{state}；来源未就绪前不会生成账单。"
        ),
        severity="warning",
        raw_context_json={"business_month": business_month, "state": state},
    )
    return keep


def month_close_job_id(business_month: str, watermark: str) -> str:
    """Stable idempotency key per (month, source watermark)."""

    return f"settlement-month-close-{business_month}-w{watermark}"


def ensure_month_close_job(
    factory: sessionmaker, *, now: datetime | None = None, bounded: bool = False,
) -> str | None:
    """Dispatch a finished month's close once per source watermark.

    Resident background discovery uses short evidence transactions and a bounded
    consistent snapshot. Direct and one-shot invocations keep their synchronous
    discovery behavior.
    """

    if factory is None or not MONTH_CLOSE_ENABLED:
        return None
    from src.dy_data.settlement_schedule import monthly_settlement_enabled
    from apps.worker.laike_close.batch import enabled as laike_enabled

    certified = monthly_settlement_enabled()
    if not certified and laike_enabled(previous_business_month(now)):
        raise ValueError("Laike close cannot fall back to legacy settlement")
    if bounded:
        return _discover_month_close(factory, now=now, certified=certified)
    if certified:
        return _ensure_certified_close_job(factory, now=now)
    with session_scope(factory) as session:
        return _queue_legacy_close(session, previous_business_month(now), now=now)


def _remaining_dispatch_seconds(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("month close discovery deadline exceeded")
    return remaining


@contextmanager
def _bounded_dispatch_session(
    factory: sessionmaker, *, deadline: float, snapshot: bool,
) -> Iterator[Session]:
    _remaining_dispatch_seconds(deadline)
    with session_scope(factory) as session:
        if session.get_bind().dialect.name == "postgresql":
            # Freeze must see a capture committed while waiting for its advisory
            # lock. Only the later digest should use a fixed MVCC snapshot.
            isolation = "REPEATABLE READ" if snapshot else "READ COMMITTED"
            session.execute(text(f"SET TRANSACTION ISOLATION LEVEL {isolation}"))
            remaining_ms = max(1, int(_remaining_dispatch_seconds(deadline) * 1000))
            budgets = {
                "lock_timeout": min(1000, remaining_ms),
                "statement_timeout": min(180000, remaining_ms),
                "idle_in_transaction_session_timeout": min(60000, remaining_ms),
            }
            if session.get_bind().dialect.server_version_info >= (17,):
                budgets["transaction_timeout"] = remaining_ms
            # Preserve narrower timeout settings supplied by the deployment.
            settings = session.execute(text(
                "SELECT name, setting FROM pg_settings WHERE name IN "
                "('lock_timeout', 'statement_timeout', "
                "'idle_in_transaction_session_timeout', 'transaction_timeout')"
            ))
            for name, value in settings:
                budget = budgets.get(name)
                if budget is not None:
                    session.execute(text("SELECT set_config(:name, :value, true)"), {
                        "name": name, "value": str(min(budget, int(value) or budget)),
                    })
        yield session
        _remaining_dispatch_seconds(deadline)


def _discover_month_close(factory: sessionmaker, *, now: datetime | None, certified: bool) -> str | None:
    """Prepare immutable evidence separately from the long snapshot scan."""
    now = now or datetime.now(timezone.utc)
    month = previous_business_month(now)
    deadline = time.monotonic() + MONTH_CLOSE_DISCOVERY_SECONDS
    if not certified:
        prepare_deadline = min(deadline, time.monotonic() + MONTH_CLOSE_PREPARE_SECONDS)
        with _bounded_dispatch_session(factory, deadline=prepare_deadline, snapshot=False) as session:
            if month >= FIRST_MONTH and _qualification_for_discovery(session, month, now=now, phase="prepare") is None:
                return None
        with _bounded_dispatch_session(factory, deadline=deadline, snapshot=True) as session:
            if not _try_discovery_lock(session):
                return None
            return _queue_legacy_close(session, month, now=now, phase="snapshot")

    last_job = None
    while month >= FIRST_MONTH:
        prepare_deadline = min(deadline, time.monotonic() + MONTH_CLOSE_PREPARE_SECONDS)
        with _bounded_dispatch_session(factory, deadline=prepare_deadline, snapshot=False) as session:
            inputs = _certified_month_inputs(session, month, now=now, phase="prepare")
            if isinstance(inputs, SettlementMonthClose):
                last_job = last_job or inputs.source_job_id
        if isinstance(inputs, _CertifiedMonthInputs):
            with _bounded_dispatch_session(factory, deadline=deadline, snapshot=True) as session:
                if not _try_discovery_lock(session):
                    return last_job
                result = _queue_certified_month(session, month, now=now, phase="snapshot")
            if result is not None:
                job_id, created = result
                last_job = last_job or job_id
                if created:
                    return job_id
        month = previous_business_month(month_bounds(month)[0])
    return last_job


def _try_discovery_lock(session: Session) -> bool:
    if session.get_bind().dialect.name != "postgresql":
        return True
    return bool(session.scalar(select(func.pg_try_advisory_xact_lock(_MONTH_CLOSE_DISCOVERY_LOCK))))


def _qualification_for_discovery(
    session: Session, month: str, *, now: datetime | None, phase: _DiscoveryPhase,
) -> AccountQualificationVersion | None:
    try:
        if phase == "snapshot":
            return frozen_version(session, month)
        if phase == "prepare":
            try:
                return frozen_version(session, month)
            except AccountQualificationError:
                pass
        return freeze_month(session, month, now=now)
    except AccountQualificationError:
        _sync_readiness_issue(session, month, QUALIFICATION_NOT_READY)
        return None


def _matching_close_job(job: JobRun, *, watermark: str | None) -> None:
    if job.job_name != SETTLEMENT_REBUILD_JOB_NAME or (
        watermark is not None and (job.metadata_json or {}).get("calculation_input_sha256") != watermark
    ):
        raise RuntimeError("month calculation input identity conflicts with existing job")


def _insert_close_job(
    session: Session, *, job_id: str, metadata: dict, watermark: str | None,
) -> bool:
    # Background and direct dispatchers may race on the same source version.
    # Inserting once protects an existing job's attempts and terminal status.
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    result = session.execute(insert(JobRun).values(
        job_id=job_id, job_name=SETTLEMENT_REBUILD_JOB_NAME, status="queued",
        started_at=datetime.now(timezone.utc), metadata_json=metadata,
        success_count=0, failed_count=0,
    ).on_conflict_do_nothing(index_elements=[JobRun.job_id]).returning(JobRun.job_id))
    if result.scalar_one_or_none() is not None:
        return True
    existing = session.get(JobRun, job_id)
    if existing is None:
        raise RuntimeError("concurrent month close job is outside the discovery snapshot")
    _matching_close_job(existing, watermark=watermark)
    return False


def _queue_legacy_close(
    session: Session, business_month: str, *, now: datetime | None, phase: _DiscoveryPhase = "synchronous",
) -> str | None:
    qualified = business_month >= FIRST_MONTH
    qualification = None
    if qualified:
        qualification = _qualification_for_discovery(session, business_month, now=now, phase=phase)
        if qualification is None:
            return None
    state, watermark = (_calculation_preflight(session, business_month) if qualified
                        else month_close_preflight(session, business_month))
    if _in_formal_window(business_month):
        _sync_readiness_issue(session, business_month, state)
    if watermark is None:
        if state in _NOT_READY_STATES:
            _logger.warning("month_close_not_ready month=%s state=%s", business_month, state)
        return None
    # Keep downstream generation/bundle IDs within their existing 128-char
    # storage boundary; retain and compare the complete SHA in metadata.
    job_id = month_close_job_id(business_month, watermark[:32] if qualified else watermark)
    input_digest = watermark if qualified else None
    existing = session.get(JobRun, job_id)
    if existing is not None:
        _matching_close_job(existing, watermark=input_digest)
        return job_id
    if state == ACTIVE_REBUILD:
        return None
    _insert_close_job(session, job_id=job_id, watermark=input_digest, metadata={
        **settlement_month_scope_metadata(business_month),
        "trigger": "month_close",
        "source_run_id": job_id,
        "source_watermark": watermark,
        **({
            "account_qualification_version_id": qualification.version_id,
            "calculation_input_protocol": CALCULATION_INPUT_PROTOCOL,
            "calculation_input_sha256": watermark,
            "month_close_phase": "calculate",
        } if qualification is not None else {}),
    })
    return job_id


def _ensure_certified_close_job(factory: sessionmaker, *, now: datetime | None) -> str | None:
    """Dispatch one changed incomplete month, newest first, without reopening a completed month."""
    month = previous_business_month(now)
    last_job = None
    with session_scope(factory) as session:
        while month >= FIRST_MONTH:
            job_id = _queue_certified_month(session, month, now=now)
            if job_id is not None:
                job, created = job_id
                last_job = last_job or job
                if created:
                    return job
            month = previous_business_month(month_bounds(month)[0])
    return last_job


@dataclass(frozen=True)
class _CertifiedMonthInputs:
    revisions: list[str]
    qualification_version_id: str
    evidence_version_id: str
    evidence_sha256: str


def _certified_month_inputs(
    session: Session, month: str, *, now: datetime | None, phase: _DiscoveryPhase,
) -> _CertifiedMonthInputs | SettlementMonthClose | None:
    from apps.worker.monthly_store_evidence import (
        MissingStoreEvidenceError, StoreEvidenceError, freeze_store_evidence, frozen_store_evidence,
    )
    from apps.worker.monthly_ledger_collection import monthly_coupon_ledgers_collected
    from apps.worker.receipt_amounts import settlement_ledger_basis_required

    prior = session.get(SettlementMonthClose, month)
    if prior is not None and prior.is_complete:
        return prior
    from apps.worker.laike_close.batch import enabled, proof

    if enabled(month) and (not settlement_ledger_basis_required() or not proof(month)):
        _sync_readiness_issue(session, month, LAIKE_NOT_READY)
        return None
    revisions = published_days_revisions(session, month)
    if revisions is None:
        _sync_readiness_issue(session, month, WATERMARK_INCOMPLETE)
        return None
    if settlement_ledger_basis_required() and not monthly_coupon_ledgers_collected(session, month, revisions):
        _sync_readiness_issue(session, month, COUPON_LEDGER_NOT_READY)
        return None
    qualification = _qualification_for_discovery(session, month, now=now, phase=phase)
    if qualification is None:
        return None
    prior = session.get(SettlementMonthClose, month, populate_existing=True)
    if prior is not None and prior.is_complete:
        return prior
    try:
        try:
            evidence = frozen_store_evidence(session, qualification_version=qualification)
        except MissingStoreEvidenceError:
            # Replacing an existing trial needs its reviewed historical
            # relationships. Never freeze missing dated sources inside the
            # bounded digest snapshot.
            if prior is not None or phase == "snapshot":
                _sync_readiness_issue(session, month, STORE_EVIDENCE_NOT_READY)
                return None
            evidence = freeze_store_evidence(session, qualification_version=qualification)
    except StoreEvidenceError:
        _sync_readiness_issue(session, month, STORE_EVIDENCE_NOT_READY)
        return None
    return _CertifiedMonthInputs(revisions, qualification.version_id, evidence.version_id, evidence.content_sha256)


def _queue_certified_month(
    session: Session, month: str, *, now: datetime | None, phase: _DiscoveryPhase = "synchronous",
    verified_amounts: dict[str, str] | None = None,
) -> tuple[str, bool] | None:
    inputs = _certified_month_inputs(session, month, now=now, phase=phase)
    if inputs is None:
        return None
    if isinstance(inputs, SettlementMonthClose):
        return inputs.source_job_id, False
    session.info["monthly_store_evidence_version_id"] = inputs.evidence_version_id
    _sync_readiness_issue(session, month, CALCULATION_READY)
    watermark = _calculation_inputs_digest(session, month, inputs.revisions, monthly=True)
    if verified_amounts is not None:
        if standalone_close_month(session, inputs.qualification_version_id) != month:
            raise AccountQualificationError("verified_amounts_requires_approved_standalone_month")
        if (inputs.qualification_version_id != verified_amounts["qualification_version_id"]
                or inputs.evidence_version_id != verified_amounts["store_evidence_version_id"]):
            raise AccountQualificationError("verified_amounts_month_close_evidence_changed")
        audit_id = VERIFIED_AMOUNTS_AUDIT_PREFIX + month
        dispatch_key = hashlib.sha256(f"{audit_id}:{watermark}".encode()).hexdigest()[:32]
    else:
        audit_id = None
        dispatch_key = watermark[:32]
        if month == APPROVED_MONTH:
            prior = session.get(SettlementMonthClose, month)
            if prior is not None and prior.source_input_sha256 == watermark:
                published_job = session.get(JobRun, prior.source_job_id)
                if published_job is not None and (published_job.metadata_json or {}).get(VERIFIED_AMOUNTS_APPROVAL_KEY):
                    return published_job.job_id, False
    job_id = month_close_job_id(month, dispatch_key)
    existing = session.get(JobRun, job_id)
    if existing is not None:
        _matching_close_job(existing, watermark=watermark)
        if audit_id is not None:
            raise AccountQualificationError("verified_amounts_month_close_job_conflict")
        return job_id, False
    if _active_rebuild_exists(session):
        return None
    created = _insert_close_job(session, job_id=job_id, watermark=watermark, metadata={
        **settlement_month_scope_metadata(month),
        "trigger": "month_close",
        "source_run_id": job_id,
        "source_watermark": watermark,
        "account_qualification_version_id": inputs.qualification_version_id,
        "store_evidence_version_id": inputs.evidence_version_id,
        "store_evidence_sha256": inputs.evidence_sha256,
        "calculation_input_protocol": CALCULATION_INPUT_PROTOCOL,
        "calculation_input_sha256": watermark,
        "month_close_phase": "calculate",
        "monthly_close_policy": MONTHLY_CLOSE_POLICY,
        **({VERIFIED_AMOUNTS_APPROVAL_KEY: audit_id} if audit_id is not None else {}),
    })
    if audit_id is not None:
        from apps.worker.account_qualification import digest

        if not created:
            raise AccountQualificationError("verified_amounts_month_close_job_conflict")
        receipt = {**verified_amounts, "business_month": month, "job_id": job_id,
                   "calculation_input_sha256": watermark}
        session.add(FinanceOperationAudit(
            audit_id=audit_id, operation_type=VERIFIED_AMOUNTS_OPERATION, target_type="SETTLEMENT_MONTH_CLOSE",
            target_id=month, operator_id="settlement-worker", operator_role=1, result_status=1, request_id=audit_id,
            request_payload_sha256=digest(receipt), after_snapshot=receipt,
        ))
        session.flush()
    return job_id, created


def queue_verified_amounts_month_close(
    session: Session, *, month: str, source_job_id: str, approval_reference: str, now: datetime | None = None,
) -> tuple[str, bool] | None:
    """Queue the single reviewed November posting with an auditable input and source close."""
    from src.dy_data.settlement_schedule import monthly_settlement_enabled

    if month != APPROVED_MONTH or not monthly_settlement_enabled():
        raise AccountQualificationError("verified_amounts_requires_approved_standalone_month")
    if not approval_reference.strip() or len(approval_reference) > 500:
        raise AccountQualificationError("approval_reference_required")
    if not _try_discovery_lock(session):
        return None
    receipt = verified_amounts_close_receipt(session, month)
    request = {"source_job_id": source_job_id, "approval_reference": approval_reference}
    if receipt is not None:
        proof = receipt.after_snapshot
        if any(proof[key] != value for key, value in request.items()):
            raise AccountQualificationError("verified_amounts_month_close_request_conflict")
        job = session.get(JobRun, proof["job_id"])
        if job is None or (job.metadata_json or {}).get(VERIFIED_AMOUNTS_APPROVAL_KEY) != receipt.audit_id:
            raise AccountQualificationError("verified_amounts_month_close_job_conflict")
        return job.job_id, False
    prior = session.get(SettlementMonthClose, month, populate_existing=True)
    source_job = session.get(JobRun, source_job_id)
    source_metadata = (source_job.metadata_json or {}) if source_job is not None else {}
    if (prior is None or prior.is_complete or prior.source_job_id != source_job_id
            or source_job is None or source_job.status != "success"
            or prior.source_input_sha256 != source_metadata.get("calculation_input_sha256")
            or standalone_close_month(session, prior.qualification_version_id) != month):
        raise AccountQualificationError("verified_amounts_month_close_source_changed")
    request.update(qualification_version_id=prior.qualification_version_id,
                   store_evidence_version_id=source_metadata.get("store_evidence_version_id", ""))
    return _queue_certified_month(session, month, now=now, verified_amounts=request)


def _active_rebuild_exists(session: Session) -> bool:
    return (
        session.scalar(
            select(JobRun.job_id)
            .where(
                JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
                JobRun.status.in_(("queued", "running", "retry_wait")),
            )
            .limit(1)
        )
        is not None
    )


__all__ = [
    "ACTIVE_REBUILD",
    "LOCKED",
    "NO_CURRENT_RESULTS",
    "READINESS_ISSUE_TYPE",
    "READY",
    "SHANGHAI",
    "WATERMARK_INCOMPLETE",
    "ensure_month_close_job",
    "month_business_dates",
    "month_close_job_id",
    "month_close_preflight",
    "month_source_watermark",
    "previous_business_month",
    "published_days_revisions",
    "readiness_issue_id",
]
