"""Run the exact queued November close through the certified worker entry point."""
from datetime import datetime, timezone
import json
from time import monotonic, sleep

from sqlalchemy import select

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import JobRun
from apps.worker.month_close import MONTHLY_CLOSE_POLICY, previous_business_month
from apps.worker.repositories import heavy_sync_rate_limit_cooldown_active, resource_admission_allows_job
from apps.worker.resource_monitor import SAMPLE_SECONDS, current_resource_decision, start_resource_monitor
from apps.worker.settlement_rebuild import claim_settlement_rebuild_job, run_settlement_month_rebuild_job, scoped_business_month
from apps.worker.standalone_month_close import VERIFIED_AMOUNTS_APPROVAL_KEY
from src.dy_data.settlement_schedule import monthly_settlement_enabled


def run_november(factory):
    month = "2026-11"
    deployed_at = datetime(2026, 12, 6, 10, 6, 47, tzinfo=timezone.utc)
    if not monthly_settlement_enabled() or previous_business_month() != month:
        raise ValueError("This maintenance operation only accepts the current November close")
    with factory() as session:
        job = session.scalar(select(JobRun).where(
            JobRun.job_id.startswith("settlement-month-close-2026-11-"),
            JobRun.started_at >= deployed_at,
        ).order_by(JobRun.started_at.desc()).limit(1))
        if job is None:
            raise ValueError("No new November calculation was queued")
        metadata = job.metadata_json or {}
        if (scoped_business_month(metadata) != month or metadata.get("trigger") != "month_close"
                or metadata.get("monthly_close_policy") != MONTHLY_CLOSE_POLICY
                or metadata.get("source_run_id") != job.job_id or VERIFIED_AMOUNTS_APPROVAL_KEY in metadata):
            raise ValueError("The queued job is not the ordinary certified November close")
        job_id = job.job_id
        if job.status != "queued":
            return {"job_id": job_id, "status": job.status, "claimed_by_this_command": False}

    monitor = start_resource_monitor(factory)
    try:
        deadline = monotonic() + 240
        if monitor is not None:
            thresholds = monitor.policy.thresholds
            deadline += thresholds.recovery_duration_seconds + thresholds.stable_duration_seconds
        claim_id = None
        cooldown = False
        decision = current_resource_decision()
        while monotonic() < deadline:
            if resource_admission_allows_job(job, decision):
                claim_id = claim_settlement_rebuild_job(factory, job_id=job_id)
                if claim_id is not None:
                    break
                with factory() as session:
                    current = session.get(JobRun, job_id)
                    if current.status != "queued":
                        break
                    cooldown = heavy_sync_rate_limit_cooldown_active(session)
            elif decision.action.value == "stop" and decision.reasons != ("awaiting_recovery_window",):
                break
            sleep(SAMPLE_SECONDS)
            decision = current_resource_decision()
        processed = claim_id is not None and run_settlement_month_rebuild_job(
            job_id=job_id, factory=factory, business_month=month, claim_id=claim_id,
        )
    finally:
        if monitor is not None:
            monitor.stop()
    with factory() as session:
        job = session.get(JobRun, job_id)
        return {"job_id": job_id, "status": job.status, "claimed_by_this_command": processed,
                "resource_action": decision.action.value, "resource_reasons": decision.reasons,
                "global_rate_limit_cooldown": cooldown,
                "outcome": (job.metadata_json or {}).get("monthly_close_outcome")}


if __name__ == "__main__":
    print(json.dumps(run_november(get_session_factory()), sort_keys=True))
