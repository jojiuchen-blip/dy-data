"""Single-process, single-use grants for the private merchant desktop."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
import logging
import os
import secrets
from threading import Event, Lock
import time

from fastapi import HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from starlette.requests import HTTPConnection

from dy_api.auth import (
    AuthContext, get_admin_settings, get_cookie_config, verify_session_payload,
)

PATH = "/run/dy-desktop/view.sock"
COOKIE = "__Host-dy-desktop"
GRANT_SECONDS = 30
SESSION_SECONDS = 300
LOG = logging.getLogger("uvicorn.error")


def enabled() -> bool:
    return os.getenv("DY_DESKTOP_ACCESS") == "1" and get_cookie_config().secure


def allowed(actor: AuthContext) -> bool:
    # is_highest_admin is a legacy alias also granted to ordinary global admins.
    return (enabled() and actor.auth_type == "env_admin" and actor.user_id is None
            and actor.can_manage_global_settings and "D10" in actor.page_keys
            and actor.username == get_admin_settings().username)


def trusted(connection: HTTPConnection, origin: str | None) -> bool:
    return bool(origin and connection.headers.getlist("origin") == [origin]
                and connection.headers.get("sec-fetch-site", "same-origin") == "same-origin"
                and not connection.url.query)


def _key(connection: HTTPConnection) -> bytes:
    token = connection.cookies.get(get_cookie_config().name, "")
    return sha256(token.encode()).digest()


@dataclass
class Grant:
    owner: bytes
    digest: bytes
    expires: float
    audit_id: str = field(default_factory=lambda: secrets.token_hex(8))
    revoked: Event = field(default_factory=Event)


class DesktopAccess:
    """At most one outstanding grant and one live session, never persisted."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.pending: Grant | None = None
        self.active: Grant | None = None

    def issue(self, request: Request, response: Response) -> str:
        ticket = secrets.token_urlsafe(32)
        grant = Grant(_key(request), sha256(ticket.encode()).digest(), time.monotonic() + GRANT_SECONDS)
        with self.lock:
            if self.active is not None:
                raise HTTPException(409, "Desktop in use")
            self.pending = grant
        response.headers["Cache-Control"] = "no-store"
        response.set_cookie(COOKIE, ticket, max_age=GRANT_SECONDS, path="/",
                            secure=True, httponly=True, samesite="strict")
        return grant.audit_id

    def consume(self, ws: WebSocket) -> Grant | None:
        digest = sha256(ws.cookies.get(COOKIE, "").encode()).digest()
        owner = _key(ws)
        with self.lock:
            grant = self.pending
            if (grant is None or self.active or grant.expires <= time.monotonic()
                    or grant.owner != owner or not secrets.compare_digest(grant.digest, digest)):
                return None
            self.pending = None
            self.active = grant
            return grant

    def revoke(self, request: Request) -> None:
        owner = _key(request)
        with self.lock:
            if self.pending and self.pending.owner == owner:
                self.pending = None
            if self.active and self.active.owner == owner:
                self.active.revoked.set()

    async def connect(self, ws: WebSocket, origin: str | None) -> None:
        if not enabled() or not trusted(ws, origin):
            await ws.close(code=1008)
            return
        try:
            session = verify_session_payload(ws.cookies.get(get_cookie_config().name))
        except (UnicodeError, ValueError):
            session = None
        if (not session or session.get("auth_type") != "env_admin"
                or session["sub"] != get_admin_settings().username or session["exp"] <= time.time()):
            await ws.close(code=1008)
            return
        grant = self.consume(ws)
        if grant is None:
            await ws.close(code=1008)
            return

        writer = None
        code = 1011
        try:
            async with asyncio.timeout(6):
                reader, writer = await asyncio.open_unix_connection(PATH)
                # Busy/exporting or missing display must never look like a connected desktop.
                protocol = await reader.readexactly(12)
                if (not protocol.startswith(b"RFB ") or grant.revoked.is_set()
                        or session["exp"] <= time.time() or grant.expires <= time.monotonic()):
                    return
                await ws.accept()
                await ws.send_bytes(protocol)
            LOG.info("desktop_connected actor=env_admin audit=%s", grant.audit_id)
            code = await _relay(ws, reader, writer, grant, session["exp"])
        except (OSError, TimeoutError, asyncio.IncompleteReadError, WebSocketDisconnect):
            pass
        finally:
            if writer:
                writer.close()
            with self.lock:
                self.active = None
            LOG.info("desktop_closed audit=%s code=%s", grant.audit_id, code)
            try:
                await ws.close(code=code)
            except (RuntimeError, OSError, WebSocketDisconnect):
                pass


async def _relay(ws: WebSocket, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 grant: Grant, session_expiry: int) -> int:
    async def receive() -> int:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return 1000
            data = message.get("bytes")
            if not data or len(data) > 65536:
                return 1008
            writer.write(data)
            await writer.drain()

    async def send() -> int:
        while data := await reader.read(65536):
            await ws.send_bytes(data)
        return 1000

    async def expiry() -> int:
        deadline = time.monotonic() + SESSION_SECONDS
        while not grant.revoked.is_set():
            remaining = min(deadline - time.monotonic(), session_expiry - time.time())
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.5, remaining))
        return 1008

    tasks = [asyncio.create_task(coro()) for coro in (receive, send, expiry)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(iter(done)).result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
