from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/api"))

from apps.api.dy_api.models import AccountPermissionAuditLog, User
from apps.cli.src.dydata_cli.environments import TEST_ENVIRONMENT
from dy_api import desktop
from dy_api.auth import hash_password_pbkdf2
from dy_api.main import create_app
from dy_api.routes._data import get_session_dependency

ORIGIN = TEST_ENVIRONMENT.web_url
HEADERS = {"origin": ORIGIN, "sec-fetch-site": "same-origin"}
URL = "/api/v1/admin/operations/desktop"
WS = ORIGIN.replace("https://", "wss://") + URL + "/connect"


@pytest.fixture
def client(monkeypatch, db_session):
    monkeypatch.setenv("DY_API_TEST_MODE", "true")
    monkeypatch.setenv("DY_SESSION_COOKIE_SECURE", "true")
    monkeypatch.setenv("DY_SUPER_ADMIN_USERNAME", "operator")
    monkeypatch.setenv("DY_TEST_ADMIN_PASSWORD", "fixture")
    monkeypatch.setenv("DY_DESKTOP_ACCESS", "1")
    monkeypatch.setenv("DY_WEB_BASE_URL", ORIGIN)
    app = create_app()
    app.dependency_overrides[get_session_dependency] = lambda: db_session
    with TestClient(app, base_url=ORIGIN) as browser:
        yield browser


def login(client, username="operator"):
    response = client.post("/api/v1/auth/login", json={"username": username, "password": "fixture"})
    assert response.status_code == 200


def rejected(client, headers=HEADERS):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WS, headers=headers):
            pytest.fail("unexpected desktop connection")


def test_only_configured_web_admin_can_open_desktop(client, db_session, monkeypatch):
    assert client.post(URL, headers=HEADERS).status_code == 401
    rejected(client)
    for index, scope in enumerate(("all", "specified")):
        username = f"account-{index}"
        db_session.add(User(user_id=username, username=username, display_name=username, role="admin",
                            status="active", is_initialized=True, store_scope_mode=scope,
                            password_hash=hash_password_pbkdf2("fixture")))
        db_session.commit()
        login(client, username)
        assert client.post(URL, headers=HEADERS).status_code == 403
        rejected(client)
        if scope == "all":
            assert not client.get("/api/v1/admin/operations/overview").json()["data"]["can_open_desktop"]
    login(client)
    assert client.get("/api/v1/admin/operations/overview").json()["data"]["can_open_desktop"]
    for headers in ({}, {"origin": "https://other.test"}, {**HEADERS, "sec-fetch-site": "cross-site"}):
        assert client.post(URL, headers=headers).status_code == 403
    monkeypatch.delenv("DY_DESKTOP_ACCESS")
    assert client.post(URL, headers=HEADERS).status_code == 403
    assert not client.get("/api/v1/admin/operations/overview").json()["data"]["can_open_desktop"]
    assert not db_session.scalar(select(AccountPermissionAuditLog).filter_by(action="desktop_grant"))


def test_grant_is_private_one_use_and_bound_to_exact_session(client, db_session, monkeypatch):
    login(client)
    response = client.post(URL, headers=HEADERS)
    assert response.status_code == 200 and response.json()["data"] == {"duration_seconds": 300}
    assert response.headers["cache-control"] == "no-store"
    assert all(s in response.headers["set-cookie"] for s in ("Secure", "HttpOnly", "SameSite=strict", "Max-Age=30"))
    row = db_session.scalars(select(AccountPermissionAuditLog).filter_by(action="desktop_grant")).one()
    assert row.actor_username == "operator" and row.after_json.keys() == {"reference"}
    assert client.cookies[desktop.COOKIE] not in str(row.after_json) + response.text
    rejected(client, {"origin": "https://other.test"})
    login(client)
    rejected(client)
    client.post(URL, headers=HEADERS)
    client.app.state.desktop_access.pending.expires = 0
    rejected(client)
    assert client.post(URL, headers=HEADERS).status_code == 200
    client.post("/api/v1/auth/logout")
    assert client.app.state.desktop_access.pending is None
    login(client)
    assert client.post(URL, headers=HEADERS).status_code == 200
    upstream = AsyncMock(side_effect=OSError("unavailable"))
    monkeypatch.setattr(asyncio, "open_unix_connection", upstream, raising=False)
    rejected(client)
    rejected(client)
    upstream.assert_awaited_once_with(desktop.PATH)
    assert client.app.state.desktop_access.active is None


@pytest.mark.parametrize("end", ["logout", "expired", "text"])
def test_real_websocket_forwards_only_binary_and_revokes(client, monkeypatch, end):
    async def connect(path):
        assert path == desktop.PATH
        reader = asyncio.StreamReader()
        reader.feed_data(b"RFB 003.008\n")
        class Writer:
            def write(self, data):
                reader.feed_data(data)
            async def drain(self):
                pass
            def close(self):
                reader.feed_eof()
        return reader, Writer()

    monkeypatch.setattr(asyncio, "open_unix_connection", connect, raising=False)
    if end == "expired":
        monkeypatch.setattr(desktop, "SESSION_SECONDS", 0.3)
    login(client)
    assert client.post(URL, headers=HEADERS).status_code == 200
    with client.websocket_connect(WS, headers=HEADERS) as ws:
        assert ws.receive_bytes() == b"RFB 003.008\n"
        ws.send_bytes(b"frame")
        assert ws.receive_bytes() == b"frame"
        if end == "logout":
            assert client.post(URL, headers=HEADERS).status_code == 409
            rejected(client)
            client.post("/api/v1/auth/logout")
        elif end == "text":
            ws.send_text("not-rfb")
        assert ws.receive()["code"] == 1008
    assert client.app.state.desktop_access.active is None
    rejected(client)
