"""Read recent account export results and failure evidence without touching browser state."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import signal

from sqlalchemy import or_, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import AccountQualificationObservation, AccountQualificationSnapshot, JobAttempt, JobRun
from apps.worker.account_qualification import canonical_bytes
from apps.worker.sale_identity import DAILY_ROSTER_POLICY, DAILY_ROSTER_SOURCE


FAILURE_SIGNALS = {
    "login_required": ("douyin_backend_login_required", "life.douyin.com/p/login"),
    "browser_connection": ("connect_over_cdp", "econnrefused", "unable to inspect browser cdp"),
    "browser_closed": ("targetclosederror", "target page, context or browser has been closed"),
    "navigation_aborted": ("net::err_aborted", "navigation interrupted", "interrupted by another navigation"),
    "page_timeout": ("waiting for locator", "timeout 30000ms exceeded", "timeout 15000ms exceeded"),
    "download_timeout": ("timed out waiting for backend aweme workbook",),
    "export_task_proof_invalid": ("exact export task proof is invalid",),
    "api_list_invalid": ("bind list", "changed during pagination"),
    "snapshot_validation": ("qualification_snapshot_size_limit", "daily_sale_identity_capture_rejected"),
    "database_failure": ("sqlalchemy.exc", "psycopg.errors", "deadlock detected"),
    "process_interrupted": ("sigterm", "signal 15", "keyboardinterrupt"),
}


def describe_attempt(attempt):
    summary = (attempt.error_summary or "").casefold()
    return {
        "number": attempt.attempt_number,
        "state": attempt.exit_type,
        "exit_code": attempt.exit_code,
        "error_code": attempt.error_code,
        "started_at": attempt.started_at.isoformat(),
        "finished_at": attempt.finished_at.isoformat() if attempt.finished_at else None,
        "failure_signals": [label for label, terms in FAILURE_SIGNALS.items() if any(term in summary for term in terms)],
    }


def daily_archive(session):
    observation = session.scalar(select(AccountQualificationObservation).where(
        AccountQualificationObservation.source_type == DAILY_ROSTER_SOURCE,
        AccountQualificationObservation.state == "success",
    ).order_by(AccountQualificationObservation.ended_at.desc()).limit(1))
    if observation is None:
        return None
    proof = observation.proof_json or {}
    full_hash = proof.get("full_content_sha256")
    snapshot = session.get(AccountQualificationSnapshot, full_hash) if full_hash else None
    verified = bool(snapshot is not None and snapshot.policy_version == DAILY_ROSTER_POLICY
                    and snapshot.record_count == proof.get("record_count") == len(snapshot.records_json)
                    and sha256(canonical_bytes({
                        "policy": snapshot.policy_version, "records": snapshot.records_json,
                    })).hexdigest() == full_hash)
    return {
        "ended_at": observation.ended_at.isoformat(),
        "complete": observation.complete,
        "records": proof.get("record_count"),
        "checked_full_snapshot": verified,
        "compared_predecessor": bool(proof.get("previous_observation_id")) and not proof.get("comparison_error"),
        "observed_changes": len(proof.get("changes", [])),
    }


def describe(job):
    return {
        "status": job.status, "job_kind": job.job_kind, "current_stage": job.current_stage,
        "attempt_count": job.attempt_count, "started_at": job.started_at.isoformat(),
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "error_code": job.error_code,
        "error_summary": (job.error_summary or job.error_message or "")[:450],
        "success_count": job.success_count, "failed_count": job.failed_count,
    }


if __name__ == "__main__":
    signal.alarm(45)
    factory = get_session_factory()
    with factory() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '15s'"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        scoped = select(JobRun).where(
            JobRun.started_at > datetime.now(timezone.utc) - timedelta(days=2),
            or_(JobRun.job_name == "backend_aweme_export",
                JobRun.metadata_json["target"].as_string() == "backend_aweme_export"),
        ).order_by(JobRun.started_at.desc())
        jobs = list(session.scalars(scoped.where(JobRun.status != "pending").limit(8)))
        latest_success = session.scalar(scoped.where(JobRun.status.in_(("success", "succeeded"))).limit(1))
        recent = []
        for job in jobs:
            attempts = session.scalars(select(JobAttempt).where(
                JobAttempt.job_id == job.job_id,
            ).order_by(JobAttempt.attempt_number.desc()).limit(3))
            recent.append({**describe(job), "attempt_evidence": [describe_attempt(attempt) for attempt in attempts]})
        print(json.dumps({
            "recent": recent,
            "latest_success": describe(latest_success) if latest_success else None,
            "daily_archive": daily_archive(session),
        }, ensure_ascii=True))
