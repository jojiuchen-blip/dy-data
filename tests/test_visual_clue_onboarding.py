from __future__ import annotations

import os
from collections.abc import Generator
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi import HTTPException, Request
from playwright.sync_api import Browser, Page, Route, expect
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from publication_fixture_helpers import publish_fixture

from test_visual_smoke import (
    AuthContext,
    browser,  # noqa: F401 -- shared Playwright fixture
    create_app,
    find_free_port,
    get_current_user,
    get_data_store,
    vite_real_api_base_url,  # noqa: F401 -- mocks disabled
    wait_for_url,
)
from dy_api.auth import _enforce_page_permission
from dy_api.models import Base, ClueAssignmentRound, ClueCenterOrder, DimStore


class TourDataStore:
    """Synthetic records behind the application's real FastAPI routes/schemas."""

    available = True

    def __init__(self, session) -> None:
        self.mode = "normal"
        self.username = "tour-store-a"
        self.page_keys = ("A01", "A02")
        self.release_detail = Event()
        self.requests: list[tuple[str, str]] = []
        self.queries: list[dict] = []
        self.records: list[dict] = []
        self.commits = 0
        self.session = session

    def commit(self):
        self.commits += 1

    def row(self, order: str) -> dict:
        pending = order == "tour-pending"
        writable = self.mode != "readonly"
        return {
            "assignment_round_id": f"{order}-1", "order_id": order, "round_no": 1,
            "lead_status": "active", "order_current_status": "active",
            "store_display_status": "待跟进" if pending else "已跟进",
            "current_assignment_round_id": f"{order}-1", "current_round_no": 1,
            "round_status": "active_unfollowed" if pending else "active_followed",
            "is_current_round": True, "can_operate_current_round": writable,
            "round_effective_status": "active", "assigned_store_id": "tour-store",
            "assigned_store_name": "引导演示门店", "phone_masked": "190****0000",
            "product_name": "引导测试保养服务", "product_type": "保养",
            "assigned_at": "2026-09-01T08:00:00Z", "follow_result": "pending",
        }

    def clue_filters(self, scope, *, include_assigned_stores=True):
        return {
            "assigned_stores": [], "assigned_provinces": [], "assigned_cities": [],
            "product_types": ["保养"], "default_product_type": "all",
            "lead_statuses": ["active"], "round_statuses": ["active_unfollowed"],
            "verification_statuses": [],
        }

    def _visible_product_types(self):
        return ("保养",)

    def clue_assignment_rounds(self, filters, actor):
        self.queries.append(dict(filters))
        if self.mode == "list-error":
            raise HTTPException(503, "列表测试失败")
        rows = [] if self.mode == "empty" else [self.row("tour-followed"), self.row("tour-pending")]
        status_filter = filters.get("store_display_status")
        if status_filter:
            rows = [row for row in rows if row["store_display_status"] == status_filter]
        return {
            "rows": rows,
            "pagination": {"page": 1, "page_size": filters["page_size"], "total": len(rows), "total_pages": 1},
        }

    def clue_order_detail(self, order, scope, actor):
        if self.mode == "detail-loading":
            self.release_detail.wait(timeout=15)
        if self.mode == "detail-error":
            return None
        return {
            "order_id": order, "lead_status": "active", "phone_masked": "190****0000",
            "product_name": "引导测试保养服务", "product_type": "保养",
            "rounds": [] if self.mode == "missing-round" else [self.row(order)],
            "follow_up_records": self.records,
        }

    def save_clue_follow_up(self, order, payload, actor):
        record = {
            **payload, "order_id": order, "round_no": 1,
            "follow_up_record_id": "tour-manual-record", "created_at": "2026-09-07T08:00:00Z",
        }
        self.records.append(record)
        return "success", record


@pytest.fixture()
def tour_backend(tmp_path) -> Generator[tuple[str, TourDataStore]]:
    # Publish the same two synthetic leads before the browser starts. Analytical
    # routes use a real read-only SQL session; operational scenarios stay synthetic.
    engine = create_engine(f"sqlite+pysqlite:///{(tmp_path / 'tour.sqlite').as_posix()}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as session:
        session.add(DimStore(store_id="tour-store", store_name="引导演示门店", is_active=True))
        assigned_at = datetime(2026, 9, 1, 8, tzinfo=timezone.utc)
        for order in ("tour-followed", "tour-pending"):
            followed = order == "tour-followed"
            status = "active_followed" if followed else "active_unfollowed"
            session.add(ClueCenterOrder(order_id=order, lead_status="active",
                current_assignment_round_id=f"{order}-1", current_round_status=status,
                assigned_at=assigned_at, assigned_store_id="tour-store",
                assigned_store_name="引导演示门店", product_type="保养"))
            session.add(ClueAssignmentRound(assignment_round_id=f"{order}-1", order_id=order,
                round_no=1, round_status=status, execution_mode="formal", assigned_at=assigned_at,
                assigned_store_id="tour-store", assigned_store_name="引导演示门店", is_followed=followed))
        publish_fixture(session, "clue-overview")
    publication_session = factory()
    app = create_app()
    store = TourDataStore(publication_session)
    # Fixture setup commits are excluded; count every commit during browser use,
    # preserving both the zero-write tour and the explicit manual-save assertions.
    def record_commit(_session):
        store.commit()
    event.listen(publication_session, "after_commit", record_commit)

    def current_user(request: Request):
        user = AuthContext(
            user_id=store.username, username=store.username, display_name="引导测试账号",
            role="store", store_ids=("tour-store",), auth_type="user",
            store_scope_mode="specified", page_keys=store.page_keys,
        )
        _enforce_page_permission(request, user)
        return user

    @app.middleware("http")
    async def record_requests(request: Request, call_next):
        store.requests.append((request.method, str(request.url.path)))
        return await call_next(request)

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_data_store] = lambda: store
    port = find_free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        wait_for_url(f"{base}/docs")
        yield base, store
    finally:
        store.release_detail.set()
        server.should_exit = True
        thread.join(timeout=10)
        event.remove(publication_session, "after_commit", record_commit)
        publication_session.close()
        engine.dispose()


def connect_backend(page: Page, base: str) -> None:
    def forward(route: Route):
        url = urlsplit(route.request.url)
        response = route.fetch(url=f"{base}{url.path}" + (f"?{url.query}" if url.query else ""))
        route.fulfill(response=response)
    page.route("**/api/v1/**", forward)


def open_clue_list(page: Page, url: str) -> None:
    # Page load can precede either initial API response on a busy runner.
    # Register both listeners before navigation so response order doesn't matter.
    with (
        page.expect_response("**/api/v1/clues/filters*") as filters,
        page.expect_response("**/api/v1/clues/assignment-rounds?*") as initial,
    ):
        page.goto(url)
    assert filters.value.ok, f"Clue filters returned HTTP {filters.value.status}"
    assert initial.value.ok, f"Clue list returned HTTP {initial.value.status}"


def close_backend_context(page: Page, store: TourDataStore) -> None:
    # Context.close disposes route.fetch responses before stopping callbacks.
    # Release synthetic slow responses and drain handlers while requests live.
    store.release_detail.set()
    try:
        page.unroute_all(behavior="wait")
    finally:
        page.context.close()


def tour_at(page: Page, step: str):
    marker = page.locator(f'[data-clue-tour-step="{step}"]')
    expect(marker).to_be_visible()
    return page.locator(".guided-tour")


def advance(page: Page, step: str):
    page.locator(".guided-tour").get_by_role("button", name="下一步", exact=True).click()
    return tour_at(page, step)


def assert_geometry(page: Page) -> None:
    # Wait for scrolling and ResizeObserver positioning, then verify containment and separation.
    page.wait_for_function("""() => {
      const panel = document.querySelector('.guided-tour');
      const light = document.querySelector('.guided-tour__spotlight');
      if (!panel || !light) return false;
      const a = panel.getBoundingClientRect(), b = light.getBoundingClientRect();
      const visible = [a,b].every(r => r.width > 0 && r.height > 0 &&
        r.left >= 0 && r.top >= 0 && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1);
      const separate = a.right <= b.left + 1 || b.right <= a.left + 1 ||
        a.bottom <= b.top + 1 || b.bottom <= a.top + 1;
      const selector = light.getAttribute('data-tour-target');
      const targets = selector ? [...document.querySelectorAll(selector)] : [];
      const hit = targets.some(e => { const r=e.getBoundingClientRect(); return (
        r.width > 0 && r.height > 0 && r.left < b.right && r.right > b.left &&
        r.top < b.bottom && r.bottom > b.top); });
      return visible && separate && hit;
    }""", timeout=10_000)


def save_evidence(page: Page, tmp_path: Path, name: str) -> None:
    target = Path(os.environ.get("DYDATA_TOUR_ARTIFACT_DIR", str(tmp_path)))
    target.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(target / f"{name}.png"))


def assert_read_only_tour(store: TourDataStore) -> None:
    assert store.commits == 0
    assert store.records == []
    assert all(method == "GET" for method, _ in store.requests)
    assert not any("/phone" in path or "/export" in path for _, path in store.requests)


@pytest.mark.parametrize("viewport", [(1440, 900), (768, 1024), (390, 844)])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_seven_step_tour_with_real_api_and_no_business_writes(
    browser: Browser, vite_real_api_base_url: str, tour_backend, tmp_path: Path, viewport, theme,
):
    base, store = tour_backend
    context = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]}, color_scheme=theme)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues?product_type=保养")
        expect(page.get_by_role("heading", name="经营线索概览")).to_be_visible()
        page.get_by_role("button", name="开始引导", exact=True).click()
        tour_at(page, "navigation")
        assert_geometry(page)
        advance(page, "status")
        assert "/clues/details?" in page.url
        assert_geometry(page)
        advance(page, "detail")
        assert_geometry(page)
        advance(page, "contact")
        expect(page.locator(".guided-tour").get_by_role("button", name="下一步", exact=True)).to_be_enabled()
        assert_geometry(page)
        assert any(path.endswith("/orders/tour-pending") for _, path in store.requests)
        assert page.locator(".clue-detail-modal").evaluate("e => e.closest('.ui-dialog-backdrop').inert")
        assert page.locator("#root").evaluate("e => e.inert")
        for _ in range(9):
            page.keyboard.press("Tab")
            assert page.locator(".guided-tour").evaluate("e => e.contains(document.activeElement)")
        save_evidence(page, tmp_path, f"{theme}-{viewport[0]}-contact")
        advance(page, "follow-up")
        assert_geometry(page)
        save_evidence(page, tmp_path, f"{theme}-{viewport[0]}-follow-up")
        advance(page, "save")
        assert_geometry(page)
        advance(page, "history")
        assert_geometry(page)
        page.locator(".guided-tour").get_by_role("button", name="上一步").click()
        tour_at(page, "save")
        advance(page, "history")
        page.locator(".guided-tour").get_by_role("button", name="完成引导").click()
        expect(page.locator(".guided-tour")).to_have_count(0)
        expect(page.locator(".clue-detail-modal")).to_have_count(0)
        expect(page.get_by_role("button", name="新手引导", exact=True)).to_be_focused()
        assert not page.locator("#root").evaluate("e => e.inert")
        assert all(query["product_type"] == "保养" and not query["store_display_status"] for query in store.queries)
        assert_read_only_tour(store)
        assert errors == []
    finally:
        close_backend_context(page, store)


def test_saved_follow_up_is_visible_without_detail_and_list_reads(browser, vite_real_api_base_url, tour_backend):
    """A completed write must not wait for either read to show up."""
    base, store = tour_backend
    page = browser.new_page(viewport={"width": 390, "height": 844})
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details?store_display_status=待跟进")
        page.get_by_role("button", name="稍后再").click()
        page.locator(".clue-card-list .clue-detail-trigger").first.click()
        detail = page.locator(".clue-detail-modal")
        note = detail.get_by_role("textbox", name="本次跟进结论/备注")
        note.fill("已确认明天回访")
        reads = []
        def reject_refresh(route):
            reads.append(route.request.url)
            route.abort()
        page.route("**/api/v1/clues/orders/*", reject_refresh)
        page.route("**/api/v1/clues/assignment-rounds*", reject_refresh)
        with page.expect_response(lambda res: res.url.endswith("/follow-up") and res.ok):
            detail.get_by_role("button", name="保存本次跟进").click()
        expect(detail.locator(".clue-followup-history")).to_contain_text("已确认明天回访", timeout=2000)
        expect(detail.get_by_text("跟进已保存", exact=True)).to_be_visible()
        expect(note).to_have_value("")
        expect(detail.locator(".clue-followup-status-card")).to_contain_text("已跟进")
        assert store.commits == 1
        assert not reads
    finally:
        close_backend_context(page, store)


def test_save_failure_preserves_draft_and_retry_closes_round(browser, vite_real_api_base_url, tour_backend):
    base, store = tour_backend
    page = browser.new_page(viewport={"width": 390, "height": 844})
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details")
        page.get_by_role("button", name="稍后再看").click()
        page.locator(".clue-card-list .clue-detail-trigger").first.click()
        detail = page.locator(".clue-detail-modal")
        note = detail.get_by_role("textbox", name="本次跟进结论/备注")
        note.fill("客户要求换店")
        detail.get_by_role("radio", name="客户要求换门店").check()
        save = detail.get_by_role("button", name="保存本次跟进")
        page.route("**/follow-up", lambda route: route.fulfill(status=503, json={"detail": "服务繁忙"}), times=1)
        save.click()
        expect(detail.get_by_role("alert")).to_be_visible()
        expect(note).to_have_value("客户要求换店")
        expect(detail.get_by_text("跟进已保存", exact=True)).to_have_count(0)
        assert store.commits == 0
        save.click()
        expect(detail.locator(".clue-followup-history")).to_contain_text("客户要求换店")
        expect(detail.locator(".clue-followup-status-card")).to_contain_text("客户要求换门店")
        expect(save).to_have_count(0)
        expect(detail.get_by_role("button", name="查看完整手机号")).to_have_count(0)
        assert store.commits == 1
        previous_queries = len(store.queries)
        with page.expect_response(lambda res: "/assignment-rounds" in res.url):
            detail.get_by_role("button", name="关闭线索详情").click()
        assert len(store.queries) == previous_queries + 1
    finally:
        close_backend_context(page, store)


def test_late_save_never_overwrites_next_order(browser, vite_real_api_base_url, tour_backend):
    base, store = tour_backend
    page = browser.new_page(viewport={"width": 1440, "height": 960})
    connect_backend(page, base)
    held = []
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details")
        page.get_by_role("button", name="稍后再看").click()
        page.locator(".clue-table-view .clue-detail-trigger:visible").first.click()
        detail = page.locator(".clue-detail-modal")
        note = detail.get_by_role("textbox", name="本次跟进结论/备注")
        note.fill("第一条的备注")
        page.route("**/follow-up", lambda route: held.append(route))
        with page.expect_request("**/follow-up"):
            detail.locator("form").evaluate("form => { form.requestSubmit(); form.requestSubmit(); }")
        expect(detail.get_by_role("button", name="保存中")).to_be_disabled()
        expect(detail.get_by_text("跟进已保存", exact=True)).to_have_count(0)
        expect(note).to_have_value("第一条的备注")
        detail.get_by_role("button", name="下一条线索").click()
        expect(detail.get_by_text("第 2 / 2 条")).to_be_visible()
        assert len(held) == 1
        held.pop().fallback()
        expect(note).to_be_enabled()
        expect(note).to_have_value("")
        expect(detail.locator(".clue-followup-history")).not_to_contain_text("第一条的备注")
        expect(detail.get_by_text("跟进已保存", exact=True)).to_have_count(0)
        assert store.commits == 1
    finally:
        for route in held:
            route.abort()
        close_backend_context(page, store)


def test_back_escape_replay_drafts_and_manual_save(browser: Browser, vite_real_api_base_url: str, tour_backend, tmp_path: Path):
    base, store = tour_backend
    context = browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
    page = context.new_page()
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details?store_display_status=待跟进")
        page.get_by_role("button", name="开始引导").click()
        advance(page, "status")
        advance(page, "detail")
        advance(page, "contact")
        expect(page.locator(".guided-tour").get_by_role("button", name="下一步")).to_be_enabled()
        assert_geometry(page)
        save_evidence(page, tmp_path, "reduced-motion-390-contact")
        page.locator(".guided-tour").get_by_role("button", name="上一步").click()
        tour_at(page, "detail")
        expect(page.locator(".clue-detail-modal")).to_have_count(0)
        advance(page, "contact")
        page.keyboard.press("Escape")
        expect(page.locator(".ui-dialog-backdrop")).to_have_count(0)
        expect(page.get_by_role("button", name="新手引导", exact=True)).to_be_focused()
        assert not page.locator("#root").evaluate("e => e.inert")
        assert all(query["store_display_status"] == "待跟进" for query in store.queries)
        assert_read_only_tour(store)
        page.reload()
        expect(page.get_by_role("button", name="新手引导", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="开始引导")).to_have_count(0)
        page.get_by_role("button", name="新手引导", exact=True).click()
        tour_at(page, "navigation")
        page.locator(".guided-tour").get_by_role("button", name="跳过引导").click()
        page.locator('.clue-card-list .clue-detail-trigger').first.click()
        detail = page.locator(".clue-detail-modal")
        note = detail.get_by_role("textbox", name="本次跟进结论/备注")
        note.fill("客户约定周五到店")
        expect(page.locator(".clue-onboarding-heading-actions button")).to_be_disabled()
        expect(note).to_have_value("客户约定周五到店")
        detail.get_by_role("button", name="保存本次跟进").click()
        expect(detail.locator(".clue-followup-history")).to_contain_text("客户约定周五到店")
        assert store.commits == 1
        detail.get_by_role("button", name="关闭线索详情").click()
        assert not page.locator("#root").evaluate("e => e.inert")
    finally:
        close_backend_context(page, store)


@pytest.mark.parametrize("mode", ["empty", "readonly", "list-error", "detail-error", "missing-round"])
def test_unavailable_data_has_a_short_exitable_tour(browser: Browser, vite_real_api_base_url: str, tour_backend, mode):
    base, store = tour_backend
    store.mode = mode
    context = browser.new_context(viewport={"width": 768, "height": 1024})
    page = context.new_page()
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details")
        page.get_by_role("button", name="开始引导").click()
        advance(page, "status")
        advance(page, "detail")
        if mode in ("empty", "list-error"):
            expect(page.locator(".guided-tour")).to_contain_text("3 / 3" if mode == "empty" else "加载失败")
        else:
            advance(page, "contact")
        if mode == "readonly":
            expect(page.locator(".guided-tour")).to_contain_text("不可编辑")
            expect(page.locator(".clue-followup-form")).to_have_count(0)
            advance(page, "history")
            expect(page.locator(".guided-tour")).to_contain_text("5 / 5")
            page.locator(".guided-tour").get_by_role("button", name="完成引导").click()
        else:
            page.locator(".guided-tour").get_by_role("button", name="结束引导").click()
        expect(page.locator(".ui-dialog-backdrop")).to_have_count(0)
        assert not page.locator("#root").evaluate("e => e.inert")
        assert_read_only_tour(store)
    finally:
        close_backend_context(page, store)


def test_preferences_are_per_account_and_storage_failure_is_safe(browser: Browser, vite_real_api_base_url: str, tour_backend):
    base, store = tour_backend
    context = browser.new_context()
    page = context.new_page()
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details")
        page.get_by_role("button", name="稍后再看").click()
        page.reload()
        expect(page.get_by_role("button", name="新手引导", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="开始引导")).to_have_count(0)
        store.username = "tour-store-b"
        page.reload()
        expect(page.get_by_role("button", name="开始引导")).to_be_visible()
        page.add_init_script("""(() => {
          const get = Storage.prototype.getItem, set = Storage.prototype.setItem;
          Storage.prototype.getItem = function(key) {
            if(key.startsWith('dy-data:clue-onboarding:')) throw new Error('storage blocked');
            return get.call(this,key);
          };
          Storage.prototype.setItem = function(key,value) {
            if(key.startsWith('dy-data:clue-onboarding:')) throw new Error('storage blocked');
            return set.call(this,key,value);
          };
        })()""")
        page.reload()
        page.get_by_role("button", name="稍后再看").click()
        page.get_by_role("button", name="新手引导", exact=True).click()
        tour_at(page, "navigation")
        page.keyboard.press("Escape")
        expect(page.locator(".guided-tour")).to_have_count(0)
        expect(page.get_by_role("button", name="开始引导")).to_have_count(0)
        assert not page.locator("#root").evaluate("e => e.inert")
    finally:
        close_backend_context(page, store)


def test_no_detail_permission_has_no_invitation_or_navigation(browser: Browser, vite_real_api_base_url: str, tour_backend):
    base, store = tour_backend
    store.page_keys = ("A01",)
    context = browser.new_context()
    page = context.new_page()
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues")
        expect(page.get_by_role("heading", name="经营线索概览")).to_be_visible()
        expect(page.get_by_role("button", name="新手引导", exact=True)).to_have_count(0)
        expect(page.locator('[data-clue-tour="navigation"]')).to_have_count(0)
        assert page.request.get(f"{base}/api/v1/clues/assignment-rounds").status == 403
    finally:
        close_backend_context(page, store)


def test_missing_target_and_slow_detail_can_exit(browser: Browser, vite_real_api_base_url: str, tour_backend):
    base, store = tour_backend
    context = browser.new_context()
    page = context.new_page()
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details")
        page.get_by_role("button", name="开始引导").click()
        tour_at(page, "navigation")
        page.locator('[data-clue-tour="navigation"]').evaluate_all("items => items.forEach(e => e.removeAttribute('data-clue-tour'))")
        page.locator(".guided-tour").get_by_role("button", name="结束引导").click(timeout=12_000)
        expect(page.locator(".guided-tour")).to_have_count(0)
        page.reload()
        store.mode = "detail-loading"
        page.get_by_role("button", name="新手引导", exact=True).click()
        advance(page, "status")
        advance(page, "detail")
        # Stall the browser response without blocking its event dispatcher.
        held_routes = []
        page.route("**/api/v1/clues/orders/*", lambda route: held_routes.append(route))
        advance(page, "contact")
        page.locator(".guided-tour").get_by_role("button", name="结束引导").click(timeout=12_000)
        expect(page.locator(".ui-dialog-backdrop")).to_have_count(0)
        assert not page.locator("#root").evaluate("e => e.inert")
        for route in held_routes:
            route.abort()
        assert_read_only_tour(store)
    finally:
        close_backend_context(page, store)


def test_resize_switches_to_visible_targets(browser: Browser, vite_real_api_base_url: str, tour_backend, tmp_path: Path):
    base, store = tour_backend
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    page = context.new_page()
    connect_backend(page, base)
    try:
        page.goto(f"{vite_real_api_base_url}/clues/details")
        page.get_by_role("button", name="开始引导").click()
        tour_at(page, "navigation")
        page.set_viewport_size({"width": 390, "height": 844})
        assert_geometry(page)
        advance(page, "status")
        assert_geometry(page)
        advance(page, "detail")
        assert_geometry(page)
        advance(page, "contact")
        expect(page.locator(".guided-tour").get_by_role("button", name="下一步")).to_be_enabled()
        advance(page, "follow-up")
        page.set_viewport_size({"width": 768, "height": 1024})
        assert_geometry(page)
        save_evidence(page, tmp_path, "reduced-motion-resize-768-follow-up")
        page.set_viewport_size({"width": 1440, "height": 900})
        assert_geometry(page)
        page.keyboard.press("Escape")
        expect(page.locator(".ui-dialog-backdrop")).to_have_count(0)
        assert not page.locator("#root").evaluate("e => e.inert")
        assert_read_only_tour(store)
    finally:
        close_backend_context(page, store)


def test_tour_waits_for_current_filter_refresh(browser: Browser, vite_real_api_base_url: str, tour_backend):
    base, store = tour_backend
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    connect_backend(page, base)
    try:
        open_clue_list(page, f"{vite_real_api_base_url}/clues/details")
        expect(page.locator(".clue-table-view .clue-detail-trigger:visible")).to_have_count(2)
        held_routes: list[Route] = []
        page.route("**/api/v1/clues/assignment-rounds?*", lambda route: held_routes.append(route))
        page.locator("#clue-status-filter").click()
        page.get_by_role("option", name="待跟进", exact=True).click()
        page.get_by_role("button", name="开始引导").click()
        advance(page, "status")
        advance(page, "detail")
        expect(page.locator(".guided-tour")).to_contain_text("正在加载当前筛选结果")
        expect(page.locator(".guided-tour").get_by_role("button", name="下一步", exact=True)).to_be_disabled()
        assert not any("/clues/orders/" in path for _, path in store.requests)
        assert held_routes
        for route in held_routes:
            url = urlsplit(route.request.url)
            route.fulfill(response=route.fetch(url=f"{base}{url.path}?{url.query}"))
        expect(page.locator(".guided-tour").get_by_role("button", name="下一步", exact=True)).to_be_enabled()
        advance(page, "contact")
        expect(page.locator(".guided-tour").get_by_role("button", name="下一步", exact=True)).to_be_enabled()
        assert any(path.endswith("/orders/tour-pending") for _, path in store.requests)
        assert not any(path.endswith("/orders/tour-followed") for _, path in store.requests)
        page.keyboard.press("Escape")
        assert_read_only_tour(store)
    finally:
        close_backend_context(page, store)
