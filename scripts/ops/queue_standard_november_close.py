"""Queue only the normal, source-versioned November close if its evidence is ready."""
from datetime import datetime, timezone
import json
import signal
from time import monotonic

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import SettlementMonthClose
from apps.worker.month_close import (
    MONTH_CLOSE_DISCOVERY_SECONDS, MONTH_CLOSE_PREPARE_SECONDS, MONTH_CLOSE_ENABLED,
    _bounded_dispatch_session, _certified_month_inputs, _queue_certified_month, _try_discovery_lock,
    previous_business_month,
)
from src.dy_data.settlement_schedule import monthly_settlement_enabled


def queue_november(factory):
    month = "2026-11"
    now = datetime.now(timezone.utc)
    if not MONTH_CLOSE_ENABLED or not monthly_settlement_enabled() or previous_business_month(now) != month:
        raise ValueError("This operation requires the ordinary previous-month November close")
    deadline = monotonic() + MONTH_CLOSE_DISCOVERY_SECONDS
    prepare = min(deadline, monotonic() + MONTH_CLOSE_PREPARE_SECONDS)
    with _bounded_dispatch_session(factory, deadline=prepare, snapshot=False) as session:
        inputs = _certified_month_inputs(session, month, now=now, phase="prepare")
        if isinstance(inputs, SettlementMonthClose):
            return {"job_id": inputs.source_job_id, "created": False, "state": "already_complete"}
        if inputs is None:
            return {"created": False, "state": "not_ready"}
    with _bounded_dispatch_session(factory, deadline=deadline, snapshot=True) as session:
        if not _try_discovery_lock(session):
            return {"created": False, "state": "scheduler_is_discovering"}
        result = _queue_certified_month(session, month, now=now, phase="snapshot")
        if result is None:
            return {"created": False, "state": "not_queued"}
        job_id, created = result
        return {"job_id": job_id, "created": created, "state": "queued" if created else "already_queued"}


if __name__ == "__main__":
    signal.alarm(MONTH_CLOSE_DISCOVERY_SECONDS + 10)
    print(json.dumps(queue_november(get_session_factory()), sort_keys=True))
