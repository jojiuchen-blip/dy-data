"""Short-lived admin previews. The isolated worker uses the real templates without a recipient."""
import base64
import json
import logging
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, text

from .. import clue_daily, clue_daily_delivery as delivery, clue_daily_directory as directory
from ..models import SyncSetting
from .config import PATHS, REGIONS, put, setting
from .source import TZ, DataError

LOG = logging.getLogger(__name__)
JOBS = ("sales", "surge", *REGIONS)
TTL = 600


def _validate(job):
    if job not in JOBS:
        raise delivery.Refused("该任务不支持预览。")


def _key(job):
    return "preview." + job


def _fresh(row, now):
    return row and row["day"] == str(now.date()) and now.timestamp() < row["expires"]


def request_preview(session, job, now):
    _validate(job)
    delivery._cipher()
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("select pg_advisory_xact_lock(:id)"), {"id": 159100 + JOBS.index(job)})
    existing = session.scalar(select(SyncSetting).where(
        SyncSetting.setting_key == "cloud_push." + _key(job)).with_for_update())
    row = json.loads(existing.setting_value) if existing else None
    if _fresh(row, now) and row["status"] == "pending":
        return row["id"]
    if row:
        session.execute(SyncSetting.__table__.delete().where(
            SyncSetting.setting_key == "cloud_push." + _key(job) + ".body"))
    ticket = uuid4().hex
    put(session, _key(job), dict(id=ticket, day=str(now.date()), expires=now.timestamp() + TTL, status="pending"))
    session.commit()
    return ticket


def read_preview(session, job, ticket, now):
    _validate(job)
    row = setting(session, _key(job))
    if not _fresh(row, now) or row["id"] != ticket:
        raise delivery.Refused("预览已更新或过期，请重新获取。")
    if row["status"] == "pending":
        return {"status": "pending"}
    try:
        encrypted = setting(session, _key(job) + ".body")
        result = json.loads(delivery._cipher().decrypt(encrypted.encode(), ttl=TTL))
        if result.pop("ticket") != ticket:
            raise ValueError("expired")
        return result
    except Exception:
        raise delivery.Refused("预览已过期，请重新获取。") from None


def _part(title, message, png=None):
    return dict(title=title, text=message, image=base64.b64encode(png).decode() if png else None)


def generate(factory, job, now):
    from . import business, posters
    _validate(job)
    day = now.date()
    if job == "sales":
        message, png = business.daily(factory, day)
        note = f"统计 {day - timedelta(days=1)} 的成交与核销，先发文字，再发趋势图。"
        parts = [_part("昨日经营图文", message, png)]
    elif job == "surge":
        note, message = business.preview_surge(now)
        parts = [_part("同期销量和销售额", message)]
    else:
        revision, items = posters.regional(factory, day, job)
        with factory() as s:
            current = clue_daily.latest(s, day)
            if not current or current.revision != revision:
                raise DataError("区域日报已更新，请重新预览。")
            stamp = datetime.fromisoformat(current.content["snapshot_at"]).astimezone(TZ)
        note = f"日报 V{revision} · 数据截至 {stamp:%m-%d %H:%M} · 共 {len(items)//2} 个区域，按下方顺序发送。"
        parts = [_part(path.split(" / ")[-1], items[2*i], items[2*i+1]) for i, path in enumerate(PATHS[job])]
    return dict(status="ready", at=now.strftime("%Y-%m-%d %H:%M"), note=note, parts=parts)


def process_one(factory):
    now = datetime.now(TZ)
    pending = []
    with factory() as s:
        keys = {"cloud_push." + _key(job): job for job in JOBS}
        for item in s.scalars(select(SyncSetting).where(SyncSetting.setting_key.in_(keys)).with_for_update()):
            job = keys[item.setting_key]
            row = json.loads(item.setting_value)
            if not _fresh(row, now):
                s.execute(SyncSetting.__table__.delete().where(
                    SyncSetting.setting_key == item.setting_key + ".body"))
                s.delete(item)
            elif row["status"] == "pending":
                pending.append((row["expires"], job, row["id"]))
        s.commit()
    if not pending:
        return
    _, job, ticket = min(pending)
    try:
        result = generate(factory, job, now)
    except (DataError, directory.DirectoryError) as exc:
        result = dict(status="error", note=str(exc))
    except Exception as exc:
        LOG.warning("preview_failed job=%s type=%s", job, type(exc).__name__)
        result = dict(status="error", note="暂时无法生成预览，请核对数据同步状态后重试。")
    with factory() as s:
        item = s.scalar(select(SyncSetting).where(
            SyncSetting.setting_key == "cloud_push." + _key(job)).with_for_update())
        current = json.loads(item.setting_value) if item else None
        finished = datetime.now(TZ)
        if _fresh(current, finished) and current["id"] == ticket:
            encrypted = delivery._cipher().encrypt(json.dumps(dict(ticket=ticket, **result), ensure_ascii=False).encode())
            put(s, _key(job) + ".body", encrypted.decode())
            current.update(status="finished", expires=finished.timestamp() + TTL)
            item.setting_value = json.dumps(current, ensure_ascii=False)
            s.commit()


def serve(factory, stop):
    while not stop.is_set():
        try:
            with factory() as s:
                engine = s.get_bind()
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                if conn.scalar(text("select pg_try_advisory_lock(159099)")):
                    try:
                        process_one(factory)
                    finally:
                        conn.execute(text("select pg_advisory_unlock(159099)"))
        except Exception as exc:
            LOG.warning("cloud_preview_failed type=%s", type(exc).__name__)
        stop.wait(3)
