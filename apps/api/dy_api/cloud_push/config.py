"""Admin-only targets. The existing leadership recipients are never returned or modified here."""

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .. import clue_daily_delivery as delivery
from ..clue_daily import SHANGHAI
from ..models import ClueDailyDelivery as Receipt
from ..models import ClueDailyRobot as Robot
from ..models import SyncSetting

REGIONS = {
    "gz": ("粤桂琼", "广州", "三二一"),
    "yd": ("粤桂琼", "粤东", "三二一"),
    "ln": ("鲁吉辽", "鲁南", "三一二"),
    "wb": ("豫皖", "皖北", "一二"),
    "jn": ("京津冀", "冀南", "一四"),
    "sn": ("苏沪", "苏南", "四五三二"),
}
PATHS = {
    key: [f"{center}服务中心 / {district}大区 / {district}{n}区" for n in numbers]
    for key, (center, district, numbers) in REGIONS.items()
}
NAMES = {
    "sales": "抖音经营日报与爆单提醒",
    **{k: v[1] + "大区" for k, v in REGIONS.items()},
    "sms": "短信名单专用群",
}
JOBS = {
    "sales": ("sales", "09:00"),
    "surge": ("sales", "15:00"),
    "day7": ("sms", "08:30"),
    "notice": ("sms", "17:00"),
    **{key: (key, "09:30") for key in REGIONS},
}
JOB_NAMES = {
    "sales": "昨日经营图文",
    "surge": "爆单监测",
    "day7": "第7天促核销",
    "notice": "下单提醒",
    **{key: "区域日报" for key in REGIONS},
}
DAY = timedelta(days=1)


def setting(session, key, default=None):
    row = session.get(SyncSetting, "cloud_push." + key)
    return json.loads(row.setting_value) if row else default


def put(session, key, value):
    session.merge(
        SyncSetting(setting_key="cloud_push." + key, setting_value=json.dumps(value, ensure_ascii=False))
    )


def describe(session):
    result = []
    for target, label in NAMES.items():
        robot = session.get(Robot, target)
        jobs = []
        for job, (key, at) in JOBS.items():
            if target != key:
                continue
            row = session.scalar(
                select(Receipt)
                .where(Receipt.target == job)
                .order_by(Receipt.report_date.desc(), Receipt.part.desc())
                .limit(1)
            )
            info = setting(session, "result." + job, {})
            if row and row.status == "unknown":
                info = dict(day=str(row.report_date), status="unknown")
            jobs.append(dict(name=JOB_NAMES[job], at=at, last=info))
        result.append(
            dict(
                target=target,
                label=label,
                areas=[p.split(" / ")[-1] for p in PATHS.get(target, [])],
                version=robot.version if robot else 0,
                group=robot.group_name if robot else "",
                enabled=bool(robot and robot.enabled),
                jobs=jobs,
            )
        )
    return result


def save(session, target, form, operator, now=None):
    if target not in NAMES:
        raise delivery.Refused("未识别的任务")
    now = now or datetime.now(UTC)
    local = now.astimezone(SHANGHAI)
    robot = session.get(Robot, target, with_for_update=True, populate_existing=True)
    if (robot.version if robot else 0) != form.version:
        raise delivery.Refused("配置已变化，请刷新")
    group = form.group.strip()
    if not group or any(c in group for c in ("@", "key=", "\r", "\n", "://")):
        raise delivery.Refused("请填写目标群名称，不要粘贴地址")
    if not form.webhook and (not robot or group != robot.group_name):
        raise delivery.Refused("首次配置或更换目标群须填写机器人链接")
    if not robot:
        robot = Robot(target=target, name=NAMES[target], version=0)
    if form.webhook:
        match = delivery.WEBHOOK.fullmatch(form.webhook.get_secret_value().strip())
        if not match:
            raise delivery.Refused("请填写完整的企微群机器人链接")
        key = match[1]
        raw = delivery._digest(key)
        # A pre-existing leadership test robot may also be the sales development group.
        # Keep region and SMS keys exclusive even in that case.
        others = session.scalars(select(Robot).where(Robot.target != target)).all()
        shared = False
        for other in others:
            if delivery._secret(other) != key:
                continue
            if target == "sales" and other.target in ("test", "live"):
                shared = True
            else:
                raise delivery.Refused("该机器人已用于其他群，请核对群和链接")
        robot.encrypted_key = delivery._cipher().encrypt(key.encode()).decode()
        robot.key_digest = delivery._digest("sales:" + key) if shared else raw
    if form.enabled:
        delivery._secret(robot)
        if not robot.enabled:
            for job, (owner, at) in JOBS.items():
                if owner == target:
                    # Never backfill before opt-in. Each job has its own first due day.
                    put(
                        session,
                        "start." + job,
                        str(local.date() + (DAY if local.strftime("%H:%M") >= at else timedelta())),
                    )
    robot.group_name = group
    robot.version += 1
    robot.updated_by = operator
    robot.updated_at = now
    robot.enabled = form.enabled
    robot.send_at = None
    session.add(robot)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise delivery.Refused("其他人已保存配置，请刷新核对") from None
