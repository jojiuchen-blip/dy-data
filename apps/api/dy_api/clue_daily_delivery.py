"""Business-group delivery only. Configuration and preview never contact WeCom."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
from datetime import UTC, datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from . import clue_daily
from .clue_task_metrics_sources import utc
from .models import ClueDailyDelivery as Receipt, ClueDailyRobot as Robot

WEBHOOK = re.compile(r"https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=([A-Za-z0-9_-]{8,128})")
# Leave room for part numbers in WeCom's 2048-byte text message.
PART_BYTES = 1960


class Refused(ValueError):
    """Business validation messages safe for display."""


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _cipher():
    secret = os.getenv("DY_CLUE_DAILY_SECRET", "").strip()
    if len(secret) < 32:
        raise Refused("请先为 API 和常驻 Worker 配置同一日报专用密钥")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def configured():
    return len(os.getenv("DY_CLUE_DAILY_SECRET", "").strip()) >= 32


def _secret(robot):
    try:
        return _cipher().decrypt(robot.encrypted_key.encode()).decode()
    except InvalidToken:
        raise Refused("无法读取机器人凭据，请重新配置") from None


def public_robot(robot):
    return dict(target=robot.target, name=robot.name, group_name=robot.group_name, version=robot.version,
                enabled=robot.enabled, send_at=robot.send_at, webhook="••••••••")


def save_robot(session, target, form, operator):
    row = session.get(Robot, target, with_for_update=True, populate_existing=True)
    if (row.version if row else 0) != form.version:
        raise Refused("机器人配置已更新，请刷新后再保存")
    name, group = form.name.strip(), form.group_name.strip()
    if not name or not group or any(x in name + group for x in ("\r", "\n", "://", "?key=", "@")):
        raise Refused("请填写机器人名称和目标群名称，请勿包含网址或邮箱")
    if form.send_at and (target != "live" or not form.enabled):
        raise Refused("仅启用的正式群可以设置定时发送")
    if row and row.group_name != group and not form.webhook:
        raise Refused("变更目标群名称时请重新填写并核对 Webhook")
    if not row:
        row = Robot(target=target, version=0)
    if form.webhook:
        match = WEBHOOK.fullmatch(form.webhook.get_secret_value().strip())
        if not match:
            raise Refused("请填写企业微信群机器人的完整 Webhook")
        key = match[1]
        row.encrypted_key = _cipher().encrypt(key.encode()).decode()
        row.key_digest = _digest(key)
    elif not row.encrypted_key:
        raise Refused("初次配置必须填写 Webhook")
    if form.enabled:
        _secret(row)
    row.version += 1
    row.name, row.group_name = name, group
    row.enabled, row.send_at = form.enabled, form.send_at
    row.updated_by, row.updated_at = operator, datetime.now(UTC)
    # Never redirect or resume an old queue after changing a target.
    session.execute(update(Receipt).where(Receipt.target == target, Receipt.status == "queued")
                    .values(status="failed", updated_at=row.updated_at))
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise Refused("测试群和正式群必须使用不同的机器人，请刷新后核对配置") from None
    return public_robot(row)


def _summary(row, previous):
    def delta(field):
        return f"{row[field] - previous[field]:+d}"

    n, d = row["followed"], row["assigned"]
    coverage = f"{n}/{d}（{n/d:.1%}）" if d else "无新分配"
    return (f"新分配 {d}（{delta('assigned')}） · 当日跟进 {coverage}\n"
            f"实际 {row['actions']} 次（{delta('actions')}）/{row['tasks']} 轮 · 日末待跟 {row['backlog']}\n"
            f"首跟超时 {row['overdue']}（{delta('overdue')}），涉及 {row['affected']}/{row['stores']} 家门店")


def _percent(n, d):
    return f"{n/d:.1%}" if d else "—"


def _operations(data):
    t = data["total"]
    rank_day = data["ranking_date"]
    timestamp = datetime.fromisoformat(data["snapshot_at"]).strftime("%m-%d %H:%M")
    yield (f"全国 · {timestamp} 快照（北京时间）\n"
           f"门店激活 {t['activated']}/{t['eligible']}，未激活有线索 {t['inactive_leads']} 家\n"
           f"昨日下发 {t['assigned']}（较前日 {t['assigned'] - data['previous']['assigned']:+d}），"
           f"已跟 {t['asof_followed']}，待首跟 {t['asof_pending']}，已结束未跟 {t['asof_ended']}，待核对 {t['asof_unresolved']}\n"
           f"有效待办 {t['todo']} · 待首跟 {t['waiting_first']}，待进一步 {t['waiting_more']}，"
           f"未联系上 {t['waiting_contact']}。另有预约 {t['open_appointments']}\n"
           f"24 小时内到期 {t['due_soon']}，昨日无新增仍有待办 {t['existing_only']} 家\n"
           f"{rank_day} 下发 · 24 小时跟进率 {_percent(t['numerator'], t['denominator'])}，"
           f"累计跟进率 {_percent(t['cumulative'], t['denominator'])}\n"
           f"9 月以来轮次内自店核销率 {_percent(t['verified'], t['received'])}\n"
           f"昨日实际跟进 {t['actions']} 次 / {t['tasks']} 轮，首跟超时 {t['overdue']} 轮")
    for key, label in (("due_soon", "待办即将到期"), ("overdue", "昨日首跟超时")):
        focus = max(data["regions"], key=lambda r: r[key], default=None)
        if focus and focus[key]:
            yield f"重点关注 · {focus['region'] or '归属待核对'} {label} {focus[key]} 轮，占全国 {_percent(focus[key], t[key])}。"
    for level, label in (("centers", "中心"), ("districts", "大区"), ("regions", "区域")):
        for row in sorted(data[level], key=lambda r: (r["rank"] or float("inf"), -r["todo"], r["region"])):
            if not row["stores"]:
                continue
            rank = f"第{row['rank']}名" if row["rank"] else "未排名"
            yield (f"{label} {rank} · {row['region'] or '归属待核对'} · 激活 {row['activated']}/{row['eligible']}\n"
                   f"下发 {row['assigned']}（{row['assigned'] - row['previous']['assigned']:+d}）"
                   f"已跟 {row['asof_followed']} 待首跟 {row['asof_pending']} 结束未跟 {row['asof_ended']}\n"
                   f"待办 {row['todo']}（首跟 {row['waiting_first']} 续跟 {row['waiting_more']} 未联 {row['waiting_contact']}）"
                   f"将到期 {row['due_soon']} 超时 {row['overdue']}\n"
                   f"24h {_percent(row['numerator'], row['denominator'])} · 累计 {_percent(row['cumulative'], row['denominator'])} · "
                   f"自店核销 {_percent(row['verified'], row['received'])}")


def _legacy_blocks(data):
    yield "全国 · 括号内增减对比 " + data["ranking_date"] + "\n" + _summary(data["total"], data["previous"])
    focus = next((r for r in data["regions"] if r["overdue"]), None)
    if focus:
        spread = (f"集中在 {focus['affected']} 家门店" if focus["affected"] * 2 < focus["stores"]
                  else f"涉及至少半数参报门店（{focus['affected']} 家）")
        yield f"重点关注 · {focus['region']} 首跟超时 {focus['overdue']} 轮，{spread}。"
    for row in data["regions"]:
        yield (row["region"] or "组织路径缺失") + "\n" + _summary(row, row["previous"])


def messages(edition, target, correction):
    data = edition.content
    title = ("【试发】" if target == "test" else "") + ("【更正】" if correction else "")
    title += f"{data['activity_date']} 精诚养车线索区域日报 · V{edition.revision}"
    blocks = _operations(data) if data.get("snapshot_at") else _legacy_blocks(data)
    chunks = []
    text = ""
    for block in blocks:
        if len((title + "\n" + block).encode()) > PART_BYTES:
            raise Refused("区域信息超长，不能安全分段")
        next_text = text + "\n\n" + block if text else block
        if len((title + "\n" + next_text).encode()) > PART_BYTES:
            chunks.append(text)
            text = block
        else:
            text = next_text
    chunks.append(text)
    return [f"{title}（{i}/{len(chunks)}）\n{chunk}" for i, chunk in enumerate(chunks, 1)]


def report_blocked(session, day, edition, *, visible=None):
    today = datetime.now(clue_daily.SHANGHAI).date()
    expired = day <= today - clue_daily.RECOVERY_DAYS * clue_daily.DAY
    if not edition:
        if day > today:
            return "该发报日尚未到达。"
        if expired:
            return "此日期没有已发布的日报，已超出最近 7 天的自动补算范围。"
        return "尚未发布。请等待前天和昨天的日批同步完成并发布线索概览。"
    if clue_daily.source_revision(session, day) != edition.source_revision:
        return "历史日批已变化，请核对数据后重建。" if expired else "日批未完成或已重跑，正在等待新版日报。"
    data = edition.content if visible is None else visible
    if not data["stores"]:
        return "当天没有符合条件的门店。"
    if data["total"].get("unresolved"):
        return "存在终止时间缺失的任务，日末状态待核对，暂停发送。"
    if data.get("backfill_only"):
        return "历史补算仅含日末数据，缺少同期激活和待办快照，暂停发送。"
    if data["total"].get("asof_unresolved"):
        return "昨日下发中有当前归属或状态待核对的任务，暂停发送。"
    return ""


def mail_blocked(edition):
    if not edition.content["total"]["assigned"]:
        return "昨日没有新分配的线索，无需生成门店邮件。"
    return ""


def region_blocked(edition):
    if any(not r["region"] and (not edition.content.get("snapshot_at") or r["assigned"] or r["todo"]
                                or r["denominator"] or r["actions"] or r["overdue"] or r["open_appointments"])
           for r in edition.content["regions"]):
        return "存在组织路径不完整的门店，请先核对门店归属。"
    return ""


def blocked_reason(session, day, edition):
    return report_blocked(session, day, edition) or region_blocked(edition)


def receipts(session, day, target):
    return session.scalars(select(Receipt).where(Receipt.report_date == day, Receipt.target == target)
                           .order_by(Receipt.revision.desc(), Receipt.part)).all()


def preview(edition, target, history):
    correction = any(r.revision < edition.revision for r in history)
    parts = messages(edition, target, correction)
    return dict(correction=correction, parts=parts, digest=_digest(json.dumps(parts, ensure_ascii=False)))


def enqueue(session, day, target, *, revision, version, digest, action, operator, automatic=False):
    """Serialize user and scheduled requests on the same target, before the network boundary."""
    robot = session.get(Robot, target, with_for_update=True, populate_existing=True)
    if not robot or not robot.enabled or robot.version != version:
        raise Refused("机器人尚未启用或配置已变更")
    _secret(robot)
    edition = clue_daily.latest(session, day)
    reason = blocked_reason(session, day, edition)
    if reason or edition.revision != revision:
        raise Refused(reason or "日报版本已更新，请重新预览")
    history = receipts(session, day, target)
    payload = preview(edition, target, history)
    if digest != payload["digest"]:
        raise Refused("预览内容已变更，请重新确认")
    current = {r.part: r for r in history if r.revision == revision}
    if automatic and (history or target != "live" or not robot.send_at):
        raise Refused("已处理或未开启定时")
    if any(r.revision != revision and r.status in ("queued", "unknown") for r in history):
        raise Refused("旧版仍在队列或回执未知，不能发送更正")
    if action == "retry":
        rows = [row for row in current.values() if row.status == "failed"]
        if not rows or any(r.key_digest != robot.key_digest or r.group_name != robot.group_name
                           or r.content_digest != digest for r in rows):
            raise Refused("无可重试分段，或目标群与原发送记录不一致")
        for row in rows:
            row.status, row.operator, row.updated_at = "queued", operator, datetime.now(UTC)
            row.attempts += 1
    else:
        if current or payload["correction"] != (action == "correct"):
            raise Refused("该版本已提交或须确认更正，请刷新发送记录")
        for part in range(1, len(payload["parts"]) + 1):
            session.add(Receipt(report_date=day, target=target, revision=revision, part=part, operator=operator,
                                group_name=robot.group_name, key_digest=robot.key_digest,
                                status="queued", content_digest=digest, updated_at=datetime.now(UTC)))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise Refused("该版本已提交，请刷新发送记录") from None


def post_text(key: str, content: str) -> str:
    """No redirects, caller-controlled hosts, request logging or unverified retries."""
    conn = http.client.HTTPSConnection("qyapi.weixin.qq.com", timeout=8)
    try:
        body = json.dumps({"msgtype": "text", "text": {"content": content}}, ensure_ascii=False).encode()
        conn.request("POST", "/cgi-bin/webhook/send?key=" + key, body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return "unknown"
        result = json.loads(response.read(8192))
        if isinstance(result, dict) and type(result.get("errcode")) is int:
            return "accepted" if result["errcode"] == 0 else "failed"
        return "unknown"
    except Exception:
        return "unknown"
    finally:
        conn.close()


def _send_next(session, target, now):
    robot = session.get(Robot, target, with_for_update=True, populate_existing=True)
    if not robot or not robot.enabled:
        return
    row = session.scalar(select(Receipt).where(Receipt.target == target, Receipt.status == "queued")
                         .order_by(Receipt.updated_at, Receipt.report_date, Receipt.part).limit(1)
                         .with_for_update())
    if not row:
        return
    day = row.report_date
    edition = clue_daily.latest(session, day)
    # Once delivery has begun, finish exactly the reviewed version even if the live
    # pool refreshes. A superseded queue with no accepted part must not start.
    if edition and edition.revision != row.revision and session.scalar(select(Receipt.part).where(
        Receipt.report_date == day, Receipt.target == target, Receipt.revision == row.revision,
        Receipt.content_digest == row.content_digest, Receipt.status == "accepted",
    ).limit(1)):
        edition = session.get(clue_daily.ClueDailyEdition, (day, row.revision))
    reason = blocked_reason(session, day, edition)
    if (reason or edition.revision != row.revision or robot.key_digest != row.key_digest
            or now - utc(row.updated_at) > timedelta(hours=2)):
        row.status = "failed"
        session.commit()
        return
    payload = preview(edition, target, receipts(session, day, target))
    if payload["digest"] != row.content_digest:
        row.status = "failed"
        session.commit()
        return
    key = _secret(robot)
    text = payload["parts"][row.part - 1]
    # A crash after claiming a part is ambiguous. Never claim it automatically again.
    row.status, row.updated_at = "unknown", now
    session.commit()
    result = post_text(key, text)
    row.status, row.updated_at = result, datetime.now(UTC)
    session.commit()


def tick(factory, now: datetime):
    local = now.astimezone(clue_daily.SHANGHAI)
    day = local.date()
    with factory() as session:
        robot = session.get(Robot, "live")
        if (robot and robot.enabled and robot.send_at and robot.send_at <= local.strftime("%H:%M")
                and not receipts(session, day, "live")):
            edition = clue_daily.latest(session, day)
            if edition:
                try:
                    enqueue(session, day, "live", revision=edition.revision, version=robot.version,
                            digest=preview(edition, "live", [])["digest"], action="send",
                            operator="定时任务", automatic=True)
                except Refused:
                    session.rollback()
    for target in ("test", "live"):
        with factory() as session:
            _send_next(session, target, now)
