"""Synthetic Laike pages only. Never connect to a configured browser."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from playwright.sync_api import Error as PlaywrightError

from apps.worker.browser_exports import active_marker, backend_aweme, login_probe as probe


ORIGIN = "https://life.douyin.com"
MANAGE = ORIGIN + probe.MANAGEMENT_PATH
LIST = ORIGIN + probe.BACKEND_AWEME_BIND_LIST_PATH


@pytest.fixture
def page(monkeypatch, tmp_path):
    monkeypatch.setattr(active_marker, "LOGIN_PROBE_TARGET", tmp_path / "probe.target")
    monkeypatch.setattr(active_marker, "FIXED_BROWSER_EXPORT_ACTIVE_FILE", tmp_path / "export.active")
    monkeypatch.delenv("BACKEND_AWEME_EXPORT_SELECTOR", raising=False)
    monkeypatch.delenv("BACKEND_AWEME_EXPORT_TEXT", raising=False)
    item = Mock(url=MANAGE)
    item.locator.return_value.inner_text.return_value = "商家号管理 登录人 导出数据"
    item.get_by_text.return_value.first.is_visible.return_value = True
    item.goto.return_value.status = 200
    return item


@pytest.mark.parametrize(("url", "text", "state"), [
    (ORIGIN + "/p/login", "抖音来客", "login_required"),
    (MANAGE, "登录状态已过期，请重新登录", "login_required"),
    (MANAGE, "扫码登录", "login_required"),
    (MANAGE, "请完成安全验证，再扫码登录", "unknown"),
    ("https://sso.douyin.com/continue", "正在跳转", "unknown"),
    ("https://passport.douyin.com/", "扫码登录", "login_required"),
    (MANAGE + "?next=/p/login", "登录人 导出数据", "authenticated"),
    ("https://life.douyin.com.example/p/login", "扫码登录", "unknown"),
    (ORIGIN + "/other", "导出数据", "unknown"),
])
def test_page_state_precedence(page, url, text, state):
    page.url = url
    page.locator.return_value.inner_text.return_value = text
    assert probe._page_state(page, True) == state


def test_recovery_requires_both_current_list_and_visible_control(page):
    assert probe._page_state(page, False) == "unknown"
    page.get_by_text.return_value.first.is_visible.return_value = False
    assert probe._page_state(page, True) == "unknown"
    page.get_by_text.assert_called_with("导出数据", exact=True)


def test_active_export_and_untrusted_targets_never_connect(page, monkeypatch):
    monkeypatch.setenv("BROWSER_CDP_URL", "http://browser:9222")
    monkeypatch.setenv("BACKEND_AWEME_EXPORT_URL", "https://life.douyin.com.example/p/liteapp/bc_manage")
    monkeypatch.setattr(probe, "sync_playwright", lambda: pytest.fail("unexpected browser connection"))
    assert probe.check_login() == "unknown"
    monkeypatch.setenv("BACKEND_AWEME_EXPORT_URL", MANAGE)
    active_marker.FIXED_BROWSER_EXPORT_ACTIVE_FILE.touch()
    assert probe.check_login() == "busy"
    assert not active_marker.LOGIN_PROBE_TARGET.exists()


def test_list_success_is_scoped_to_laike_and_valid_business_result():
    response = Mock(url=LIST + "?page=1", status=200)
    payload = {"Total": 1, "integration_info": [{}], "status_code": 0}
    response.json.return_value = payload
    assert probe._binding_list_ok(response)
    for key, value in (("status_code", 4000100), ("status_code", False), ("Total", True),
                       ("integration_info", None)):
        response.json.return_value = dict(payload, **{key: value})
        assert not probe._binding_list_ok(response)
    response.json.return_value = payload
    response.url = LIST.replace("life.douyin.com", "other.example")
    assert not probe._binding_list_ok(response)
    response.url, response.status = LIST, 503
    assert not probe._binding_list_ok(response)


def test_observe_delayed_login_after_redirect_race_and_never_clicks(page):
    page.locator.return_value.inner_text.side_effect = [PlaywrightError("redirect")] + ["扫码登录"] * 5
    assert probe._observe(page, MANAGE) == "login_required"
    assert page.wait_for_timeout.call_count == 5
    page.get_by_text.assert_not_called()
    page.remove_listener.assert_called_once()


def test_observe_requires_stable_authenticated_page_and_ignores_transient_login(page):
    page.locator.return_value.inner_text.side_effect = ["请先登录"] * 3 + ["登录人 导出数据"] * 2
    response = Mock(url=LIST, status=200)
    response.json.return_value = {"Total": 1, "integration_info": [{}], "status_code": "0"}

    def render(_):
        _, listener = page.on.call_args.args
        listener(Mock(url=LIST, response=Mock(return_value=response)))

    page.wait_for_timeout.side_effect = render
    assert probe._observe(page, MANAGE) == "authenticated"
    assert page.wait_for_timeout.call_count == 4
    page.get_by_text.return_value.first.click.assert_not_called()


def test_undetermined_page_has_a_deadline(page, monkeypatch):
    times = iter([0, 1, 11, 21])
    monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=lambda: next(times)))
    assert probe._observe(page, MANAGE) == "unknown"
    assert page.wait_for_timeout.call_count == 2
    page.remove_listener.assert_called_once()


def test_late_login_redirect_is_confirmed_without_starting_a_second_navigation(page, monkeypatch):
    times = iter([0, 1, 9, 11, 12, 13, 14])
    monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=lambda: next(times)))
    page.locator.return_value.inner_text.side_effect = ["加载中"] + ["扫码登录"] * 5
    assert probe._observe(page, MANAGE) == "login_required"
    page.goto.assert_called_once()


@pytest.mark.parametrize("export_started", [False, True])
def test_only_hidden_target_is_closed_even_on_failure_or_competing_export(page, export_started):
    browser, context = Mock(), Mock()
    browser.contexts = [context]
    context.expect_page.return_value = nullcontext(SimpleNamespace(value=page))
    session = browser.new_browser_cdp_session.return_value
    session.send.side_effect = [{"targetId": "probe-id"}, {"targetInfo": {"type": "page"}}, {}]
    marker = active_marker.LOGIN_PROBE_TARGET
    if export_started:
        active_marker.FIXED_BROWSER_EXPORT_ACTIVE_FILE.touch()
    with marker.open("a+", encoding="ascii") as stream:
        if export_started:
            assert probe._inspect_browser(browser, MANAGE, stream) == "busy"
            page.goto.assert_not_called()
        else:
            page.goto.side_effect = PlaywrightError("unavailable")
            with pytest.raises(PlaywrightError):
                probe._inspect_browser(browser, MANAGE, stream)
    assert not marker.read_text()
    assert session.send.call_args_list[0].args[1]["hidden"] is True
    session.send.assert_called_with("Target.closeTarget", {"targetId": "probe-id"})
    session.detach.assert_called_once()
    context.close.assert_not_called()
    browser.close.assert_not_called()


def test_headed_chromium_replaces_non_page_before_navigation(page, monkeypatch):
    browser, context = Mock(), Mock()
    browser.contexts = [context]
    context.expect_page.return_value = nullcontext(SimpleNamespace(value=page))
    session = browser.new_browser_cdp_session.return_value
    hidden, background = {"targetId": "hidden"}, {"targetId": "background"}
    session.send.side_effect = [hidden, {"targetInfo": {"type": "other"}}, {}, background, {}]

    def observe(opened, url):
        assert opened is page and url == MANAGE
        assert active_marker.login_probe_target() == "background"
        return "login_required"

    monkeypatch.setattr(probe, "_observe", observe)
    with active_marker.LOGIN_PROBE_TARGET.open("a+", encoding="ascii") as marker:
        assert probe._inspect_browser(browser, MANAGE, marker) == "login_required"
    calls = session.send.call_args_list
    assert calls[2].args == ("Target.closeTarget", hidden)
    assert calls[3].args[0] == "Target.createTarget"
    assert calls[3].args[1]["background"] and not calls[3].args[1].get("hidden")
    assert calls[3].args[1]["url"] != calls[0].args[1]["url"]
    assert calls[-1].args == ("Target.closeTarget", background)
    assert active_marker.login_probe_target() == ""


def test_export_skips_hidden_probe_even_if_it_closes_during_selection(page):
    target = active_marker.LOGIN_PROBE_TARGET
    target.write_text("probe-id", encoding="ascii")
    operator = Mock(url=MANAGE)
    for candidate, identity in [(page, "probe-id"), (operator, "other")]:
        session = candidate.context.new_cdp_session.return_value
        session.send.return_value = {"targetInfo": {"targetId": identity}}

    class Context:
        @property
        def pages(self):
            target.write_text("", encoding="ascii")
            return [page, operator]

    with backend_aweme.managed_backend_aweme_page(Context(), MANAGE) as selected:
        assert selected is operator
    page.close.assert_not_called()
    operator.close.assert_not_called()


def test_unreadable_probe_file_does_not_block_normal_export(page):
    active_marker.LOGIN_PROBE_TARGET.write_bytes(b"\xff")
    fresh = Mock(url="about:blank")
    context = SimpleNamespace(pages=[page], new_page=Mock(return_value=fresh))
    with backend_aweme.managed_backend_aweme_page(context, MANAGE) as selected:
        assert selected is fresh
    page.close.assert_not_called()


def test_transient_probe_login_does_not_replace_the_real_login_tab(page):
    active_marker.LOGIN_PROBE_TARGET.write_text("probe-id", encoding="ascii")
    page.url = ORIGIN + "/p/login"
    session = page.context.new_cdp_session.return_value
    session.send.return_value = {"targetInfo": {"targetId": "probe-id"}}
    created = Mock(url="about:blank")
    created.locator.return_value.inner_text.return_value = "扫码登录"
    context = SimpleNamespace(pages=[page], new_page=Mock(return_value=created))
    with backend_aweme.managed_backend_aweme_page(context, MANAGE) as selected:
        selected.url = page.url
    created.close.assert_not_called()
    page.close.assert_not_called()


def test_real_chromium_probe_uses_own_tab_and_only_reads_management_list(page, tmp_path):
    with probe.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Chromium is not installed")
        profile = tmp_path / "profile"
        context = playwright.chromium.launch_persistent_context(
            profile, headless=True, args=["--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
                                         "--host-resolver-rules=MAP * ~NOTFOUND", "--disable-background-networking"],
        )
        try:
            port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
            browser = playwright.chromium.connect_over_cdp("http://127.0.0.1:" + port)
            original_pages = context.pages
            requests = []

            def respond(route):
                url = route.request.url
                requests.append((route.request.method, url))
                if url == MANAGE:
                    return route.fulfill(content_type="text/html; charset=utf-8", body=(
                        '<button>导出数据</button><div hidden>扫码登录</div>'
                        f'<script>fetch("{LIST}")</script>'
                    ))
                if url == LIST:
                    return route.fulfill(json={"status_code": 0, "Total": 1, "integration_info": [{}]})
                route.abort()

            browser.contexts[0].route("**/*", respond)
            with active_marker.LOGIN_PROBE_TARGET.open("a+", encoding="ascii") as marker:
                assert probe._inspect_browser(browser, MANAGE, marker) == "authenticated"
            assert requests == [("GET", MANAGE), ("GET", LIST)]
            assert context.pages == original_pages
        finally:
            context.close()
