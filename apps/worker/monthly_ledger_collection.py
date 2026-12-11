"""Advance the monthly coupon ledger collection one committed day at a time."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
import json
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dy_api.models import JobRun, SettlementMonthClose
from apps.worker.collectors.coupon_ledgers import collect_coupon_ledgers
from apps.worker.receipt_amounts import settlement_ledger_basis_required
from src.dy_data.settlement_schedule import monthly_settlement_enabled


_JOB_NAME = "coupon_ledger_collection"
_RETRY_DELAY = timedelta(minutes=15)
_LOG = logging.getLogger(__name__)


def _job_id(month: str, collection_revisions: list[str]) -> str:
    digest = sha256(json.dumps(collection_revisions, separators=(",", ":")).encode()).hexdigest()
    return f"{_JOB_NAME}-{month}-{digest[:32]}"


def monthly_coupon_ledgers_collected(session: Session, month: str, collection_revisions: list[str]) -> bool:
    job = session.get(JobRun, _job_id(month, collection_revisions))
    return job is not None and job.status == "success"


def advance_monthly_coupon_ledgers(factory: sessionmaker, *, now: datetime | None = None) -> bool:
    if not monthly_settlement_enabled() or not settlement_ledger_basis_required():
        return False
    from apps.worker.month_close import (
        FIRST_MONTH, SHANGHAI, month_business_dates, month_bounds, previous_business_month,
        published_days_revisions,
    )
    from apps.worker.pipeline import build_douyin_client_from_env

    now = now or datetime.now(timezone.utc)
    month = previous_business_month(now)
    with factory.begin() as session:
        if session.get_bind().dialect.name == "postgresql" and not session.scalar(
            select(func.pg_try_advisory_xact_lock(7462180078))
        ):
            return False
        while month >= FIRST_MONTH:
            close = session.get(SettlementMonthClose, month)
            if close is None or not close.is_complete:
                revisions = published_days_revisions(session, month)
                if revisions is not None and not monthly_coupon_ledgers_collected(session, month, revisions):
                    break
            month = previous_business_month(month_bounds(month)[0])
        else:
            return False

        job_id = _job_id(month, revisions)
        job = session.get(JobRun, job_id)
        if job is None:
            job = JobRun(job_id=job_id, job_name=_JOB_NAME, status="partial", metadata_json={"month": month})
            session.add(job)
        elif job.status == "failed" and job.finished_at is not None:
            last_attempt = job.finished_at
            if last_attempt.tzinfo is None:
                last_attempt = last_attempt.replace(tzinfo=timezone.utc)
            if now - last_attempt < _RETRY_DELAY:
                return False
        state = dict(job.metadata_json or {})
        dates = month_business_dates(month)
        offset = state.get("completed_days", 0)
        day = dates[offset]
        start = datetime.combine(day, time.min, tzinfo=SHANGHAI)
        end = start + timedelta(days=1)
        if now - end < timedelta(hours=1):
            return False
        try:
            with session.begin_nested():
                stats = collect_coupon_ledgers(
                    session, build_douyin_client_from_env(), start=start, end=end, now=now, apply=True,
                )
        except Exception as exc:
            job.status = "failed"
            job.finished_at = now
            job.metadata_json = {**state, "last_error_type": type(exc).__name__}
            _LOG.warning("Monthly coupon ledger collection deferred for %s (%s)", day, type(exc).__name__)
            return False

        totals = Counter(state.get("totals", {}))
        totals.update(stats)
        job.metadata_json = {"month": month, "completed_days": offset + 1, "totals": dict(totals)}
        job.status = "success" if offset + 1 == len(dates) else "partial"
        job.finished_at = now if job.status == "success" else None
        return True
