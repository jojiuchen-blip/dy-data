"""Check the worker's Laike web session without exporting or reusing an operator's tab."""

from __future__ import annotations

import os
import re
import secrets
import time
from typing import Any, TextIO
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from apps.worker.browser_exports import active_marker
from apps.worker.browser_exports.backend_aweme import (
    BACKEND_AWEME_BIND_LIST_PATH,
    DEFAULT_EXPORT_URL,
    is_login_required,
    resolve_playwright_cdp_url,
)

MANAGEMENT_PATH = "/p/liteapp/bc_manage"
CHALLENGE = re.compile(r"安全验证|安全检查|滑块|请填写验证码|captcha|verify.{0,30}human|security check", re.I)
POLL_MS = 500
OBSERVATION_SECONDS = 20


def _trusted(url: str, host: str = "life.douyin.com") -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.netloc.lower() in {host, host + ":443"}


def _binding_list_ok(response: Any) -> bool:
    if response is None or response.status != 200 or not _trusted(response.url):
        return False
    if urlparse(response.url).path.rstrip("/") != BACKEND_AWEME_BIND_LIST_PATH:
        return False
    try:
        data = response.json()
    except (ValueError, PlaywrightError):
        return False
    return (isinstance(data, dict) and str(data.get("status_code", 0)) == "0"
            and type(data.get("Total")) is int and data["Total"] >= 0
            and isinstance(data.get("integration_info"), list))


def _page_state(page: Any, listing_ok: bool) -> str:
    url = page.url
    if not any(_trusted(url, host) for host in ("life.douyin.com", "passport.douyin.com", "sso.douyin.com")):
        return "unknown"
    text = page.locator("body").inner_text(timeout=1500)
    if page.url != url or CHALLENGE.search(text):
        return "unknown"
    # A passport/SSO hop can finish automatically. Require an actual prompt
    # there, or a stable login route on the merchant site.
    if is_login_required(url if _trusted(url) else "", text):
        return "login_required"
    if listing_ok and _trusted(url) and urlparse(url).path.rstrip("/") == MANAGEMENT_PATH:
        selector = os.getenv("BACKEND_AWEME_EXPORT_SELECTOR")
        control = (page.locator(selector) if selector else
                   page.get_by_text(os.getenv("BACKEND_AWEME_EXPORT_TEXT", "导出数据"), exact=True))
        if control.first.is_visible() and page.url == url:
            return "authenticated"
    return "unknown"


def _observe(page: Any, target_url: str) -> str:
    listing_ok = False

    def observe_list(request: Any) -> None:
        nonlocal listing_ok
        if _trusted(request.url) and urlparse(request.url).path.rstrip("/") == BACKEND_AWEME_BIND_LIST_PATH:
            listing_ok = _binding_list_ok(request.response())

    page.on("requestfinished", observe_list)
    try:
        response = page.goto(target_url, wait_until="commit", timeout=8000)
        if response is None or response.status >= 400:
            return "unknown"
        # The login SPA can navigate twice. Keep the same tab alive long
        # enough to confirm the final page even on a busy collection host.
        deadline = time.monotonic() + OBSERVATION_SECONDS
        previous = "unknown"
        samples = 0
        while time.monotonic() < deadline:
            if active_marker.FIXED_BROWSER_EXPORT_ACTIVE_FILE.exists():
                return "busy"
            try:
                current = _page_state(page, listing_ok)
            except PlaywrightError:
                # SPA redirects can destroy the execution context between reads.
                current = "unknown"
            samples = samples + 1 if current == previous else 1
            if current == "login_required" and samples >= 5:
                return current
            if current == "authenticated" and samples >= 2:
                return current
            previous = current
            page.wait_for_timeout(POLL_MS)
        return "unknown"
    finally:
        page.remove_listener("requestfinished", observe_list)


def _inspect_browser(browser: Any, target_url: str, marker: TextIO) -> str:
    if not browser.contexts:
        return "unknown"
    # Prefer a hidden target tied to this CDP session. Some headed Chromium
    # versions expose it as "other", which Playwright cannot control as a Page.
    session = browser.new_browser_cdp_session()
    blank = "about:blank#" + secrets.token_hex(16)
    target = None
    try:
        with browser.contexts[0].expect_page(lambda page: page.url == blank, timeout=5000) as opened:
            target = session.send("Target.createTarget", {"url": blank, "background": True, "hidden": True})
            info = session.send("Target.getTargetInfo", target)["targetInfo"]
            if info["type"] == "other":
                # Replace only our own blank target. Never navigate a shared
                # tab or take focus from an operator completing a login.
                session.send("Target.closeTarget", target)
                target = None
                blank = "about:blank#" + secrets.token_hex(16)
                target = session.send("Target.createTarget", {"url": blank, "background": True})
        marker.write(target["targetId"])
        marker.flush()
        # Publish identity before navigation, then yield to any export that
        # started while we were connecting. Never acquire the export marker.
        if active_marker.FIXED_BROWSER_EXPORT_ACTIVE_FILE.exists():
            return "busy"
        return _observe(opened.value, target_url)
    finally:
        try:
            if target:
                session.send("Target.closeTarget", target)
        finally:
            session.detach()
            marker.truncate(0)


def check_login() -> str:
    if active_marker.FIXED_BROWSER_EXPORT_ACTIVE_FILE.exists():
        return "busy"
    cdp_url = os.getenv("BROWSER_CDP_URL", "").strip()
    target_url = os.getenv("BACKEND_AWEME_EXPORT_URL", DEFAULT_EXPORT_URL)
    target = urlparse(target_url)
    if not cdp_url or not _trusted(target_url) or target.path.rstrip("/") not in ("", MANAGEMENT_PATH):
        return "unknown"
    if not target.path.rstrip("/"):
        target_url = target._replace(path=MANAGEMENT_PATH).geturl()

    import fcntl  # The scheduler container is Linux.

    with active_marker.LOGIN_PROBE_TARGET.open("a+", encoding="ascii") as marker:
        try:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
        marker.truncate(0)
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(resolve_playwright_cdp_url(cdp_url), timeout=5000)
            return _inspect_browser(browser, target_url, marker)


if __name__ == "__main__":
    # Bound discovery separately from the normal export's startup allowance.
    os.environ["BROWSER_CDP_READY_TIMEOUT_SECONDS"] = "0"
    try:
        result = check_login()
    except Exception:
        # Never propagate exceptions containing URLs, page text or credentials.
        result = "unknown"
    print(result)
