from __future__ import annotations

import signal

from apps.worker import scheduler


def test_scheduler_consumes_settlement_queue_when_auto_sync_is_paused(
    monkeypatch,
) -> None:
    factory = object()
    calls: list[str] = []
    from apps.worker import settlement_maintenance
    monkeypatch.setattr(settlement_maintenance, "process_automatic_settlement_maintenance", lambda _factory: False)

    monkeypatch.setattr(scheduler, "get_session_factory", lambda: factory)
    monkeypatch.setattr(scheduler, "_auto_sync_enabled", lambda _factory: False)
    monkeypatch.setattr(
        scheduler,
        "ensure_month_close_job",
        lambda _factory: calls.append("month_close"),
    )
    monkeypatch.setattr(
        scheduler,
        "process_queued_settlement_rebuilds",
        lambda _factory: calls.append("settlement"),
    )
    monkeypatch.setattr(
        scheduler,
        "process_queued_finance_dispute_detections",
        lambda _factory, *, max_jobs: calls.append("finance"),
    )
    monkeypatch.setattr(scheduler, "drain_ready_daily_children", lambda _factory, *, max_children: ())

    def stop_after_sleep(_seconds: float) -> None:
        scheduler._STOP = True

    monkeypatch.setattr(scheduler, "_sleep_until_stop", stop_after_sleep)
    monkeypatch.setattr(scheduler, "_STOP", False)
    monkeypatch.delenv("WORKER_RUN_ONCE", raising=False)

    # main() installs the production drain handler. Restore the test process so
    # subsequent browser-export cleanup tests see their original signal policy.
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        scheduler.main()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    assert calls == ["month_close", "settlement", "finance"]
