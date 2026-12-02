"""Register a reviewed current roster and zero opening balances for one close."""
from __future__ import annotations

import base64
from binascii import Error as Base64Error
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from apps.api.dy_api.models import FinanceOperationAudit, JobRun, SettlementMonthClose, SettlementStatement
from apps.worker.account_qualification import (
    POLICY_VERSION, AccountQualificationError, BindingRecords, Observation, Version,
    _freeze_observation, canonical_records, complete_observation, digest, month_bounds, start_observation, utc,
)
from apps.worker.browser_exports.backend_aweme_parser import parse_backend_aweme_workbook
from apps.worker.browser_exports.backend_aweme_proof import is_complete_export_task

APPROVAL_KEY = "standalone_month_close"
APPROVED_MONTH = "2026-11"
VERIFIED_AMOUNTS_APPROVAL_KEY = "verified_amounts_approval_id"
VERIFIED_AMOUNTS_AUDIT_PREFIX = "verified-amounts-close-"
VERIFIED_AMOUNTS_OPERATION = "APPROVE_VERIFIED_AMOUNTS_MONTH_CLOSE"


def standalone_close_month(session: Session, qualification_version_id: str | None) -> str | None:
    """Resolve the approved month from its immutable qualification observation."""
    version = session.get(Version, qualification_version_id) if qualification_version_id else None
    if version is None:
        return None
    observation = session.get(Observation, version.observation_id)
    approval = (observation.proof_json or {}).get(APPROVAL_KEY) if observation is not None else None
    if isinstance(approval, dict) and approval.get("business_month") == version.business_month:
        return version.business_month
    return None


def verified_amounts_close_receipt(session: Session, month: str) -> FinanceOperationAudit | None:
    row = session.scalar(select(FinanceOperationAudit).where(
        FinanceOperationAudit.audit_id == VERIFIED_AMOUNTS_AUDIT_PREFIX + month,
    ))
    if row is None:
        return None
    proof = row.after_snapshot
    if (month != APPROVED_MONTH or row.operation_type != VERIFIED_AMOUNTS_OPERATION
            or row.target_type != "SETTLEMENT_MONTH_CLOSE" or row.target_id != month or row.result_status != 1
            or not isinstance(proof, dict) or proof.get("business_month") != month
            or not all(isinstance(proof.get(key), str) and proof[key] for key in (
                "approval_reference", "source_job_id", "job_id", "qualification_version_id",
                "store_evidence_version_id", "calculation_input_sha256",
            )) or digest(proof) != row.request_payload_sha256):
        raise AccountQualificationError("verified_amounts_month_close_receipt_invalid")
    return row


def verify_amounts_close_approval(session: Session, month: str, job: JobRun) -> None:
    metadata = job.metadata_json or {}
    if VERIFIED_AMOUNTS_APPROVAL_KEY not in metadata:
        return
    receipt = verified_amounts_close_receipt(session, month)
    prior = session.get(SettlementMonthClose, month, populate_existing=True)
    proof = receipt.after_snapshot if receipt is not None else {}
    if (receipt is None or receipt.audit_id != metadata[VERIFIED_AMOUNTS_APPROVAL_KEY]
            or proof.get("job_id") != job.job_id or prior is None or prior.is_complete
            or proof.get("source_job_id") != prior.source_job_id
            or proof.get("qualification_version_id") != prior.qualification_version_id
            or proof.get("qualification_version_id") != metadata.get("account_qualification_version_id")
            or proof.get("store_evidence_version_id") != metadata.get("store_evidence_version_id")
            or proof.get("calculation_input_sha256") != metadata.get("calculation_input_sha256")
            or standalone_close_month(session, proof["qualification_version_id"]) != month):
        raise AccountQualificationError("verified_amounts_month_close_approval_mismatch")


def _checked_capture(
    capture: dict, *, cutoff: datetime, current: datetime,
) -> tuple[datetime, datetime, BindingRecords]:
    try:
        started_at = datetime.fromisoformat(capture["observed_from"])
        ended_at = datetime.fromisoformat(capture["ready"])
    except (KeyError, TypeError, ValueError) as exc:
        raise AccountQualificationError("invalid_capture_time") from exc
    if (started_at.tzinfo is None or ended_at.tzinfo is None
            or not cutoff <= started_at <= ended_at < cutoff + timedelta(days=1) or ended_at > current):
        raise AccountQualificationError("capture_outside_approved_close_day")
    proof = capture.get("proof")
    if not isinstance(proof, dict):
        raise AccountQualificationError("complete_backend_export_required")
    task = proof.get("export_task")
    artifact_sha256 = capture.get("artifact_sha256")
    if (capture.get("complete") is not True or proof.get("complete") is not True
            or proof.get("file_complete") is not True or proof.get("scope") != "unfiltered_download_bc_empty_request"
            or capture.get("proof_digest") != digest(proof) or APPROVAL_KEY in proof
            or not is_complete_export_task(task)
            or artifact_sha256 != proof.get("workbook_sha256") or artifact_sha256 != task.get("workbook_sha256")):
        raise AccountQualificationError("complete_backend_export_required")
    metadata = task["completed_task"]
    if not (int(started_at.timestamp()) <= metadata["generate_start_time"]
            <= metadata["generate_complete_time"] <= int(ended_at.timestamp())):
        raise AccountQualificationError("export_task_outside_observation")
    try:
        body = base64.b64decode(capture["workbook_base64"], validate=True)
    except (Base64Error, KeyError, TypeError, ValueError) as exc:
        raise AccountQualificationError("invalid_capture_workbook") from exc
    if not body or len(body) != task.get("file_bytes") or sha256(body).hexdigest() != artifact_sha256:
        raise AccountQualificationError("capture_workbook_digest_mismatch")
    with TemporaryDirectory(prefix="standalone-month-close-") as directory:
        path = Path(directory) / "source.xlsx"
        path.write_bytes(body)
        records = parse_backend_aweme_workbook(path)
    if (not records or records.proof.get("file_complete") is not True
            or proof.get("record_count") != len(records) or proof.get("export_row_count") != len(records)):
        raise AccountQualificationError("complete_backend_export_required")
    records.proof = proof
    return utc(started_at), utc(ended_at), records


def register_standalone_month_close(
    session: Session, capture: dict, *, month: str, approval_ref: str,
    expected_preview_sha256: str | None = None, now: datetime | None = None,
) -> dict:
    """Preview or atomically freeze an approved first-day export for one month."""
    if month != APPROVED_MONTH:
        raise AccountQualificationError("standalone_month_not_approved")
    if not approval_ref.strip() or len(approval_ref) > 512:
        raise AccountQualificationError("approval_reference_required")
    _, cutoff = month_bounds(month)
    current = utc(now or datetime.now(UTC))
    started_at, ended_at, records = _checked_capture(capture, cutoff=cutoff, current=current)
    canonical = canonical_records(records)
    receipt = {
        "business_month": month, "approval_ref": approval_ref,
        "observed_from": started_at.isoformat(), "observed_to": ended_at.isoformat(),
        "proof_sha256": capture["proof_digest"], "workbook_sha256": capture["artifact_sha256"],
        "snapshot_sha256": digest({"policy": POLICY_VERSION, "records": canonical}),
        "source_record_count": len(records), "snapshot_record_count": len(canonical),
    }
    preview_sha256 = digest(receipt)
    if expected_preview_sha256 is not None:
        if preview_sha256 != expected_preview_sha256:
            raise AccountQualificationError("standalone_preview_mismatch")
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(7462180066)"))
    existing = session.scalar(select(Version).where(Version.business_month == month))
    result = {
        key: receipt[key] for key in ("business_month", "observed_from", "observed_to",
                                     "snapshot_record_count", "workbook_sha256", "snapshot_sha256")
    }
    result.update(preview_sha256=preview_sha256, already_applied=existing is not None)
    if existing is not None:
        observation = session.get(Observation, existing.observation_id)
        if (observation is None or observation.proof_json.get(APPROVAL_KEY) != receipt
                or existing.content_sha256 != receipt["snapshot_sha256"]):
            raise AccountQualificationError("qualification_already_frozen")
        return {**result, "qualification_version_id": existing.version_id}
    if session.get(SettlementMonthClose, month) is not None or session.scalar(
        select(SettlementStatement.statement_id).where(SettlementStatement.statement_month == month).limit(1),
    ) is not None:
        raise AccountQualificationError("month_close_already_started")
    if expected_preview_sha256 is None:
        return result

    audit_id = "standalone-close-" + preview_sha256
    observation_id = start_observation(session, source_run_id=audit_id, started_at=started_at,
                                       proof={APPROVAL_KEY: receipt})
    complete_observation(session, observation_id, records, ended_at=ended_at)
    version = _freeze_observation(session, month, session.get(Observation, observation_id),
                                  cutoff=cutoff, current=current)
    session.add(FinanceOperationAudit(
        audit_id=audit_id, operation_type="APPROVE_STANDALONE_MONTH_CLOSE",
        target_type="ACCOUNT_QUALIFICATION_VERSION", target_id=version.version_id,
        operator_id="settlement-worker", operator_role=1, result_status=1,
        request_id=audit_id, request_payload_sha256=preview_sha256, after_snapshot=receipt,
    ))
    return {**result, "qualification_version_id": version.version_id}
