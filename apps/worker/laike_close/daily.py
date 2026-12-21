"""Run a complete Shanghai month-to-yesterday estimate in a bounded worker process."""
from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, select

from apps.api.dy_api.dashboard_publications.lifecycle import cleanup_publications, publish_module
from apps.api.dy_api.dashboard_publications.schema import daily_commission as lines, heads, runs
from apps.api.dy_api.dashboard_publications.sources import assert_sources_ready, source_fingerprint, writer_lock_keys
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import SettlementMonthClose
from apps.worker.account_qualification import digest
from apps.worker.collectors.coupon_ledgers import collect_coupon_ledgers
from apps.worker.month_close import _day_state, _priority_rows_for_day
from apps.worker.receipt_amounts import settlement_ledger_basis_required
from src.dy_data.settlement_schedule import monthly_settlement_enabled
from .batch import FIRST, MONTH, bounds, enabled
from .daily_source import capture
from .estimate import calculate
from .source import SH

LOG = logging.getLogger(__name__)


def target(now):
    local = now.astimezone(SH)
    through = local.date() - timedelta(days=1)
    first = os.getenv("LAIKE_DAILY_FROM", "").strip()
    month = through.strftime("%Y-%m")
    if first and (not MONTH.fullmatch(first) or first < FIRST):
        raise ValueError("invalid daily start")
    if first and first <= month and enabled(month) and local.hour >= 8:
        return through
    return None


def current(session, month):
    return session.scalar(select(runs.c.stats_json).join(heads, heads.c.publication_id == runs.c.id).where(
        heads.c.module == "daily-commission-" + month, runs.c.status == "success")) or {}


def pending(session, through):
    month = through.strftime("%Y-%m")
    close = session.get(SettlementMonthClose, month)
    return not (close and close.is_complete) and current(session, month).get("through", "") < through.isoformat()


def revisions(session, through):
    result = []
    for number in range(1, through.day + 1):
        day = through.replace(day=number)
        state = _day_state(day, _priority_rows_for_day(session, day))
        finalized = [row.job_id for row in state.rows if row.job_kind == "finalize"]
        if state.state != "success" or len(finalized) != 1:
            raise RuntimeError("daily source not finalized")
        result.append(finalized[0])
    return result


def collect_ledgers(factory, through):
    from apps.worker.pipeline import build_douyin_client_from_env

    client = build_douyin_client_from_env()
    start = bounds(through.strftime("%Y-%m"))[0]
    for offset in range(through.day):
        day = start + timedelta(days=offset)
        with factory.begin() as session:
            if session.get_bind().dialect.name == "postgresql" and not session.scalar(
                select(func.pg_try_advisory_xact_lock(7462180078))
            ):
                raise RuntimeError("monthly ledger collector busy")
            collect_coupon_ledgers(session, client, start=day, end=day + timedelta(days=1), apply=True)


def publish(session, publication_id, entries, stats):
    expected = defaultdict(lambda: [0, 0, 0])
    for entry in entries:
        amounts = expected[entry["store_id"], entry["direction"], entry["day"]]
        amounts[0] += entry["base_cent"]
        amounts[1] += entry["fee_cent"]
        amounts[2] += 1
    for offset in range(0, len(entries), 400):
        session.execute(lines.insert(), [dict(row, publication_id=publication_id)
                                         for row in entries[offset:offset + 400]])
    c = lines.c
    group = (c.store_id, c.direction, c.day)
    saved = session.execute(select(*group, func.sum(c.base_cent), func.sum(c.fee_cent), func.count())
                            .where(c.publication_id == publication_id).group_by(*group))
    actual = {tuple(row[:3]): list(row[3:]) for row in saved}
    if actual != expected:
        raise ValueError("store/day totals do not reconcile")
    return {**stats, "rows": len(entries), "stores": len({k[0] for k in expected})}


def run(factory, through):
    if not monthly_settlement_enabled() or not settlement_ledger_basis_required():
        raise RuntimeError("monthly and coupon ledger mode required")
    month = through.strftime("%Y-%m")
    module = "daily-commission-" + month
    with factory() as session:
        if not pending(session, through):
            return
        source_days = revisions(session, through)
    rows, sales, receipt = capture(factory, through)
    collect_ledgers(factory, through)

    def check(session):
        assert_sources_ready(session)
        if not pending(session, through) or revisions(session, through) != source_days:
            raise RuntimeError("daily coverage changed during capture")

    def build(session, publication_id, now):
        entries, stats = calculate(session, through, rows, sales, receipt, now)
        return publish(session, publication_id, entries, stats)

    now = datetime.now(SH)
    tomorrow = (now + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    published = publish_module(
        factory, module, build, now=now, readiness_check=check, shared_lock_keys=writer_lock_keys(),
        fingerprint=lambda s: digest([source_days, receipt["hashes"], source_fingerprint(s, "daily-commission")]),
        refresh_at=tomorrow,
    )
    if not published:
        raise RuntimeError("daily publication busy")
    with factory.begin() as session:
        cleanup_publications(session, module=module, limit=2)


if __name__ == "__main__":
    try:
        day = target(datetime.now(SH))
        if day:
            run(get_session_factory(), day)
    except Exception as exc:
        LOG.warning("laike_estimate_retry type=%s", type(exc).__name__)
        raise SystemExit(1) from None
