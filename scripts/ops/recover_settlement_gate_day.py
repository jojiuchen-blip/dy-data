"""Read or queue the certified recovery of the day blocking November's scheduler."""
from datetime import date, datetime, timedelta, timezone
import json
import signal

from sqlalchemy import func, or_, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    ClueMaterializationWorkItem, ComponentHeartbeat, JobAttempt, JobImpactWatermark, JobRun, JobStageRun,
)
from apps.worker.daily_task import _materialization_scope
from apps.worker.day_recovery import plan_day_recovery, recovery_generations
from apps.worker.priority_scheduler import _day_state, _priority_rows_for_day, priority_business_date
from apps.worker.repositories import HEAVY_SYNC_CLAIM_LOCK_KEY, heavy_sync_rate_limit_cooldown_active


DAY = date(2026, 12, 5)
REQUEST_KEY = "dydata-103-20261205-materialize-recovery-1"
REASON = "DYDATA-103: recover the collected day after three clue work-item completion lease failures"


def inspect_day(session, now):
    rows = _priority_rows_for_day(session, DAY)
    day = _day_state(DAY, rows)
    root = day.parent
    if root is None:
        raise ValueError("The exact daily plan is missing")
    children = [row for row in rows if row.parent_job_id == root.job_id]
    day_child = next((row for row in children if row.job_kind == "date_sync"), None)
    stages = dict(session.execute(select(JobStageRun.stage_name, JobStageRun.status).where(
        JobStageRun.job_id == day_child.job_id,
    )).all()) if day_child is not None else {}
    attempts = session.scalars(select(JobAttempt).where(
        JobAttempt.job_id == day_child.job_id,
    ).order_by(JobAttempt.attempt_number)).all() if day_child is not None else []
    failures = sum(
        "clue materialization completion lost its lease" in (attempt.error_summary or "")
        for attempt in attempts
    )
    scope = _materialization_scope(day_child)
    checkpoint = session.get(JobImpactWatermark, scope)
    work = ClueMaterializationWorkItem
    unfinished = []
    if checkpoint is not None:
        unfinished = session.execute(select(
            work.state, work.raw_page_complete, func.count(),
            func.count().filter(work.lease_expires_at > func.clock_timestamp()),
        ).where(work.scope == scope, work.impact_id <= checkpoint.frozen_upper_bound_id,
                work.state != "completed").group_by(work.state, work.raw_page_complete)).all()
    recent_steps = []
    for attempt in attempts:
        if attempt.finished_at is not None:
            completed = session.scalar(select(func.count()).select_from(work).where(
                work.scope == scope, work.completed_at >= attempt.started_at, work.completed_at <= attempt.finished_at,
            ))
            recent_steps.append({
                "attempt": attempt.attempt_number,
                "completed_work_items": completed,
                "seconds": (attempt.finished_at - attempt.started_at).total_seconds(),
            })
    running = session.scalar(select(func.count()).select_from(JobRun).where(
        JobRun.status == "running",
        or_(JobRun.execution_slot == "heavy_sync", JobRun.job_name == "settlement_rebuild"),
    ))
    guard = session.scalar(select(ComponentHeartbeat.activity_json["resource_guard"]).where(
        ComponentHeartbeat.component_type == "worker",
        ComponentHeartbeat.last_heartbeat_at > now - timedelta(seconds=30),
        ComponentHeartbeat.activity_json["resource_guard"]["state"].as_string().is_not(None),
    ).order_by(ComponentHeartbeat.last_heartbeat_at.desc()).limit(1))
    report = {
        "business_day": DAY.isoformat(), "required_day": priority_business_date(now).isoformat(),
        "root_job": root.job_id, "day_state": day.state, "stages": stages,
        "attempts": len(attempts), "work_item_lease_failures": failures, "attempt_progress": recent_steps,
        "unfinished": [{"state": state, "raw_complete": raw_complete, "count": count,
                        "live_leases": leased} for state, raw_complete, count, leased in unfinished],
        "recoveries": len(recovery_generations(root)), "running_heavy_jobs": running,
        "daily_resources_admitted": bool(guard and guard.get("allow_daily")),
        "upstream_cooldown": heavy_sync_rate_limit_cooldown_active(session),
    }
    return root, report


def main(factory, *, apply):
    now = datetime.now(timezone.utc)
    with factory.begin() as session:
        if not apply:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '18s'"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        if apply and not session.scalar(select(func.pg_try_advisory_xact_lock(HEAVY_SYNC_CLAIM_LOCK_KEY))):
            return {"outcome": "deferred", "reason": "heavy claim lock is busy"}
        root, report = inspect_day(session, now)
        if not apply:
            return report
        if report["required_day"] != report["business_day"] or report["day_state"] != "failed":
            return report | {"outcome": "deferred", "reason": "the failed day no longer owns the current date"}
        if (report["running_heavy_jobs"] or report["upstream_cooldown"] or not report["daily_resources_admitted"]
                or any(item["live_leases"] for item in report["unfinished"])):
            return report | {"outcome": "deferred", "reason": "the normal resource or upstream gate is active"}
        if (report["recoveries"] != 0 or report["attempts"] != 3 or report["work_item_lease_failures"] != 3
                or report["stages"] != {"collect": "success", "materialize": "failed"}):
            return report | {"outcome": "deferred", "reason": "the original failure or recovery ledger changed"}
        plan, replayed = plan_day_recovery(
            session, parent=root, request_key=REQUEST_KEY, reason=REASON, actor="dydata-103-ops", now=now,
        )
        return report | {"outcome": "replayed" if replayed else "queued", "recovery_parent": plan.parent_job_id}


if __name__ == "__main__":
    signal.alarm(90)
    print(json.dumps(main(get_session_factory(), apply=globals().get("queue_recovery", False)), sort_keys=True))
