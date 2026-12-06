"""Read recent account export results and failure evidence without touching browser state."""
from datetime import datetime, timedelta, timezone
import json
import signal

from sqlalchemy import or_, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import JobRun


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
        print(json.dumps({"recent": [describe(job) for job in jobs],
                          "latest_success": describe(latest_success) if latest_success else None}, ensure_ascii=True))
