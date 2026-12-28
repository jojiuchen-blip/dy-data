"""No real network, business writes or delivery credentials."""

import json
from types import SimpleNamespace

import pytest

from scripts.ops import health_watch as watch


def test_recovery_waiting_for_a_slot_does_not_clear_failed_day_alert():
    days = (1, 2, 3)
    states = {day: SimpleNamespace(state="success") for day in days}
    states[3].state = "incomplete"
    assert not watch.daily_at_risk(days, states)
    states[1].state = "incomplete"
    assert watch.daily_at_risk(days, states)
    states[1].state, states[3].state = "success", "failed"
    assert watch.daily_at_risk(days, states)


def test_roster_evidence_is_independent_of_fallback_jobs_and_uses_shanghai_cutoff(db_session):
    from datetime import datetime, timedelta
    from apps.api.dy_api.models import (
        AccountQualificationObservation as Observation, AccountQualificationSnapshot as Snapshot,
        AccountQualificationVersion as Version,
    )
    from apps.worker.sale_identity import DAILY_ROSTER_SOURCE, daily_roster_id

    now = datetime.fromisoformat("2026-10-31T18:00:00+00:00")
    yesterday = (now - timedelta(hours=3)).date()
    observed = now - timedelta(hours=3)
    db_session.add(Snapshot(content_sha256="s", records_json=[{}], record_count=1, policy_version="v1"))
    db_session.flush()
    for key, source in ((daily_roster_id(yesterday), DAILY_ROSTER_SOURCE), ("last", "backend_workbook")):
        db_session.add(Observation(observation_id=key, source_run_id="run", source_type=source,
                                   started_at=observed, ended_at=observed, state="success",
                                   complete=True, content_sha256="s"))
    db_session.flush()
    assert watch.roster_checks(db_session, now - timedelta(seconds=1)) == {
        "daily_roster": False, "month_roster": False,
    }
    assert watch.roster_checks(db_session, now) == {"daily_roster": True, "month_roster": True}
    version = Version(version_id="month", business_month="2026-10", cutoff_at=now - timedelta(hours=2),
                      observation_id="last", content_sha256="s", policy_version="v1", frozen_at=now)
    db_session.add(version)
    db_session.flush()
    assert watch.roster_checks(db_session, now) == {"daily_roster": True, "month_roster": False}
    version.policy_version = "unrelated"
    db_session.flush()
    assert watch.roster_checks(db_session, now)["month_roster"]


def test_worker_heartbeat_excludes_concurrent_maintenance_and_child_processes(db_session):
    from datetime import datetime, timezone

    from apps.api.dy_api.models import ComponentHeartbeat

    for identity, second, status in (
        ("worker-resource-monitor-primary-1-main", 5, "healthy"),
        ("worker-resource-monitor-primary-7-main", 6, "draining"),
        ("worker-resource-monitor-once-1-once", 7, "draining"),
        ("child", 8, "unhealthy"),
    ):
        beat = datetime(2026, 12, 12, 15, 0, second, tzinfo=timezone.utc)
        db_session.add(ComponentHeartbeat(component_instance_id=identity, component_type="worker",
                                          started_at=beat, last_heartbeat_at=beat, status=status))
    db_session.flush()
    assert watch.latest_heartbeat(db_session, "worker", "primary").status == "healthy"
    assert watch.latest_heartbeat(db_session, "worker", "primary", 7).status == "draining"
    assert watch.latest_heartbeat(db_session, "worker", "primary", 0) is None
    assert watch.latest_heartbeat(db_session, "worker", "once").status == "draining"
    assert watch.latest_heartbeat(db_session, "worker", "missing") is None
    assert watch.latest_heartbeat(db_session, "worker", "%") is None


def test_cooldown_unknown_recovery_and_failed_delivery(tmp_path, monkeypatch):
    state = tmp_path / "watch.json"
    sent = []
    monkeypatch.setattr(watch, "send", sent.append)
    watch.notify({"browser": True, "daily": True}, state, 100)
    watch.notify({"browser": True, "daily": True}, state, 101)
    assert len(sent) == 1 and "浏览器心跳" in sent[0] and "日批" in sent[0]
    watch.notify({"probe": True}, state, 102)
    assert len(sent) == 2 and "已恢复" not in sent[-1]
    assert json.loads(state.read_text()) == {"browser": 100, "daily": 100, "probe": 102}
    watch.notify({"probe": False, "browser": False, "daily": True}, state, 103)
    assert "已恢复 浏览器心跳" in sent[-1] and "日批" not in sent[-1]
    before = state.read_bytes()

    def rejected(_):
        raise RuntimeError("not delivered")

    monkeypatch.setattr(watch, "send", rejected)
    with pytest.raises(RuntimeError):
        watch.notify({"daily": True}, state, 100 + watch.COOLDOWN)
    assert state.read_bytes() == before
    monkeypatch.setattr(watch, "send", sent.append)
    watch.notify({"daily": True}, state, 101 + watch.COOLDOWN)
    assert len(sent) == 4 and "日批" in sent[-1]


def test_probe_failure_does_not_clear_business_alerts_or_send_by_default(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(watch.sys, "argv", ["health_watch", "--backups", str(tmp_path)])
    monkeypatch.setattr(watch.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=b"{}", returncode=0))
    monkeypatch.setattr(watch, "send", lambda *_: pytest.fail("dry run sent a message"))
    assert watch.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["probe"] and result["backup"] and "browser" not in result
    assert not list(tmp_path.iterdir())


def test_laike_alert_survives_busy_unknown_and_failed_delivery(monkeypatch, tmp_path):
    state = tmp_path / "watch.json"
    sent = []
    monkeypatch.setattr(watch, "send", sent.append)
    outcomes = iter([b"login_required\n", b"login_required", b"busy", b"unknown",
                     b"private-url-or-credentials", b"authenticated", b"authenticated"])

    def run(command, *, input, capture_output, timeout, check):
        assert command[0:4] == ["docker", "exec", "-i", "dy-dashboard-worker-1"]
        assert command[-3:] == ["python", "-B", "-"]
        assert b"def check_login()" in input and b"DYDATA_WECOM_WEBHOOK" not in input
        assert check and capture_output and timeout <= 45
        return SimpleNamespace(stdout=next(outcomes))

    monkeypatch.setattr(watch.subprocess, "run", run)
    for now in range(5):
        watch.notify(watch.login_checks(), state, now)
    assert len(sent) == 2
    assert "重新登录" in sent[0] and "最高管理员" in sent[0] and "登录抖音来客" in sent[0]
    assert sent[0].index("https://dy-business-engine.com/admin/sync") < sent[0].index("/browser/")
    assert "无法确认" in sent[1] and "已恢复" not in sent[1]
    assert "private" not in "".join(sent) + state.read_text()
    assert json.loads(state.read_text()) == {"laike_login": 0, "laike_probe": 3}

    def fail(_):
        raise RuntimeError("not delivered")

    monkeypatch.setattr(watch, "send", fail)
    with pytest.raises(RuntimeError):
        watch.notify(watch.login_checks(), state, 5)
    assert "laike_login" in json.loads(state.read_text())
    monkeypatch.setattr(watch, "send", sent.append)
    watch.notify(watch.login_checks(), state, 6)
    assert "已恢复 来客网页登录" in sent[-1] and "正式采集" in sent[-1]
    assert "/admin/sync" not in sent[-1]
    assert json.loads(state.read_text()) == {}


def test_login_check_is_opt_in_and_independent_of_publisher(monkeypatch, tmp_path, capsys):
    results = iter([b"busy", b"login_required"])

    def run(command, **kwargs):
        if "dy-dashboard-worker-1" in command and "--worker-probe" not in command:
            return SimpleNamespace(stdout=next(results))
        raise watch.subprocess.TimeoutExpired(command, 5)

    monkeypatch.setattr(watch.subprocess, "run", run)
    monkeypatch.setattr(watch, "send", lambda *_: pytest.fail("dry run sent a message"))
    monkeypatch.setattr(watch.sys, "argv", ["health_watch", "--backups", str(tmp_path)])
    assert watch.main() == 1
    assert "laike_login" not in json.loads(capsys.readouterr().out)
    watch.sys.argv.append("--check-login")
    assert watch.main() == 1
    output = json.loads(capsys.readouterr().out)
    assert output["laike_login"] is None and output["laike_probe"] is None
    assert watch.main() == 1
    output = json.loads(capsys.readouterr().out)
    assert output["probe"] and output["laike_login"] and not output["laike_probe"]


def test_probe_recovery_while_logged_out_does_not_announce_login_recovery(monkeypatch, tmp_path):
    sent = []
    state = tmp_path / "watch.json"
    monkeypatch.setattr(watch, "send", sent.append)
    watch.notify({"laike_login": True}, state, 0)
    watch.notify({"laike_probe": True}, state, 1)
    watch.notify({"laike_probe": False, "laike_login": True}, state, 2)
    assert "仍需重新登录" in sent[-1] and "已恢复" not in sent[-1]
    assert "https://dy-business-engine.com/admin/sync" in sent[-1]
    assert json.loads(state.read_text()) == {"laike_login": 0}
    watch.notify({"laike_probe": True}, state, 3)
    watch.notify({"laike_probe": False, "laike_login": True}, state, watch.COOLDOWN)
    assert sent[-1].count("/admin/sync") == 1


def test_worker_timeout_does_not_change_other_health_results(monkeypatch, tmp_path):
    business = {key: False for key in watch.LABELS
                if key not in {"probe", "storage", "backup", "disk", "laike_login", "laike_probe", "desktop", "laike_capacity"}}

    def run(command, **kwargs):
        if "dy-dashboard-publication-worker-1" in command:
            return SimpleNamespace(stdout=json.dumps(business).encode())
        raise watch.subprocess.TimeoutExpired(command, 42)

    monkeypatch.setattr(watch.subprocess, "run", run)
    result = watch.collect(tmp_path, check_login=True)
    assert not result["probe"] and not result["browser"] and not result["daily_roster"]
    assert result["laike_probe"] and "laike_login" not in result


@pytest.mark.parametrize(("seconds", "second", "expected"), [
    (12, b"login_required", {"laike_login": True, "laike_probe": False}),
    (14, b"authenticated", {"laike_login": False, "laike_probe": False}),
    (12, b"busy", {}),
    (16, b"unknown", {"laike_probe": True}),
    (17, None, {"laike_probe": True}),
    (1, None, {"laike_probe": True}),
])
def test_only_slow_indeterminate_observation_gets_one_bounded_retry(monkeypatch, seconds, second, expected):
    times = iter([100, 100 + seconds])
    results = iter([b"unknown"] if second is None else [b"unknown", second])
    monkeypatch.setattr(watch, "time", SimpleNamespace(monotonic=times.__next__))
    monkeypatch.setattr(watch, "_login_status", results.__next__)
    assert watch.login_checks() == expected
    assert not list(results)


@pytest.mark.parametrize("status,body", [(200, b'{"errcode":0}'), (302, b'{"errcode":0}'),
                                          (200, b'{"errcode":93000}'), (200, b'{"errcode":false}')])
def test_wecom_requires_success_and_never_follows_redirects(status, body, monkeypatch):
    calls = []

    class Connection:
        def __init__(self, host, timeout):
            assert (host, timeout) == ("qyapi.weixin.qq.com", 5)

        def request(self, method, path, data, headers):
            calls.append((method, json.loads(data)))
            assert path == "/cgi-bin/webhook/send?key=synthetic"

        def getresponse(self):
            return SimpleNamespace(status=status, read=lambda limit: body)

        def close(self):
            pass

    monkeypatch.setattr(watch.http.client, "HTTPSConnection", Connection)
    monkeypatch.setenv("DYDATA_WECOM_WEBHOOK", "https://example.invalid/?key=synthetic")
    with pytest.raises(ValueError, match="invalid notification"):
        watch.send("测试")
    monkeypatch.setenv("DYDATA_WECOM_WEBHOOK", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=synthetic")
    if status == 200 and body == b'{"errcode":0}':
        watch.send("测试")
    else:
        with pytest.raises(RuntimeError, match="rejected"):
            watch.send("测试")
    assert calls == [("POST", {"msgtype": "text", "text": {"content": "测试"}})]


def test_saturated_day_is_unknown_even_when_neighbors_can_be_read(monkeypatch):
    from datetime import date
    from apps.worker import priority_scheduler as scheduler

    first, second = date(2026, 12, 10), date(2026, 12, 11)
    calls = []

    def rows(session, *, lower_date, upper_date, limit):
        calls.append((lower_date, upper_date))
        assert limit == scheduler.MAX_PRIORITY_ROWS
        return [SimpleNamespace(business_date=first)] * limit if lower_date == first else []

    monkeypatch.setattr(scheduler, "_all_priority_rows", rows)
    states = dict(scheduler.priority_day_states(None, (first, second)))
    assert list(states) == [second]
    assert calls == [(first, second), (first, first), (second, second)]
    assert watch.daily_at_risk((first, second), states)


@pytest.mark.parametrize("state,reason", [
    ("protected", "awaiting_recovery_window"),
    ("recovering", "recovery_window_complete"),
    ("recovering", "stabilizing_after_recovery"),
])
def test_startup_gate_is_unknown_only_for_fresh_recovery_samples(state, reason):
    from datetime import datetime, timezone, timedelta

    now = datetime.now(timezone.utc)
    record = SimpleNamespace(status="draining", started_at=now - timedelta(minutes=6),
                             last_heartbeat_at=now - timedelta(seconds=4),
                             activity_json={"resource_guard": {"state": state, "reasons": [reason]}})
    assert watch.heartbeat_risk("worker", record, now, 300) is None
    assert watch.heartbeat_risk("browser", record, now, 120)
    assert watch.heartbeat_risk("worker", record, now + timedelta(seconds=301), 300)
    record.started_at = now - timedelta(minutes=16)
    assert watch.heartbeat_risk("worker", record, now, 300)
    record.started_at = now - timedelta(minutes=6)
    record.activity_json["resource_guard"]["reasons"] = ["pressure_reappeared"]
    assert watch.heartbeat_risk("worker", record, now, 300)
    record.status = "healthy"
    assert not watch.heartbeat_risk("worker", record, now, 300)


def test_worker_warmup_does_not_clear_an_existing_alert(monkeypatch, tmp_path):
    business = {key: False for key in watch.LABELS
                if key not in {"probe", "storage", "backup", "disk", "laike_login", "laike_probe", "desktop", "laike_capacity"}}
    business["worker"] = None
    monkeypatch.setattr(watch.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(stdout=json.dumps(business).encode(), returncode=0))
    sent = []
    monkeypatch.setattr(watch, "send", sent.append)
    filename = tmp_path / "state"
    watch.notify({"worker": True}, filename, 1)
    risks = watch.collect(tmp_path)
    assert "worker" not in risks and not risks["probe"]
    watch.notify(risks, filename, 2)
    assert json.loads(filename.read_text())["worker"] == 1
    assert not any("已恢复 采集服务心跳" in text for text in sent)


def test_worker_status_handles_init_transient_processes_and_capacity(monkeypatch, tmp_path):
    monkeypatch.setenv("BROWSER_EXPORT_ARTIFACT_DIR", str(tmp_path))
    for pid, args in (
        (1, [b"docker-init", b"--", b"python", b"-m", b"apps.worker.scheduler"]),
        (7, [b"python", b"-m", b"apps.worker.scheduler"]),
        (24, [b"python", b"-m", b"apps.worker.laike_close.daily"]),
    ):
        proc = tmp_path / str(pid)
        proc.mkdir()
        (proc / "cmdline").write_bytes(bytes(1).join(args))
    assert watch.worker_status(tmp_path) == {"host": watch.socket.gethostname(), "pid": 7, "capacity": False}
    (tmp_path / ".laike-export-capacity").touch()
    assert watch.worker_status(tmp_path)["capacity"] is True
    (tmp_path / "7" / "cmdline").unlink()
    assert watch.worker_status(tmp_path)["pid"] == 0
    monkeypatch.delenv("BROWSER_EXPORT_ARTIFACT_DIR")
    assert watch.worker_status(tmp_path)["capacity"] is None


def test_capacity_survives_probe_failure_and_stays_independent_of_login(monkeypatch, tmp_path):
    samples = iter([True, True, None, False])

    def run(command, **kwargs):
        if "--worker-probe" in command:
            data = {"host": "production", "pid": 7, "capacity": next(samples)}
            return SimpleNamespace(stdout=json.dumps(data).encode())
        assert "--worker-pid=7" in command and "--worker-host=production" in command
        raise watch.subprocess.TimeoutExpired(command, 45)

    monkeypatch.setattr(watch.subprocess, "run", run)
    sent = []
    monkeypatch.setattr(watch, "send", sent.append)
    path = tmp_path / "alerts"
    for time in range(4):
        risks = watch.collect(tmp_path)
        assert risks["probe"] and "laike_login" not in risks
        watch.notify(risks, path, time)
        if time == 2:
            assert "laike_capacity" not in risks and "laike_capacity" in json.loads(path.read_text())
    assert len(sent) == 2 and "100 个待下载文件" in sent[0] and "已恢复 来客报表导出额度" in sent[1]
