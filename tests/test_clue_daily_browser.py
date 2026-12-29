"""Synthetic admin smoke checks, including offline MIME parsing. No real recipients or groups."""
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
import re
from types import SimpleNamespace
from urllib.parse import urlparse, parse_qs

import pytest
from playwright.sync_api import expect

from apps.api.dy_api import clue_daily, clue_daily_directory
from apps.api.dy_api.clue_daily import DailyRollup, mail_summary
from test_api_access_control import _login, client  # noqa: F401
from test_clue_daily_directory import _page, _row
from test_visual_smoke import api_payload, browser, vite_real_api_base_url  # noqa: F401


WIDTHS = [1440, 1024, 768, 390, 360, 320]
PREVIEW = "模拟区域通报（1/1）\n全国\n\n华东大区 / 运营一区\n实际跟进 3 次\n\n华南大区 / 运营二区\n实际跟进 2 次"


def _check_kit_alignment(page, width):
    """Measure the controls themselves, not the label + input wrapper."""
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.locator(".ui-section-card .ui-section-card").count()
    assert page.locator(".ui-button--primary:visible").count() <= 1
    header = page.locator(".ui-page-header__actions")
    date_field = header.locator('input[type="date"]').bounding_box()
    refresh = header.get_by_role("button", name="刷新", exact=True).bounding_box()
    assert date_field["height"] == refresh["height"] == (44 if width <= 920 else 38)
    assert abs(date_field["y"] - refresh["y"]) < 0.5
    assert page.locator(".ui-page-header, .ui-metric-strip, .ui-tabs--sections, .ui-section-card").evaluate_all(
        """els => els.every(el => {
            const box = el.getBoundingClientRect(), ref = els[0].getBoundingClientRect();
            return Math.abs(box.left - ref.left) < .5 && Math.abs(box.right - ref.right) < .5;
        })"""
    )
    assert page.locator(".ui-metric-strip .metric-card").evaluate_all(
        """cards => cards.every(card => {
            const box = card.getBoundingClientRect();
            const siblings = cards.filter(c => Math.abs(c.getBoundingClientRect().y - box.y) < .5);
            return siblings.every(other =>
                Math.abs(other.getBoundingClientRect().height - box.height) < .5 &&
                ['label', 'value', 'meta'].every(k => {
                    const top = item => item.querySelector('.metric-card__' + k).getBoundingClientRect().top;
                    return Math.abs(top(card) - top(other)) < .5;
                })
            );
        })"""
    )
    assert page.locator(".ui-section-card__actions,.ui-section-card__footer,.ui-callout,.ui-field__label-row").evaluate_all(
        "els => els.every(el => el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().right <= innerWidth)"
    )


def _check_mail_buttons(page, width, group=0):
    buttons = page.locator(".ui-section-card__actions").nth(group).get_by_role("button")
    # At 360px, closing the dialog can leave the pointer over the primary button,
    # which the shared kit raises by 1px on hover. Measure the same resting state.
    page.mouse.move(0, 0)
    bounds = buttons.evaluate_all("""async els => {
        await Promise.allSettled(els.flatMap(el => el.getAnimations().map(a => a.finished)));
        return els.map(el => el.getBoundingClientRect().toJSON());
    }""")
    assert len(bounds) == 3
    assert all(abs(b["y"] - bounds[0]["y"]) < .5 and b["height"] == (44 if width <= 920 else 32)
               for b in bounds), bounds
    return [(b["x"], b["width"]) for b in bounds]


def _stub(page, *, size=3, global_admin=True, state=None):
    if state is None:
        state = {}
    user = dict(username="local-admin", user_id="sample", display_name="模拟管理员", role="admin",
                status="active", is_initialized=True, store_ids=[], store_scope_mode="all" if global_admin else "specified",
                page_keys=["D01", "D11"], can_manage_accounts=True, can_manage_global_settings=global_admin)
    page.route("**/api/v1/auth/me", lambda route: route.fulfill(
        content_type="application/json", body=api_payload(user)))
    hits = []
    stores = []

    def respond(route):
        hits.append(route.request)
        q = parse_qs(urlparse(route.request.url).query)
        day = q["report_date"][0]
        if urlparse(route.request.url).path.endswith("/poster"):
            from test_clue_daily_poster import _edition, _render

            target = q["target"][0]
            part = int(q["part"][0])
            payload = dict(account="sample", report_date=day, revision=1, part=part, target=target,
                           digest="a"*64, html=_render(_edition(), part, target=target))
            if state.get("stale"):
                payload["revision"] = 2
            route.fulfill(content_type="application/json", body=api_payload(payload))
            return
        if urlparse(route.request.url).path.endswith("/owners"):
            names = {"服务中心 / 华东大区": "模拟督导", "服务中心 / 华东大区 / 运营1区": "模拟经理"}
            payload = dict(account="sample", report_date=day, publication_id="example", revision=1,
                           names=names, source_date="2026-12-18")
            route.fulfill(content_type="application/json", body=api_payload(payload))
            return
        if urlparse(route.request.url).path.endswith("/recipients"):
            if state.get("fail"):
                route.fulfill(status=503, json={"detail": {"code": "CLUE_DAILY_REFUSED", "message": "服务店总表读取失败"}})
                return
            candidates = [row for row in stores if row["assigned"]]
            limit = size - int(state.get("excluded", False))
            matched = [row for row in candidates if int(row["store_id"]) < limit]
            count = len(matched)
            reasons = ["引擎缺少服务店编码", "总表中没有此编码", "售前撤销店，需核实"]
            if state.get("long_reason"):
                reasons[-1] = "区域负责人或大区督导邮箱不一致"
            issues = [dict(store_id=str(i), reason=reasons[(i-limit) % 3], lead_count=(3 if i == limit else 1))
                      for i in range(limit, size)]
            payload = dict(account="changed" if state.get("account") else "sample",
                           report_date=day, revision=2 if state.get("revision") else int(q["revision"][0]),
                           publication_id=q["publication_id"][0], version="two" if state.get("version") else "one",
                           source_date="2026-12-18", matched=count, missing=sum("撤销" not in x["reason"] for x in issues),
                           issues=issues, total_leads=len(candidates)*3 if count else max(3, len(issues)+1),
                           affected_leads=(max(3, len(issues)+1) if issues else 0),
                           mail=mail_summary(matched),
                           branches=sorted(f"s{row['store_id']}@example.invalid" for row in matched),
                           managers=["lead@example.invalid", "r0@example.invalid", "r1@example.invalid"] if count else [])
            if state.get("changed_scope"):
                payload["mail"]["ranking"][0]["store_id"] = "not-confirmed"
            if state.get("snapshot"):
                payload["mail"]["owners"] = {"服务中心 / 华东大区": "模拟督导", "服务中心 / 华东大区 / 运营1区": "模拟经理"}
            if state.get("no_scope"):
                del payload["mail"]
            if state.get("no_counts"):
                del payload["total_leads"]
            if state.get("changed_impact"):
                payload["affected_leads"] += 1
            if state.get("bad_impact"):
                payload["affected_leads"] = payload["total_leads"] + 1
            if state.get("address"):
                payload["branches"][0] = "changed@example.invalid"
            route.fulfill(content_type="application/json", body=api_payload(payload))
            return
        target = q["target"][0]
        report = DailyRollup(date.fromisoformat(day), "ready")
        roster = {}
        area_count = state.get("area_count", 2)
        for idx in range(size):
            report.today[str(idx)].update(assigned=2, followed=1, pending=1, numerator=1, denominator=2,
                                          actions=1, tasks=1, further_follow_up=1)
            roster[str(idx)] = (f"模拟门店{idx}", f"服务中心 / 华东大区 / 运营{idx % area_count + 1}区")
            if state.get("snapshot"):
                report.today[str(idx)].update(eligible=1, activated=int(idx % 3 != 0),
                    month_numerator=3, month_cumulative=4, month_denominator=5, cumulative=2,
                    received=10, verified=1, linked_verified=2, todo=3, waiting_first=1, waiting_more=1, waiting_contact=1,
                    due_soon=1, open_appointments=2, asof_followed=1, asof_pending=1)
                if idx == 1:
                    report.today[str(idx)].update(activated=0, assigned=0, followed=0, pending=0, asof_followed=0, asof_pending=0)
        if state.get("rank_cases"):
            report.today["2"].update(numerator=0)
            report.today["3"].update(numerator=0, denominator=0)
        data = dict(report.content(roster), revision=1, published_at="2026-12-23T00:00:00Z", publication_id="example")
        if state.get("snapshot"):
            data.update(snapshot_at="2026-12-23T09:00:00+08:00")
        for row in data["stores"]:
            index = int(row["store_id"])
            if index > size - int(state.get("excluded", 0)):
                row["service_store_code"] = f"TEST{index:04}W"
            if state.get("long_names"):
                row["name"] = f"模拟汽车销售服务有限公司（测试门店{index}）"
        if state.get("unsafe_label"):
            data["stores"][0]["name"] = "private@example.invalid"
        if state.get("markup"):
            data["stores"][-1]["name"] += "<img>"
        stores[:] = data["stores"]
        preview = dict(parts=[PREVIEW], digest="a"*64, correction=False)
        if state.get("images"):
            preview.update(mode="image", revision=1, snapshot_at=data["snapshot_at"], parts=["中心总览", "大区明细"])
        robots, receipts = [], []
        if state.get("configured"):
            robots = [dict(target=target, name="模拟机器人", group_name="模拟区域通报群", enabled=True,
                           version=2, send_at="09:00" if target == "live" else None)]
        if state.get("history"):
            data["revision"] = 2
            preview.update(correction=True, parts=[PREVIEW.replace("1/1", "1/2"), "第 2 段\n\n华北大区 / 运营三区"])
            receipts = [dict(revision=1, part=i+1, operator="模拟管理员", group_name="模拟区域通报群",
                             attempts=1, updated_at="2026-12-23T01:00:00Z",
                             status=["unknown", "accepted", "failed"][i % 3]) for i in range(10)]
        payload = dict(account="sample", report_date=day, target=target, secret_ready=True, mail_blocked="",
                       blocked="组织路径不完整" if state.get("excluded") else "", robots=robots,
                       receipts=receipts, report=data, preview=preview)
        route.fulfill(content_type="application/json", body=api_payload(payload))
    page.route("**/api/v1/admin/clue-daily**", respond)
    return hits


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_wecom_image_previews_are_scoped_and_lazy(browser, vite_real_api_base_url, width):
    with browser.new_context(viewport={"width": width, "height": 940}) as context:
        page = context.new_page()
        state = {"images": True, "configured": True, "snapshot": True}
        hits = _stub(page, state=state)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_role("button", name="下载 EML")).to_be_enabled()
        assert not any("/poster" in r.url for r in hits)
        page.get_by_role("tab", name="企微通报").click()
        for name in ["中心总览", "大区明细"]:
            page.get_by_role("tab", name=name).click()
            frame = page.locator(f'iframe[title="{name}"]')
            expect(frame).to_have_attribute("sandbox", "")
            title = frame.content_frame.locator("title").first.text_content()
            assert title.startswith(f"精诚养车 · 抖音线索经营日报（{name}）")
            badge = frame.content_frame.locator(".masthead-left .badge").inner_text()
            assert badge.startswith(f"{name} · ")
            expect(frame.content_frame.locator("tbody").first).to_be_visible()
            _check_kit_alignment(page, width)
        assert len([r for r in hits if "/poster" in r.url]) == 2
        page.get_by_role("button", name="试发到测试群").click()
        expect(page.get_by_role("dialog")).to_contain_text("依次发送中心总览和大区明细")
        page.keyboard.press("Escape")
        state["stale"] = True
        page.get_by_role("tab", name="正式群", exact=True).click()
        expect(page.locator("iframe")).to_have_count(0)
        expect(page.get_by_role("button", name="发送到正式群")).to_be_disabled()
        assert all(r.method == "GET" for r in hits)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [1440, 1024, 768, 414, 390])
def test_operations_drilldown(browser, vite_real_api_base_url, tmp_path, theme, width):
    with browser.new_context(viewport={"width": width, "height": 1050}, color_scheme=theme) as context:
        context.add_init_script(f"localStorage.setItem('dydata.theme.preference', '{theme}')")
        page = context.new_page()
        hits = _stub(page, size=20, state={"snapshot": True})
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        page.get_by_role("tab", name="经营概览").click()
        section = page.get_by_role("region", name="组织明细")
        expect(section.get_by_role("button", name="服务中心", exact=True)).to_be_visible()
        expect(section).not_to_contain_text("负责人")
        expect(section).not_to_contain_text("模拟督导")
        expect(page.get_by_label("跟进与核销")).to_contain_text("50.0%")
        _check_kit_alignment(page, width)
        page.screenshot(path=tmp_path / f"overview-{width}-{theme}.png", full_page=True)
        page.get_by_role("tab", name="月度累计").click()
        expect(page.get_by_label("跟进与核销")).to_contain_text("60.0%")
        expect(page.get_by_label("跟进与核销")).to_contain_text("80.0%")
        expect(page.get_by_label("跟进与核销")).to_contain_text("10.0%")
        section.get_by_role("button", name="服务中心", exact=True).click()
        expect(section.get_by_text("模拟督导", exact=True).filter(visible=True).first).to_be_visible()
        section.get_by_role("button", name="华东大区", exact=True).click()
        expect(section.get_by_text("模拟经理", exact=True).filter(visible=True).first).to_be_visible()
        section.get_by_role("button", name="查看服务中心 / 华东大区 / 运营1区未激活门店").click()
        expect(section).to_contain_text("模拟门店0")
        expect(section).not_to_contain_text("模拟门店2")
        _check_kit_alignment(page, width)
        page.screenshot(path=tmp_path / f"unactivated-{width}-{theme}.png", full_page=True)
        page.get_by_role("button", name="回全国").click()
        section.get_by_role("button", name="昨日无新增仍有待办", exact=False).click()
        expect(section).to_contain_text("模拟门店1")
        section.get_by_role("button", name="未激活有线索", exact=False).click()
        expect(section).to_contain_text("模拟门店0")
        page.get_by_role("tab", name="门店邮件").click()
        mail = page.get_by_role("region", name="邮件正文")
        expect(mail).to_contain_text("19 家门店参报")
        expect(mail).to_contain_text("当前有效待办")
        expect(mail).to_contain_text("累计跟进率 100.0%")
        expect(mail).to_contain_text("线索自店核销率（考核） 10.0%")
        expect(mail).to_contain_text("线索核销率（参考） 20.0%")
        expect(mail).to_contain_text("模拟经理")
        expect(mail).to_contain_text("模拟督导")
        toggle = mail.get_by_role("button", name="区域激活明细 2 个区域")
        search = mail.get_by_label("查找区域或未激活门店")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(search).to_be_hidden()
        expect(mail.get_by_text("潜在影响")).to_be_visible()
        page.screenshot(path=tmp_path / f"mail-overview-{width}-{theme}.png", full_page=True)
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        search.fill("模拟门店1")
        toggle.click()
        expect(search).to_be_hidden()
        toggle.click()
        expect(search).to_have_value("模拟门店1")
        with page.expect_popup() as popup:
            mail.get_by_role("button", name="预览 HTML").click()
        preview = popup.value
        fold = preview.locator(".dy149-area-fold > summary")
        expect(fold).to_have_text("区域激活明细 2 个区域")
        expect(preview.locator(".dy149-regions")).to_be_hidden()
        fold.press("Enter")
        expect(preview.locator(".dy149-regions")).to_be_visible()
        expect(preview.locator("article tr[data-level='1']")).not_to_contain_text("负责人")
        expect(preview.locator("article tr[data-level='2']")).to_contain_text("模拟督导")
        assert preview.locator("article .comparison-table").evaluate_all("""tables => tables.every(table => {
            const head = table.tHead;
            if (getComputedStyle(head).opacity === "0") return true;
            const bottom = head.querySelector("th").getBoundingClientRect().bottom;
            return bottom <= table.tBodies[0].rows[0].getBoundingClientRect().top + .5;
        })""")
        preview.locator("article .dy149-activation details summary").first.click()
        expect(preview.locator(".dy149-activation details[open]")).to_contain_text("有效待办")
        detail = preview.locator("article .dy149-detail").filter(has_text="模拟门店1昨日下发")
        expect(detail.locator("b").first).to_have_text("0")
        expect(preview.locator("[data-brand-logo] img")).to_be_visible()
        expect(preview.locator(".metrics .metric")).to_have_count(4)
        assert preview.locator("[data-brand-logo] img").evaluate("img => img.naturalWidth > 0")
        assert preview.locator(".dy149-activation details[open] .dy149-detail").first.evaluate(
            "el => el.clientWidth > el.closest('table').clientWidth * .8")
        expect(preview.locator("article #store-board")).not_to_contain_text("模拟门店1服务中心")
        expect(preview.locator("article #store-board tr")).to_have_count(19)
        preview.locator("#dy149-l4").check()
        expect(preview.locator(".dy149-grid tbody tr:visible")).to_have_count(19)
        preview.locator("#dy149-s3").check()
        expect(preview.locator(".dy149-grid tbody tr:visible")).to_have_count(0)
        preview.locator("#dy149-s2").check()
        expect(preview.locator(".dy149-grid tbody tr:visible")).to_have_count(19)
        expect(preview.locator(".dy149-activation tr:visible")).to_have_count(2)
        fold.click()
        expect(preview.locator(".dy149-area-scroll")).to_be_hidden()
        expect(preview.locator(".dy149-detail:visible")).to_have_count(0)
        expect(preview.locator(".dy149-grid tbody tr:visible")).to_have_count(19)
        assert preview.evaluate("document.documentElement.scrollWidth <= innerWidth")
        preview.screenshot(path=tmp_path / f"mail-html-{width}-{theme}.png")
        preview.close()
        expect(page.get_by_role("button", name="下载 EML")).to_be_enabled()
        with page.expect_download() as event:
            page.get_by_role("button", name="下载 EML").click()
        dest = tmp_path / "operations.eml"
        event.value.save_as(dest)
        msg = BytesParser(policy=policy.default).parsebytes(dest.read_bytes())
        body = msg.get_body("html").get_content()
        assert body.count("<thead>") == 2 and body.count('align="left">模拟门店') == 19
        assert "模拟门店1<br>" not in body and "s1@example.invalid" not in str(msg["Bcc"])
        assert "模拟门店1</span>" in body and "昨日下发　<b>0</b>" in body
        reader = context.new_page()
        reader.set_content(body)
        expect(reader.locator(".dy149-regions")).to_be_hidden()
        reader.locator(".dy149-area-fold > summary").click()
        expect(reader.get_by_text("查看各中心及大区激活情况")).to_be_visible()
        reader.locator("#dy149-l3").check()
        expect(reader.locator(".dy149-grid tbody tr:visible")).to_have_count(2)
        reader.locator("#dy149-s2").check()
        reader.locator("#dy149-c1").check()
        reader.locator("#dy149-a2").check()
        expect(reader.locator(".dy149-grid tbody tr:visible")).to_have_count(2)
        reader.locator("#dy149-a3").check()
        expect(reader.locator(".dy149-grid tbody tr:visible")).to_have_count(0)
        expect(reader.locator(".dy149-activation tr:visible")).to_have_count(2)
        reader.locator("style, input, label").evaluate_all("els => els.forEach(el => el.remove())")
        expect(reader.locator("#store-board tr:visible")).to_have_count(19)
        assert not reader.locator("script, form, iframe, img").count()
        expect(reader.locator(".dy149-activation tr:visible")).to_have_count(2)
        assert reader.locator(".dy149-region").first.inner_text().strip()
        for part in msg.iter_parts():
            text = part.get_content()
            assert "模拟督导" in text and "模拟经理" in text
            assert "@" not in re.sub(r"<style>.*?</style>", "", text, flags=re.DOTALL)
            assert "24 小时内到期" in text and "线索自店核销率（考核）" in text
        assert all(hit.method == "GET" for hit in hits)


@pytest.mark.parametrize("width", [390, 1280])
def test_activation_collapses_from_middle_of_quoted_mail(browser, vite_real_api_base_url, width):
    with browser.new_page() as page:
        _stub(page, size=55, state={"snapshot": True, "area_count": 53})
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        with page.expect_download() as event:
            page.get_by_role("button", name="下载 EML").click()
        body = BytesParser(policy=policy.default).parsebytes(event.value.path().read_bytes()).get_body("html").get_content()
    with browser.new_page(viewport={"width": width, "height": 820}, java_script_enabled=False) as reader:
        reader.set_content(f"<blockquote>{body}</blockquote>")
        reader.set_content(reader.content())
        toggle = reader.locator(".dy149-area-fold > summary")
        table = reader.locator(".dy149-activation")
        expect(toggle).to_have_text("区域激活明细 53 个区域")
        expect(table).to_be_hidden()
        toggle.click()
        expect(table.locator("tr")).to_have_count(53)
        table.locator("summary").first.click()
        expect(table.locator(".dy149-detail:visible").first).to_be_visible()
        table.locator("tr").nth(26).evaluate("row => row.scrollIntoView({block: 'center'})")
        expect(toggle).to_be_in_viewport(ratio=1)
        assert reader.locator(".dy149-area-scroll").evaluate("el => el.scrollTop > 0")
        toggle.click()
        expect(table).to_be_hidden()
        heading = reader.locator("#follow-board h2")
        expect(heading).to_be_in_viewport(ratio=1)
        rect = toggle.bounding_box()
        assert 0 <= heading.bounding_box()["y"] - rect["y"] - rect["height"] <= 30
        # Readers that unwrap the disclosures must still show the complete static report.
        reader.locator("style, input, label").evaluate_all("els => els.forEach(el => el.remove())")
        reader.locator("details, summary").evaluate_all("els => els.forEach(el => el.replaceWith(...el.childNodes))")
        expect(table.locator("tr:visible")).to_have_count(53)
        expect(table.locator(".dy149-detail:visible")).to_have_count(20)


def test_activation_rich_paste_keeps_unactivated_stores(browser, vite_real_api_base_url):
    with browser.new_context(permissions=["clipboard-write", "clipboard-read"]) as context:
        page = context.new_page()
        _stub(page, size=20, state={"snapshot": True})
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        page.get_by_role("button", name="复制正文").click()
        expect(page.get_by_text("已复制排版正文", exact=False)).to_be_visible()
        # The raw clipboard can be intact while paste discards every closed disclosure's children.
        editor = context.new_page()
        editor.set_content('<main contenteditable="true"></main>')
        editor.locator("main").focus()
        editor.keyboard.press("Control+v")
        editor.set_content(editor.content())
        expect(editor.locator(".dy149-regions")).to_be_hidden()
        editor.locator(".dy149-area-fold > summary").click()
        expect(editor.locator(".dy149-activation tr:visible")).to_have_count(2)
        expect(editor.locator(".dy149-detail")).to_have_count(8)
        editor.locator(".dy149-activation summary").first.click()
        expect(editor.locator(".dy149-detail:visible").first).to_be_visible()
        expect(editor.locator("#store-board tr:visible")).to_have_count(19)


@pytest.mark.parametrize("width", [390, 1280])
def test_follow_board_shrinks_after_quoted_draft_reopens(browser, vite_real_api_base_url, tmp_path, width):
    with browser.new_context(viewport={"width": width, "height": 820}) as context:
        page = context.new_page()
        hits = _stub(page, size=20, state={"snapshot": True})
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        with page.expect_download() as event:
            page.get_by_role("button", name="下载 EML").click()
        dest = tmp_path / "follow.eml"
        event.value.save_as(dest)
        body = BytesParser(policy=policy.default).parsebytes(dest.read_bytes()).get_body("html").get_content()
        reader = context.new_page()
        reader.set_content(body)
        grid = reader.locator("#follow-board .dy149-grid")
        original = grid.locator("tbody tr").all_text_contents()
        activation = reader.locator(".dy149-activation").inner_html()
        # Some editors freeze the full unfiltered height when quoting or saving the draft.
        grid.evaluate("""grid => {
            const quote = document.createElement('blockquote');
            document.body.append(quote);
            quote.append(grid.closest('.dy149'));
            const h = grid.offsetHeight;
            for (const el of [grid, ...grid.querySelectorAll('.table-wrap,table,thead,tbody,tr,th,td')]) {
                el.setAttribute('height', h);
                el.style.height = el.style.minHeight = h + 'px';
            }
        }""")
        reader.set_content(reader.content())
        for options, count in [(("l1", "c1"), 1), (("l3",), 2), (("a3",), 0), (("a0", "c0", "l0"), len(original))]:
            for option in options:
                reader.locator(f"#dy149-{option}").check()
            expect(grid.locator("tbody tr:visible")).to_have_count(count)
            assert grid.evaluate("""grid => {
                window.scrollTo(0, 0);
                const t = grid.querySelector('table');
                const rows = [...t.querySelectorAll('tbody tr')].filter(r => r.offsetHeight);
                let end = t.tHead.getBoundingClientRect().bottom;
                for (const r of rows) {
                    const box = r.getBoundingClientRect();
                    if (Math.abs(box.top - end) > 1 || box.height > 110 || r.cells.length !== 9) return false;
                    end = box.bottom;
                }
                return t.tHead.offsetHeight < 90 && Math.abs(grid.getBoundingClientRect().bottom - end) <= 1;
            }"""), options
        assert grid.locator("tbody tr:visible").all_text_contents() == original
        assert reader.locator(".dy149-activation").inner_html() == activation
        assert reader.locator(".dy149-regions table").get_attribute("cellpadding") == "8"
        assert all(hit.method == "GET" for hit in hits)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", WIDTHS)
def test_daily_views(browser, vite_real_api_base_url, tmp_path, theme, width):
    with browser.new_context(viewport={"width": width, "height": 940}, color_scheme=theme) as context:
        context.add_init_script(f"localStorage.setItem('dydata.theme.preference', '{theme}')")
        page = context.new_page()
        hits = _stub(page)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_role("heading", name="线索日报", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="下载 EML")).to_be_enabled()
        assert not page.locator('input[type="file"]').count()
        for label, text in [("门店邮件", "模拟门店2"), ("收件名册", "服务店总表"),
                            ("企微通报", "区域通报预览"), ("机器人配置", "保存配置")]:
            page.get_by_role("tab", name=label).click()
            expect(page.get_by_text(text, exact=False).filter(visible=True).first).to_be_visible()
            assert page.locator("html").get_attribute("data-theme") == theme
            _check_kit_alignment(page, width)
            if label == "门店邮件":
                _check_mail_buttons(page, width)
                _check_mail_buttons(page, width, group=1)
                mail = page.get_by_role("region", name="邮件正文")
                if width > 920:
                    expect(mail.locator("thead th").first).to_have_css("position", "sticky")
                    expect(mail.locator("tbody td").first).to_have_css("position", "sticky")
                    expect(mail.locator("tbody tr").first.locator("td.is-numeric")).to_have_count(7)
                else:
                    expect(mail.locator(".data-table-mobile-card:visible")).to_have_count(3)
                expect(page.locator(".ui-section-card__actions .ui-button--primary")).to_have_css("color", "rgb(255, 255, 255)")
                expect(page.locator("article p + p").first).to_have_css("margin-top", "12px")
                page.screenshot(path=tmp_path / f"daily-{width}-{theme}.png")
            if label == "收件名册":
                fields = page.locator(".ui-split-workspace .ui-field")
                expect(fields).to_have_count(2)
                for field in fields.all():
                    expect(field.locator(".ui-field__meta .ui-button")).to_be_visible()
                if width > 1100:
                    boxes = [field.locator("textarea").bounding_box() for field in fields.all()]
                    assert abs(boxes[0]["y"] - boxes[1]["y"]) < .5 and boxes[0]["height"] == boxes[1]["height"]
            if label == "企微通报":
                expect(page.get_by_label("通报正文", exact=False)).to_have_value(PREVIEW)
                expect(page.get_by_role("tab", name="正式群")).to_have_css("height", "44px" if width <= 920 else "32px")
        page.get_by_role("tab", name="正式群").click()
        expect(page.get_by_role("heading", name="正式群机器人")).to_be_visible()
        assert all(hit.method == "GET" for hit in hits)


def test_mail_ranking_keeps_ties_zero_and_unranked_separate(browser, vite_real_api_base_url):
    with browser.new_context() as context:
        page = context.new_page()
        _stub(page, size=4, state={"rank_cases": True})
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        mail = page.get_by_role("region", name="邮件正文")
        search = mail.get_by_label("查找参报门店")
        search.fill("运营1区")
        expect(mail.locator("tbody tr")).to_have_count(2)
        expect(mail.locator("tbody tr td:first-child")).to_have_text(["1", "3"])
        with page.expect_popup() as opened:
            mail.get_by_role("button", name="预览 HTML").click()
        preview = opened.value
        expect(preview.locator("tbody tr td:first-child")).to_have_text(["1", "1", "3", "未排名"])
        expect(preview.locator("tbody tr").nth(2).locator("td").nth(2)).to_contain_text("0.0%")
        expect(preview.locator("tbody tr").last.locator("td").nth(2)).to_have_text("无有效样本")
        expect(preview.locator("tbody tr").last.locator("td").nth(3)).to_have_text("2")
        preview.close()


@pytest.mark.parametrize("size", [300, 1200, 1354])
def test_automatic_directory_copy_and_full_eml(browser, vite_real_api_base_url, tmp_path, size):
    with browser.new_context(permissions=["clipboard-write", "clipboard-read"]) as context:
        page = context.new_page()
        hits = _stub(page, size=size)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_role("button", name="下载 EML")).to_be_enabled()
        assert "example.invalid" not in page.evaluate("JSON.stringify(localStorage)")
        page.reload()
        page.get_by_label("查找参报门店").fill("模拟门店12")
        with page.expect_popup() as opened:
            page.get_by_role("button", name="预览 HTML").click()
        preview = opened.value
        expect(preview.locator("article p")).to_have_count(4)
        expect(preview.locator("article tbody tr")).to_have_count(size)
        expect(preview.locator("article table")).to_have_count(1)
        expect(preview.locator("article thead")).to_have_count(1)
        expect(preview.locator("article thead").first.locator("th")).to_have_count(8)
        expect(preview.locator("article tbody tr").first.locator("td").nth(2)).to_contain_text("50.0%")
        expect(preview.locator("article tbody tr").first.locator("td").nth(2)).to_contain_text("1/2")
        expect(preview.get_by_text("100%", exact=True)).to_be_visible()
        expect(preview.locator("details")).to_have_count(0)
        expect(preview.get_by_text(f"{size + 3:,} 个", exact=True)).to_be_visible()
        assert preview.evaluate("window.opener === null")
        assert "example.invalid" not in preview.content()
        preview.locator("article tbody tr").nth(150).scroll_into_view_if_needed()
        expect(preview.locator("article thead th").first).to_be_in_viewport()
        preview.get_by_role("link", name="核对末尾").click()
        expect(preview.locator("article tbody tr").last).to_be_in_viewport()
        body = preview.locator("article > div").evaluate("el => el.outerHTML")
        preview.close()
        page.get_by_role("button", name="复制收件人").click()
        expect(page.get_by_text("已复制，请核对粘贴结果。", exact=True)).to_be_visible()
        assert len(page.evaluate("navigator.clipboard.readText()").split("; ")) == size + 3
        page.get_by_role("button", name="复制正文").click()
        expect(page.get_by_text("已复制排版正文", exact=False)).to_be_visible()
        assert f"模拟门店{size-1}" in page.evaluate("navigator.clipboard.readText()")
        clipboard_rows = page.evaluate("""async () => {
            const [item] = await navigator.clipboard.read();
            const html = await (await item.getType('text/html')).text();
            const doc = new DOMParser().parseFromString(html, 'text/html');
            return [doc.querySelectorAll('thead').length, doc.querySelectorAll('tbody tr').length];
        }""")
        assert clipboard_rows == [1, size]
        with page.expect_download() as event:
            page.get_by_role("button", name="下载 EML").click()
        path = tmp_path / "offline.eml"
        event.value.save_as(path)
        raw = path.read_bytes()
        assert b"\n" not in raw.replace(b"\r\n", b"")
        message = BytesParser(policy=policy.default).parsebytes(raw)
        assert message["X-Unsent"] == "1" and message["Subject"].startswith("线索日报")
        assert "精诚养车" in message["Subject"]
        assert all(message[h] is None for h in ("To", "Cc", "From", "Reply-To"))
        assert {a.addr_spec for a in message["Bcc"].addresses} == (
            {f"s{i}@example.invalid" for i in range(size)} | {"lead@example.invalid", "r0@example.invalid", "r1@example.invalid"})
        assert len(message["Bcc"].addresses) == size + 3
        assert [p.get_content_type() for p in message.iter_parts()] == ["text/plain", "text/html"]
        assert message.get_body().get_content() == f"<!doctype html><html><body>{body}</body></html>"
        for part in message.iter_parts():
            text = part.get_content()
            assert f"模拟门店{size-1}" in text and "模拟门店0" in text and "@" not in text
            assert ("<table" in text) == (part.get_content_type() == "text/html")
        assert not list(message.iter_attachments())
        assert all(hit.method == "GET" and "example.invalid" not in hit.url for hit in hits)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", WIDTHS)
def test_operator_html_preserves_full_mail_and_hides_addresses(browser, vite_real_api_base_url, tmp_path, width, theme):
    with browser.new_context(viewport={"width": width, "height": 940}, color_scheme=theme) as context:
        page = context.new_page()
        state = {"excluded": 1, "long_names": True, "unsafe_label": True, "markup": True}
        hits = _stub(page, state=state)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_text("66.67%", exact=True)).to_be_visible()
        page.get_by_label("查找参报门店").fill("不存在")
        expect(page.get_by_text("没有符合条件的门店。")).to_be_visible()
        with page.expect_popup() as opened:
            page.get_by_role("button", name="预览 HTML").click()
        preview = opened.value
        expect(preview.locator("summary")).to_contain_text("1 家门店未覆盖，涉及 3 条线索")
        expect(preview.locator("html")).to_have_attribute("data-theme", theme)
        expect(preview.get_by_text("66.67%", exact=True)).to_be_visible()
        expect(preview.get_by_text("5 个", exact=True)).to_be_visible()
        preview.locator("summary").click()
        expect(preview.locator("li")).to_contain_text("测试门店2")
        expect(preview.locator("li")).to_contain_text("<img>")
        expect(preview.locator("li")).to_contain_text("3 条")
        expect(preview.locator("article")).to_contain_text("门店名称待核对")
        expect(preview.locator("article")).not_to_contain_text("测试门店2")
        expect(preview.locator("article")).to_contain_text("2 家门店参报")
        expect(preview.locator("article p")).to_have_count(4)
        expect(preview.locator("article tbody tr")).to_have_count(2)
        expect(preview.locator("article tbody tr").last).to_contain_text("测试门店1")
        assert preview.locator("article table").first.evaluate("""el => {
            const wrapper = el.parentElement;
            const left = el.querySelector('td').getBoundingClientRect().left;
            wrapper.scrollLeft = wrapper.scrollWidth;
            const right = el.querySelector('tbody td:last-child').getBoundingClientRect().right;
            const pinned = Math.abs(el.querySelector('td').getBoundingClientRect().left - left) < 1;
            wrapper.scrollLeft = 0;
            return pinned && right <= wrapper.getBoundingClientRect().right + 1;
        }""")
        assert "example.invalid" not in preview.content()
        assert not preview.locator("script, iframe, img, form").count()
        assert preview.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        preview.screenshot(path=tmp_path / f"operator-{width}-{theme}.png", full_page=True)
        preview.close()
        expect(page.get_by_role("button", name="下载 EML")).to_be_disabled()
        expect(page.get_by_role("button", name="复制收件人")).to_be_disabled()
        assert all(r.method == "GET" for r in hits)


def test_operator_html_rechecks_and_hides_body_when_directory_unavailable(browser, vite_real_api_base_url, tmp_path):
    with browser.new_context() as context:
        page = context.new_page()
        page.add_init_script("window.open = () => null")
        state = {}
        hits = _stub(page, state=state)
        downloads = []
        page.on("download", lambda item: downloads.append(item))
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_role("button", name="下载 EML")).to_be_enabled()
        state["version"] = True
        button = page.get_by_role("button", name="预览 HTML")
        button.click()
        save = page.get_by_role("dialog").get_by_role("button", name="下载 HTML")
        expect(save).to_be_visible()
        assert not downloads
        save.click()
        expect(page.get_by_text("日报、总表或登录状态已变化", exact=False)).to_be_visible()
        assert not downloads
        state.update(fail=True)
        page.get_by_role("button", name="刷新总表").click()
        expect(page.get_by_text("服务店总表读取失败", exact=False)).to_be_visible()
        button.click()
        with page.expect_download() as event:
            save.click()
        path = tmp_path / "preview.html"
        event.value.save_as(path)
        assert event.value.suggested_filename.endswith(".html")
        assert "example.invalid" not in path.read_text(encoding="utf-8")
        expect(page.get_by_role("button", name="下载 EML")).to_be_disabled()
        expect(page.get_by_role("button", name="复制正文")).to_be_disabled()
        page.goto(path.as_uri())
        expect(page.locator("aside")).to_contain_text("暂时无法核对收件范围")
        expect(page.locator("dl div").first).to_contain_text("待核对")
        expect(page.locator("article, table")).to_have_count(0)
        expect(page.locator("body")).not_to_contain_text("模拟门店")
        assert all(r.method == "GET" for r in hits)


def test_scoped_admin_can_visit_daily_but_cannot_access_delivery(browser, vite_real_api_base_url):
    with browser.new_context() as context:
        page = context.new_page()
        hits = _stub(page, global_admin=False, state={"snapshot": True})
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_text("我的管理范围", exact=True)).to_be_visible()
        expect(page.get_by_text("精诚养车 ·", exact=False).first).to_be_visible()
        expect(page.get_by_role("tab", name="收件名册")).to_have_count(0)
        expect(page.get_by_role("button", name="下载 EML")).to_have_count(0)
        expect(page.get_by_role("tab", name="机器人配置")).to_have_count(0)
        assert hits and all(r.method == "GET" and "/recipients" not in r.url for r in hits)


def test_exceptions_require_confirmation_and_never_inherit_it(browser, vite_real_api_base_url, tmp_path):
    with browser.new_context(permissions=["clipboard-write", "clipboard-read"]) as context:
        page = context.new_page()
        state = {"excluded": True, "unsafe_label": True}
        _stub(page, state=state)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        button = page.get_by_role("button", name="下载 EML")
        expect(page.get_by_text("1 家门店未纳入收件名单", exact=False)).to_be_visible()
        expect(page.get_by_text("66.67%", exact=True)).to_be_visible()
        expect(button).to_be_disabled()
        expect(page.get_by_role("button", name="复制收件人")).to_be_disabled()
        page.get_by_role("tab", name="收件名册").click()
        expect(page.get_by_role("row").filter(has_text="模拟门店2")).to_contain_text("引擎缺少服务店编码")
        expect(page.get_by_role("row").filter(has_text="模拟门店2").get_by_role("cell", name="3", exact=True)).to_be_visible()
        page.get_by_role("button", name="仅使用已匹配名单").click()
        expect(page.get_by_role("dialog")).to_contain_text("涉及 3 条线索")
        page.get_by_role("button", name="确认使用已匹配名单").click()
        page.get_by_role("tab", name="门店邮件").click()
        page.get_by_role("button", name="核对密送地址", exact=False).click()
        page.get_by_role("button", name="仅复制区域邮箱").click()
        expect(page.get_by_text("已复制，请核对粘贴结果。")).to_be_visible()
        expect(page.get_by_role("button", name="收起密送地址", exact=False)).to_have_attribute("aria-expanded", "true")
        expect(page.get_by_label("区域管理邮箱", exact=False)).to_be_visible()
        assert set(page.evaluate("navigator.clipboard.readText()").split("; ")) == {
            "lead@example.invalid", "r0@example.invalid", "r1@example.invalid"}
        with page.expect_download() as event:
            button.click()
        path = tmp_path / "partial.eml"
        event.value.save_as(path)
        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        assert len(message["Bcc"].addresses) == 5
        assert "s2@" not in str(message["Bcc"])
        for part in message.iter_parts():
            assert "模拟门店2" not in part.get_content() and "2 家门店参报" in part.get_content()
            assert "门店名称待核对" in part.get_content() and "@" not in part.get_content()
        page.get_by_role("button", name="刷新总表").click()
        expect(page.get_by_role("button", name="仅使用已匹配名单")).to_be_visible()
        expect(button).to_be_disabled()
        state.clear()
        page.get_by_role("button", name="刷新总表").click()
        expect(button).to_be_enabled()
        expect(page.get_by_text("100%", exact=True)).to_be_visible()
        expect(page.get_by_text("全部参报门店已匹配")).to_be_visible()


def test_mailing_matches_yesterday_assignments_and_verified_addresses(
    browser, vite_real_api_base_url, tmp_path, client, db_session, monkeypatch,
):
    """Load the real admin routes and change the directory while the preview stays open."""
    _login(client, "db-admin")
    monkeypatch.setattr(clue_daily, "source_revision", lambda session, day: "ready")
    daily = DailyRollup(datetime.now(clue_daily.SHANGHAI).date(), "ready")
    orgs, contacts = [], []
    for index in range(5):
        key, code, name = str(index), f"DEMO{index}", f"模拟门店{index}"
        daily.today[key].update(assigned=2, followed=1, pending=1, numerator=1, denominator=2)
        daily.lead_stores[key].add(key)
        orgs.append(SimpleNamespace(store_id=key, store_name=name, service_store_code=code,
                                    service_center_name="中心", district_name="大区", area_name="一区"))
        if index != 4:
            contacts.append(_row(code, company=name))
    daily.today["0"].update(numerator=2, assigned=0, pending=0, followed=0, overdue=1, backlog=17)
    daily.today["2"].update(numerator=0)
    daily.today["3"].update(numerator=0, denominator=0)
    daily.publish(db_session, "mail-test", orgs)
    db_session.commit()
    monkeypatch.setattr(clue_daily_directory, "_download", lambda: _page(*contacts))

    def serve(route):
        assert route.request.method == "GET"
        url = urlparse(route.request.url)
        response = client.get(url.path, params=parse_qs(url.query))
        route.fulfill(status=response.status_code, content_type="application/json", body=response.content)

    with browser.new_context(permissions=["clipboard-write", "clipboard-read"], timezone_id="Asia/Shanghai") as context:
        page = context.new_page()
        page.route("**/api/v1/auth/me", serve)
        page.route("**/api/v1/admin/clue-daily**", serve)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_text("75%", exact=True)).to_be_visible()
        mail = page.get_by_role("region", name="邮件正文")
        expect(mail.locator("tbody tr td:first-child")).to_have_text(["1", "2", "未排名"])
        expect(mail).to_contain_text("3 家门店参报")
        expect(mail).to_contain_text("新分配 6 轮")
        expect(mail).to_contain_text("25.0%（1/4）")
        expect(mail).not_to_contain_text("模拟门店0")
        expect(mail).not_to_contain_text("模拟门店4")
        page.get_by_role("button", name="仅使用已匹配名单").click()
        page.get_by_role("button", name="确认使用已匹配名单").click()
        mail.get_by_label("查找参报门店").fill("模拟门店2")
        mail.get_by_role("button", name="复制正文").click()
        expect(page.get_by_text("已复制排版正文", exact=False)).to_be_visible()
        plain = page.evaluate("navigator.clipboard.readText()")
        assert "模拟门店0" not in plain and "模拟门店4" not in plain
        assert all(f"模拟门店{i}" in plain for i in (1, 2, 3))
        with page.expect_download() as event:
            page.get_by_role("button", name="下载 EML").click()
        path = tmp_path / "confirmed.eml"
        event.value.save_as(path)
        msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        assert {a.addr_spec for a in msg["Bcc"].addresses} == {
            _row(f"DEMO{i}")["email"] for i in (1, 2, 3)} | {_row()["personEmail"], _row()["superEmail"]}
        assert msg.get_body("html").get_content().count("<thead>") == 1
        assert msg.get_body("plain").get_content().splitlines() == plain.splitlines()
        for part in msg.iter_parts():
            assert "模拟门店0" not in part.get_content() and "模拟门店4" not in part.get_content()
        contacts.pop()
        mail.get_by_role("button", name="复制正文").click()
        expect(page.get_by_text("日报、总表或登录状态已变化", exact=False)).to_be_visible()
        expect(mail.get_by_role("button", name="复制正文")).to_be_disabled()
        expect(mail.locator("tbody")).to_have_count(0)


@pytest.mark.parametrize("change", ["account", "version", "fail", "address", "revision", "changed_impact", "changed_scope"])
def test_mail_rechecks_before_export(browser, vite_real_api_base_url, change):
    with browser.new_context() as context:
        page = context.new_page()
        state = {"excluded": 3} if change == "changed_impact" else {}
        hits = _stub(page, size=6, state=state)
        downloads = []
        page.on("download", lambda item: downloads.append(item))
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        button = page.get_by_role("button", name="下载 EML")
        if change == "changed_impact":
            page.get_by_role("button", name="仅使用已匹配名单").click()
            page.get_by_role("button", name="确认使用已匹配名单").click()
        expect(button).to_be_enabled()
        initial = len([r for r in hits if "/recipients" in r.url])
        assert initial >= 1
        state[change] = True
        button.click()
        expect(page.get_by_text("服务店总表读取失败" if change == "fail" else "日报、总表或登录状态已变化",
                                exact=False)).to_be_visible()
        expect(button).to_be_disabled()
        expect(page.get_by_role("button", name="复制收件人")).to_be_disabled()
        expect(page.get_by_role("button", name="复制主题")).to_be_enabled()
        assert not downloads
        assert len([r for r in hits if "/recipients" in r.url]) == initial + 1
        assert all(r.method == "GET" for r in hits)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", WIDTHS)
def test_daily_coverage_at_each_width(browser, vite_real_api_base_url, tmp_path, width, theme):
    with browser.new_context(viewport={"width": width, "height": 980}, color_scheme=theme) as context:
        context.add_init_script(f"localStorage.setItem('dydata.theme.preference', '{theme}')")
        page = context.new_page()
        state = {"excluded": 3, "long_names": True}
        _stub(page, size=40, state=state)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        summary = page.get_by_role("region", name="门店邮箱覆盖情况")
        expect(summary).to_contain_text("92.5%")
        expect(summary).to_contain_text("已覆盖 37 / 40 家")
        expect(page.get_by_text("昨日有新分配 40 家", exact=False)).to_be_visible()
        expect(summary).to_contain_text("4 条")
        expect(summary).to_contain_text("占全部 120 条的 3.33%")
        expect(page.get_by_text("3 家门店未纳入收件名单，涉及 4 条线索")).to_be_visible()
        expect(page.get_by_role("button", name="下载 EML")).to_be_disabled()
        _check_kit_alignment(page, width)
        before = _check_mail_buttons(page, width)
        assert page.locator(".ui-button--primary:visible").count() == 1
        if width > 920:
            expect(page.locator("thead th").first).to_have_css("position", "sticky")
            expect(page.locator("tbody td").first).to_have_css("position", "sticky")
            expect(page.locator("tbody tr").first).to_contain_text("测试门店37")
            expect(page.locator("tbody tr").first.locator("td.is-numeric")).to_have_text("3")
        else:
            count = page.locator(".data-table-mobile-card").first.locator("dl > div").filter(has_text="涉及线索（条）")
            expect(count.locator("dd")).to_have_text("3")
            expect(page.locator(".data-table-mobile-card").first.locator(".ui-status-chip")).to_be_visible()
            expect(page.locator(".data-table-mobile-card").first).to_contain_text("华东大区 / 运营2区")
        page.screenshot(path=tmp_path / f"coverage-{width}-{theme}.png")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert page.locator(".ui-section-card__actions, .ui-callout, .ui-callout__actions, .metric-card").evaluate_all(
            "(elements) => elements.every(el => el.getBoundingClientRect().right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1)"
        )
        if width == 390:
            page.get_by_role("heading", name="发送前核对").evaluate("element => element.scrollIntoView({block:'start'})")
            page.screenshot(path=tmp_path / f"coverage-list-{width}-{theme}.png")
        page.get_by_role("button", name="仅使用已匹配名单").click()
        actions = page.locator(".ui-dialog__actions .ui-button")
        assert actions.evaluate_all("""buttons => buttons.every(el => {
            const first = buttons[0].getBoundingClientRect();
            const {top, height} = el.getBoundingClientRect();
            return top === first.top && height === first.height && height === (innerWidth <= 920 ? 44 : 38);
        })""")
        page.get_by_role("button", name="确认使用已匹配名单").click()
        expect(page.get_by_role("button", name="下载 EML")).to_be_enabled()
        assert _check_mail_buttons(page, width) == before
        state.update(excluded=12, long_reason=True)
        page.get_by_role("button", name="刷新总表").click()
        expect(page.get_by_text("显示 1-8 / 共 12 条")).to_be_visible()
        page.locator(".ui-section-card").first.get_by_role("button", name="下一页").click()
        expect(page.get_by_text("显示 9-12 / 共 12 条")).to_be_visible()
        assert page.locator(".data-table-mobile-card:visible .ui-status-chip").evaluate_all(
            "els => els.every(el => el.getBoundingClientRect().right <= el.closest('dd').getBoundingClientRect().right + 1)"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_coverage_no_addresses_and_unavailable_are_distinct(browser, vite_real_api_base_url):
    with browser.new_context() as context:
        page = context.new_page()
        state = {"excluded": 3}
        _stub(page, state=state)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        expect(page.get_by_text("0%", exact=True)).to_be_visible()
        expect(page.get_by_text("占全部 4 条的 100%")).to_be_visible()
        expect(page.get_by_text("没有可用的门店邮箱", exact=False)).to_be_visible()
        expect(page.get_by_role("button", name="仅使用已匹配名单")).to_have_count(0)
        expect(page.get_by_role("button", name="下载 EML")).to_be_disabled()
        with page.expect_popup() as opened:
            page.get_by_role("button", name="预览 HTML").click()
        preview = opened.value
        expect(preview.get_by_text("0%", exact=True)).to_be_visible()
        expect(preview.locator("summary")).to_contain_text("3 家门店未覆盖，涉及 4 条线索")
        preview.locator("summary").click()
        expect(preview.locator("details li")).to_have_count(3)
        expect(preview.locator("details")).to_contain_text("暂无可用收件人")
        expect(preview.locator("article, table")).to_have_count(0)
        expect(page.get_by_role("button", name="复制正文")).to_be_disabled()
        preview.close()
        for trigger, notice in [("fail", "服务店总表读取失败"), ("no_counts", "线索统计或邮箱格式异常"),
                                ("no_scope", "线索统计或邮箱格式异常"), ("changed_scope", "线索统计或邮箱格式异常"),
                                ("bad_impact", "线索统计或邮箱格式异常")]:
            state.clear()
            state[trigger] = True
            page.get_by_role("button", name="刷新总表").click()
            expect(page.get_by_text(notice, exact=False)).to_be_visible()
            expect(page.get_by_role("region", name="门店邮箱覆盖情况")).to_have_count(0)
            expect(page.get_by_role("button", name="下载 EML")).to_be_disabled()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [1440, 768, 390, 320])
def test_daily_region_receipts_and_configured_robot(browser, vite_real_api_base_url, tmp_path, width, theme):
    with browser.new_context(viewport={"width": width, "height": 940}, color_scheme=theme) as context:
        context.add_init_script(f"localStorage.setItem('dydata.theme.preference', '{theme}')")
        page = context.new_page()
        hits = _stub(page, state={"configured": True, "history": True})
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        page.get_by_role("tab", name="企微通报").click()
        expect(page.get_by_role("button", name="试发到测试群")).to_be_disabled()
        expect(page.get_by_label("通报正文 · 第 1 / 2 段")).to_have_value(PREVIEW.replace("1/1", "1/2"))
        expect(page.get_by_label("通报正文 · 第 2 / 2 段")).to_have_value("第 2 段\n\n华北大区 / 运营三区")
        expect(page.get_by_text("旧版有分段回执未知", exact=False)).to_be_visible()
        expect(page.get_by_text("显示 1-8 / 共 10 条")).to_be_visible()
        _check_kit_alignment(page, width)
        if width == 1440:
            expect(page.locator("tbody td").first).to_have_css("position", "sticky")
            expect(page.locator("thead th").first).to_have_css("position", "sticky")
            expect(page.locator("tbody td.is-numeric").first).to_have_css("text-align", "right")
            expect(page.locator("tbody tr").first.locator("td").last).to_have_css("white-space", "nowrap")
        expect(page.locator(".ui-status-chip:visible").filter(has_text="结果未知").first).to_be_visible()
        page.get_by_role("button", name="下一页").click()
        expect(page.get_by_text("显示 9-10 / 共 10 条")).to_be_visible()
        page.screenshot(path=tmp_path / f"receipts-{width}-{theme}.png")
        page.get_by_role("tab", name="机器人配置").click()
        page.get_by_role("tab", name="正式群").click()
        save = page.get_by_role("button", name="保存配置")
        expect(page.get_by_role("switch", name="每日定时推送")).to_be_checked()
        expect(page.get_by_label("每日发送时间", exact=False)).to_have_value("09:00")
        expect(save).to_be_disabled()
        _check_kit_alignment(page, width)
        if width > 1100:
            names = [page.get_by_label(label, exact=True).bounding_box() for label in ("机器人名称", "目标群名称")]
            assert abs(names[0]["y"] - names[1]["y"]) < .5 and names[0]["width"] == names[1]["width"]
        page.screenshot(path=tmp_path / f"settings-{width}-{theme}.png")
        page.get_by_label("目标群名称", exact=True).fill("Group" * 16)
        page.get_by_label("机器人名称", exact=True).fill("Name" * 15)
        hook = page.get_by_label("企微机器人 Webhook", exact=True)
        hook.fill("  ")
        expect(hook).to_have_attribute("aria-invalid", "true")
        expect(save).to_be_disabled()
        hook.fill("https://example.invalid/test-only")
        save.click()
        expect(page.get_by_role("dialog")).to_contain_text("保存会停止该群尚未发送的分段")
        expect(page.get_by_role("dialog")).to_have_accessible_name("确认正式群配置")
        assert page.locator(".ui-dialog__header h2").evaluate("el => el.clientHeight <= parseFloat(getComputedStyle(el).fontSize) * 1.5")
        assert page.locator(".ui-dialog__body").evaluate("el => el.scrollWidth <= el.clientWidth")
        page.get_by_role("button", name="取消", exact=True).click()
        assert all(hit.method == "GET" for hit in hits)


def test_daily_robot_save_locks_context_until_response(browser, vite_real_api_base_url):
    with browser.new_context() as context:
        page = context.new_page()
        hits = _stub(page, state={"configured": True})
        held = []
        page.route("**/api/v1/admin/clue-daily/robots/test", lambda route: held.append(route))
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        page.get_by_role("tab", name="机器人配置").click()
        page.get_by_label("机器人名称", exact=True).fill("新名称")
        page.get_by_role("button", name="保存配置").click()
        with page.expect_request("**/api/v1/admin/clue-daily/robots/test"):
            page.get_by_role("button", name="确认保存").click()
        expect(page.get_by_role("tab", name="正式群")).to_be_disabled()
        expect(page.get_by_role("tab", name="门店邮件")).to_be_disabled()
        expect(page.get_by_label("发报日")).to_be_disabled()
        expect(page.get_by_role("button", name="刷新", exact=True)).to_be_disabled()
        assert len(held) == 1 and held[0].request.method == "PUT"
        held[0].fulfill(status=409, json={"detail": {"code": "CLUE_DAILY_REFUSED", "message": "机器人配置已更新，请刷新后再保存"}})
        expect(page.get_by_role("tab", name="正式群")).to_be_enabled()
        expect(page.get_by_label("机器人名称", exact=True)).to_have_value("新名称")
        assert all(hit.method == "GET" for hit in hits)
