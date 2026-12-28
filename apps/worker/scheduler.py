from __future__ import annotations

import json
import os
import math
import signal
import subprocess
import sys
import time
from threading import Event, Thread
from datetime import datetime, time as datetime_time, timedelta, timezone
from collections.abc import Mapping
from collections.abc import Callable

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from apps.api.dy_api.models import JobRun
from apps.api.dy_api.db import get_session_factory, session_scope
from apps.worker.backfill import iter_backfill_windows, run_backfill
from apps.worker.collectors.types import CollectionWindow, PhaseStats
from apps.worker.collectors.windows import resolve_collection_window
from apps.worker.clue_routing_store_sync import run_daily_routing_store_sync
from apps.worker.daily_windows import (
    SHANGHAI_TIMEZONE,
    SHANGHAI_TIMEZONE_NAME,
    DailySyncPlan,
    plan_daily_sync,
)
from apps.worker.materialize_once import MATERIALIZATION_STAGES
from apps.worker.pipeline import run_collect_and_settle, sanitize_error_message
from apps.worker.product_sync import PRODUCT_SYNC_JOB_NAME, run_product_sync_job
from apps.worker.month_close import ensure_month_close_job
from apps.worker.queued_jobs import (
    process_queued_finance_dispute_detections,
    process_queued_settlement_rebuilds,
)
from apps.worker.repositories import finish_job_run, queue_job_run, start_job_run
from apps.worker.settlement import run_settlement_job
from apps.worker.sync_config import DEFAULT_INTERVAL_SECONDS, DEFAULT_ROLLING_DAYS, load_sync_config
from apps.worker.subprocess_supervisor import (
    DEFAULT_LEASE_SECONDS,
    ChildRunResult,
    ChildRunStatus,
    SubprocessSupervisor,
)
from src.dy_data.config import douyin_account_id, douyin_app_id, douyin_app_secret
from src.dy_data.settlement_schedule import monthly_settlement_enabled


_STOP = False
DISABLED_POLL_SECONDS = 60
DEFAULT_DAILY_QUEUE_POLL_SECONDS = 5
DEFAULT_DAILY_CHILD_TIMEOUT_SECONDS = 6 * 60 * 60
DEFAULT_INCREMENTAL_CHUNK_MAX_ATTEMPTS = 2
DEFAULT_MATERIALIZATION_STAGE_TIMEOUT_SECONDS = 7200
DEFAULT_PRODUCT_SYNC_INTERVAL_SECONDS = 86400
MONTH_CLOSE_DISCOVERY_INTERVAL_SECONDS = 30 * 60
MONTH_CLOSE_DISCOVERY_DEFER_SECONDS = 60
BrowserExportRunner = Callable[[Session, str], PhaseStats]


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _handle_stop(signum: int, frame: object) -> None:
    global _STOP
    _STOP = True


def _job_id(prefix: str = "settlement") -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"{prefix}_{stamp}"


def _chunk_job_id(prefix: str, index: int, window: CollectionWindow) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"{prefix}_{index:04d}_{window.start:%Y%m%d}_{stamp}"


def resolve_worker_mode(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    value = source.get("WORKER_MODE", "collect_and_settle").strip().lower()
    if value not in {"collect_and_settle", "settlement_only", "backfill", "browser_export_only"}:
        raise ValueError("WORKER_MODE must be collect_and_settle, settlement_only, backfill, or browser_export_only.")
    return value


def resolve_scheduler_mode(env: Mapping[str, str] | None = None) -> str:
    """Resolve the scheduler family independently from the legacy worker mode."""

    from apps.worker.priority_scheduler import (
        resolve_scheduler_mode as resolve_priority_scheduler_mode,
    )

    return resolve_priority_scheduler_mode(env)


def resolve_incremental_collection_window(
    *,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> CollectionWindow:
    source = os.environ if env is None else env
    days = int(source.get("WORKER_ROLLING_DAYS", str(DEFAULT_ROLLING_DAYS)))
    if days <= 0:
        raise ValueError("WORKER_ROLLING_DAYS must be greater than 0.")
    configured_timezone = (
        source.get("DOUYIN_COLLECT_TIMEZONE") or SHANGHAI_TIMEZONE_NAME
    ).strip()
    if configured_timezone != SHANGHAI_TIMEZONE_NAME:
        raise ValueError(
            "DOUYIN_COLLECT_TIMEZONE must be Asia/Shanghai for daily planning."
        )
    current = now or datetime.now(SHANGHAI_TIMEZONE)
    local_current = (
        current.astimezone(SHANGHAI_TIMEZONE)
        if current.tzinfo is not None
        else current.replace(tzinfo=SHANGHAI_TIMEZONE)
    )
    range_end_date = local_current.date()
    range_start_date = range_end_date - timedelta(days=days)
    return CollectionWindow(
        start=datetime.combine(
            range_start_date,
            datetime_time.min,
            tzinfo=SHANGHAI_TIMEZONE,
        ),
        end=datetime.combine(
            range_end_date,
            datetime_time.min,
            tzinfo=SHANGHAI_TIMEZONE,
        ),
        timezone_name=SHANGHAI_TIMEZONE_NAME,
    )


def run_once() -> None:
    source_run_id = os.getenv("WORKER_SOURCE_RUN_ID", "scheduled")
    mode = resolve_worker_mode()
    _log(f"run_once_start mode={mode} source_run_id={source_run_id}")
    factory = get_session_factory()
    if factory is None:
        raise RuntimeError("Set DY_DATABASE_URL or DATABASE_URL before running worker scheduler.")
    if _process_queued_jobs(factory):
        return
    from apps.ops_agent.resources import ResourceAction
    from apps.worker.resource_monitor import current_resource_decision

    if current_resource_decision().action is not ResourceAction.ALLOW:
        # Legacy direct settlement/browser/product jobs carry no explicit
        # daily-required admission. Planning is cheap; executing them is not.
        _plan_legacy_sources(factory, mode)
        return
    if mode == "browser_export_only":
        run_browser_export_once(factory)
        return
    with session_scope(factory) as session:
        if mode == "settlement_only":
            if not monthly_settlement_enabled():
                run_settlement_job(session, job_id=_job_id("settlement"), source_run_id=source_run_id)
            return
    plan = _plan_legacy_sources(factory, mode)
    child = execute_ready_daily_child(factory, plan)
    if mode == "backfill":
        return
    if child is not None and (child.attempts > 0 or child.status is not ChildRunStatus.BUSY):
        return
    run_due_product_jobs(factory)


def run_due_product_jobs(factory, *, now: datetime | None = None) -> str | None:
    """Run at most one scheduled product job per scheduler tick."""
    product_job = run_scheduled_product_sync(factory) if now is None else run_scheduled_product_sync(factory, now=now)
    return product_job or run_daily_routing_store_sync(factory, now=now)


def _plan_legacy_sources(factory, mode: str) -> DailySyncPlan | None:
    """Plan dates without using the tick's execution budget."""
    if mode not in {"collect_and_settle", "backfill"}:
        return None
    with session_scope(factory) as session:
        config = load_sync_config(session)
    if mode == "backfill":
        return run_backfill(
            factory=factory, start=config.history_start,
            end=config.history_end or None, chunk_days=config.history_chunk_days,
            skip_completed=config.backfill_skip_completed,
        )
    return _plan_incremental_collection(factory, config)


def run_scheduled_product_sync(factory, *, now: datetime | None = None) -> str | None:
    """Run the product master refresh when its independent interval is due."""

    if not _truthy(os.getenv("DOUYIN_PRODUCT_SYNC_ENABLED", "true")):
        return None
    if not all((douyin_app_id(), douyin_app_secret(), douyin_account_id())):
        _log("product_sync_skip reason=credentials_not_configured")
        return None
    current_time = now or datetime.now(timezone.utc)
    interval_seconds = _bounded_product_sync_interval()
    with session_scope(factory) as session:
        running = session.scalar(
            select(JobRun.job_id)
            .where(
                JobRun.job_name == PRODUCT_SYNC_JOB_NAME,
                JobRun.status == "running",
            )
            .limit(1)
        )
        if running is not None:
            _log("product_sync_skip reason=active_run")
            return None
        queued = session.scalar(
            select(JobRun.job_id).where(
                JobRun.job_name == PRODUCT_SYNC_JOB_NAME,
                JobRun.status == "queued",
            ).order_by(JobRun.started_at, JobRun.job_id).limit(1)
        )
        if queued is not None:
            # A deferred API or scheduled run keeps its original identity,
            # mode and metadata; the interval applies only to new jobs.
            job_id = queued
        else:
            latest_started_at = session.scalar(
                select(func.max(JobRun.started_at)).where(
                    JobRun.job_name == PRODUCT_SYNC_JOB_NAME
                )
            )
            if latest_started_at is not None:
                if latest_started_at.tzinfo is None:
                    latest_started_at = latest_started_at.replace(tzinfo=timezone.utc)
                if (current_time - latest_started_at).total_seconds() < interval_seconds:
                    _log("product_sync_skip reason=interval_not_due")
                    return None
            job_id = f"product-sync-scheduled-{current_time:%Y%m%d%H%M%S}"
            queue_job_run(
                session,
                job_id,
                PRODUCT_SYNC_JOB_NAME,
                started_at=current_time,
                metadata_json={
                    "mode": "INCREMENTAL",
                    "reason": "scheduled product master refresh",
                    "phase_counts": {},
                },
            )
    _log(f"product_sync_start job_id={job_id}")
    result = run_product_sync_job(job_id=job_id, factory=factory)
    if getattr(result, "status", None) == "DEFERRED":
        _log(f"product_sync_deferred job_id={job_id} reason={result.error_code}")
    else:
        _log(f"product_sync_done job_id={job_id}")
    return job_id


def run_incremental_collection_chunks(factory, config) -> DailySyncPlan:
    plan = _plan_incremental_collection(factory, config)
    execute_ready_daily_child(factory, plan)
    return plan


def _plan_incremental_collection(factory, config) -> DailySyncPlan:
    source_window = resolve_incremental_collection_window(
        env={
            **os.environ,
            "WORKER_ROLLING_DAYS": str(config.rolling_days),
        }
    )
    with session_scope(factory) as session:
        plan = plan_daily_sync(
            session,
            start=source_window.start,
            end=source_window.end,
            target="all",
            requested_by="worker-scheduler",
            trigger_source="scheduler",
        )
    _log(
        "incremental_planned "
        f"parent_job_id={plan.parent_job_id} dates={len(plan.daily_jobs)} "
        f"start={plan.window_start.isoformat()} end={plan.window_end.isoformat()}"
    )
    return plan

def run_daily_child(
    factory,
    job_id: str | None = None,
    *,
    supervisor: SubprocessSupervisor | None = None,
    max_attempts: int | None = None,
    timeout_seconds: float | None = None,
) -> ChildRunResult:
    configured_lease_seconds = _configured_daily_lease_seconds()
    effective_timeout_seconds = (
        _configured_daily_child_timeout_seconds()
        if timeout_seconds is None
        else _validate_daily_child_timeout_seconds(timeout_seconds)
    )
    active_supervisor = supervisor or SubprocessSupervisor(
        control_session_factory=factory,
        lease_seconds=configured_lease_seconds,
        heartbeat_interval_seconds=_configured_daily_heartbeat_seconds(
            configured_lease_seconds
        ),
    )
    command = [sys.executable, "-m", "apps.worker.daily_task"]
    if job_id is not None:
        command.extend(("--job-id", job_id))
    return active_supervisor.run(
        job_id=job_id,
        command=command,
        max_attempts=max_attempts or _configured_chunk_max_attempts(),
        timeout_seconds=effective_timeout_seconds,
    )


def drain_ready_daily_children(
    factory,
    *,
    max_children: int | None = None,
) -> tuple[ChildRunResult, ...]:
    if not _truthy(os.getenv("WORKER_EXECUTE_DAILY_CHILD")):
        return ()
    if max_children is not None and max_children <= 0:
        raise ValueError("max_children must be positive when provided")

    results: list[ChildRunResult] = []
    yield_statuses = {
        ChildRunStatus.RETRY_WAIT,
        ChildRunStatus.BUSY,
        ChildRunStatus.CONTROL_ERROR,
    }
    while not _STOP and (
        max_children is None or len(results) < max_children
    ):
        result = run_daily_child(factory)
        results.append(result)
        _log(
            "daily_child_finished "
            f"job_id={result.job_id} status={result.status.value} "
            f"attempts={result.attempts} exit_code={result.exit_code} "
            f"rss_peak_bytes={result.rss_peak_bytes}"
        )
        if result.status in yield_statuses:
            break
    return tuple(results)


def execute_ready_daily_child(
    factory,
    plan: DailySyncPlan | None,
) -> ChildRunResult | None:
    _ = plan
    results = drain_ready_daily_children(factory, max_children=1)
    return results[-1] if results else None


def _configured_daily_lease_seconds() -> int:
    raw = os.getenv("WORKER_DAILY_LEASE_SECONDS")
    return DEFAULT_LEASE_SECONDS if raw is None else int(raw)


def _validate_daily_child_timeout_seconds(value: float | int) -> float:
    try:
        timeout_seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "WORKER_DAILY_CHILD_TIMEOUT_SECONDS must be a finite positive number"
        ) from exc
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError(
            "WORKER_DAILY_CHILD_TIMEOUT_SECONDS must be a finite positive number"
        )
    return timeout_seconds


def _configured_daily_child_timeout_seconds() -> float:
    raw = os.getenv("WORKER_DAILY_CHILD_TIMEOUT_SECONDS")
    if raw is None:
        return float(DEFAULT_DAILY_CHILD_TIMEOUT_SECONDS)
    return _validate_daily_child_timeout_seconds(raw)


def _configured_daily_heartbeat_seconds(lease_seconds: int) -> float:
    raw = os.getenv("WORKER_DAILY_HEARTBEAT_INTERVAL_SECONDS")
    if raw is None:
        return min(5.0, max(0.1, lease_seconds / 2))
    return float(raw)


def _configured_daily_queue_poll_seconds() -> float:
    raw = os.getenv("WORKER_DAILY_QUEUE_POLL_SECONDS")
    if raw is None:
        return float(DEFAULT_DAILY_QUEUE_POLL_SECONDS)
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(
            "WORKER_DAILY_QUEUE_POLL_SECONDS must be a number"
        ) from exc
    return min(60.0, max(0.1, value))


def run_isolated_materialization(
    *,
    window: CollectionWindow,
    job_id: str,
    command_runner=subprocess.run,
    timeout_seconds: int | None = None,
) -> tuple[str, ...]:
    """Run each memory-heavy projection in a fresh process."""

    timeout = timeout_seconds or _configured_materialization_stage_timeout()
    completed: list[str] = []
    for stage in MATERIALIZATION_STAGES:
        command = [
            sys.executable,
            "-m",
            "apps.worker.materialize_once",
            "--job-id",
            job_id,
            "--stage",
            stage,
        ]
        _log(
            f"materialization_stage_start job_id={job_id} stage={stage} "
            f"start={window.start.isoformat()} end={window.end.isoformat()}"
        )
        try:
            result = command_runner(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"materialization stage {stage} timed out after {timeout} seconds"
            ) from exc
        if result.returncode != 0:
            detail = _subprocess_detail(result.stderr or result.stdout)
            raise RuntimeError(
                f"materialization stage {stage} exited {result.returncode}: {detail}"
            )
        completed.append(stage)
        _log(
            f"materialization_stage_done job_id={job_id} stage={stage} "
            f"result={_subprocess_detail(result.stdout)}"
        )
    return tuple(completed)


def run_browser_export_once(factory) -> None:
    error: Exception | None = None
    with session_scope(factory) as session:
        try:
            run_browser_export_job(session)
        except Exception as exc:
            error = exc
    if error is not None:
        raise error


def run_browser_export_job(
    session: Session,
    *,
    job_id: str | None = None,
    runner: BrowserExportRunner | None = None,
) -> PhaseStats:
    source_run_id = job_id or _job_id("backend_aweme_export")
    start_job_run(
        session,
        source_run_id,
        "backend_aweme_export",
        metadata_json={"phases": {}},
    )
    try:
        active_runner = runner or _run_backend_aweme_export
        stats = active_runner(session, source_run_id)
        job = session.get(JobRun, source_run_id)
        if job is not None:
            job.metadata_json = {"phases": {stats.name: stats.as_metadata()}}
            session.flush()
        finish_job_run(
            session,
            source_run_id,
            status="success",
            success_count=stats.success_count,
            failed_count=stats.failed_count,
        )
        return stats
    except Exception as exc:
        finish_job_run(
            session,
            source_run_id,
            status="failed",
            failed_count=1,
            error_message=sanitize_error_message(str(exc)),
        )
        raise


def _run_backend_aweme_export(session: Session, source_run_id: str) -> PhaseStats:
    from apps.worker.browser_exports.backend_aweme import run_backend_aweme_export

    return run_backend_aweme_export(session, source_run_id=source_run_id)


def _formal_compensation_loop(factory, stop: Event) -> None:
    from apps.worker.formal_allocation_runtime import run_formal_allocation_batch

    while not stop.is_set() and not _STOP:
        try:
            # priority_daily deliberately keeps the legacy auto-sync flag off.
            # Its consumer must follow the selected scheduler, not that flag.
            if factory is not None and resolve_scheduler_mode() == "priority_daily":
                run_formal_allocation_batch(factory)
        except Exception as exc:
            _log(f"formal_compensation_failed type={type(exc).__name__}")
        stop.wait(60)


def _clue_phone_recovery_loop(factory, stop: Event) -> None:
    """Run phone-only recovery beside allocation, never in its transaction."""

    from apps.worker.clue_phone_recovery import run_clue_phone_recovery_batch

    while not stop.is_set() and not _STOP:
        try:
            # The recovery worker is owned by priority_daily just like formal
            # first allocation, while its network call gets its own thread so
            # it cannot delay the allocation compensation loop.
            if factory is not None and resolve_scheduler_mode() == "priority_daily":
                result = run_clue_phone_recovery_batch(factory)
                if any(result.get(key) for key in ("requested", "repaired", "failed", "deferred")):
                    _log(f"clue_phone_recovery_result {json.dumps(result, sort_keys=True)}")
        except Exception as exc:
            _log(f"clue_phone_recovery_failed type={type(exc).__name__}")
        stop.wait(60)


def _run_clue_follow_up_tick(factory) -> None:
    """Run an independent deadline batch without aborting scheduler work."""

    if factory is None:
        return
    try:
        from apps.worker.clue_follow_up_state import run_product_follow_up_batch

        result = run_product_follow_up_batch(factory)
        if result.get("processed") or result.get("failed"):
            _log(f"clue_follow_up_result {json.dumps(result, sort_keys=True)}")
    except Exception as exc:
        # Keep the same safe signal in once and resident modes. SQL driver
        # messages can contain source values or credentials; retain the error
        # class while allowing the independent maintenance budget to proceed.
        _log(f"clue_follow_up_failed type={type(exc).__name__}")


def _clue_daily_loop(factory, stop: Event) -> None:
    """Keep group delivery away from HTTP requests, manual sync and deployment prewarm."""
    import logging
    from apps.api.dy_api.clue_daily_delivery import tick

    while not stop.is_set() and not _STOP:
        try:
            tick(factory, datetime.now(timezone.utc))
        except Exception as error:
            logging.getLogger(__name__).warning("clue_daily_tick_failed type=%s", type(error).__name__)
        stop.wait(5)


def _clue_follow_up_loop(factory, stop: Event) -> None:
    """Run product flow deadlines independently of collection and settlement."""

    while not stop.is_set() and not _STOP:
        _run_clue_follow_up_tick(factory)
        stop.wait(60)


def _month_close_discovery_deferred(factory) -> bool:
    """Probe current sync work without acquiring a claim or holding a transaction open."""
    from apps.worker.publication_priority import priority_sync_pending

    with factory() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SET TRANSACTION READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '2s'"))
            session.execute(text("SET LOCAL lock_timeout = '500ms'"))
        active = session.scalar(select(JobRun.job_id).where(
            JobRun.status == "running",
            or_(JobRun.execution_slot == "heavy_sync", JobRun.job_name == "settlement_rebuild"),
        ).limit(1))
        return active is not None or priority_sync_pending(session)


def _month_close_discovery_loop(factory, stop: Event) -> None:
    """Queue eligible month closes at a separate cadence from daily claims."""
    from apps.ops_agent.resources import ResourceAction
    from apps.worker.monthly_ledger_collection import advance_monthly_coupon_ledgers
    from apps.worker.resource_monitor import current_resource_decision

    while not stop.is_set() and not _STOP:
        delay = MONTH_CLOSE_DISCOVERY_DEFER_SECONDS
        try:
            if (current_resource_decision().action is ResourceAction.ALLOW
                    and not _month_close_discovery_deferred(factory)
                    and not stop.is_set() and not _STOP):
                if advance_monthly_coupon_ledgers(factory):
                    _log("month_close_coupon_ledger_day_finished")
                else:
                    delay = MONTH_CLOSE_DISCOVERY_INTERVAL_SECONDS
                    started_at = time.monotonic()
                    _log("month_close_discovery_started")
                    job_id = ensure_month_close_job(factory, bounded=True)
                    elapsed_seconds = round(time.monotonic() - started_at, 1)
                    _log(f"month_close_discovery_finished job_available={job_id is not None} elapsed_seconds={elapsed_seconds}")
        except Exception as exc:  # noqa: BLE001 - a failed scan stays off the daily scheduler.
            _log(f"month_close_discovery_failed type={type(exc).__name__}")
        stop.wait(delay)


def _run_priority_daily_mode(factory) -> None:
    from apps.worker.resource_monitor import start_resource_monitor

    resource_monitor = start_resource_monitor(factory)
    # Allocation cannot wait behind a long history collection/settlement tick.
    stop = Event()
    thread = Thread(target=_formal_compensation_loop, args=(factory, stop), daemon=True,
                    name="formal-allocation-compensation")
    phone_thread = Thread(target=_clue_phone_recovery_loop, args=(factory, stop), daemon=True,
                          name="clue-phone-recovery")
    month_thread = Thread(target=_month_close_discovery_loop, args=(factory, stop), daemon=True,
                         name="month-close-discovery")
    laike_thread = None
    if not _truthy(os.getenv("WORKER_RUN_ONCE")):
        thread.start()
        phone_thread.start()
        if factory is not None:
            month_thread.start()
            if os.getenv("LAIKE_CLOSE_FROM", "").strip():
                from apps.worker.laike_close.collect import collection_loop
                laike_thread = Thread(target=collection_loop, args=(factory, stop), daemon=True,
                                      name="laike-month-export")
                laike_thread.start()
    try:
        _run_priority_daily_ticks(factory)
    finally:
        stop.set()
        if resource_monitor is not None:
            resource_monitor.stop()
        if thread.is_alive():
            thread.join(timeout=5)
        if phone_thread.is_alive():
            phone_thread.join(timeout=5)
        if month_thread.is_alive():
            month_thread.join(timeout=5)
        if laike_thread is not None and laike_thread.is_alive():
            laike_thread.join(timeout=5)


def _run_priority_daily_ticks(factory) -> None:
    """Run the bounded priority scheduler loop without the legacy drain."""

    run_once_only = _truthy(os.getenv("WORKER_RUN_ONCE"))
    run_on_start = _truthy(os.getenv("WORKER_RUN_ON_START", "true"))
    if run_once_only:
        _run_clue_follow_up_tick(factory)
        _run_priority_tick_with_maintenance(factory)
        return

    if run_on_start and factory is not None:
        try:
            _run_priority_tick_with_maintenance(factory, resident_priority=True)
        except Exception as exc:  # noqa: BLE001 - keep the supervisor alive.
            _log(f"priority_daily_tick_failed error={sanitize_error_message(str(exc))}")

    while not _STOP:
        try:
            _run_priority_tick_with_maintenance(factory, resident_priority=True)
        except Exception as exc:  # noqa: BLE001 - keep polling after one tick.
            _log(f"priority_daily_tick_failed error={sanitize_error_message(str(exc))}")
        _sleep_until_stop(_configured_daily_queue_poll_seconds())


def _run_priority_tick_with_maintenance(factory, *, resident_priority: bool = False) -> None:
    """Use the same single-heavy-work budget for startup, run-once and polling."""

    from apps.ops_agent.resources import ResourceAction
    from apps.worker.priority_scheduler import run_priority_daily_tick
    from apps.worker.resource_monitor import current_resource_decision

    if factory is not None:
        if current_resource_decision().action is ResourceAction.STOP:
            return
        if resident_priority:
            if _process_queued_jobs(factory, resident_priority=True):
                return
            run_priority_daily_tick(
                factory, optional_queue_runner=lambda allow_month_close: _process_settlement_and_finance_queue(
                    factory, discover_month_close=False, allow_automatic_month_close=allow_month_close,
                ),
            )
            return
        if _process_queued_jobs(factory):
            return
    run_priority_daily_tick(factory)


def main() -> None:
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    run_on_start = _truthy(os.getenv("WORKER_RUN_ON_START", "true"))
    run_once_only = _truthy(os.getenv("WORKER_RUN_ONCE"))
    factory = get_session_factory()
    follow_up_stop = Event()
    follow_up_thread = Thread(
        target=_clue_follow_up_loop, args=(factory, follow_up_stop), daemon=True,
        name="clue-follow-up-transitions",
    )
    daily_thread = Thread(target=_clue_daily_loop, args=(factory, follow_up_stop), daemon=True,
                          name="clue-daily-delivery")
    if not run_once_only and factory is not None:
        follow_up_thread.start()
        if len(os.getenv("DY_CLUE_DAILY_SECRET", "").strip()) >= 32:
            daily_thread.start()
            from apps.api.dy_api.cloud_push.runner import start_threads
            start_threads(factory, follow_up_stop)
    try:
        if resolve_scheduler_mode() == "priority_daily":
            _run_priority_daily_mode(factory)
            return
        from apps.worker.resource_monitor import start_resource_monitor

        monitor = start_resource_monitor(factory)
        try:
            _run_legacy_scheduler(factory, run_once_only=run_once_only, run_on_start=run_on_start)
        finally:
            if monitor is not None:
                monitor.stop()
    finally:
        follow_up_stop.set()
        if follow_up_thread.is_alive():
            follow_up_thread.join(timeout=5)
        if daily_thread.is_alive():
            daily_thread.join(timeout=10)


def _run_legacy_scheduler(factory, *, run_once_only: bool, run_on_start: bool) -> None:
    if run_once_only:
        _run_clue_follow_up_tick(factory)
        run_once()
        return
    auto_enabled = _auto_sync_enabled(factory)
    if run_on_start and auto_enabled:
        run_once()
        next_plan_at = time.monotonic() + _configured_interval_seconds(factory)
    elif auto_enabled:
        next_plan_at = time.monotonic() + _configured_interval_seconds(factory)
    else:
        next_plan_at = None

    while not _STOP:
        work_consumed = False
        if factory is not None:
            work_consumed = bool(_process_queued_jobs(factory))
        if _STOP:
            break

        auto_enabled = _auto_sync_enabled(factory)
        now = time.monotonic()
        if auto_enabled:
            if next_plan_at is None or now >= next_plan_at:
                mode = resolve_worker_mode()
                planning_completed = False
                if work_consumed:
                    # A backlog must not prevent planning newly due dates.
                    # Direct modes have nothing cheap to plan and wait a tick.
                    _plan_legacy_sources(factory, mode)
                    planning_completed = mode in {"collect_and_settle", "backfill"}
                else:
                    run_once()
                    work_consumed = True
                    planning_completed = True
                if planning_completed:
                    next_plan_at = time.monotonic() + _configured_interval_seconds(factory)
            sleep_seconds = _configured_daily_queue_poll_seconds()
            if next_plan_at is not None and next_plan_at > time.monotonic():
                sleep_seconds = min(
                    sleep_seconds,
                    max(0.1, next_plan_at - time.monotonic()),
                )
        else:
            next_plan_at = None
            sleep_seconds = _configured_daily_queue_poll_seconds()
        if not work_consumed:
            drain_ready_daily_children(factory, max_children=1)
        if _STOP:
            break
        _sleep_until_stop(sleep_seconds)


def _process_queued_jobs(factory, *, resident_priority: bool = False) -> bool:
    """Return whether work ran or maintenance must defer further heavy work."""

    from apps.worker.settlement_maintenance import process_automatic_settlement_maintenance
    from apps.worker.resource_monitor import current_resource_decision
    from apps.ops_agent.resources import ResourceAction
    from apps.worker.priority_scheduler import run_maintenance_safe_account_tick

    decision = current_resource_decision()
    if decision.action is ResourceAction.STOP:
        return True
    maintenance_options = {}
    if resolve_scheduler_mode() == "priority_daily":
        maintenance_options["on_manifest_limit"] = run_maintenance_safe_account_tick
    if process_automatic_settlement_maintenance(factory, **maintenance_options):
        return True
    if resident_priority or decision.action is not ResourceAction.ALLOW:
        # In the resident priority loop, current collection gets the next claim.
        return False
    return _process_settlement_and_finance_queue(factory, discover_month_close=True)


def _process_settlement_and_finance_queue(
    factory, *, discover_month_close: bool, allow_automatic_month_close: bool = True,
) -> bool:
    from apps.worker.billing_auto_confirmation import process_due_auto_confirmations
    from apps.ops_agent.resources import ResourceAction
    from apps.worker.resource_monitor import current_resource_decision

    if current_resource_decision().action is not ResourceAction.ALLOW:
        return False
    if process_due_auto_confirmations(factory):
        return True
    if discover_month_close:
        from apps.worker.monthly_ledger_collection import advance_monthly_coupon_ledgers

        if allow_automatic_month_close and advance_monthly_coupon_ledgers(factory):
            return True
        ensure_month_close_job(factory)
    rebuild_options = {} if allow_automatic_month_close else {"allow_automatic_month_close": False}
    rebuild = process_queued_settlement_rebuilds(factory, **rebuild_options)
    if rebuild is not None and rebuild.processed_job_id is not None:
        return True
    detection = process_queued_finance_dispute_detections(factory, max_jobs=1)
    return bool(detection is not None and detection.processed_job_ids)


def _configured_interval_seconds(factory) -> int:
    if factory is None:
        return int(os.getenv("WORKER_INTERVAL_SECONDS", str(DEFAULT_INTERVAL_SECONDS)))
    with session_scope(factory) as session:
        return load_sync_config(session).interval_seconds


def _auto_sync_enabled(factory) -> bool:
    if factory is None:
        return _truthy(os.getenv("WORKER_AUTO_SYNC_ENABLED", "true"))
    with session_scope(factory) as session:
        return load_sync_config(session).auto_sync_enabled


def _configured_chunk_max_attempts() -> int:
    try:
        attempts = int(os.getenv("WORKER_CHUNK_MAX_ATTEMPTS", str(DEFAULT_INCREMENTAL_CHUNK_MAX_ATTEMPTS)))
    except ValueError:
        attempts = DEFAULT_INCREMENTAL_CHUNK_MAX_ATTEMPTS
    return max(1, min(3, attempts))


def _configured_materialization_stage_timeout() -> int:
    try:
        seconds = int(
            os.getenv(
                "WORKER_MATERIALIZATION_STAGE_TIMEOUT_SECONDS",
                str(DEFAULT_MATERIALIZATION_STAGE_TIMEOUT_SECONDS),
            )
        )
    except ValueError:
        seconds = DEFAULT_MATERIALIZATION_STAGE_TIMEOUT_SECONDS
    return max(60, min(21600, seconds))


def _bounded_product_sync_interval() -> int:
    try:
        seconds = int(
            os.getenv(
                "DOUYIN_PRODUCT_SYNC_INTERVAL_SECONDS",
                str(DEFAULT_PRODUCT_SYNC_INTERVAL_SECONDS),
            )
        )
    except ValueError as exc:
        raise ValueError("DOUYIN_PRODUCT_SYNC_INTERVAL_SECONDS must be an integer") from exc
    return max(1800, min(604800, seconds))


def _sleep_until_stop(seconds: int) -> None:
    sleep_until = time.monotonic() + seconds
    while not _STOP and time.monotonic() < sleep_until:
        time.sleep(min(5, max(0, sleep_until - time.monotonic())))


def _record_failed_collect_chunk(
    factory,
    *,
    job_id: str,
    window: CollectionWindow,
    error: Exception,
) -> None:
    with session_scope(factory) as session:
        start_job_run(
            session,
            job_id,
            "collect_and_settle",
            metadata_json={"source_window": window.as_metadata(), "phases": {}},
        )
        finish_job_run(
            session,
            job_id,
            status="failed",
            failed_count=1,
            error_message=sanitize_error_message(str(error)),
        )


def _record_successful_materialization(
    factory,
    *,
    job_id: str,
    window: CollectionWindow,
    completed_stages: tuple[str, ...],
) -> None:
    phases = {
        stage: {"name": stage, "status": "success"}
        for stage in completed_stages
    }
    with session_scope(factory) as session:
        start_job_run(
            session,
            job_id,
            "collect_and_settle",
            metadata_json={"source_window": window.as_metadata(), "phases": phases},
        )
        finish_job_run(
            session,
            job_id,
            status="success",
            success_count=len(completed_stages),
        )


def _successful_collect_window_keys(
    session: Session,
    *,
    since: datetime,
) -> set[tuple[str, str, str]]:
    rows = session.scalars(
        select(JobRun).where(
            JobRun.job_name == "collect_and_settle",
            JobRun.status == "success",
            JobRun.started_at >= since,
        )
    ).all()
    keys: set[tuple[str, str, str]] = set()
    for row in rows:
        key = _metadata_window_key(row.metadata_json)
        if key is not None:
            keys.add(key)
    return keys


def _incremental_chunks_latest_first(
    source_window: CollectionWindow,
    *,
    chunk_days: int,
) -> list[CollectionWindow]:
    """Process the newest window first so long historical retries do not hide fresh data."""

    return list(reversed(list(iter_backfill_windows(source_window, chunk_days=chunk_days))))


def _metadata_window_key(metadata: dict | None) -> tuple[str, str, str] | None:
    source_window = (metadata or {}).get("source_window")
    if not isinstance(source_window, dict):
        return None
    start = source_window.get("start")
    end = source_window.get("end")
    timezone_name = source_window.get("timezone")
    if not isinstance(start, str) or not isinstance(end, str) or not isinstance(timezone_name, str):
        return None
    return (start, end, timezone_name)


def _window_key(window: CollectionWindow) -> tuple[str, str, str]:
    return (window.start.isoformat(), window.end.isoformat(), window.timezone_name)


def _window_day_start(window: CollectionWindow) -> datetime:
    return window.end.replace(hour=0, minute=0, second=0, microsecond=0)


def _subprocess_detail(value: str | None) -> str:
    lines = [line.strip() for line in (value or "").splitlines() if line.strip()]
    return sanitize_error_message(lines[-1] if lines else "no output")


def _log(message: str) -> None:
    print(f"[worker-scheduler] {message}", flush=True)


if __name__ == "__main__":
    main()
