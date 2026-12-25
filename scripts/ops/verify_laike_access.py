"""Release checks for the opt-in Laike desktop. No credentials or real grants."""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import sys
from urllib.parse import urlsplit


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def configured(services: dict) -> bool:
    api = services["api"]["environment"]
    browser = services["browser"]["environment"]
    flag = api.get("DY_DESKTOP_ACCESS")
    require(flag in ("0", "1") and flag == browser.get("DY_DESKTOP_ACCESS"),
            "missing or inconsistent desktop configuration")
    if flag == "0":
        return False
    require(api.get("DY_SESSION_COOKIE_SECURE") == "true" and
            api.get("DY_WEB_BASE_URL", "").startswith("https://"), "desktop requires HTTPS")
    mounts = [(name, volume["target"], bool(volume.get("read_only")))
              for name, spec in services.items() for volume in spec.get("volumes", [])
              if volume.get("type") == "volume" and volume.get("source") == "desktop-channel"]
    require(sorted(mounts) == [("api", "/run/dy-desktop", True), ("browser", "/run/dy-desktop", False)],
            "desktop volume must be private to API and browser")
    return True


def request(url: str, path: str, *, method="GET", status=200, headers=None) -> bytes:
    # Only the loopback reverse proxy. Never follow a redirect or send cookies.
    target = urlsplit(url)
    require(target.scheme == "http" and target.hostname in ("localhost", "127.0.0.1", "::1"),
            "expected local HTTP proxy")
    connection = http.client.HTTPConnection(target.hostname, target.port, timeout=4)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        require(response.status == status, f"{path} returned {response.status}, expected {status}")
        if path.endswith(".js"):
            require("javascript" in response.getheader("Content-Type", ""), "expected a JS asset")
        return response.read(8 * 1024 * 1024)
    finally:
        connection.close()


def check_site(url: str) -> None:
    def asset(page: bytes, prefix: bytes) -> bytes:
        match = re.search(rb"\b" + prefix + rb"-[A-Za-z0-9_-]+\.js\b", page)
        require(match is not None, f"missing {prefix.decode()} entry")
        return request(url, "/assets/" + match[0].decode())

    # Old assets can remain after a hotfix. Follow only the live import chain.
    index = asset(request(url, "/admin/sync"), b"index")
    room = asset(index, b"AdminSyncPage")
    require(b"can_open_desktop" in room and "登录抖音来客".encode() in room,
            "desktop action missing from the active sync page")
    require(bool(asset(room, b"rfb")), "missing desktop viewer")
    route = "/api/v1/admin/operations/desktop"
    request(url, route, method="POST", status=401)
    request(url, route + "/connect", status=403, headers={
        "Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url")
    args = parser.parse_args()
    if args.url:
        check_site(args.url)
    else:
        # Never print the resolved Compose document, which contains secrets.
        print(int(configured(json.load(sys.stdin)["services"])))
