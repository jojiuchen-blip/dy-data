"""Post the user-approved second November batch using frozen settlement sources."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import signal
import socket
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from apps.api.dy_api.dashboard_publications.lifecycle import PublicationError
from apps.api.dy_api.dashboard_publications.sources import assert_sources_ready
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    ComponentHeartbeat, DimStore, DouyinRefundEvent, FinanceOperationAudit, JobRun, RawDouyinOrder, RawDouyinOrderCoupon,
    RawDouyinVerifyRecord, SettlementFeeAdjustment, SettlementFeeResult, SettlementFeeResultCurrent,
    SettlementMonthClose, SettlementProjectionActive, SettlementStatement, SettlementStatementBalance,
    SettlementStatementEntry,
)
from apps.ops_agent.resources import ResourceAction, ResourceDecision
from apps.worker import monthly_close_scope, resource_monitor, settlement, settlement_rebuild
from apps.worker.month_close import MONTHLY_CLOSE_POLICY
from apps.worker.receipt_amounts import SubOrderReceipts, load_order_attributions
from apps.worker.repositories import HEAVY_SYNC_CLAIM_LOCK_KEY, queue_job_run


MONTH = "2026-11"
BATCH_ID = "dydata-125-november-verified-second-batch"
APPROVAL_REFERENCE = "https://linear.app/keith-lim/issue/DYDATA-125#comment-2143c59e-bd58-4c4c-a851-c69d92f2ebba"
EXPECTED = {"stores": 347, "sources": 1213, "promotion_cent": 1658656, "management_cent": 1170235}
REVIEWED_AT = datetime.fromisoformat("2026-12-07T05:49:50.800387+00:00")
FIVE_CASE_ATTESTATION = "4f54548eb610f3dd457b45b6f834067ba49bd48cfc8979e705e3e98ac81a5500"
AUDIT_OPERATION = "POST_REVIEWED_NOVEMBER_STORE_BATCH"


class BatchReviewError(ValueError):
    """The proposed batch differs from the reviewed financial scope."""


class BatchWriterBusyError(RuntimeError):
    """Someone else currently owns the settlement source window."""


@dataclass(frozen=True)
class ReviewedSource:
    source_type: int
    source_id: str
    store_id: str
    month: str
    direction: int
    order_id: str
    base_cent: int
    fee_cent: int
    rule_version: str | None
    rate: str | None


def _digest(payload):
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _rate(value):
    return format(Decimal(value).normalize(), "f") if value is not None else None


def batch_source_digest(sources: tuple[ReviewedSource, ...]) -> str:
    ordered = sorted(sources, key=lambda source: (source.source_type, source.source_id, source.store_id))
    return _digest([asdict(source) for source in ordered])


def select_batch_sources(sources: tuple[ReviewedSource, ...], existing_stores: set[str]) -> tuple[ReviewedSource, ...]:
    store_totals = defaultdict(Counter)
    seen = set()
    unissued = []
    for row in sources:
        identity = (row.source_type, row.source_id)
        if identity in seen:
            raise BatchReviewError("duplicate billing source")
        seen.add(identity)
        if row.store_id in existing_stores:
            continue
        if not row.store_id or row.month != MONTH or row.source_type not in (1, 2) or row.direction not in (1, 2):
            raise BatchReviewError("invalid billing source")
        unissued.append(row)
        store_totals[row.store_id][row.direction] += row.fee_cent
    return tuple(row for row in unissued if any(store_totals[row.store_id].values()))


def validate_captured_sources(expected: tuple[ReviewedSource, ...], actual: tuple[ReviewedSource, ...]) -> None:
    if len(expected) != len(actual) or batch_source_digest(expected) != batch_source_digest(actual):
        raise BatchReviewError("billing source drift")


def _injected(name):
    namespace = {"__name__": f"reviewed_november_{name}"}
    exec(compile(globals()[f"{name}_source"], f"<{name}>", "exec"), namespace)
    return SimpleNamespace(**namespace)


def _existing_rows(session):
    statement = SettlementStatement
    return list(session.execute(select(statement.store_id, statement.statement_id, statement.is_current,
        statement.statement_status, statement.monthly_close_input_sha256, statement.promotion_net_fee_cent,
        statement.management_net_fee_cent,
    ).where(statement.statement_month == MONTH).order_by(statement.store_id, statement.statement_id)))


def _existing_signature(rows):
    return _digest([(row.store_id, row.statement_id, row.is_current, row.monthly_close_input_sha256,
                     row.promotion_net_fee_cent, row.management_net_fee_cent) for row in rows])


def _reviewed_plan(session):
    repair = _injected("repair_november_five_cases")
    plan = repair.saved_plan(session)
    if plan is None or repair.encoded_digest(plan) != FIVE_CASE_ATTESTATION:
        raise BatchReviewError("the approved five-case repair is missing")
    return repair, plan


def _validate_positive_basis(rows, case):
    if len(rows) != 2:
        raise BatchReviewError("the reviewed ¥299 case is missing a fee direction")
    for row, expected in zip(rows, case["directions"], strict=True):
        store_id = row.sale_store_id if row.fee_direction == settlement.PROMOTION_FEE else row.verify_store_id
        if (row.fee_direction, store_id, row.source_amount_cent, row.fee_base_cent, row.fee_amount_cent,
            row.refunded_amount_cent, row.fee_rate, row.rule_version, row.qualifying_verify_id,
            row.original_business_month, row.order_id) != (expected["direction"], expected["store_id"],
            case["source"]["cent"], case["source"]["cent"], expected["positive_cent"], 0,
            Decimal(expected["rate"]), case["rule_version"], case["verify_id"], MONTH, case["order_id"]):
            raise BatchReviewError("the ¥299 case differs from its approved source or attribution")


def _fee_rows(session, coupon_id, *, original_run=None):
    fee = SettlementFeeResult
    query = select(fee).where(fee.coupon_id == coupon_id).order_by(fee.fee_direction)
    if original_run is not None:
        query = query.where(fee.calculation_run_id == original_run)
    else:
        query = query.join(SettlementFeeResultCurrent, SettlementFeeResultCurrent.fee_result_id == fee.fee_result_id)
    return list(session.scalars(query))


def _positive_source(session, repair, case, *, lock):
    reviewed = _fee_rows(session, case["coupon_id"], original_run=repair.OPERATION_ID)
    _validate_positive_basis(reviewed, case)
    current = _fee_rows(session, case["coupon_id"])
    if current:
        _validate_positive_basis(current, case)
        return []

    if any(row.result_status != settlement.SUPERSEDED_FEE_RESULT for row in reviewed):
        raise BatchReviewError("the reviewed fee rows are missing their expected archived status")
    coupon = session.get(RawDouyinOrderCoupon, case["raw_coupon_id"], with_for_update=lock)
    order = session.get(RawDouyinOrder, case["raw_order_id"], with_for_update=lock)
    verify = session.get(RawDouyinVerifyRecord, case["verify_id"], with_for_update=lock)
    if (coupon is None or order is None or verify is None or coupon.coupon_id != case["coupon_id"]
            or coupon.raw_order_id != order.id or coupon.order_id != order.order_id or order.order_id != case["order_id"]
            or verify.coupon_id != coupon.coupon_id or verify.cancel_time is not None
            or verify.verify_time != datetime.fromisoformat(case["verify_time"])):
        raise BatchReviewError("the original order and verification no longer match the ¥299 review")
    source = case["source"]
    lines = SubOrderReceipts.from_payload(order.raw_payload)
    attributed = load_order_attributions(session, (order.id,))[order.id]
    if (source["cent"] != 29900 or lines.corrupt or lines.complete_total != 59800 or len(lines.unique) != 2
            or coupon.order_item_id != source["coupon_order_item_id"] or lines.unique.get(coupon.order_item_id) != 29900
            or attributed.item_share_count(coupon.order_item_id) != 1):
        raise BatchReviewError("the exact original ¥299 suborder evidence changed")
    facts = repair.financial_state(session, coupon.coupon_id, order.order_id)
    if facts["refund_event_ids"] or facts["any_adjustment"] or facts["any_formal_entry"]:
        raise BatchReviewError("the ¥299 order now has refund or protected billing activity")
    return reviewed


def _restore_positive_basis(session, calculation_id):
    repair, plan = _reviewed_plan(session)
    repair.bound_source_context(session)
    case, = [item for item in plan["cases"] if item["reason"] == repair.RECEIPT_ISSUE]
    if not _positive_source(session, repair, case, lock=True):
        return
    source = case["source"]
    original_receipt = settlement._direction_source_amount

    def reviewed_receipt(session, order, coupon, verify):
        if (order.order_id, coupon.coupon_id, verify.verify_id if verify else None) == (
            case["order_id"], case["coupon_id"], case["verify_id"],
        ):
            return source["cent"]
        return original_receipt(session, order, coupon, verify)

    with patch.object(settlement, "_direction_source_amount", reviewed_receipt):
        stats = settlement.rebuild_dual_fee_results(session, calculation_run_id=calculation_id,
            coupon_ids=(case["coupon_id"],), accounting_month=MONTH)
    if (stats.result_count, stats.adjustment_count, stats.blocked_count) != (2, 0, 0):
        raise BatchReviewError("the reviewed ¥299 case did not generate its exact two preserved fees")
    _validate_positive_basis(_fee_rows(session, case["coupon_id"]), case)


def _diagnostic(session):
    mend, plan = _reviewed_plan(session)
    close = session.get(SettlementMonthClose, MONTH)
    job = session.get(JobRun, close.source_job_id) if close is not None else None
    batch_job = session.scalar(select(JobRun).where(
        JobRun.metadata_json["reviewed_batch"].as_string() == BATCH_ID,
    ).order_by(JobRun.started_at.desc()).limit(1))
    active_jobs = session.execute(text("""
        SELECT job_name, job_kind, status, current_stage, started_at, heartbeat_at, next_retry_at
        FROM job_runs WHERE status IN ('running', 'retry_wait')
        AND (job_kind IN ('date_sync', 'parent_sync', 'finalize', 'product_sync')
             OR job_name IN ('collect_and_settle', 'settlement_rebuild', 'manual_backend_aweme_export',
                             'manual_sync', 'collect_once', 'settlement_compaction', 'refund_evidence_replay'))
        ORDER BY started_at DESC LIMIT 10
    """)).mappings().all()
    write_gates = _injected("audit_november_sku_release").runtime_state(session, MONTH).get("heavy_claim_gate", {})
    source = settlement._sparse_authority_source((MONTH,))
    reports = []
    for case in plan["cases"]:
        coupon_id, order_id = case["coupon_id"], case["order_id"]
        fee, current, adjustment = SettlementFeeResult, SettlementFeeResultCurrent, SettlementFeeAdjustment
        fees = list(session.execute(select(fee.result_version, fee.fee_direction, fee.original_business_month,
            fee.result_status, fee.source_amount_cent, fee.fee_amount_cent, fee.calculation_run_id, fee.updated_at,
            current.fee_result_id.is_not(None).label("current"),
        ).outerjoin(current, current.fee_result_id == fee.fee_result_id).where(fee.coupon_id == coupon_id)
          .order_by(fee.fee_direction, fee.result_version)).mappings())
        corrections = list(session.execute(select(adjustment.original_business_month, adjustment.adjustment_posting_month,
            adjustment.adjustment_fee_cent, adjustment.fee_direction, adjustment.created_at, adjustment.created_by,
        ).where(adjustment.coupon_id == coupon_id).order_by(adjustment.id)).mappings())
        events = list(session.execute(select(DouyinRefundEvent.refund_type, DouyinRefundEvent.refund_status,
            DouyinRefundEvent.refund_amount_cent, DouyinRefundEvent.source_run_id, DouyinRefundEvent.updated_at,
        ).where(DouyinRefundEvent.order_id == order_id)).mappings())
        active = list(session.execute(select(source.c.fee_direction, func.sum(source.c.fee_amount_cent), func.count())
            .where(source.c.order_id == order_id).group_by(source.c.fee_direction)))
        reports.append({"tail": order_id[-6:], "fees": [dict(row) for row in fees],
                        "adjustments": [dict(row) for row in corrections], "refund_events": [dict(row) for row in events],
                        "effective_fee_rows": [list(row) for row in active]})
    return {"close": None if close is None else {"source": close.source_job_id, "updated_at": close.updated_at,
        "unscoped": close.unscoped_issue_count, "blocked": len(close.blocked_store_ids), "complete": close.is_complete,
        "job_status": job.status if job else None}, "cases": reports,
        "existing_formal": sum(row.is_current and row.statement_status in (2, 3, 4) for row in _existing_rows(session)),
        "active_jobs": [dict(row) for row in active_jobs], "claim_lock_holders": write_gates.get("claim_lock_holders"),
        "batch_job": None if batch_job is None else {"job_id": batch_job.job_id, "status": batch_job.status,
            "stage": batch_job.current_stage, "started_at": batch_job.started_at, "heartbeat_at": batch_job.heartbeat_at,
            "progress": [batch_job.progress_current, batch_job.progress_total]}}


def _authority_rows(session, scope):
    source = settlement._sparse_authority_source((MONTH,), monthly_scope=scope)
    return tuple(ReviewedSource(1 if row.source_kind == "result" else 2, row.source_id, row.store_id, row.month,
        row.fee_direction, row.order_id, row.base_amount_cent, row.fee_amount_cent, row.source_rule_version,
        _rate(row.source_fee_rate),
    ) for row in session.execute(select(source)))


def _source_totals(rows):
    amounts = Counter()
    for row in rows:
        amounts[row.direction] += row.fee_cent
    return {"stores": len({row.store_id for row in rows}), "sources": len(rows),
            "promotion_cent": amounts[1], "management_cent": amounts[2]}


def _prepare(session, *, preview=False):
    repair, plan = _reviewed_plan(session)
    refunds = [case for case in plan["cases"] if case["reason"] == repair.REFUND_ISSUE]
    repair.persisted_results(session, {**plan, "cases": refunds})
    positive, = [case for case in plan["cases"] if case["reason"] == repair.RECEIPT_ISSUE]
    preview_results = ()
    if preview:
        reviewed = _positive_source(session, repair, positive, lock=False)
        preview_results = tuple(ReviewedSource(1,
            settlement._stable_business_id("fee-result", row.coupon_id, str(row.fee_direction),
                str(settlement._next_fee_result_version(session, row.coupon_id, row.fee_direction))),
            row.sale_store_id if row.fee_direction == settlement.PROMOTION_FEE else row.verify_store_id,
            MONTH, row.fee_direction, row.order_id, row.fee_base_cent, row.fee_amount_cent,
            row.rule_version, _rate(row.fee_rate),
        ) for row in reviewed)
    else:
        _validate_positive_basis(_fee_rows(session, positive["coupon_id"]), positive)
    corrected = {(case["coupon_id"], case["order_id"], case["reason"]) for case in plan["cases"]}
    context = _injected("preview_verified_november_posting")
    close, job, coupons, scope = context.review_context(session, approved_repairs=corrected)
    if (len({coupon for coupon, _ in scope.held_fee_keys}), scope.unscoped_issue_count,
            len(scope.blocked_store_ids)) != (27, 22, 27):
        raise BatchReviewError("the isolated exceptions differ from the reviewed November batch")
    reviewed_scope = replace(scope, verified_amounts_approval_id=BATCH_ID)
    existing = _existing_rows(session)
    existing_stores = {row.store_id for row in existing}
    if len(existing) != 144 or len(existing_stores) != 144 or not all(
        row.is_current and row.statement_status in (2, 3, 4) and row.monthly_close_input_sha256 for row in existing
    ):
        raise BatchReviewError("the existing 144 formal statements differ from the review")
    chosen = select_batch_sources(_authority_rows(session, reviewed_scope) + preview_results, existing_stores)
    totals = _source_totals(chosen)
    if totals != EXPECTED:
        raise BatchReviewError(f"the approved store count or totals changed: {totals}")
    stores = {row.store_id for row in chosen}
    known = set(session.scalars(select(DimStore.store_id).where(DimStore.store_id.in_(sorted(stores)))))
    if known != stores:
        raise BatchReviewError("an approved store is missing from the store master")
    # Every other source must already have been current at the reviewed cutoff.
    # The single ¥299 order has separately matched its two original frozen quotes.
    result_ids = {row.source_id for row in chosen if row.source_type == 1 and row.order_id != positive["order_id"]}
    adjustment_ids = {row.source_id for row in chosen if row.source_type == 2}
    pointer = SettlementFeeResultCurrent
    if (session.scalar(select(pointer.id).where(pointer.fee_result_id.in_(sorted(result_ids)),
            pointer.updated_at > REVIEWED_AT).limit(1)) is not None
            or session.scalar(select(SettlementFeeAdjustment.id).where(
                SettlementFeeAdjustment.adjustment_id.in_(sorted(adjustment_ids)),
                SettlementFeeAdjustment.updated_at > REVIEWED_AT).limit(1)) is not None):
        raise BatchReviewError("an unreviewed fee source changed after the approved cutoff")
    body = {"batch_id": BATCH_ID, "month": MONTH, "approval": APPROVAL_REFERENCE, "reviewed_at": REVIEWED_AT.isoformat(),
            "source_job": job.job_id, "source_calculation": close.source_input_sha256,
            "qualification": scope.qualification_version_id, "store_evidence": scope.store_evidence_version_id,
            "source_digest": batch_source_digest(chosen), "prior_statement_digest": _existing_signature(existing),
            "held_digest": _digest([sorted(scope.blocked_store_ids), sorted(scope.held_fee_keys), sorted(scope.held_order_ids)]),
            "source_totals": totals}
    return reviewed_scope, chosen, body


def _approved_existing_batch(session):
    audit = session.scalar(select(FinanceOperationAudit).where(FinanceOperationAudit.audit_id == BATCH_ID))
    if audit is None:
        return None
    receipt = audit.after_snapshot or {}
    body = receipt.get("approval", {})
    if (audit.operation_type != AUDIT_OPERATION or audit.result_status != 1 or audit.target_id != MONTH
            or body.get("approval") != APPROVAL_REFERENCE or body.get("source_totals") != EXPECTED
            or _digest(body) != audit.request_payload_sha256):
        raise BatchReviewError("existing batch receipt failed validation")
    return receipt


def _read_transaction(session):
    session.autoflush = False
    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    session.execute(text("SET LOCAL statement_timeout = '28s'"))
    session.execute(text("SET LOCAL lock_timeout = '2s'"))


def _check_source_window(session):
    try:
        assert_sources_ready(session)
    except PublicationError as error:
        if error.code != "PUBLICATION_SOURCE_BUSY":
            raise
        raise BatchWriterBusyError("settlement source job is active") from error


def _scheduler_resource_decision(session):
    # This process runs in the same worker container as the scheduler. Use its
    # continuing pressure policy rather than starting a new policy clock.
    if not resource_monitor.guard_enabled():
        return resource_monitor.current_resource_decision()
    heartbeat = ComponentHeartbeat
    identity_prefix = f"worker-resource-monitor-{socket.gethostname()}-"
    row = session.scalar(select(heartbeat).where(
        heartbeat.component_type == "worker", heartbeat.component_instance_id.startswith(identity_prefix),
    ).order_by(heartbeat.last_heartbeat_at.desc()).limit(1))
    if row is None or row.status != "healthy":
        raise BatchWriterBusyError("no healthy resource heartbeat from the active settlement worker")
    now = settlement_rebuild._database_utcnow(session)
    payload = (row.activity_json or {}).get("resource_guard") or {}
    sampled_at = payload.get("sampled_at")
    if (not isinstance(sampled_at, str) or payload.get("state") != "normal"
            or payload.get("allow_daily") is not True or payload.get("allow_history") is not True
            or now - row.last_heartbeat_at > timedelta(seconds=resource_monitor.STALE_SECONDS)
            or now - datetime.fromisoformat(sampled_at) > timedelta(seconds=resource_monitor.STALE_SECONDS)):
        raise BatchWriterBusyError("the live resource decision does not admit the settlement batch")
    return ResourceDecision(ResourceAction.ALLOW, tuple(payload.get("reasons", ())))


def _claim_batch(factory, job_id, attestation):
    deadline = monotonic() + 430
    while True:
        try:
            with factory.begin() as session:
                # Queue behind the publisher's shared leases. Polling try-locks
                # can repeatedly miss the short window between module builds.
                session.execute(text("SET LOCAL lock_timeout = '45s'"))
                try:
                    for key in (HEAVY_SYNC_CLAIM_LOCK_KEY, settlement_rebuild.SETTLEMENT_REBUILD_CLAIM_LOCK_KEY):
                        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
                except OperationalError as error:
                    if getattr(error.orig, "sqlstate", getattr(error.orig, "pgcode", None)) != "55P03":
                        raise
                    raise BatchWriterBusyError("waiting for a shared settlement publication lock") from error
                if _approved_existing_batch(session) is not None:
                    return None
                _check_source_window(session)
                admission = _scheduler_resource_decision(session)
                session.execute(text("SET LOCAL lock_timeout = '2s'"))
                _restore_positive_basis(session, job_id)
                scope, chosen, body = _prepare(session)
                if _digest(body) != attestation:
                    raise BatchReviewError("the posting request does not match the signed preview")
                queue_job_run(session, job_id, settlement_rebuild.SETTLEMENT_REBUILD_JOB_NAME, metadata_json={
                    **settlement_rebuild.settlement_month_scope_metadata(MONTH),
                    "trigger": "reviewed_independent_november_batch", "source_run_id": job_id,
                    "account_qualification_version_id": body["qualification"], "store_evidence_version_id": body["store_evidence"],
                    "calculation_input_sha256": _digest(body), "reviewed_batch": BATCH_ID,
                    "monthly_close_policy": MONTHLY_CLOSE_POLICY,
                    "monthly_close_outcome": {"complete": False, "blocked_store_count": 27,
                        "unscoped_issue_count": 22, "preceding_scope_unresolved": False},
                })
                with patch.object(settlement_rebuild, "current_resource_decision", lambda: admission):
                    claim = settlement_rebuild._claim_settlement_rebuild_in_session(session, job_id=job_id,
                        claim_time=settlement_rebuild._database_utcnow(session),
                        lease_duration=settlement_rebuild.DEFAULT_SETTLEMENT_REBUILD_LEASE)
                if claim is None:
                    raise BatchWriterBusyError("cannot acquire a settlement slot for the batch")
                return claim, scope, chosen, body
        except BatchWriterBusyError:
            if monotonic() >= deadline:
                raise
            sleep(1)


def _captured_row(source):
    return ReviewedSource(source.source_type, source.source_record_id, source.store_id, source.posting_month,
        source.fee_direction, source.order_id, source.base_amount_cent, source.fee_amount_cent,
        source.rule_version, _rate(source.fee_rate))


def _statement_rows(session, body, stores):
    existing = _existing_rows(session)
    prior = [row for row in existing if row.store_id not in stores]
    if len(prior) != 144 or _existing_signature(prior) != body["prior_statement_digest"]:
        raise BatchReviewError("prior November statements changed")
    prepared = [row for row in existing if row.store_id in stores]
    if (len(prepared) != EXPECTED["stores"] or {row.store_id for row in prepared} != stores
            or any(not row.is_current or row.statement_status not in (2, 3, 4)
                or row.monthly_close_input_sha256 != _digest(body) for row in prepared)):
        raise BatchReviewError("the new statements do not match the approved scope")
    return prepared


def _validate_written_entries(session, body, new_statements):
    entry = SettlementStatementEntry
    found = {row.statement_id: row for row in new_statements}
    totals = defaultdict(Counter)
    actual_sources = []
    for row in session.scalars(select(entry).where(entry.statement_id.in_(sorted(found)))):
        store = found[row.statement_id].store_id
        source = ReviewedSource(row.source_type, row.source_record_id, store, row.statement_posting_month,
            row.fee_direction, row.order_id, row.base_amount_cent, row.fee_amount_cent,
            row.rule_version, _rate(row.fee_rate_snapshot))
        totals[row.statement_id][row.fee_direction] += source.fee_cent
        actual_sources.append(source)
    if _source_totals(actual_sources) != EXPECTED or batch_source_digest(tuple(actual_sources)) != body["source_digest"]:
        raise BatchReviewError("frozen statement entries differ from the approved sources")
    for row in new_statements:
        if (totals[row.statement_id][1], totals[row.statement_id][2]) != (row.promotion_net_fee_cent, row.management_net_fee_cent):
            raise BatchReviewError("a statement total differs from its approved entries")
    balance = SettlementStatementBalance
    balances = list(session.scalars(select(balance).where(balance.statement_id.in_(sorted(found)))))
    if len(balances) != 2 * len(found) or any(row.opening_balance_cent != 0
        or row.period_net_fee_cent != totals[row.statement_id][row.fee_direction] for row in balances):
        raise BatchReviewError("the standard standalone balances do not reconcile")


def _post(factory, attestation):
    job_id = f"settlement-november-batch-{uuid4().hex}"
    claimed = _claim_batch(factory, job_id, attestation)
    if claimed is None:
        return
    claim, scope, chosen, body = claimed
    stores = {row.store_id for row in chosen}
    selected_sources = settlement_rebuild._collect_publication_sources

    def capture_exact_batch(session, plan, slots, monthly_scope):
        if plan.job_id != job_id or plan.affected_months != (MONTH,) or slots or monthly_scope != scope:
            raise BatchReviewError("settlement publication scope differs from the approved batch")
        captured = [row for row in selected_sources(session, plan, slots, monthly_scope) if row.store_id in stores]
        validate_captured_sources(chosen, tuple(_captured_row(row) for row in captured))
        return captured

    def check_inputs(session):
        current_scope, _, current_body = _prepare(session)
        if current_scope != scope or current_body != body:
            raise BatchReviewError("the signed November inputs changed before publication")

    def record_batch(session, published_scope, *, job_id, input_sha256):
        if published_scope != scope or input_sha256 != _digest(body) or _approved_existing_batch(session) is not None:
            raise BatchReviewError("the independent batch is already posted or its approval changed")
        new_statements = _statement_rows(session, body, stores)
        _validate_written_entries(session, body, new_statements)
        active = session.get(SettlementProjectionActive, "settlement", populate_existing=True)
        session.add(FinanceOperationAudit(audit_id=BATCH_ID, operation_type=AUDIT_OPERATION,
            target_type="SETTLEMENT_MONTH_CLOSE", target_id=MONTH, operator_id="codex-dydata-125-approved",
            operator_role=1, result_status=1, request_id=BATCH_ID, idempotency_key_hash=_digest(BATCH_ID),
            request_payload_sha256=input_sha256, after_snapshot={"approval": body, "job_id": job_id,
                "generation_id": active.generation_id, "store_ids": sorted(stores),
                "statement_ids": sorted(row.statement_id for row in new_statements)},
        ))
        session.flush()

    try:
        # The regular job certifies a whole month's scope. This approved batch
        # leaves that certificate intact and records the exact issued cohort.
        with (patch.object(settlement_rebuild, "_collect_publication_sources", capture_exact_batch),
              patch.object(monthly_close_scope, "record_month_close", record_batch),
              settlement_rebuild._settlement_rebuild_heartbeat_watchdog(factory, job_id=job_id, claim_id=claim,
                  lease_duration=settlement_rebuild.DEFAULT_SETTLEMENT_REBUILD_LEASE,
                  heartbeat_interval_seconds=None) as progress):
            outcome = settlement_rebuild.refresh_active_settlement_lineage(factory, job_id=job_id, claim_id=claim,
                months=(MONTH,), monthly_scope=scope, source_guard=check_inputs, progress_callback=progress)
            if outcome is None:
                raise BatchReviewError("settlement projection was not published")
        settlement_rebuild._finish_claimed_settlement_rebuild(factory, job_id=job_id, claim_id=claim,
            stats=settlement.SettlementStats(detail_count=0, issue_count=0, ranking_count=0, monthly_count=0))
    except Exception as error:
        settlement_rebuild._fail_claimed_settlement_rebuild(factory, job_id=job_id, claim_id=claim,
            error_message=f"Reviewed November batch stopped: {type(error).__name__}", requires_new_job=True)
        raise


def _readback(session):
    receipt = _approved_existing_batch(session)
    if receipt is None:
        raise BatchReviewError("there is no committed second November batch")
    body = receipt["approval"]
    stores = set(receipt["store_ids"])
    prepared = _statement_rows(session, body, stores)
    if sorted(row.statement_id for row in prepared) != receipt["statement_ids"]:
        raise BatchReviewError("approved statement identities changed")
    _validate_written_entries(session, body, prepared)
    job = session.get(JobRun, receipt["job_id"])
    if job is None or job.status != "success" or (job.metadata_json or {}).get("settlement_projection", {}).get(
            "generation_id") != receipt["generation_id"]:
        raise BatchReviewError("the committed batch job has not yet finished")
    account = _injected("audit_november_sku_release")
    batch_page = account.confirmation_state(session, MONTH, store_ids=stores)
    all_page = account.confirmation_state(session, MONTH)
    return {"status": "posted", "observed_at": datetime.now(UTC).isoformat(), "attestation": _digest(body),
            "job_id": job.job_id, "generation": receipt["generation_id"], "batch": EXPECTED,
            "new_stores": batch_page, "all_november": all_page, "publication": account.settlement_publication_state(session)}


def _main():
    factory = get_session_factory()
    if factory is None:
        raise BatchReviewError("production database unavailable")
    if reviewed_batch_mode == "apply":
        with factory() as session:
            _read_transaction(session)
            receipt = _approved_existing_batch(session)
            if receipt is not None and _digest(receipt["approval"]) != reviewed_batch_attestation:
                raise BatchReviewError("the posting request does not match the signed preview")
        if receipt is None:
            _post(factory, reviewed_batch_attestation)
    with factory() as session:
        _read_transaction(session)
        if reviewed_batch_mode == "diagnostic":
            result = _diagnostic(session)
        elif reviewed_batch_mode == "preview":
            _, _, body = _prepare(session, preview=True)
            result = {"attestation": _digest(body), **body}
        elif reviewed_batch_mode in ("apply", "readback"):
            result = _readback(session)
        else:
            raise BatchReviewError("this command requires an approved batch")
        if session.new or session.dirty or session.deleted:
            raise BatchReviewError("the read-only batch check has pending writes")
    print(json.dumps({"november_reviewed_batch": result}, sort_keys=True, default=str))


if __name__ == "__main__":
    def time_limit(_signal, _frame):
        raise TimeoutError("Reviewed November batch exceeded its runtime limit")

    signal.signal(signal.SIGALRM, time_limit)
    signal.alarm(780)
    _main()
