"""Read-only legacy confirmation audit and durable directional review holds."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import time
from uuid import uuid4

from sqlalchemy import event, func, select, text, tuple_
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dy_api.dashboard_publications.period_readiness import FORMAL_START
from apps.api.dy_api.models import (
    AccountQualificationVersion, FinanceOperationAudit, InvoiceRecord, JobRun,
    PromotionInvoiceAllocation, SettlementBillingSourceBundle, SettlementDispute,
    SettlementFeeResult, SettlementMonthlyOverlay, SettlementProjectionActive,
    SettlementProjectionGeneration,
    SettlementStatement, SettlementStatementConfirmation, SettlementStatementEntry,
    SettlementStatementVisibility,
)
from apps.worker.month_close import MONTHLY_CLOSE_POLICY, published_days_revisions, require_current_month_qualification
from apps.worker.account_qualification import FIRST_MONTH, AccountQualificationError
from apps.worker.priority_scheduler import _live_heavy_job
from apps.worker.projection_lineage import LineageError, resolve_projection_partitions
from apps.worker.settlement import _lock_settlement_slot, _sparse_authority_relation
from src.dy_data.billing_dates import confirmation_due_at
from src.dy_data.billing_holds import HOLD_OPERATION, HOLD_TARGET, hold_target as _hold_target
from src.dy_data.billing_amounts import statement_confirmable_amounts
from src.dy_data.settlement_schedule import monthly_settlement_enabled

PROTOCOL = "billing-auto-confirmation-v2"
FREEZE_OPERATION = "FREEZE_MONTHLY_BILLING"
GENERATION_OPERATION = "GENERATE_PENDING_STATEMENT"
MAX_BATCH_SOURCE_ROWS = 50000
TRANSACTION_WALL_SECONDS = 30
STATEMENT_TIMEOUT_MS = 5000
_DEADLINE_KEY = "billing_confirmation_deadline"
_wall_clock = time.monotonic


class AutoConfirmationConflict(ValueError):
    """The reviewed financial state changed or is not safe to confirm."""


def auto_confirmation_enabled() -> bool:
    """Legacy environment switches cannot restart confirmation writes."""
    return False


def scheduler_start_month() -> str | None:
    """The first month covered by the unattended policy, excluding earlier bills."""
    month = os.getenv("BILLING_AUTO_CONFIRM_START_MONTH", "").strip()
    if month < FORMAL_START:
        return None
    try:
        confirmation_due_at(month)
    except (ValueError, OverflowError):
        return None
    return month


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def current_confirmation_hold(session: Session, *, store_id: str, month: str, direction: int) -> dict | None:
    """Read the latest explicit hold event; a release remains in audit history."""
    row = session.scalar(select(FinanceOperationAudit).where(
        FinanceOperationAudit.operation_type == HOLD_OPERATION,
        FinanceOperationAudit.target_type == HOLD_TARGET,
        FinanceOperationAudit.target_id == _hold_target(store_id, month, direction),
    ).order_by(FinanceOperationAudit.id.desc()).limit(1))
    if row is None or not (row.after_snapshot or {}).get("active"):
        return None
    return {"audit_id": row.audit_id, **row.after_snapshot}


def set_confirmation_hold(session: Session, *, store_id: str, month: str, direction: int,
                          active: bool, reason: str, evidence_reference: str,
                          operator: str, request_key: str) -> FinanceOperationAudit:
    """Append an explicit hold/release event; caller owns commit and authorization.

    No scheduler or rebuild calls this writer. A release requires the same
    exact slot, operator, reason and source reference as a new explicit action.
    """
    confirmation_due_at(month)
    if direction not in (1, 2) or not all(isinstance(value, str) and value.strip()
            for value in (store_id, reason, evidence_reference, operator, request_key)):
        raise ValueError("hold requires an exact slot, reason, evidence, operator and request key")
    _lock_settlement_slot(session, store_id, month)
    # Registration and import both lock the current bill before rechecking eligibility.
    session.scalar(select(SettlementStatement.statement_id).where(
        SettlementStatement.store_id == store_id,
        SettlementStatement.statement_month == month,
        SettlementStatement.is_current.is_(True),
    ).with_for_update())
    payload = {"store_id": store_id, "month": month, "direction": direction,
               "active": bool(active), "reason": reason, "evidence_reference": evidence_reference}
    key = _hash([HOLD_OPERATION, request_key])
    replay = session.scalar(select(FinanceOperationAudit).where(FinanceOperationAudit.idempotency_key_hash == key))
    if replay is not None:
        if replay.request_payload_sha256 != _hash(payload):
            raise AutoConfirmationConflict("hold request key reused for a different action")
        return replay
    prior = current_confirmation_hold(session, store_id=store_id, month=month, direction=direction)
    if not active and prior is None:
        raise AutoConfirmationConflict("there is no active hold to release")
    audit = FinanceOperationAudit(audit_id="billing-hold-" + uuid4().hex,
        operation_type=HOLD_OPERATION, target_type=HOLD_TARGET,
        target_id=_hold_target(store_id, month, direction), operator_id=operator,
        operator_role=1, before_snapshot=prior, after_snapshot=payload, result_status=1,
        request_id=request_key, idempotency_key_hash=key, request_payload_sha256=_hash(payload))
    session.add(audit)
    session.flush()
    return audit


def _check_budget(session: Session) -> float:
    deadline = session.info.get(_DEADLINE_KEY)
    remaining = deadline - _wall_clock() if deadline is not None else TRANSACTION_WALL_SECONDS
    if remaining <= 0:
        raise AutoConfirmationConflict("confirmation transaction wall budget exceeded")
    return remaining


@contextmanager
def _transaction_budget(session: Session):
    """Bound reads, Python comparison, flush and commit to the same wall budget."""
    session.info[_DEADLINE_KEY] = _wall_clock() + TRANSACTION_WALL_SECONDS
    connection = session.connection()
    postgres = connection.dialect.name == "postgresql"
    sql_budget_ms = STATEMENT_TIMEOUT_MS
    if postgres:
        settings = {name: int(value) for name, value, unit in session.execute(text(
            "SELECT name, setting, unit FROM pg_settings WHERE name IN ('statement_timeout', 'lock_timeout')"))
            if unit == "ms"}
        if set(settings) != {"statement_timeout", "lock_timeout"}:
            raise AutoConfirmationConflict("database timeout evidence is unavailable")
        sql_budget_ms = min(STATEMENT_TIMEOUT_MS, settings["statement_timeout"] or STATEMENT_TIMEOUT_MS)
        lock_budget_ms = min(3000, settings["lock_timeout"] or 3000)
        session.execute(text(f"SET LOCAL statement_timeout = '{sql_budget_ms}ms'"))
        session.execute(text(f"SET LOCAL lock_timeout = '{lock_budget_ms}ms'"))

    def before_execute(_connection, cursor, _sql, _parameters, _context, _many):
        remaining = _check_budget(session)
        if postgres and remaining * 1000 < sql_budget_ms:
            # Streaming SELECTs use a named server cursor, which cannot execute
            # SET LOCAL. A separate ordinary driver cursor keeps its contract.
            with _connection.connection.dbapi_connection.cursor() as timeout_cursor:
                timeout_cursor.execute(f"SET LOCAL statement_timeout = '{max(1, int(remaining * 1000))}ms'")

    def before_commit(_session):
        remaining = _check_budget(session)
        if postgres and remaining * 1000 < sql_budget_ms:
            with connection.connection.dbapi_connection.cursor() as timeout_cursor:
                timeout_cursor.execute(f"SET LOCAL statement_timeout = '{max(1, int(remaining * 1000))}ms'")

    event.listen(connection, "before_cursor_execute", before_execute)
    event.listen(session, "before_commit", before_commit)
    try:
        _check_budget(session)
        yield
        if session.in_transaction():
            _check_budget(session)
    finally:
        event.remove(connection, "before_cursor_execute", before_execute)
        event.remove(session, "before_commit", before_commit)
        session.info.pop(_DEADLINE_KEY, None)


def _bounded_rows(session: Session, query, *, limit: int = MAX_BATCH_SOURCE_ROWS):
    """Stream a hard-capped batch; saturation refuses the whole operation."""
    cap = min(limit, MAX_BATCH_SOURCE_ROWS)
    result = session.execute(query.limit(cap + 1).execution_options(yield_per=500))
    try:
        for index, row in enumerate(result):
            _check_budget(session)
            if index >= cap:
                raise AutoConfirmationConflict("confirmation source/dependency row limit exceeded")
            yield row
    finally:
        result.close()


def _batch_dependencies(session: Session, bills: list[SettlementStatement]) -> dict:
    ids = [row.statement_id for row in bills]
    slots = sorted({(row.store_id, row.statement_month) for row in bills})
    result = {"confirmations": defaultdict(dict), "disputes": defaultdict(list),
              "holds": {}, "invoices": set(), "allocations": set()}
    if not bills:
        return result
    for (row,) in _bounded_rows(session, select(SettlementStatementConfirmation).where(
            SettlementStatementConfirmation.statement_id.in_(ids))):
        result["confirmations"][row.statement_id][row.fee_direction] = row
    for row in _bounded_rows(session, select(SettlementDispute.dispute_id, SettlementDispute.store_id,
            SettlementDispute.statement_month, SettlementDispute.fee_direction, SettlementDispute.status,
            SettlementDispute.disputed_amount_cent).where(
            tuple_(SettlementDispute.store_id, SettlementDispute.statement_month).in_(slots),
            SettlementDispute.status.in_((1, 2, 3, 4)))):
        result["disputes"][(row.store_id, row.statement_month)].append(row)
    target_ids = [_hold_target(store, month, direction) for store, month in slots for direction in (1, 2)]
    latest = select(func.max(FinanceOperationAudit.id).label("id")).where(
        FinanceOperationAudit.operation_type == HOLD_OPERATION,
        FinanceOperationAudit.target_type == HOLD_TARGET,
        FinanceOperationAudit.target_id.in_(target_ids)).group_by(FinanceOperationAudit.target_id).subquery()
    for (row,) in _bounded_rows(session, select(FinanceOperationAudit).join(latest, FinanceOperationAudit.id == latest.c.id)):
        if (row.after_snapshot or {}).get("active"):
            result["holds"][row.target_id] = {"audit_id": row.audit_id, **row.after_snapshot}
    result["invoices"] = {tuple(row) for row in _bounded_rows(session, select(
        InvoiceRecord.store_id, InvoiceRecord.statement_month, InvoiceRecord.fee_direction).where(
            tuple_(InvoiceRecord.store_id, InvoiceRecord.statement_month).in_(slots)).distinct())}
    result["allocations"] = {tuple(row) for row in _bounded_rows(session, select(
        PromotionInvoiceAllocation.store_id, PromotionInvoiceAllocation.statement_month).where(
            tuple_(PromotionInvoiceAllocation.store_id, PromotionInvoiceAllocation.statement_month).in_(slots)).distinct())}
    return result


def _month_source_proof(session: Session, month: str, generation_id: str | None) -> tuple:
    """One immutable/month proof, including publication owner and job evidence."""
    revisions = published_days_revisions(session, month)
    if revisions is None:
        return "SOURCE_INCOMPLETE", None, None
    try:
        qualification = require_current_month_qualification(session, month)
        resolution = resolve_projection_partitions(session, artifact="monthly", partition_keys=[month],
            pinned_generation_id=generation_id)[month] if generation_id else None
    except (ValueError, LineageError, AccountQualificationError):
        return "PUBLICATION_NOT_READY", None, None
    if resolution is None or resolution.source_kind not in ("overlay", "tombstone"):
        return "PUBLICATION_NOT_READY", None, None
    owner_id = resolution.actual_data_generation_id or resolution.nearest_manifest_owner_generation
    owner = session.get(SettlementProjectionGeneration, owner_id)
    source_job_ids = sorted({revision.rsplit("@", 1)[-1] for revision in revisions})
    finished = list(session.execute(select(JobRun.job_id, JobRun.finished_at).where(JobRun.job_id.in_(source_job_ids))))
    if (owner is None or owner.published_at is None or len(finished) != len(source_job_ids)
            or any(at is None for _, at in finished)):
        return "SOURCE_REVISION_EVIDENCE_MISSING", resolution, None
    if max(_utc(at) for _, at in finished) > _utc(owner.published_at):
        return "COLLECTION_NEWER_THAN_PUBLICATION", resolution, None
    token = [generation_id, owner_id, revisions,
        [qualification.version_id, qualification.content_sha256] if qualification else None]
    return None, resolution, token


def _batch_economic_proofs(session: Session, bills: list[SettlementStatement], generation_id: str | None) -> dict:
    month_proofs = {month: _month_source_proof(session, month, generation_id)
        for month in sorted({row.statement_month for row in bills})}
    output = {bill.statement_id: (month_proofs[bill.statement_month][0], None) for bill in bills}
    eligible = [bill for bill in bills if month_proofs[bill.statement_month][0] is None]
    if not eligible:
        return output
    ids = [bill.statement_id for bill in eligible]
    slots = sorted({(bill.store_id, bill.statement_month) for bill in eligible})
    entries, sources = defaultdict(list), defaultdict(list)
    for row in _bounded_rows(session, select(SettlementStatementEntry.statement_id,
            SettlementStatementEntry.source_type, SettlementStatementEntry.source_record_id,
            SettlementStatementEntry.fee_direction, SettlementStatementEntry.base_amount_cent,
            SettlementStatementEntry.fee_amount_cent).where(SettlementStatementEntry.statement_id.in_(ids))):
        entries[row[0]].append(tuple(row)[1:])
    relation = _sparse_authority_relation(tuple(sorted(month_proofs)))
    for row in _bounded_rows(session, select(relation.c.store_id, relation.c.month,
            relation.c.source_kind, relation.c.source_id, relation.c.fee_direction,
            relation.c.base_amount_cent, relation.c.fee_amount_cent).where(
            tuple_(relation.c.store_id, relation.c.month).in_(slots),
            relation.c.product_scope == "all", relation.c.product_type == "all")):
        sources[(row[0], row[1])].append((1 if row[2] == "result" else 2, *tuple(row)[3:]))
    aggregate_keys = [(month_proofs[bill.statement_month][1].actual_data_generation_id,
        bill.statement_month, bill.store_id) for bill in eligible
        if month_proofs[bill.statement_month][1].source_kind == "overlay"]
    aggregates = { (row.generation_id, row.month, row.store_id): row for (row,) in _bounded_rows(session,
        select(SettlementMonthlyOverlay).where(
            tuple_(SettlementMonthlyOverlay.generation_id, SettlementMonthlyOverlay.month,
                SettlementMonthlyOverlay.store_id).in_(aggregate_keys),
            SettlementMonthlyOverlay.product_scope == "all", SettlementMonthlyOverlay.product_type == "all",
            SettlementMonthlyOverlay.tombstone.is_(False)))} if aggregate_keys else {}
    # A missing store row is only a real zero when the formal generator recorded
    # an exactly empty source payload; arbitrary missing projections stay unknown.
    empty_audits = {row[0] for row in _bounded_rows(session, select(FinanceOperationAudit.target_id).where(
        FinanceOperationAudit.target_id.in_(ids), FinanceOperationAudit.operation_type == "GENERATE_PENDING_STATEMENT",
        FinanceOperationAudit.request_payload_sha256 == _hash([])).distinct())}
    money_fields = tuple(f"{prefix}_{kind}_fee_cent" for prefix in ("promotion", "management")
        for kind in ("original", "adjustment", "net"))
    for bill in eligible:
        _check_budget(session)
        _, resolution, token = month_proofs[bill.statement_month]
        aggregate = aggregates.get((resolution.actual_data_generation_id, bill.statement_month, bill.store_id))
        bill_entries = sorted(entries[bill.statement_id])
        authority = sorted(sources[(bill.store_id, bill.statement_month)])
        reason = None
        if any((getattr(aggregate, name) if aggregate is not None else 0) != getattr(bill, name) for name in money_fields):
            reason = "BILL_PUBLICATION_MISMATCH"
        elif bill_entries != authority:
            reason = "BILL_SOURCE_VERSION_MISMATCH"
        elif not bill_entries and bill.statement_id not in empty_audits:
            reason = "BILL_SOURCE_EVIDENCE_MISSING"
        elif aggregate is None and (bill_entries or authority):
            reason = "BILL_PUBLICATION_MISMATCH"
        output[bill.statement_id] = (reason, None if reason else _hash([*token, bill_entries]))
    return output


_FROZEN_ENTRY_FIELDS = (
    "source_type", "source_record_id", "original_fee_result_id", "coupon_id", "order_id",
    "fee_direction", "original_business_month", "posting_month", "product_scope",
    "product_type", "base_amount_cent", "fee_amount_cent", "rule_version",
)
_FROZEN_ENTRY_COLUMNS = tuple(
    SettlementStatementEntry.statement_posting_month if field == "posting_month"
    else getattr(SettlementStatementEntry, field) for field in _FROZEN_ENTRY_FIELDS
)


def _frozen_bill_receipts(session, bills):
    """Require both the capture publication and the original immutable bill receipt."""
    audits = defaultdict(list)
    for (row,) in _bounded_rows(session, select(FinanceOperationAudit).where(
        FinanceOperationAudit.target_type == "SETTLEMENT_STATEMENT",
        FinanceOperationAudit.target_id.in_([bill.statement_id for bill in bills]),
        FinanceOperationAudit.operation_type.in_((FREEZE_OPERATION, GENERATION_OPERATION)),
        FinanceOperationAudit.result_status == 1,
    )):
        audits[row.target_id, row.operation_type].append(row)
    receipts = {}
    for bill in bills:
        freezes = audits[bill.statement_id, FREEZE_OPERATION]
        generations = audits[bill.statement_id, GENERATION_OPERATION]
        if len(freezes) != 1 or len(generations) != 1:
            continue
        freeze, generated = freezes[0], generations[0]
        basis, capture = freeze.after_snapshot, generated.after_snapshot
        if not isinstance(basis, dict) or not isinstance(capture, dict):
            continue
        if freeze.request_payload_sha256 != bill.monthly_close_input_sha256 or any(
            receipt.get("versionNo") != bill.version_no for receipt in (basis, capture)
        ):
            continue
        if not all(isinstance(basis.get(key), str) and basis[key] for key in (
            "generationId", "sourceJobId", "qualificationVersionId",
        )):
            continue
        count = capture.get("sourceCount")
        if type(count) is not int or count < 0 or capture.get("status") != "COMPUTED":
            continue
        receipts[bill.statement_id] = (basis, capture, generated.request_payload_sha256)
    if sum(capture["sourceCount"] for _, capture, _ in receipts.values()) > MAX_BATCH_SOURCE_ROWS:
        raise AutoConfirmationConflict("confirmation frozen source row limit exceeded")
    return receipts


def _frozen_bill_sources(session, bills, receipts):
    bundle_ids = {
        (receipts[bill.statement_id][0]["generationId"], bill.store_id, bill.statement_month)
        for bill in bills if bill.statement_id in receipts
    }
    generations = {
        generation.generation_id: (generation, job)
        for generation, job in _bounded_rows(session, select(SettlementProjectionGeneration, JobRun)
            .join(JobRun, JobRun.job_id == SettlementProjectionGeneration.source_job_id)
            .where(SettlementProjectionGeneration.generation_id.in_({key[0] for key in bundle_ids})))
    }
    qualifications = {
        version.version_id: version for (version,) in _bounded_rows(session, select(AccountQualificationVersion)
            .where(AccountQualificationVersion.version_id.in_({
                basis["qualificationVersionId"] for basis, _, _ in receipts.values()
            })))
    }
    bundles = {
        (bundle.generation_id, bundle.store_id, bundle.statement_month): bundle
        for (bundle,) in _bounded_rows(session, select(SettlementBillingSourceBundle).where(
            tuple_(SettlementBillingSourceBundle.generation_id, SettlementBillingSourceBundle.store_id,
                   SettlementBillingSourceBundle.statement_month).in_(bundle_ids),
        ))
    }
    return generations, qualifications, bundles


def _frozen_store_proof(bill, receipt, generation_job, qualification, bundle, billed_rows):
    basis, capture, source_hash = receipt
    if generation_job is None or qualification is None or bundle is None:
        return "FROZEN_BILL_SOURCE_EVIDENCE_MISSING", None
    generation, job = generation_job
    metadata = job.metadata_json or {}
    if not isinstance(metadata, dict) or not isinstance(metadata.get("settlement_projection"), dict):
        return "FROZEN_BILL_SOURCE_EVIDENCE_MISSING", None
    projection = metadata["settlement_projection"]
    if (
        generation.state != "published" or generation.published_at is None
        or job.job_id != basis["sourceJobId"] or bundle.source_job_id != job.job_id
        or job.job_name != "settlement_rebuild" or job.status != "success"
        or metadata.get("monthly_close_policy") != MONTHLY_CLOSE_POLICY
        or metadata.get("business_month") != bill.statement_month
        or metadata.get("calculation_input_sha256") != bill.monthly_close_input_sha256
        or metadata.get("account_qualification_version_id") != qualification.version_id
        or qualification.business_month != bill.statement_month
        or projection.get("status") != "published"
        or projection.get("generation_id") != generation.generation_id
    ):
        return "FROZEN_BILL_VERSION_MISMATCH", None
    payload = bundle.sources_json
    if (not isinstance(payload, list) or len(payload) != capture["sourceCount"]
            or bundle.source_fingerprint != source_hash or _hash(payload) != source_hash):
        return "FROZEN_BILL_SOURCE_VERSION_MISMATCH", None

    expected = []
    for row in payload:
        if (not isinstance(row, dict) or row.get("store_id") != bill.store_id
                or row.get("posting_month") != bill.statement_month):
            return "FROZEN_BILL_SOURCE_SLOT_MISMATCH", None
        if any(field not in row for field in _FROZEN_ENTRY_FIELDS):
            return "FROZEN_BILL_SOURCE_EVIDENCE_MISSING", None
        expected.append(tuple(row[field] for field in _FROZEN_ENTRY_FIELDS))
    entries = [tuple(row[:len(_FROZEN_ENTRY_FIELDS)]) for row in billed_rows]
    if sorted(expected) != sorted(entries):
        return "FROZEN_BILL_SOURCE_VERSION_MISMATCH", None
    totals = defaultdict(int)
    for row in billed_rows:
        (source_type, source_id, original_id, coupon_id, order_id, direction, original_month,
         _, _, _, _, fee_amount, _) = row[:len(_FROZEN_ENTRY_FIELDS)]
        found_id, result_coupon, result_order, result_direction, result_month, qualification_id = row[-6:]
        if (found_id, result_coupon, result_order, result_direction, result_month) != (
            original_id, coupon_id, order_id, direction, original_month,
        ):
            return "FROZEN_BILL_SOURCE_EVIDENCE_MISSING", None
        if source_type == 1 and (source_id != original_id or original_month != bill.statement_month):
            return "FROZEN_BILL_SOURCE_SLOT_MISMATCH", None
        if original_month == bill.statement_month and qualification_id != qualification.version_id:
            return "FROZEN_BILL_QUALIFICATION_MISMATCH", None
        totals[direction, source_type] += fee_amount
    for direction, prefix in ((1, "promotion"), (2, "management")):
        original, adjustment = totals[direction, 1], totals[direction, 2]
        if (original, adjustment, original + adjustment) != tuple(
            getattr(bill, f"{prefix}_{kind}_fee_cent") for kind in ("original", "adjustment", "net")
        ):
            return "BILL_PUBLICATION_MISMATCH", None
    return None, _hash([
        bill.monthly_close_input_sha256, generation.generation_id, job.job_id,
        qualification.version_id, qualification.content_sha256, source_hash, entries,
    ])


def _batch_frozen_economic_proofs(session: Session, bills: list[SettlementStatement]) -> dict:
    """Validate certified store facts without consulting now-mutable month inputs."""
    if not bills:
        return {}
    output = {bill.statement_id: ("FROZEN_BILL_SOURCE_EVIDENCE_MISSING", None) for bill in bills}
    receipts = _frozen_bill_receipts(session, bills)
    if not receipts:
        return output
    generations, qualifications, bundles = _frozen_bill_sources(session, bills, receipts)
    entries = defaultdict(list)
    for row in _bounded_rows(session, select(
        SettlementStatementEntry.statement_id, *_FROZEN_ENTRY_COLUMNS,
        SettlementFeeResult.fee_result_id, SettlementFeeResult.coupon_id, SettlementFeeResult.order_id,
        SettlementFeeResult.fee_direction, SettlementFeeResult.original_business_month,
        SettlementFeeResult.account_qualification_version_id,
    ).outerjoin(SettlementFeeResult, SettlementFeeResult.fee_result_id == SettlementStatementEntry.original_fee_result_id)
      .where(SettlementStatementEntry.statement_id.in_(receipts))
      .order_by(SettlementStatementEntry.statement_id, SettlementStatementEntry.source_type,
                SettlementStatementEntry.source_record_id)):
        entries[row[0]].append(tuple(row[1:]))
    for bill in bills:
        if receipt := receipts.get(bill.statement_id):
            basis = receipt[0]
            generation_id = basis["generationId"]
            output[bill.statement_id] = _frozen_store_proof(
                bill, receipt, generations.get(generation_id), qualifications.get(basis["qualificationVersionId"]),
                bundles.get((generation_id, bill.store_id, bill.statement_month)), entries[bill.statement_id],
            )
    return output


def _preview(session: Session, *, now: datetime, months: tuple[str, ...] = (),
             store_ids: tuple[str, ...] = (), after_id: int = 0, limit: int = 50) -> dict:
    if limit < 1 or limit > 200 or after_id < 0:
        raise ValueError("preview requires 1..200 statements and a nonnegative cursor")
    for month in months:
        confirmation_due_at(month)
    now = _utc(now)
    conditions = [SettlementStatement.is_current.is_(True),
        SettlementStatement.statement_month >= "2026-08", SettlementStatement.id > after_id]
    if months:
        conditions.append(SettlementStatement.statement_month.in_(months))
    if store_ids:
        conditions.append(SettlementStatement.store_id.in_(store_ids))
    active_query = select(SettlementProjectionActive).where(SettlementProjectionActive.projection_name == "settlement")
    active = session.scalar(active_query.execution_options(populate_existing=True))
    bills = list(session.scalars(select(SettlementStatement).where(*conditions)
        .order_by(SettlementStatement.id).limit(limit + 1)))
    has_more = len(bills) > limit
    bills = bills[:limit]
    has_legacy = any(bill.monthly_close_input_sha256 is None for bill in bills)
    generation_id = active.generation_id if active and has_legacy else None
    busy = (_live_heavy_job(session, now) or session.scalar(select(JobRun).where(
        JobRun.job_name == "settlement_rebuild", JobRun.status.in_(("queued", "pending", "retry_wait")))
        .order_by(JobRun.job_id).limit(1))) if has_legacy else None
    monthly_mode = monthly_settlement_enabled()
    dependencies = _batch_dependencies(session, bills)
    bill_ids = [bill.statement_id for bill in bills]
    visibility = {
        row.statement_id: row for (row,) in _bounded_rows(
            session,
            select(SettlementStatementVisibility).where(SettlementStatementVisibility.statement_id.in_(bill_ids)),
        )
    } if bill_ids else {}
    rows = []
    for bill in bills:
        _check_budget(session)
        confirmations = dependencies["confirmations"][bill.statement_id]
        slot = (bill.store_id, bill.statement_month)
        disputes = dependencies["disputes"][slot]
        frozen = {direction: sum(row.disputed_amount_cent for row in disputes
            if row.fee_direction == direction and row.status in (1, 2, 3)) for direction in (1, 2)}
        confirmable = statement_confirmable_amounts(promotion_net_fee_cent=bill.promotion_net_fee_cent,
            management_net_fee_cent=bill.management_net_fee_cent, frozen_by_direction=frozen)
        visible = visibility.get(bill.statement_id)
        first_visible_at = _utc(visible.first_visible_at) if visible is not None else None
        due_at = confirmation_due_at(
            bill.statement_month, first_visible_at=first_visible_at,
        ) if first_visible_at is not None else None
        for direction, prefix in ((1, "promotion"), (2, "management")):
            existing = confirmations.get(direction)
            hold = dependencies["holds"].get(_hold_target(*slot, direction))
            reason = None
            state = "candidate"
            if existing is not None:
                state = "already_confirmed" if existing.confirmation_status == 1 else "blocked"
                reason = None if state == "already_confirmed" else "EXISTING_CONFIRMATION_PROTECTED"
            elif due_at is not None and now < due_at:
                state, reason = "not_due", "CONFIRMATION_WINDOW_OPEN"
            elif not bill.is_current:
                reason = "STATEMENT_VERSION_CHANGED"
            elif bill.locked_at is not None or bill.lock_version is not None or bill.statement_status == 4:
                reason = "STATEMENT_LOCKED"
            elif bill.statement_status != 2:
                reason = "STATEMENT_STATE_PROTECTED"
            elif hold:
                reason = "EXPLICIT_REVIEW_HOLD"
            elif any(row.fee_direction == direction for row in disputes):
                reason = "DISPUTE_PROTECTED"
            elif (*slot, direction) in dependencies["invoices"] or (direction == 1 and slot in dependencies["allocations"]):
                reason = "INVOICE_FACT_PROTECTED"
            elif monthly_mode and bill.statement_month >= FIRST_MONTH and bill.monthly_close_input_sha256 is None:
                reason = "FROZEN_BILL_SOURCE_EVIDENCE_MISSING"
            elif due_at is None:
                reason = "BILL_VISIBILITY_EVIDENCE_MISSING"
            elif busy is not None and bill.monthly_close_input_sha256 is None:
                reason = "SOURCE_JOB_ACTIVE"
            if reason and state == "candidate":
                state = "blocked"
            rows.append({"statement_id": bill.statement_id, "store_id": bill.store_id,
                "month": bill.statement_month, "version": bill.version_no, "direction": direction,
                "amount_cent": confirmable["PROMOTION" if direction == 1 else "MANAGEMENT"],
                "statement_amount_cent": getattr(bill, f"{prefix}_net_fee_cent"), "state": state, "reason": reason,
                "due_at": due_at.isoformat() if due_at is not None else None,
                "first_visible_at": first_visible_at.isoformat() if first_visible_at is not None else None,
                "first_publication_id": visible.publication_id if visible is not None else None,
                "confirmation_id": existing.confirmation_id if existing else None,
                "confirmed_at": existing.confirmed_at.isoformat() if existing else None,
                "confirmed_by": existing.confirmed_by if existing else None,
                "hold": hold, "source_proof": None,
                "bill_state": [bill.statement_status, bill.confirmed_by, bill.confirmed_at, bill.locked_at, bill.lock_version],
                "disputes": sorted((row.dispute_id, row.fee_direction, row.status) for row in disputes),
            })
    candidate_ids = {row["statement_id"] for row in rows if row["state"] == "candidate"}
    candidates = [bill for bill in bills if bill.statement_id in candidate_ids]
    proofs = _batch_economic_proofs(
        session, [bill for bill in candidates if bill.monthly_close_input_sha256 is None], generation_id,
    )
    proofs.update(_batch_frozen_economic_proofs(
        session, [bill for bill in candidates if bill.monthly_close_input_sha256 is not None],
    ))
    for row in rows:
        if row["state"] == "candidate":
            reason, proof = proofs[row["statement_id"]]
            row["source_proof"] = proof
            if reason:
                row["state"], row["reason"] = "blocked", reason
    start_month = scheduler_start_month()
    result = {"protocol": PROTOCOL, "scheduler_enabled": auto_confirmation_enabled() and start_month is not None,
        "scheduler_start_month": start_month,
        "months": list(months), "store_ids": list(store_ids),
        "after_id": after_id, "limit": limit, "has_more": has_more,
        "next_after_id": bills[-1].id if bills else after_id, "generation_id": generation_id,
        "rows": rows, "counts": dict(Counter(row["state"] for row in rows))}
    result["preview_hash"] = _hash(result)
    return result


def preview_auto_confirmation(factory: sessionmaker, *, now: datetime | None = None,
                              months: tuple[str, ...] = (), store_ids: tuple[str, ...] = (),
                              after_id: int = 0, limit: int = 50) -> dict:
    """Return a read-only exact batch, including explicit reasons for each refusal."""
    with factory() as session, _transaction_budget(session):
        return _preview(session, now=now or datetime.now(timezone.utc), months=months,
            store_ids=store_ids, after_id=after_id, limit=limit)


def apply_auto_confirmation(factory: sessionmaker, *, preview_hash: str,
                            months: tuple[str, ...] = (), store_ids: tuple[str, ...] = (),
                            after_id: int = 0, limit: int = 50, now: datetime | None = None) -> dict:
    """Reject legacy CLI runs, including old signed previews, without opening a session."""
    raise AutoConfirmationConflict("门店账单确认已取消，不能再写入自动确认记录")


def process_due_auto_confirmations(factory: sessionmaker) -> bool:
    """Retired hook kept for callers rolling from an earlier worker."""
    return False
