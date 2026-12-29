"""Independent worker lanes. Reserve each part before external I/O, never replay ambiguous posts."""

import hashlib
import hmac
import logging
import os
import threading
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select, text

from .. import clue_daily
from .. import clue_daily_delivery as delivery
from .config import DAY, JOBS, REGIONS, Receipt, Robot, put, setting
from .source import TZ, Api, DataError

LOG = logging.getLogger(__name__)


def due(session, job, now):
    target, at = JOBS[job]
    robot = session.get(Robot, target)
    if not robot or not robot.enabled:
        return None
    first = setting(session, "start." + job)
    if not first:
        return None
    last = now.date() if now.strftime("%H:%M") >= at else now.date() - DAY
    scheduled = max(date.fromisoformat(first), date.fromisoformat(setting(session, "next." + job, first)))
    if target != "sms":
        # No stale leadership, sales or district reports, even after downtime.
        scheduled = max(scheduled, now.date())
        if job == "sales" and now.hour >= 15:
            return None
    if scheduled > last:
        return None
    prior = setting(session, "result." + job, {})
    if prior.get("day") == str(scheduled) and prior.get("version") == robot.version:
        if prior.get("status") in ("unknown", "failed", "partial"):
            return None
        if prior.get("retry_at", "") > now.isoformat():
            return None
    claimed = session.scalar(
        select(Receipt)
        .where(Receipt.target == job, Receipt.report_date == scheduled)
        .order_by(Receipt.part.desc())
        .limit(1)
    )
    if claimed:
        # A state without the atomic final advance indicates interruption after an attempt.
        put(
            session,
            "result." + job,
            dict(
                day=str(scheduled),
                status=claimed.status if claimed.status != "accepted" else "partial",
                parts=claimed.part,
                version=robot.version,
            ),
        )
        session.commit()
        return None
    return scheduled, robot.version, delivery._secret(robot)


def mark(factory, job, day, version, status, **details):
    with factory() as s:
        put(s, "result." + job, dict(day=str(day), status=status, version=version, **details))
        s.commit()


def phone_token(value):
    return hmac.new(
        os.environ["DY_CLUE_DAILY_SECRET"].encode(), ("sms:" + value).encode(), "sha256"
    ).hexdigest()


def send(key, content):
    if isinstance(content, bytes):
        return delivery.post_image(key, content)
    if isinstance(content, dict):
        return delivery._post(key, content)
    return delivery.post_text(key, content)


def finish(factory, job, day, version, key, items, actual, *, revision=1, stats=None, tokens=None):
    target = JOBS[job][0]
    stats = stats or {}
    for part, item in enumerate(items or [None], 1):
        if datetime.now(TZ).date() != actual:
            raise DataError("已跨日")
        with factory() as s:
            robot = s.get(Robot, target, with_for_update=True)
            if not robot or not robot.enabled or robot.version != version:
                return
            if target in REGIONS:
                edition = clue_daily.latest(s, day)
                if not edition or edition.revision != revision or delivery.report_blocked(s, day, edition):
                    raise DataError("日报版本变化")
            if s.scalar(
                select(Receipt).where(Receipt.target == job, Receipt.report_date == day, Receipt.part == part)
            ):
                return
            digest = hashlib.sha256(item if isinstance(item, bytes) else str(item).encode()).hexdigest()
            row = Receipt(
                report_date=day,
                target=job,
                revision=revision,
                part=part,
                group_name=robot.group_name,
                key_digest=robot.key_digest,
                content_digest=digest,
                status="unknown",
                attempts=1,
                operator="云端定时",
            )
            s.add(row)
            if item is not None:
                s.commit()
                status = send(key, item)
            else:
                status = "quiet" if job == "surge" else "empty"
            row.status = status
            row.updated_at = datetime.now(UTC)
            ok = status in ("accepted", "quiet", "empty")
            if ok and part == len(items or [None]):
                put(s, "next." + job, str(day + DAY))
                if tokens:
                    seen = setting(s, "seen." + job, {})
                    put(s, "seen." + job, {str(actual): list(set(seen.get(str(actual), [])) | set(tokens))})
            put(
                s,
                "result." + job,
                dict(
                    day=str(day),
                    version=version,
                    status="partial" if ok and part < len(items) else status,
                    parts=part,
                    total=len(items),
                    **stats,
                ),
            )
            s.commit()
            if not ok:
                return


def process(factory, job):
    now = datetime.now(TZ)
    with factory() as s:
        batch = due(s, job, now)
        if not batch:
            return
        day, version, key = batch
        prior = setting(s, "result." + job, {})
        attempt = (
            prior.get("attempt", 0) + 1
            if prior.get("day") == str(day) and prior.get("version") == version
            else 1
        )
        seen = set(setting(s, "seen." + job, {}).get(str(now.date()), []))
    retry = (now + timedelta(minutes=3)).isoformat()
    mark(factory, job, day, version, "running", attempt=attempt, retry_at=retry)
    try:
        options = {}
        if job in REGIONS:
            from .posters import regional

            revision, items = regional(factory, day, job)
            options["revision"] = revision
        elif job in ("day7", "notice"):
            from . import sms

            name, blob, tokens, stats, checked = sms.prepare(
                Api(), day, "order_notice" if job == "notice" else job, seen, phone_token
            )
            # A campaign may have been stopped while waiting for the 17:10 synchronization window.
            with factory() as s:
                current = s.get(Robot, "sms")
                if not current or not current.enabled or current.version != version:
                    mark(factory, job, day, version, "stopped")
                    return
            items = [sms.upload(key, name, blob)] if blob else []
            if (datetime.now(TZ) - checked).total_seconds() > 900:
                raise DataError("末次校验已过期")
            options.update(tokens=tokens, stats=stats)
        else:
            from . import business

            items = business.daily(factory, day) if job == "sales" else business.surge(day)
        finish(factory, job, day, version, key, items, now.date(), **options)
    except Exception as exc:
        # Only a preparation failure is retryable. Check for reservations after a commit/transport error.
        with factory() as s:
            if s.scalar(select(Receipt).where(Receipt.target == job, Receipt.report_date == day).limit(1)):
                return
        LOG.warning("cloud_prepare_failed job=%s type=%s", job, type(exc).__name__)
        if job in REGIONS:
            status = "waiting"
            retry = (datetime.now(TZ) + timedelta(minutes=10)).isoformat()
        elif job in ("day7", "notice"):
            # No receipt and no file-send attempt. Recover from upstream outages without losing a date.
            status = "waiting"
            retry = (datetime.now(TZ) + timedelta(minutes=min(120, 10 * attempt))).isoformat()
        else:
            status = "waiting" if attempt < 2 else "failed"
        mark(factory, job, day, version, status, attempt=attempt, retry_at=retry)


def lane(factory, stop, number, jobs):
    while not stop.is_set():
        try:
            # Connection-scoped lock survives individual receipt commits and is released on process exit.
            with factory() as s:
                engine = s.get_bind()
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                lock = 159000 + number
                if conn.scalar(text("select pg_try_advisory_lock(:id)"), {"id": lock}):
                    try:
                        for job in jobs:
                            if stop.is_set():
                                break
                            try:
                                process(factory, job)
                            except Exception as exc:
                                LOG.error("cloud_job_failed job=%s type=%s", job, type(exc).__name__)
                    finally:
                        conn.execute(text("select pg_advisory_unlock(:id)"), {"id": lock})
        except Exception as exc:
            LOG.warning("cloud_loop_failed lane=%s type=%s", number, type(exc).__name__)
        stop.wait(30)


def start_threads(factory, stop):
    from .preview import serve

    threading.Thread(name="wecom-preview", target=serve, args=(factory, stop), daemon=True).start()
    for i, jobs in enumerate([("sales", "surge"), tuple(REGIONS), ("day7", "notice")]):
        threading.Thread(
            name=f"wecom-cloud-{i}", target=lane, args=(factory, stop, i, jobs), daemon=True
        ).start()
    print("cloud_push_started lanes=3", flush=True)
