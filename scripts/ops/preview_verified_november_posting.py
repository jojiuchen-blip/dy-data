"""Measure the next November batch with the existing verified-amount filters."""
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime
import json
import signal
from unittest.mock import patch

from sqlalchemy import func, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import DimStore, JobRun, SettlementMonthClose, SettlementStatement
from apps.worker import monthly_close_scope as scope_module, settlement
from apps.worker.monthly_close_scope import inspect_month_close_scope
from apps.worker.standalone_month_close import (
    APPROVAL_KEY, APPROVED_MONTH, VERIFIED_AMOUNTS_APPROVAL_KEY,
    standalone_close_month, verified_amounts_close_receipt,
)


def review_context(session, *, approved_repairs=frozenset()):
    month = APPROVED_MONTH
    close = session.get(SettlementMonthClose, month)
    if close is None or close.is_complete:
        raise ValueError("Missing current incomplete November close")
    job = session.get(JobRun, close.source_job_id)
    if job is None or job.status != "success":
        raise ValueError("Current November calculation is not terminal")
    metadata = job.metadata_json or {}
    if metadata.get("calculation_input_sha256") != close.source_input_sha256:
        raise ValueError("Current November calculation does not match the close receipt")
    if standalone_close_month(session, close.qualification_version_id) != month:
        raise ValueError("The November standalone input is missing")
    session.info[APPROVAL_KEY] = month
    session.info["monthly_store_evidence_version_id"] = metadata["store_evidence_version_id"]

    coupons = settlement.select_coupon_ids_by_verify_business_month(session, month, monthly=True)
    scope_inputs = dict(month=month, calculation_run_id=job.job_id,
                        qualification_version_id=close.qualification_version_id, coupon_ids=tuple(coupons))
    scope = inspect_month_close_scope(session, **scope_inputs)
    if (scope.unscoped_issue_count != close.unscoped_issue_count
            or scope.blocked_store_ids != frozenset(close.blocked_store_ids)):
        raise ValueError("Store impact changed since the current November receipt")
    if scope.has_unlinked_issues:
        raise ValueError("The existing verified-amount filters require source-linked exceptions")

    if approved_repairs:
        original_exclusion = scope_module._is_confirmed_exclusion

        def historical_issue_is_resolved(issue):
            return ((issue.coupon_id, issue.order_id, issue.issue_type) in approved_repairs
                    or original_exclusion(issue))

        # Ignore only stale diagnoses with a committed repair receipt in this read-only preview.
        with patch.object(scope_module, "_is_confirmed_exclusion", historical_issue_is_resolved):
            scope = inspect_month_close_scope(session, **scope_inputs)

    if scope.has_unlinked_issues:
        raise ValueError("The recalculated scope contains unlinked exceptions")
    return close, job, coupons, scope


def preview(session, *, approved_repairs=frozenset()):
    month = APPROVED_MONTH
    close, job, coupons, scope = review_context(session, approved_repairs=approved_repairs)
    metadata = job.metadata_json or {}
    # The marker only selects the existing coupon/order exclusions in the SELECT.
    # The transaction is read-only. No approval or publication entry point runs.
    preview_scope = replace(scope, verified_amounts_approval_id="read-only-preview")
    source = settlement._sparse_authority_source((month,), monthly_scope=preview_scope)
    existing = list(session.execute(select(
        SettlementStatement.store_id, SettlementStatement.is_current, SettlementStatement.statement_status,
    ).where(SettlementStatement.statement_month == month)))
    existing_stores = {row.store_id for row in existing}
    issued_stores = {row.store_id for row in existing if row.is_current and row.statement_status in (2, 3, 4)}
    statement_slots = defaultdict(Counter)
    row_counts = Counter()
    history_only = set()
    grouped = select(
        source.c.store_id, source.c.fee_direction, func.sum(source.c.fee_amount_cent), func.count(),
    ).where(source.c.store_id.is_not(None)).group_by(source.c.store_id, source.c.fee_direction)
    for store_id, direction, amount, count in session.execute(grouped):
        if store_id in existing_stores:
            if store_id not in issued_stores and amount:
                history_only.add(store_id)
            continue
        statement_slots[store_id][direction] += int(amount or 0)
        row_counts[store_id] += count

    store_ids = set(session.scalars(select(DimStore.store_id).where(DimStore.store_id.in_(tuple(statement_slots)))))
    candidates = {
        store_id: directions for store_id, directions in statement_slots.items()
        if store_id in store_ids and any(directions.values())
    }
    amounts = Counter()
    for directions in candidates.values():
        amounts.update(directions)

    old_approval = verified_amounts_close_receipt(session, month)
    old_proof = (old_approval.after_snapshot or {}) if old_approval else {}
    old_job = session.get(JobRun, old_proof["job_id"]) if old_approval else None
    old_outcome = (old_job.metadata_json or {}).get("monthly_close_outcome", {}) if old_job else {}
    return {
        "observed_at": datetime.now(UTC).isoformat(),
        "currently_issued": len(issued_stores),
        "current_calculation_coupons": len(coupons),
        "current_standard_publication_allowed": scope.can_publish,
        "current_job_has_partial_approval": bool(metadata.get(VERIFIED_AMOUNTS_APPROVAL_KEY)),
        "prior_single_approval_exists": old_approval is not None,
        "prior_approval_matches_current_calculation": (
            old_proof.get("calculation_input_sha256") == close.source_input_sha256
        ),
        "prior_job_issued": old_outcome.get("verified_amounts_statement_count"),
        "prior_job_finished_at": old_job.finished_at.isoformat() if old_job and old_job.finished_at else None,
        "unscoped_items_held": scope.unscoped_issue_count,
        "located_stores_with_hold": len(scope.blocked_store_ids),
        "held_coupons": len({coupon for coupon, _ in scope.held_fee_keys}),
        "eligible_new_nonzero_stores": len(candidates),
        "new_nonzero_billing_rows": sum(row_counts[store_id] for store_id in candidates),
        "direction_amounts_in_cent": {"promotion": amounts[1], "management": amounts[2]},
        "already_existing_unissued_slots": len(history_only),
        "new_sources_without_store_master": len(statement_slots.keys() - store_ids),
        "zero_only_new_source_stores": sum(
            not any(directions.values()) for store_id, directions in statement_slots.items() if store_id in store_ids
        ),
    }


if __name__ == "__main__":
    signal.alarm(150)
    factory = get_session_factory()
    with factory() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '28s'"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        print(json.dumps({"november_verified_amount_preview": preview(session)}, sort_keys=True))
