"""Queue one roster-only production verification after the operator signs in."""
import json
import signal

from sqlalchemy import func, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import AccountQualificationObservation, JobRun
from apps.worker.daily_windows import plan_daily_sync
from apps.worker.priority_scheduler import (
    DAILY_REQUIRED_PURPOSE,
    DIMENSION_CONFIG_PREFIX,
    _account_refresh_rows,
    _day_window,
    _stamp_plan_metadata,
    local_shanghai_now,
)
from apps.worker.repositories import HEAVY_SYNC_CLAIM_LOCK_KEY
from apps.worker.sale_identity import daily_roster_id


def queue_roster(factory):
    today = local_shanghai_now().date()
    with factory.begin() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SET LOCAL statement_timeout = '15s'"))
            session.execute(text("SET LOCAL lock_timeout = '1s'"))
            if not session.scalar(select(func.pg_try_advisory_xact_lock(
                HEAVY_SYNC_CLAIM_LOCK_KEY
            ))):
                return {"state": "admission_busy", "created": False}
        observation = session.get(AccountQualificationObservation, daily_roster_id(today))
        if observation and observation.complete and (observation.proof_json or {}).get("full_content_sha256"):
            return {"state": "already_archived", "created": False}
        active = _account_refresh_rows(session, today)
        if active:
            job = min(active, key=lambda row: (row.status != "running", row.started_at, row.job_id))
            return {"state": job.status, "job_id": job.job_id, "created": False}

        config = f"{DIMENSION_CONFIG_PREFIX}operator-roster-{today:%Y%m%d}"
        job = session.scalar(select(JobRun).where(
            JobRun.config_version == config, JobRun.job_kind == "parent_sync",
        ))
        if job:
            return {"state": job.status, "job_id": job.job_id, "created": False}

        start, end = _day_window(today)
        plan = plan_daily_sync(
            session, start=start, end=end, target="backend_aweme_export",
            requested_by="codex-release-operator", trigger_source="operator_roster_after_login",
            config_version=config,
        )
        _stamp_plan_metadata(
            session, parent_job_id=plan.parent_job_id, purpose=DAILY_REQUIRED_PURPOSE,
            priority_date=today, request_budget_date=today,
            extra={"priority_kind": "dimensions", "priority_dimension_target": "backend_aweme_export"},
        )
        job = session.scalars(select(JobRun).where(
            JobRun.parent_job_id == plan.parent_job_id, JobRun.job_kind == "parent_sync",
        )).one()
        return {"state": job.status, "job_id": job.job_id, "created": True}


if __name__ == "__main__":
    signal.alarm(35)
    print(json.dumps(queue_roster(get_session_factory()), sort_keys=True))
