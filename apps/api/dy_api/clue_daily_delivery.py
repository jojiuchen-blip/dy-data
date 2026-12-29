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

from . import clue_daily, clue_daily_poster as poster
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


def _verification_rates(row):
    assessed = _percent(row["verified"], row["received"])
    if "linked_verified" not in row:
        return f"线索核销率（考核） {assessed}"
    reference = _percent(row["linked_verified"], row["received"])
    return f"线索自店核销率（考核） {assessed} · 线索核销率（参考） {reference}"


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
           f"近 30 天{_verification_rates(t)}\n"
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
                   f"{_verification_rates(row)}")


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
    if data := edition.content.get("wecom_v33"):
        # Historical to-dos aren't shown in V33. Check only the leads that feed these charts.
        if data["unmapped_leads"]:
            return "近 30 天有线索的门店归属不完整，请先核对。"
        if not all(data["ranks"].values()):
            return "没有可展示的中心或大区，请先核对门店归属。"
        return ""
    if any(not r["region"] and (not edition.content.get("snapshot_at") or r["assigned"] or r["todo"]
                                or r["denominator"] or r["actions"] or r["overdue"] or r["open_appointments"])
           for r in edition.content["regions"]):
        return "存在组织路径不完整的门店，请先核对门店归属。"
    return ""


def blocked_reason(session, day, edition):
    return report_blocked(session, day, edition) or region_blocked(edition)


def poster_blocked(session, day, edition):
    if edition.content.get("wecom_pending"):
        return "近 30 天日批尚未全部完成，请等待新版企微通报。"
    data = edition.content.get("wecom_v33")
    if data and data["source"] != clue_daily.wecom_revision(session, day):
        return "近 30 天日批已变化，请等待新版企微通报。"
    return ""


def receipts(session, day, target):
    return session.scalars(select(Receipt).where(Receipt.report_date == day, Receipt.target == target)
                           .order_by(Receipt.revision.desc(), Receipt.part)).all()


def delivery_edition(session, latest, history):
    # Preserve a partially transmitted pair across publication refreshes. Mail still uses latest.
    if not latest or len(history) < 2 or history[0].revision >= latest.revision:
        return latest
    first, second = history[:2]
    if (first.revision != second.revision or first.status != "accepted" or second.status == "accepted"
            or first.content_digest != second.content_digest):
        return latest
    original = session.get(clue_daily.ClueDailyEdition, (latest.report_date, first.revision))
    robot = session.get(Robot, first.target)
    if (original and original.content.get("wecom_v33") and robot is not None and robot.key_digest == first.key_digest
            and robot.group_name == first.group_name
            and not blocked_reason(session, latest.report_date, original)
            and not poster_blocked(session, latest.report_date, original)):
        try:
            if preview(original, first.target, history)["digest"] == first.content_digest:
                return original
        except Refused:
            return latest
    return latest


def poster_html(edition, target, correction, part, *, fingerprint=False):
    try:
        return poster.render_wecom_html(
            edition.content, report_date=edition.report_date, revision=edition.revision, target=target,
            correction=correction, part=part, fingerprint=fingerprint,
        )
    except (KeyError, OSError, TypeError, ValueError) as error:
        raise Refused("双图数据或模板不完整，请核对后重新发布。") from error


def _unclaimed_pair(history):
    if len(history) != 2 or {r.part for r in history} != {1, 2}:
        return False
    first, second = history
    return (first.revision == second.revision and first.operator == second.operator
            and first.content_digest == second.content_digest and first.key_digest == second.key_digest
            and first.group_name == second.group_name
            and all(r.status == "queued" and r.attempts == 0 for r in history))


def preview(edition, target, history):
    # An unclaimed schedule is a reservation, not an earlier delivered edition.
    correction = not _unclaimed_pair(history) and any(r.revision < edition.revision for r in history)
    if edition.content.get("wecom_pending"):
        raise Refused("近 30 天日批尚未全部完成，请等待新版企微通报。")
    if "wecom_v33" in edition.content:
        fingerprints = [_digest(poster_html(edition, target, correction, part, fingerprint=True)) for part in (1, 2)]
        return dict(mode="image", correction=correction, parts=["中心总览", "大区明细"],
                    revision=edition.revision, snapshot_at=edition.content["snapshot_at"],
                    digest=_digest("|".join(fingerprints)))
    parts = messages(edition, target, correction)
    return dict(correction=correction, parts=parts, digest=_digest(json.dumps(parts, ensure_ascii=False)))


def enqueue(session, day, target, *, revision, version, digest, action, operator, automatic=False):
    """Serialize user and scheduled requests on the same target, before the network boundary."""
    robot = session.get(Robot, target, with_for_update=True, populate_existing=True)
    if not robot or not robot.enabled or robot.version != version:
        raise Refused("机器人尚未启用或配置已变更")
    _secret(robot)
    history = receipts(session, day, target)
    edition = delivery_edition(session, clue_daily.latest(session, day), history)
    reason = blocked_reason(session, day, edition) or poster_blocked(session, day, edition)
    if reason or edition.revision != revision:
        raise Refused(reason or "日报版本已更新，请重新预览")
    payload = preview(edition, target, history)
    if digest != payload["digest"]:
        raise Refused("预览内容已变更，请重新确认")
    current = {r.part: r for r in history if r.revision == revision}
    if automatic:
        # The test timer is a server-side, pinned group job. It never enables the live schedule.
        scheduled = (target == "live" and robot.send_at) or (target == "test" and payload.get("mode") == "image")
        if history or action != "send" or not scheduled:
            raise Refused("已处理或未开启定时")
    if any(r.revision != revision and r.status in ("queued", "unknown") for r in history):
        raise Refused("旧版仍在队列或回执未知，不能发送更正")
    if payload.get("mode") == "image" and current:
        if set(current) != {1, 2} or any(r.status in ("queued", "unknown") for r in current.values()):
            raise Refused("双图仍在处理或回执未知，请先在群内核实")
        if any(r.content_digest != digest or r.key_digest != robot.key_digest or r.group_name != robot.group_name
               for r in current.values()):
            raise Refused("图片或目标群已变更，不能续发原版")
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
        # Zero attempts identifies an unclaimed automatic pair. Manual confirmations,
        # corrections and explicit retries always reserve at least one attempt.
        attempts = 0 if automatic and payload.get("mode") == "image" else 1
        for part in range(1, len(payload["parts"]) + 1):
            session.add(Receipt(report_date=day, target=target, revision=revision, part=part, operator=operator,
                                group_name=robot.group_name, key_digest=robot.key_digest,
                                status="queued", attempts=attempts, content_digest=digest, updated_at=datetime.now(UTC)))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise Refused("该版本已提交，请刷新发送记录") from None


def post_text(key: str, content: str) -> str:
    return _post(key, {"msgtype": "text", "text": {"content": content}})


def post_image(key: str, png: bytes) -> str:
    if not png or len(png) > poster.WECOM_IMAGE_MAX_BYTES:
        return "failed"
    return _post(key, {"msgtype": "image", "image": {
        "base64": base64.b64encode(png).decode("ascii"),
        "md5": hashlib.md5(png, usedforsecurity=False).hexdigest(),
    }})


def _post(key, payload):
    """No redirects, caller-controlled hosts, request logging or unverified retries."""
    conn = http.client.HTTPSConnection("qyapi.weixin.qq.com", timeout=8)
    try:
        body = json.dumps(payload, ensure_ascii=False).encode()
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


def _fail_remaining(session, row):
    session.execute(update(Receipt).where(
        Receipt.target == row.target, Receipt.report_date == row.report_date, Receipt.revision == row.revision,
        Receipt.status == "queued",
    ).values(status="failed", updated_at=datetime.now(UTC)))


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
    history = receipts(session, day, target)
    current = {r.part: r for r in history if r.revision == row.revision}
    edition = clue_daily.latest(session, day)
    scheduled = row.part == 1 and _unclaimed_pair(history)
    # A second consumer must wait for the first HTTP response even across a publication.
    if (row.part == 2 and 1 in current and current[1].status == "unknown"
            and now - utc(current[1].updated_at) < timedelta(minutes=1)):
        return
    # Finish a reviewed version once the first part has been accepted.
    if edition and edition.revision != row.revision and any(
        r.content_digest == row.content_digest and r.status == "accepted" for r in current.values()
    ):
        edition = session.get(clue_daily.ClueDailyEdition, (day, row.revision))
    try:
        if (robot.key_digest != row.key_digest or robot.group_name != row.group_name
                or now - utc(row.updated_at) > timedelta(hours=2)):
            raise Refused("队列已过期或发送条件已变化")
        if scheduled:
            if (day != now.astimezone(clue_daily.SHANGHAI).date() or (target == "live" and not robot.send_at)
                    or not edition or edition.revision < row.revision):
                raise Refused("定时任务或版本已变化")
            if edition.revision != row.revision:
                original = session.get(clue_daily.ClueDailyEdition, (day, row.revision))
                if not original or preview(original, target, [])["digest"] != row.content_digest:
                    raise Refused("原通报已变化")
            if (not edition.content.get("wecom_v33") or blocked_reason(session, day, edition)
                    or poster_blocked(session, day, edition)):
                # Wait for a completed publication without resetting the original two-hour deadline.
                return
        elif (blocked_reason(session, day, edition) or edition.revision != row.revision
              or poster_blocked(session, day, edition)):
            raise Refused("队列已过期或发送条件已变化")
        payload = preview(edition, target, history)
        if edition.revision == row.revision and payload["digest"] != row.content_digest:
            raise Refused("通报已变化")
        key = _secret(robot)
        is_image = payload.get("mode") == "image"
        if is_image:
            if set(current) != {1, 2} or any(
                r.content_digest != row.content_digest or r.key_digest != row.key_digest
                or r.group_name != row.group_name for r in current.values()
            ):
                raise Refused("双图版本或目标群不一致")
            if row.part == 2 and current[1].status != "accepted":
                raise Refused("中心图尚未受理")
            document = poster_html(edition, target, payload["correction"], row.part)
            try:
                png = poster.render_poster_png(document)
            except poster.BrowserBusyError:
                return
            except Exception as error:
                raise Refused("生成通报图片失败") from error
    except Refused:
        _fail_remaining(session, row)
        session.commit()
        return

    if scheduled:
        # Publication can advance during rendering. Claim the two rows together under
        # the same robot lock only after a successful render of the latest edition.
        if blocked_reason(session, day, edition) or poster_blocked(session, day, edition):
            return
        latest = clue_daily.latest(session, day)
        if not latest or latest.revision != edition.revision:
            return
        for item in history:
            item.revision, item.content_digest = edition.revision, payload["digest"]

    # A crash after claiming a part is ambiguous. Never claim it automatically again.
    part = row.part
    row.attempts = max(1, row.attempts)
    row.status, row.updated_at = "unknown", now
    session.commit()
    result = post_image(key, png) if is_image else post_text(key, payload["parts"][part - 1])
    row.status, row.updated_at = result, datetime.now(UTC)
    if is_image and result != "accepted":
        _fail_remaining(session, row)
    session.commit()


def tick(factory, now: datetime):
    local = now.astimezone(clue_daily.SHANGHAI)
    day = local.date()
    with factory() as session:
        robot = session.get(Robot, "live")
        if (robot and robot.enabled and robot.send_at and robot.send_at <= local.strftime("%H:%M")
                and not receipts(session, day, "live")):
            edition = clue_daily.latest(session, day)
            if edition and not edition.content.get("wecom_pending") and (
                edition.content.get("wecom_v33") or not edition.content.get("snapshot_at")
            ):
                try:
                    enqueue(session, day, "live", revision=edition.revision, version=robot.version,
                            digest=preview(edition, "live", [])["digest"], action="send",
                            operator="定时任务", automatic=True)
                except Refused:
                    session.rollback()
    for target in ("test", "live"):
        with factory() as session:
            _send_next(session, target, now)
