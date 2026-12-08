"""Publish the one newly available November store bill after the fee completion."""

from dataclasses import replace
import json
import signal
import sys
from time import monotonic, sleep
from types import ModuleType
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from apps.api.dy_api.models import (
    FinanceOperationAudit, SettlementFeeResult, SettlementStatement, SettlementStatementEntry,
    SettlementStatementVisibility,
)
from apps.api.dy_api.db import get_session_factory
from apps.worker import monthly_close_scope, settlement, settlement_rebuild
from apps.worker.historical_fee_correction import _request_lock, evidence_sha256
from apps.worker.repositories import HEAVY_SYNC_CLAIM_LOCK_KEY, queue_job_run


PUBLICATION_ID = "dydata104-202611-reviewed-32-one-ordinary-bill"
PUBLICATION_OPERATION = "POST_REVIEWED_NOVEMBER_ONE_ORDINARY_BILL"


def _fee_by_business_id(session, fee_result_id):
    return session.scalars(select(SettlementFeeResult).where(
        SettlementFeeResult.fee_result_id == fee_result_id,
    )).one()


def _projection_scope_for_month(month, monthly_scope, reviewed_scope):
    _require(monthly_scope == reviewed_scope and month in (MONTH, PROCESSING_MONTH),
             "An unrelated projection month cannot be included in this publication")
    # The correction recipient is billed in its December cycle. Its derived
    # projection must use the ordinary authority for December, without the
    # November-only eligibility filter or any December statement generation.
    return reviewed_scope if month == MONTH else None


def _existing_single_bill(session, ordinary):
    bill = SettlementStatement
    entry = SettlementStatementEntry
    rows = list(session.execute(select(bill, entry).join(entry, entry.statement_id == bill.statement_id).where(
        bill.statement_month == MONTH, bill.store_id == ordinary.verify_store_id,
        bill.is_current.is_(True), entry.source_type == 1, entry.source_record_id == ordinary.fee_result_id,
    )))
    if not rows:
        return None
    statement, source = rows[0]
    _require(len(rows) == 1 and source.fee_direction == 2 and source.fee_amount_cent == 1610
             and statement.statement_status in (2, 3, 4), "The ordinary statement has an ambiguous reviewed fee")
    return {"statement_id": statement.statement_id, "store_id": statement.store_id,
            "promotion_cent": statement.promotion_net_fee_cent, "management_cent": statement.management_net_fee_cent,
            "visible": session.get(SettlementStatementVisibility, statement.statement_id) is not None}


def _single_store_plan(session, approved, frozen):
    receipt = _readback(session, approved)
    ordinary = _fee_by_business_id(session, receipt["ordinary_result_id"])
    current = _existing_single_bill(session, ordinary)
    if current is not None:
        return None, ordinary, current
    _require(session.scalar(select(SettlementStatement.id).where(
        SettlementStatement.store_id == ordinary.verify_store_id, SettlementStatement.statement_month == MONTH,
    ).limit(1)) is None, "The ordinary store already has a different November bill history")
    close, job, _, raw_scope = frozen.review_context(session, approved_repairs=frozenset({
        (ordinary.coupon_id, ordinary.order_id, "dual_fee_missing_coupon_amount"),
    }))
    scope = replace(raw_scope, verified_amounts_approval_id=PUBLICATION_ID)
    _require(scope.can_publish and scope.unscoped_issue_count > 0 and ordinary.verify_store_id not in scope.blocked_store_ids,
             "The one ordinary store remains blocked by an independent monthly close issue")
    source = settlement._sparse_authority_source((MONTH,), monthly_scope=scope)
    available = list(session.execute(select(source).where(source.c.store_id == ordinary.verify_store_id)))
    _require(len(available) == 1 and (available[0].source_kind, available[0].source_id, available[0].fee_direction,
             available[0].fee_amount_cent, available[0].base_amount_cent) ==
             ("result", ordinary.fee_result_id, 2, 1610, ordinary.fee_base_cent),
             "The new store must have exactly its one approved regular November billing source")
    closure = settlement._sparse_expand_affected_months(session, (MONTH,))
    _require(closure == (MONTH, PROCESSING_MONTH), "The projection depends on months outside the reviewed correction")
    body = {"request": PUBLICATION_ID, "fee_completion": receipt["attestation"],
            "original_bills": receipt["original_bills"]["fingerprint"],
            "fee_result": ordinary.fee_result_id, "month": MONTH, "store": ordinary.verify_store_id,
            "source_job": job.job_id, "certified_month": close.source_input_sha256,
            "qualification": scope.qualification_version_id, "store_evidence": scope.store_evidence_version_id,
            "projection_months": closure,
            "held": [sorted(scope.blocked_store_ids), sorted(scope.held_fee_keys), sorted(scope.held_order_ids)]}
    return scope, ordinary, body


def _claim_single_store(factory, approved, frozen, support, job_id):
    deadline = monotonic() + 270
    while True:
        try:
            with factory.begin() as session:
                session.autoflush = False
                session.execute(text("SET LOCAL lock_timeout = '35s'"))
                session.execute(text("SET LOCAL statement_timeout = '45s'"))
                for key in (HEAVY_SYNC_CLAIM_LOCK_KEY, settlement_rebuild.SETTLEMENT_REBUILD_CLAIM_LOCK_KEY):
                    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
                _request_lock(session, PUBLICATION_ID)
                scope, _, body = _single_store_plan(session, approved, frozen)
                if scope is None:
                    return None, None, body
                support._check_source_window(session)
                admission = support._scheduler_resource_decision(session)
                session.execute(text("SET LOCAL lock_timeout = '2s'"))
                queue_job_run(session, job_id, settlement_rebuild.SETTLEMENT_REBUILD_JOB_NAME, metadata_json={
                    **settlement_rebuild.settlement_month_scope_metadata(MONTH),
                    "trigger": "reviewed_exact_november_one_store", "source_run_id": job_id,
                    "account_qualification_version_id": body["qualification"],
                    "store_evidence_version_id": body["store_evidence"],
                    "calculation_input_sha256": evidence_sha256(body),
                    "monthly_close_policy": support.MONTHLY_CLOSE_POLICY,
                    "monthly_close_outcome": {
                        "complete": False, "blocked_store_count": len(scope.blocked_store_ids),
                        "unscoped_issue_count": scope.unscoped_issue_count, "preceding_scope_unresolved": False,
                    },
                })
                with patch.object(settlement_rebuild, "current_resource_decision", lambda: admission):
                    claim = settlement_rebuild._claim_settlement_rebuild_in_session(
                        session, job_id=job_id, claim_time=settlement_rebuild._database_utcnow(session),
                        lease_duration=settlement_rebuild.DEFAULT_SETTLEMENT_REBUILD_LEASE)
                if claim is None:
                    raise WriterBusyError("Waiting for a publishing worker slot")
                return claim, scope, body
        except OperationalError as exc:
            if getattr(exc.orig, "sqlstate", getattr(exc.orig, "pgcode", None)) != "55P03" or monotonic() >= deadline:
                raise
        except (WriterBusyError, support.BatchWriterBusyError):
            if monotonic() >= deadline:
                raise
        sleep(2)


def _publish_single_store(factory, approved, frozen, support):
    job_id = "settlement-november-one-reviewed-bill-" + uuid4().hex
    claim, scope, body = _claim_single_store(factory, approved, frozen, support, job_id)
    if claim is None:
        return {"status": "already_issued", "bill": body}
    selected = settlement_rebuild._collect_publication_sources
    write_monthly = settlement._sparse_write_monthly_partition

    def build_monthly_partition(*args, month, monthly_scope=None, **kwargs):
        partition_scope = _projection_scope_for_month(month, monthly_scope, scope)
        return write_monthly(*args, month=month, monthly_scope=partition_scope, **kwargs)

    def capture(session, plan, slots, monthly_scope):
        _require(plan.job_id == job_id and plan.affected_months == (MONTH,) and not slots and monthly_scope == scope,
                 "The ordinary store's billing scope no longer matches its approval")
        sources = [source for source in selected(session, plan, slots, monthly_scope)
                   if source.store_id == body["store"]]
        _require(len(sources) == 1 and (sources[0].source_record_id, sources[0].source_type,
                 sources[0].posting_month, sources[0].fee_direction, sources[0].fee_amount_cent)
                 == (body["fee_result"], 1, MONTH, 2, 1610), "The captured ordinary fee has changed")
        return sources

    def check_inputs(session):
        actual_scope, _, actual_body = _single_store_plan(session, approved, frozen)
        _require((actual_scope, actual_body) == (scope, body), "The reviewed ordinary publication inputs changed")

    def record(session, published_scope, *, job_id, input_sha256):
        _require(published_scope == scope and evidence_sha256(body) == input_sha256,
                 "The ordinary store's publication lost its approved basis")
        ordinary = _fee_by_business_id(session, body["fee_result"])
        bill = _existing_single_bill(session, ordinary)
        _require(bill is not None and (bill["promotion_cent"], bill["management_cent"]) == (0, 1610),
                 "The one ordinary bill's stored amount is incorrect")
        session.add(FinanceOperationAudit(audit_id=PUBLICATION_ID, operation_type=PUBLICATION_OPERATION,
            target_type="SETTLEMENT_STATEMENT", target_id=bill["statement_id"], operator_id=APPROVER,
            operator_role=1, result_status=1, request_id=job_id, request_payload_sha256=input_sha256,
            after_snapshot={"validated_source": body, "bill": bill}))
        session.flush()

    try:
        with (patch.object(settlement_rebuild, "_collect_publication_sources", capture),
              patch.object(settlement, "_sparse_write_monthly_partition", build_monthly_partition),
              patch.object(monthly_close_scope, "record_month_close", record),
              settlement_rebuild._settlement_rebuild_heartbeat_watchdog(factory, job_id=job_id, claim_id=claim,
                  lease_duration=settlement_rebuild.DEFAULT_SETTLEMENT_REBUILD_LEASE,
                  heartbeat_interval_seconds=None) as progress):
            result = settlement_rebuild.refresh_active_settlement_lineage(factory, job_id=job_id, claim_id=claim,
                months=(MONTH,), monthly_scope=scope, source_guard=check_inputs, progress_callback=progress)
            _require(result is not None, "The new November bill was not published into settlement lineage")
        settlement_rebuild._finish_claimed_settlement_rebuild(factory, job_id=job_id, claim_id=claim,
            stats=settlement.SettlementStats(detail_count=0, issue_count=0, ranking_count=0, monthly_count=0))
    except Exception as exc:
        settlement_rebuild._fail_claimed_settlement_rebuild(factory, job_id=job_id, claim_id=claim,
            error_message=f"Exact November normal-bill publication stopped: {type(exc).__name__}", requires_new_job=True)
        raise
    with factory() as session:
        _configure(session)
        readback = _readback(session, approved)
        ordinary = _fee_by_business_id(session, readback["ordinary_result_id"])
        return {"status": "ordinary_bill_issued", "bill": _existing_single_bill(session, ordinary),
                "business_month_readback": readback}


def _load_existing(name, source):
    module = ModuleType(name)
    sys.modules[name] = module
    exec(compile(source, name, "exec", dont_inherit=True), module.__dict__)
    return module


if __name__ == "__main__":
    signal.alarm(560)
    reviewed = _load_existing("reviewed_november_fee_completion", approved_november_completion_source)
    for name in ("MONTH", "PROCESSING_MONTH", "APPROVER", "_require", "_readback", "_configure",
                 "_approved_scope", "WriterBusyError"):
        globals()[name] = getattr(reviewed, name)
    frozen = _load_existing("verified_november_source_scope", approved_november_scope_source)
    support = _load_existing("verified_november_publication_support", approved_november_writer_source)
    print(json.dumps({"november_reviewed_32": _publish_single_store(
        get_session_factory(), _approved_scope(approved_fee_scope), frozen, support)}, ensure_ascii=True))
