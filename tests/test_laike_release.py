from pathlib import Path
import subprocess

import pytest
import yaml

from scripts.ops import health_watch, verify_laike_access as gate


ROOT = Path(__file__).resolve().parents[1]


def _services():
    return {
        "api": {"environment": {"DY_DESKTOP_ACCESS": "1", "DY_SESSION_COOKIE_SECURE": "true",
                                "DY_WEB_BASE_URL": "https://example.test"}},
        "browser": {"environment": {"DY_DESKTOP_ACCESS": "1"}},
    }


def test_standard_compose_opt_in_and_release_checks():
    doc = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text(encoding="utf-8"))
    owners = {name: [m for m in service.get("volumes", []) if isinstance(m, str) and
                     m.startswith("desktop-channel:")] for name, service in doc["services"].items()}
    assert {k: v for k, v in owners.items() if v} == {
        "api": ["desktop-channel:/run/dy-desktop:ro"], "browser": ["desktop-channel:/run/dy-desktop"]}
    assert "desktop-channel" in doc["volumes"]
    for name in ("api", "browser"):
        assert doc["services"][name]["environment"]["DY_DESKTOP_ACCESS"] == "${DY_DESKTOP_ACCESS:-0}"
    release = (ROOT / "deploy/tencent/deploy.sh").read_text(encoding="utf-8")
    assert release.index("verify_laike_access.py)") < release.index("compose build --progress")
    assert release.index("force-recreate proxy") < release.index("verify_laike_access.py --url") < release.index("deployment complete")
    assert "import LOGIN_PROBE_TARGET" in release and "import priority_day_states" in release


def test_missing_config_or_third_volume_reader_rejects_deploy():
    services = _services()
    for service, spec in services.items():
        spec["volumes"] = [dict(type="volume", source="desktop-channel", target="/run/dy-desktop",
                                read_only=service == "api")]
    assert gate.configured(services)
    services["worker"] = services["api"]
    with pytest.raises(ValueError):
        gate.configured(services)
    del services["worker"]
    services["browser"]["environment"].clear()
    with pytest.raises(ValueError):
        gate.configured(services)
    for spec in services.values():
        spec["environment"]["DY_DESKTOP_ACCESS"] = "0"
    assert not gate.configured(services)


def test_only_active_assets_and_anonymous_rejections_count(monkeypatch):
    assets = {
        "/admin/sync": b'<script src="/assets/index-new.js">',
        "/assets/index-new.js": b'import("./AdminSyncPage-current.js")',
        "/assets/AdminSyncPage-old.js": '登录抖音来客 can_open_desktop rfb-old.js'.encode(),
        "/assets/AdminSyncPage-current.js": b"room",
        "/assets/rfb-old.js": b"viewer",
    }
    calls = []

    def request(url, path, **kwargs):
        calls.append((path, kwargs))
        return assets.get(path, b"")

    monkeypatch.setattr(gate, "request", request)
    with pytest.raises(ValueError, match="desktop action missing"):
        gate.check_site("http://localhost")
    assets["/assets/AdminSyncPage-current.js"] = assets["/assets/AdminSyncPage-old.js"]
    gate.check_site("http://localhost")
    assert calls[-2][1] == {"method": "POST", "status": 401}
    assert calls[-1][1]["status"] == 403
    assert "Cookie" not in calls[-1][1]["headers"]


def test_real_dashboard_build_if_available(monkeypatch):
    dist = ROOT / "apps/web/dist"
    if not (dist / "index.html").is_file():
        pytest.skip("separate frontend build job")

    def read_bundle(url, path, **kwargs):
        if path.startswith("/api/"):
            return b""
        return (dist / ("index.html" if path == "/admin/sync" else path.lstrip("/"))).read_bytes()

    monkeypatch.setattr(gate, "request", read_bundle)
    gate.check_site("http://localhost")


def test_desktop_alert_survives_lost_worker_and_keeps_emergency_path(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "unavailable")

    monkeypatch.setattr(health_watch.subprocess, "run", fail)
    monkeypatch.setattr(health_watch, "login_checks", lambda: {"laike_login": True, "laike_probe": False})
    monkeypatch.delenv("DY_DESKTOP_ACCESS", raising=False)
    assert "desktop" not in health_watch.collect(tmp_path, check_login=True)
    monkeypatch.setenv("DY_DESKTOP_ACCESS", "1")
    risks = health_watch.collect(tmp_path, check_login=True)
    assert risks["desktop"] and risks["laike_login"] and not risks["laike_probe"]
    sent = []
    monkeypatch.setattr(health_watch, "send", sent.append)
    state = tmp_path / "state"
    health_watch.notify(risks, state, 0)
    health_watch.notify(risks, state, 1)
    assert len(sent) == 1 and "/browser/" in sent[0] and "/admin/sync" not in sent[0]
    health_watch.notify({"desktop": False}, state, 2)
    assert "已恢复 看板来客登录入口" in sent[1]
