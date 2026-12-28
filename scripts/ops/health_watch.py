"""One read-only check from the Compose host. Sending requires explicit opt-in."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo


MODULES = {
    "clue-overview": "线索总览", "douyin-ranking": "抖音榜单",
    "sales": "销售", "finance": "财务", "settlement": "结算",
}
LAIKE_LOGIN_ACTION = (
    "请最高管理员打开 https://dy-business-engine.com/admin/sync\n"
    "在「组件机房」点击「登录抖音来客」扫码。应急入口 /browser/"
)
LABELS = {
    "probe": "P1 应用或数据库探测失败，其他业务项状态未知",
    "browser": "P1 浏览器心跳异常或超过 2 分钟未更新",
    "worker": "P1 采集服务超过 5 分钟没有健康心跳",
    "laike_capacity": "P1 来客报表已达 100 个待下载文件上限，请核对重复记录并释放额度，自动新建暂停 6 小时",
    "laike_login": "P1 服务器上的抖音来客需要重新登录",
    "desktop": "P1 看板来客登录入口或桌面通道不可用，请核查发布版本、私有连接与代理",
    "laike_probe": "P2 无法确认来客登录状态，请检查采集浏览器、网络或安全验证",
    "roster": "P1 来客账号采集超过 2 小时没有成功任务，请检查采集记录",
    "daily_roster": "P1 缺少当天可用的销售身份名册，请核对来客完整导出",
    "month_roster": "P1 上月账号资格冻结版本或关联快照缺失，请核对月末采集",
    "product": "P2 商品同步失败或超过 36 小时无成功记录，请检查 SKU 缺口",
    "daily": "P1 近 35 天有失败日批，或前天及更早的日批仍未闭合",
    "depth": "P1 结算链深度已达 44 或活动版本异常，请复核压实预算",
    "disk": "P1 磁盘空间不足以同时保留安全余量与下次备份",
    "backup": "P2 未发现近 7 天非空的部署前备份，请核实独立备份",
    "storage": "P2 无法读取备份目录或磁盘容量",
    **{name: f"P1 {title}看板无成功版本或数据截止时间已超过 24 小时"
       for name, title in MODULES.items()},
}
NAMES = dict(MODULES, desktop="看板来客登录入口", probe="业务探测", browser="浏览器心跳", worker="采集服务心跳",
             laike_capacity="来客报表导出额度",
             laike_login="来客网页登录，名册更新仍以正式采集为准", laike_probe="来客登录状态检测",
             roster="来客账号采集", daily_roster="每日销售身份名册", month_roster="月末账号资格",
             product="商品同步", daily="日批检查", depth="结算链",
             disk="磁盘余量", backup="备份时效", storage="存储探测")
COOLDOWN = 6 * 3600
HOOK = re.compile(r"https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=([a-zA-Z0-9_-]{8,128})")


def worker_status(proc: Path = Path("/proc")) -> dict:
    """Identify the actual scheduler even under Docker --init. Do not expose paths or args."""
    pids = []
    for command in proc.glob("[0-9]*/cmdline"):
        try:
            args = command.read_bytes().split(bytes(1))
        except (FileNotFoundError, ProcessLookupError):
            continue
        if args[1:3] == [b"-m", b"apps.worker.scheduler"]:
            pids.append(int(command.parent.name))
    root = Path(os.environ.get("BROWSER_EXPORT_ARTIFACT_DIR", ""))
    capacity = None
    if root.is_absolute() and root.is_dir():
        marker = root / ".laike-export-capacity"
        try:
            marker.stat()
            capacity = True
        except FileNotFoundError:
            capacity = False
    return {"host": socket.gethostname(), "pid": pids[0] if len(pids) == 1 else 0, "capacity": capacity}


def latest_heartbeat(session, component: str, worker_host: str, worker_pid: int = 1):
    from sqlalchemy import text

    # Task subprocesses and one-off maintenance also report as "worker".
    if component == "worker" and (worker_pid < 1 or not re.fullmatch(r"[a-zA-Z0-9.-]{1,63}", worker_host)):
        return None
    return session.execute(text("""
        SELECT status, last_heartbeat_at, started_at, activity_json FROM component_heartbeats
        WHERE component_type=:component
          AND (:component='browser' OR component_instance_id LIKE :monitor)
        ORDER BY last_heartbeat_at DESC LIMIT 1
    """), {"component": component, "monitor": f"worker-resource-monitor-{worker_host}-{worker_pid}-%"}).first()


def heartbeat_risk(component, latest, now: datetime, seconds: int) -> bool | None:
    if not latest or not now - timedelta(seconds=seconds) <= latest.last_heartbeat_at <= now:
        return True
    if latest.status == "healthy":
        return False
    # A new scheduler deliberately waits 3 + 10 minutes before normal admission.
    # While it has fresh positive samples, neither raise nor clear a prior alarm.
    if (component == "worker" and latest.status == "draining" and
            now - timedelta(minutes=15) <= latest.started_at <= latest.last_heartbeat_at):
        activity = latest.activity_json
        guard = activity.get("resource_guard") if isinstance(activity, dict) else None
        if isinstance(guard, dict) and (guard.get("state"), guard.get("reasons")) in (
            ("protected", ["awaiting_recovery_window"]),
            ("recovering", ["recovery_window_complete"]),
            ("recovering", ["stabilizing_after_recovery"]),
        ):
            return None
    return True


def roster_checks(session, now: datetime) -> dict[str, bool]:
    """Check evidence separately from task status. Allow two hours after midnight."""
    from sqlalchemy import select
    from apps.api.dy_api.models import (
        AccountQualificationObservation as Observation, AccountQualificationSnapshot as Snapshot,
        AccountQualificationVersion as Version,
    )
    from apps.worker.account_qualification import FIRST_MONTH
    from apps.worker.sale_identity import DAILY_ROSTER_SOURCE, daily_roster_id

    day = (now.astimezone(ZoneInfo("Asia/Shanghai")) - timedelta(hours=2)).date()
    month = (day.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    # Only query metadata. Reading or recomputing the immutable evidence is a
    # separate settlement validation, not part of every five-minute probe.
    complete = select(Observation.observation_id).join(
        Snapshot, Snapshot.content_sha256 == Observation.content_sha256,
    ).where(Observation.state == "success", Observation.complete.is_(True),
            Observation.ended_at.is_not(None), Snapshot.record_count > 0)
    daily = complete.where(Observation.observation_id == daily_roster_id(day),
                           Observation.source_type == DAILY_ROSTER_SOURCE)
    frozen = complete.join(Version, Version.observation_id == Observation.observation_id).where(
        Version.business_month == month, Version.content_sha256 == Snapshot.content_sha256,
        Version.policy_version == Snapshot.policy_version, Observation.source_type != DAILY_ROSTER_SOURCE,
    )
    return {"daily_roster": session.scalar(daily) is None,
            "month_roster": month >= FIRST_MONTH and session.scalar(frozen) is None}


def daily_at_risk(days, states) -> bool:
    # Only yesterday can legitimately still be waiting for the daily cutoff.
    return (any(day not in states or states[day].state != "success" for day in days[:-1])
            or days[-1] not in states or states[days[-1]].state == "failed")


def database_checks(worker_host: str, worker_pid: int = 1):
    """Executed in the publisher. No claims, browser control or business writes."""
    from sqlalchemy import text
    from apps.api.dy_api.db import get_session_factory
    from apps.worker.priority_scheduler import priority_day_states

    factory = get_session_factory()
    with factory() as session:
        session.execute(text("SET TRANSACTION READ ONLY, ISOLATION LEVEL REPEATABLE READ"))
        session.execute(text("SET LOCAL statement_timeout = '6s'"))
        session.execute(text("SET LOCAL lock_timeout = '500ms'"))
        session.execute(text("SET LOCAL TIME ZONE 'Asia/Shanghai'"))
        now = session.scalar(text("SELECT now()"))
        heads = dict(session.execute(text("""
            SELECT h.module, r.cutoff FROM dashboard_publication_heads h
            JOIN dashboard_publication_runs r ON r.id=h.publication_id AND r.module=h.module
            WHERE r.status='success' AND r.published_at IS NOT NULL
        """)).all())
        risks = {m: m not in heads or not now - timedelta(days=1) <= heads[m] <= now for m in MODULES}
        for component, seconds in (("browser", 120), ("worker", 300)):
            latest = latest_heartbeat(session, component, worker_host, worker_pid)
            risks[component] = heartbeat_risk(component, latest, now, seconds)
        depth = session.scalar(text("""
            SELECT g.lineage_depth FROM settlement_projection_active a
            JOIN settlement_projection_generation g USING (generation_id)
            WHERE a.projection_name='settlement' AND g.state='published'
        """))
        risks["depth"] = depth is None or depth >= 44
        risks["roster"] = not session.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM job_runs WHERE job_kind='parent_sync'
              AND metadata_json->>'target'='backend_aweme_export' AND status='success'
              AND finished_at BETWEEN now()-interval '2 hours' AND now())
        """))
        risks.update(roster_checks(session, now))
        risks["product"] = not session.scalar(text("""
            SELECT status='success' AND finished_at BETWEEN now()-interval '36 hours' AND now()
            FROM job_runs WHERE job_name='product_sync' AND status IN ('failed','success')
            ORDER BY started_at DESC LIMIT 1
        """))
        days = tuple(now.date() - timedelta(days=n) for n in range(35, 0, -1))
        states = dict(priority_day_states(session, days))
        risks["daily"] = daily_at_risk(days, states)
        return risks


def _login_status() -> bytes:
    # Ship the paired probe with this host script, like the publisher probe.
    # Tuning the observation window must not restart the business scheduler.
    source = Path(__file__).resolve().parents[2] / "apps/worker/browser_exports/login_probe.py"
    result = subprocess.run(
        ["docker", "exec", "-i", "dy-dashboard-worker-1", "timeout", "-k", "3", "35",
         "python", "-B", "-"],
        input=source.read_bytes(), capture_output=True, timeout=42, check=True,
    )
    return result.stdout.strip()


def login_checks() -> dict[str, bool]:
    """Only a positive business-page observation can clear a login alert."""
    started = time.monotonic()
    try:
        status = _login_status()
        # Retry a short, inconclusive navigation only within the service
        # budget. Never reload after the full 20s observation or during export.
        if status == b"unknown" and 10 <= time.monotonic() - started <= 16:
            status = _login_status()
    except (OSError, subprocess.SubprocessError):
        status = b"unknown"
    if status == b"busy":
        return {}
    if status in (b"login_required", b"authenticated"):
        return {"laike_probe": False, "laike_login": status == b"login_required"}
    return {"laike_probe": True}


def desktop_at_risk() -> bool:
    """Probe the live bundle and private channel without a user session."""
    try:
        subprocess.run(
            ["docker", "exec", "dy-dashboard-api-1", "sh", "-ec",
             'test "$DY_DESKTOP_ACCESS" = 1 && test -S /run/dy-desktop/view.sock'],
            capture_output=True, timeout=4, check=True,
        )
        subprocess.run(
            [sys.executable, "-B", str(Path(__file__).with_name("verify_laike_access.py")), "--url",
             os.getenv("DY_DESKTOP_HEALTH_URL", "http://127.0.0.1:8080")],
            capture_output=True, timeout=10, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return False


def collect(backup_dir: Path, *, check_login: bool = False) -> dict[str, bool]:
    # Absent checks are unknown. Never attribute a recovery to a failed probe.
    risks = {}
    try:
        worker = subprocess.run(
            ["docker", "exec", "-i", "dy-dashboard-worker-1", "python", "-B", "-", "--worker-probe"],
            input=Path(__file__).read_bytes(), capture_output=True, timeout=6, check=True,
        )
        info = json.loads(worker.stdout)
        host, pid = info["host"], info["pid"]
        if not isinstance(host, str) or type(pid) is not int:
            raise ValueError("invalid worker identity")
        if type(info.get("capacity")) is bool:
            risks["laike_capacity"] = info["capacity"]
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError, AttributeError):
        host, pid = "", 0
    try:
        result = subprocess.run(
            ["docker", "exec", "-i", "dy-dashboard-publication-worker-1", "python", "-B", "-", "--probe",
             "--worker-host=" + host, f"--worker-pid={pid}"],
            input=Path(__file__).read_bytes(), capture_output=True, timeout=45, check=True,
        )
        business = json.loads(result.stdout)
        host_checks = {"probe", "disk", "backup", "storage", "laike_login", "laike_probe", "desktop", "laike_capacity"}
        if (set(business) != LABELS.keys() - host_checks
                or any(type(value) is not bool and not (key == "worker" and value is None)
                       for key, value in business.items())):
            raise ValueError("invalid probe")
        risks.update({key: value for key, value in business.items() if value is not None}, probe=False)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
        risks["probe"] = True
    if check_login:
        risks.update(login_checks())
        if os.getenv("DY_DESKTOP_ACCESS") == "1":
            risks["desktop"] = desktop_at_risk()
    try:
        space = shutil.disk_usage(backup_dir)
        dumps = [p.stat() for p in backup_dir.iterdir()
                 if p.match("pre-migrate-*.dump") and not p.is_symlink() and p.is_file()]
        latest = max(dumps, key=lambda info: info.st_mtime, default=None)
        reserve = max(10 * 1024**3, (space.total * 15 + 99) // 100)
        risks["disk"] = space.free < reserve + (latest.st_size * 3 // 2 if latest else 0)
        risks["backup"] = not (latest and latest.st_size and 0 <= time.time() - latest.st_mtime <= 7 * 86400)
        risks["storage"] = False
    except OSError:
        risks["storage"] = True
    return risks


def send(text: str) -> None:
    match = HOOK.fullmatch(os.environ.get("DYDATA_WECOM_WEBHOOK", ""))
    if not match:
        raise ValueError("invalid notification configuration")
    body = json.dumps({"msgtype": "text", "text": {"content": text}}, ensure_ascii=False).encode()
    connection = http.client.HTTPSConnection("qyapi.weixin.qq.com", timeout=5)
    try:
        connection.request("POST", "/cgi-bin/webhook/send?key=" + match[1], body,
                           {"Content-Type": "application/json; charset=utf-8"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError("notification rejected")
        code = json.loads(response.read(4096))["errcode"]
        if type(code) is not int or code != 0:
            raise RuntimeError("notification rejected")
    finally:
        connection.close()


def notify(risks: dict[str, bool], state: Path, now: int) -> None:
    previous = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    if not isinstance(previous, dict) or not all(
        key in LABELS and type(value) is int and value >= 0 for key, value in previous.items()
    ):
        raise ValueError("invalid state")
    updated = previous.copy()
    lines = []
    include_login_action = False
    for key, failed in sorted(risks.items()):
        if failed and (key not in previous or not 0 <= now - previous[key] < COOLDOWN):
            lines.append("告警 " + LABELS[key])
            if key == "laike_login":
                include_login_action = True
            updated[key] = now
        elif not failed and key in previous:
            if key == "laike_probe" and risks.get("laike_login"):
                lines.append("来客登录状态已可检测，仍需重新登录")
                include_login_action = True
            else:
                lines.append("已恢复 " + NAMES[key])
            del updated[key]
    if not lines:
        return
    if include_login_action:
        lines.append("后台入口异常，请使用应急入口 /browser/" if risks.get("desktop") else LAIKE_LOGIN_ACTION)
    stamp = datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).strftime("%m-%d %H:%M")
    with tempfile.NamedTemporaryFile(mode="w", dir=state.parent, delete=False) as tmp:
        json.dump(updated, tmp)
    try:
        send(f"抖音结算中心 · 生产 · {stamp}\n" + "\n".join(lines))
        os.replace(tmp.name, state)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--worker-probe", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--worker-pid", type=int, default=1, help=argparse.SUPPRESS)
    parser.add_argument("--worker-host", default="", help=argparse.SUPPRESS)
    parser.add_argument("--check-login", action="store_true", help="Check the worker's Laike web session")
    parser.add_argument("--notify", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--backups", type=Path, default=Path("/opt/dy-dashboard/logs/backups"))
    args = parser.parse_args()
    if args.worker_probe:
        print(json.dumps(worker_status()))
        return 0
    if args.probe:
        print(json.dumps(database_checks(args.worker_host, args.worker_pid)))
        return 0
    if args.notify:
        import fcntl  # Production Compose host is Linux.
        if not args.state or not args.state.is_absolute():
            parser.error("--notify requires an absolute --state file in a private directory")
        with args.state.with_name(args.state.name + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            risks = collect(args.backups, check_login=args.check_login)
            notify(risks, args.state, int(time.time()))
    else:
        risks = collect(args.backups, check_login=args.check_login)
    output = dict(risks)
    if not risks.get("probe"):
        output.setdefault("worker", None)
    if args.check_login:
        # Null is an unknown observation, never a recovery or a clean login.
        output.setdefault("laike_login", None)
        output.setdefault("laike_probe", None)
    print(json.dumps(output, sort_keys=True))
    return int(any(risks.values()))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("health_watch_failed", file=sys.stderr)
        sys.exit(2)
