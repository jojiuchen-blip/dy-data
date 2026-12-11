"""A scheduler tick has one heavy-work budget, including all startup paths."""
from datetime import date, datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from apps.api.dy_api.models import JobRun
from apps.ops_agent.resources import ResourceAction, ResourceDecision
from apps.worker import priority_scheduler, resource_monitor, scheduler
from apps.worker.queued_jobs import QueuedFinanceDisputeDetectionResult, QueuedSettlementRebuildResult
from apps.worker.subprocess_supervisor import ChildRunResult, ChildRunStatus


@pytest.fixture
def queue_calls(monkeypatch):
    from apps.worker import settlement_maintenance

    calls = []
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: ResourceDecision(ResourceAction.ALLOW, ()))
    monkeypatch.setattr(settlement_maintenance, "process_automatic_settlement_maintenance", lambda _factory: calls.append("maintenance") or False)
    monkeypatch.setattr(scheduler, "ensure_month_close_job", lambda _factory: calls.append("month"))
    monkeypatch.setattr(scheduler, "process_queued_settlement_rebuilds", lambda _factory: calls.append("rebuild") or QueuedSettlementRebuildResult())
    monkeypatch.setattr(scheduler, "process_queued_finance_dispute_detections", lambda _factory, *, max_jobs: calls.append(("detection", max_jobs)) or QueuedFinanceDisputeDetectionResult())
    return calls


def test_pending_maintenance_defers_other_work(monkeypatch, queue_calls):
    from apps.worker import settlement_maintenance

    monkeypatch.setattr(settlement_maintenance, "process_automatic_settlement_maintenance", lambda _factory: True)
    assert scheduler._process_queued_jobs(object()) is True
    assert queue_calls == []


def test_executed_rebuild_yields_before_detection(monkeypatch, queue_calls):
    monkeypatch.setattr(scheduler, "process_queued_settlement_rebuilds", lambda _factory: QueuedSettlementRebuildResult(processed_job_id="rebuilt"))
    assert scheduler._process_queued_jobs(object()) is True
    assert queue_calls == ["maintenance", "month"]


def test_detection_batch_is_one(queue_calls):
    assert scheduler._process_queued_jobs(object()) is False
    assert queue_calls == ["maintenance", "month", "rebuild", ("detection", 1)]


@pytest.mark.parametrize("action,consumed,expected", [(ResourceAction.STOP, True, []), (ResourceAction.DRAIN, False, ["maintenance"])])
def test_resource_pressure_never_runs_monthly_or_finance_work(monkeypatch, queue_calls, action, consumed, expected):
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: ResourceDecision(action, ()))
    assert scheduler._process_queued_jobs(object()) is consumed
    assert queue_calls == expected


@pytest.mark.parametrize("entry", ["once", "start", "poll"])
@pytest.mark.parametrize("consumed", [True, False])
def test_priority_startup_and_poll_share_budget(monkeypatch, entry, consumed):
    calls = []
    monkeypatch.setenv("WORKER_RUN_ONCE", str(entry == "once"))
    monkeypatch.setenv("WORKER_RUN_ON_START", str(entry == "start"))
    monkeypatch.setattr(scheduler, "_STOP", False)
    # This fixture owns the heavy-work budget. The independent clue deadline
    # consumer has its own failure/retry coverage and does not use this DB sentinel.
    monkeypatch.setattr(scheduler, "_run_clue_follow_up_tick", lambda _factory: None)
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: ResourceDecision(ResourceAction.ALLOW, ()))

    def queue(_factory, *, resident_priority=False):
        assert resident_priority is (entry != "once")
        calls.append("maintenance")
        scheduler._STOP = True
        return consumed

    monkeypatch.setattr(scheduler, "_process_queued_jobs", queue)
    monkeypatch.setattr(priority_scheduler, "run_priority_daily_tick", lambda _factory, **_kwargs: calls.append("priority"))
    monkeypatch.setattr(scheduler, "_sleep_until_stop", lambda _seconds: None)
    scheduler._run_priority_daily_ticks(object())
    assert calls == (["maintenance"] if consumed else ["maintenance", "priority"])


def test_resident_idle_queue_does_not_run_month_close_discovery(monkeypatch, queue_calls):
    def priority_tick(_factory, *, optional_queue_runner):
        queue_calls.append("priority")
        assert optional_queue_runner(True) is False

    monkeypatch.setattr(priority_scheduler, "run_priority_daily_tick", priority_tick)
    scheduler._run_priority_tick_with_maintenance(object(), resident_priority=True)
    assert queue_calls == ["maintenance", "priority", "rebuild", ("detection", 1)]


@pytest.mark.parametrize("action,priority_due", [(ResourceAction.DRAIN, False), (ResourceAction.ALLOW, True)])
def test_month_close_discovery_waits_for_resources_and_required_sync(monkeypatch, action, priority_due):
    waits = []

    class StopAfterOneCheck:
        def is_set(self):
            return bool(waits)

        def wait(self, delay):
            waits.append(delay)

    monkeypatch.setattr(scheduler, "_STOP", False)
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: ResourceDecision(action, ()))
    monkeypatch.setattr(scheduler, "_month_close_discovery_deferred", lambda _factory: priority_due)
    monkeypatch.setattr(scheduler, "ensure_month_close_job", lambda *_args, **_kwargs: pytest.fail("preflight ran"))
    scheduler._month_close_discovery_loop(object(), StopAfterOneCheck())
    assert waits == [scheduler.MONTH_CLOSE_DISCOVERY_DEFER_SECONDS]


def test_resident_daily_loop_runs_while_month_close_preflight_is_still_active(monkeypatch):
    started, release = Event(), Event()
    factory = object()
    invoked = []

    def preflight(passed_factory, *, bounded=False):
        assert passed_factory is factory and bounded
        invoked.append("preflight")
        started.set()
        assert release.wait(5)

    def daily_loop(passed_factory):
        assert started.wait(5)
        assert not release.is_set()
        scheduler._run_priority_tick_with_maintenance(passed_factory, resident_priority=True)
        release.set()

    monkeypatch.delenv("WORKER_RUN_ONCE", raising=False)
    monkeypatch.setattr(scheduler, "_STOP", False)
    monkeypatch.setattr(scheduler, "ensure_month_close_job", preflight)
    monkeypatch.setattr(scheduler, "_month_close_discovery_deferred", lambda _factory: False)
    monkeypatch.setattr(scheduler, "_formal_compensation_loop", lambda _factory, stop: stop.wait())
    monkeypatch.setattr(scheduler, "_clue_phone_recovery_loop", lambda _factory, stop: stop.wait())
    monkeypatch.setattr(scheduler, "_process_queued_jobs", lambda _factory, *, resident_priority: False)
    monkeypatch.setattr(scheduler, "_run_priority_daily_ticks", daily_loop)
    monkeypatch.setattr(resource_monitor, "start_resource_monitor", lambda _factory: None)
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: ResourceDecision(ResourceAction.ALLOW, ()))
    monkeypatch.setattr(priority_scheduler, "run_priority_daily_tick", lambda _factory, **_kwargs: invoked.append("daily"))

    scheduler._run_priority_daily_mode(factory)
    assert invoked == ["preflight", "daily"]


def test_resident_month_close_collects_coupon_ledgers_before_discovery(monkeypatch):
    from apps.worker import monthly_ledger_collection

    calls = []
    factory = object()

    class StopAfterOneCheck:
        def is_set(self):
            return bool(calls and calls[-1] == scheduler.MONTH_CLOSE_DISCOVERY_DEFER_SECONDS)

        def wait(self, delay):
            calls.append(delay)
            assert delay == scheduler.MONTH_CLOSE_DISCOVERY_DEFER_SECONDS

    monkeypatch.setattr(scheduler, "_STOP", False)
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: ResourceDecision(ResourceAction.ALLOW, ()))
    monkeypatch.setattr(scheduler, "_month_close_discovery_deferred", lambda _factory: False)
    monkeypatch.setattr(monthly_ledger_collection, "advance_monthly_coupon_ledgers", lambda db: calls.append(db) or True)
    monkeypatch.setattr(scheduler, "ensure_month_close_job", lambda *_args, **_kwargs: pytest.fail("date collection consumed the work slot"))

    scheduler._month_close_discovery_loop(factory, StopAfterOneCheck())

    assert calls == [factory, scheduler.MONTH_CLOSE_DISCOVERY_DEFER_SECONDS]


def test_coupon_ledger_collection_resumes_at_the_failed_business_day(db_session, monkeypatch):
    from apps.worker import month_close, monthly_ledger_collection, pipeline

    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    monkeypatch.setenv("SETTLEMENT_LEDGER_BASIS_REQUIRED", "true")
    factory = sessionmaker(db_session.get_bind())
    month = "2026-11"
    first, second = date(2026, 11, 1), date(2026, 11, 2)
    revisions = ["day-one", "day-two"]
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    calls = []

    def collect(_session, _client, *, start, end, now, apply):
        assert apply and end - start == timedelta(days=1)
        calls.append(start.date())
        if calls == [first, second]:
            raise ValueError("temporary failure")
        return {"resolved": 1}

    monkeypatch.setattr(month_close, "published_days_revisions", lambda _db, value: revisions if value == month else None)
    monkeypatch.setattr(month_close, "month_business_dates", lambda _month: (first, second))
    monkeypatch.setattr(pipeline, "build_douyin_client_from_env", object)
    monkeypatch.setattr(monthly_ledger_collection, "collect_coupon_ledgers", collect)

    assert monthly_ledger_collection.advance_monthly_coupon_ledgers(factory, now=now) is True
    assert monthly_ledger_collection.advance_monthly_coupon_ledgers(factory, now=now) is False
    with factory() as session:
        assert not monthly_ledger_collection.monthly_coupon_ledgers_collected(session, month, revisions)
    assert monthly_ledger_collection.advance_monthly_coupon_ledgers(factory, now=now + timedelta(minutes=1)) is False
    assert monthly_ledger_collection.advance_monthly_coupon_ledgers(factory, now=now + timedelta(minutes=16)) is True
    with factory() as session:
        assert monthly_ledger_collection.monthly_coupon_ledgers_collected(session, month, revisions)
        assert not monthly_ledger_collection.monthly_coupon_ledgers_collected(session, month, [*revisions, "revised"])
    assert calls == [first, second, second]


def test_legacy_run_once_stops_after_durable_work(monkeypatch):
    monkeypatch.setattr(scheduler, "get_session_factory", lambda: object())
    monkeypatch.setattr(scheduler, "_process_queued_jobs", lambda _factory: True)
    monkeypatch.setattr(scheduler, "run_backfill", lambda **_kwargs: pytest.fail("second heavy job"))
    monkeypatch.setenv("WORKER_MODE", "backfill")
    scheduler.run_once()


def test_legacy_poll_never_drains_after_maintenance(monkeypatch):
    monkeypatch.setattr(scheduler, "_STOP", False)
    monkeypatch.setattr(scheduler, "_auto_sync_enabled", lambda _factory: False)
    monkeypatch.setattr(scheduler, "_process_queued_jobs", lambda _factory: True)
    monkeypatch.setattr(scheduler, "drain_ready_daily_children", lambda *args, **kwargs: pytest.fail("second heavy job"))
    monkeypatch.setattr(scheduler, "_sleep_until_stop", lambda _seconds: setattr(scheduler, "_STOP", True))
    scheduler._run_legacy_scheduler(object(), run_once_only=False, run_on_start=False)


def test_daily_drain_is_limited_to_one_child(monkeypatch):
    limits = []
    child = ChildRunResult("one", ChildRunStatus.SUCCESS, 1)
    monkeypatch.setattr(scheduler, "drain_ready_daily_children", lambda _factory, *, max_children: limits.append(max_children) or (child,))
    assert scheduler.execute_ready_daily_child(object(), SimpleNamespace()) is child
    assert limits == [1]


@pytest.mark.parametrize("mode", ["settlement_only", "browser_export_only", "collect_and_settle"])
def test_legacy_drain_never_executes_direct_heavy_work(monkeypatch, mode):
    monkeypatch.setenv("WORKER_MODE", mode)
    monkeypatch.setattr(scheduler, "get_session_factory", lambda: object())
    monkeypatch.setattr(scheduler, "_process_queued_jobs", lambda _factory: False)
    monkeypatch.setattr(resource_monitor, "current_resource_decision", lambda: ResourceDecision(ResourceAction.DRAIN, ()))
    plans = []
    monkeypatch.setattr(scheduler, "_plan_legacy_sources", lambda _factory, mode: plans.append(mode))
    for name in ("run_settlement_job", "run_browser_export_once", "execute_ready_daily_child", "run_scheduled_product_sync"):
        monkeypatch.setattr(scheduler, name, lambda *args, **kwargs: pytest.fail("direct heavy work during DRAIN"))
    scheduler.run_once()
    assert plans == [mode]


@pytest.mark.parametrize("consumed,mode,expected", [
    (True, "collect_and_settle", ["plan", "plan"]),
    (False, "settlement_only", ["run", "child", "run"]),
])
def test_legacy_due_planning_and_interval_survive_backlog(monkeypatch, consumed, mode, expected):
    calls = []
    clock = [0.0]
    sleeps = []
    monkeypatch.setattr(scheduler, "_STOP", False)
    monkeypatch.setattr(scheduler.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(scheduler, "_auto_sync_enabled", lambda _factory: True)
    monkeypatch.setattr(scheduler, "_configured_interval_seconds", lambda _factory: 20)
    monkeypatch.setattr(scheduler, "_configured_daily_queue_poll_seconds", lambda: 10)
    monkeypatch.setattr(scheduler, "resolve_worker_mode", lambda: mode)
    monkeypatch.setattr(scheduler, "_process_queued_jobs", lambda _factory: consumed)
    monkeypatch.setattr(scheduler, "_plan_legacy_sources", lambda *args: calls.append("plan"))
    monkeypatch.setattr(scheduler, "run_once", lambda: calls.append("run"))
    monkeypatch.setattr(scheduler, "drain_ready_daily_children", lambda *args, **kwargs: calls.append("child"))

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds
        if len(sleeps) == 5:
            scheduler._STOP = True

    monkeypatch.setattr(scheduler, "_sleep_until_stop", sleep)
    scheduler._run_legacy_scheduler(object(), run_once_only=False, run_on_start=False)
    # Ticks at 0, 10, 20, 30, 40; planning remains due at 20 and 40.
    assert sleeps == [10] * 5
    assert calls == (expected if consumed else ["child", "child", *expected])


def test_legacy_slotless_rebuild_blocks_priority_product_refresh(db_session):
    now = datetime.now(timezone.utc)
    db_session.add(JobRun(job_id="legacy-rebuild", job_name="settlement_rebuild", status="running", started_at=now, execution_slot=None, lease_expires_at=now - timedelta(hours=1)))
    db_session.commit()
    assert priority_scheduler._live_heavy_job(db_session, now).job_id == "legacy-rebuild"
