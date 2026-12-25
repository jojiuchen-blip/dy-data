"""Real FastAPI + Chromium regression for independent month/cumulative readiness.

The database and collection evidence are synthetic and isolated. HTTP readers,
publication pinning, React pages and shared selection controls are production code.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
from datetime import datetime
from unittest.mock import patch

import pytest
import uvicorn
from playwright.sync_api import expect
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_visual_smoke import browser, find_free_port, stop_process_tree, wait_for_url
from test_dashboard_publication_browser import WEB
from publication_fixture_helpers import publish_fixture, ready_periods_fixture
from dy_api.access_control import ALL_PAGE_KEYS
from dy_api.auth import AuthContext, get_current_user
from dy_api.db import Base
from dy_api.main import create_app
from dy_api.models import (
    DimStore, SettlementMonthlyOverlay, SettlementProjectionActive,
    SettlementProjectionGeneration, SettlementProjectionPartitionManifest,
    SettlementRankingOverlay, SettlementStatement,
)
from dy_api.routes._data import get_session_dependency
from apps.api.dy_api.dashboard_publications import commission_monthly, finance


@pytest.fixture(scope="module")
def availability_api(request, tmp_path_factory):
    complete = request.param in {"complete", "pagination"}
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path_factory.mktemp('monthly-availability') / 'db.sqlite3'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as session:
        session.add(SettlementProjectionGeneration(generation_id="monthly-source", state="published",
                                                   input_fingerprint="monthly-availability"))
        session.flush()
        session.add(SettlementProjectionActive(projection_name="settlement", generation_id="monthly-source"))
        for kind, partition in (("monthly", "2026-09"), ("ranking", "monthly:2026-09"),
                                ("ranking", "cumulative:2026-09")):
            session.add(SettlementProjectionPartitionManifest(generation_id="monthly-source", artifact=kind,
                partition_key=partition, source_kind="overlay", data_generation_id="monthly-source"))
        stores = [("fee-store", 12345), ("zero-store", 0)]
        if request.param == "pagination":
            stores += [(f"page-store-{index:02d}", 0) for index in range(22)]
        for store_id, amount in stores:
            session.add(DimStore(store_id=store_id, store_name=store_id, is_active=True))
            session.add(SettlementMonthlyOverlay(generation_id="monthly-source", partition_key="2026-09",
                month="2026-09", store_id=store_id, product_scope="all", product_type="all",
                promotion_net_fee_cent=amount, management_net_fee_cent=amount))
            for period_type, partition in ((1, "monthly:2026-09"), (2, "cumulative:2026-09")):
                session.add(SettlementRankingOverlay(generation_id="monthly-source", partition_key=partition,
                    period_type=period_type, period_key="2026-09", month="2026-09", store_id=store_id,
                    store_name=store_id, promotion_net_fee_cent=amount * period_type, management_net_fee_cent=amount * period_type))
            session.add(SettlementStatement(statement_id=f"bill-{store_id}", store_id=store_id,
                statement_month="2026-09", version_no=1, is_current=True, statement_status=1,
                promotion_original_fee_cent=amount, promotion_net_fee_cent=amount,
                management_original_fee_cent=amount, management_net_fee_cent=amount))

        def build_with_evidence(session, publication_id, cutoff):
            evidence = ready_periods_fixture(session, cutoff)
            evidence["months"]["2026-08"]["ready"] = complete
            with patch.object(finance.period_readiness, "capture", return_value=evidence):
                stats = finance.build_settlement(session, publication_id, cutoff)
            session.execute(commission_monthly.rows.insert(), [
                {
                    "publication_id": publication_id,
                    "month": "2026-09",
                    "store_id": store_id,
                    "store_name": store_id,
                    "product_type": "养车服务",
                    "is_formal": True,
                    "sales_commission_base_cent": amount * 11,
                    "verified_commission_base_cent": amount * 10,
                    "promotion_month_fee_cent": amount,
                }
                for store_id, amount in stores
            ])
            return stats

        publication = publish_fixture(session, "settlement", builder=build_with_evidence)
    previous = os.environ.get("DY_API_CORS_ORIGINS")
    os.environ["DY_API_CORS_ORIGINS"] = "*"
    app = create_app()

    def user():
        return AuthContext(user_id="monthly-ui", username="monthly-ui", display_name="Monthly UI",
            role="admin", store_ids=(), store_scope_mode="all", auth_type="env_admin",
            page_keys=tuple(ALL_PAGE_KEYS))

    def database():
        with factory() as session:
            yield session

    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_session_dependency] = database
    port = find_free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    try:
        wait_for_url(f"{url}/docs")
        yield url, publication.id
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        engine.dispose()
        if previous is None:
            os.environ.pop("DY_API_CORS_ORIGINS", None)
        else:
            os.environ["DY_API_CORS_ORIGINS"] = previous


@pytest.fixture(scope="module")
def availability_web(availability_api, tmp_path_factory):
    port = find_free_port()
    with (tmp_path_factory.mktemp("monthly-vite") / "vite.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [shutil.which("node"), str(WEB / "node_modules/vite/bin/vite.js"),
             "--host", "127.0.0.1", "--port", str(port), "--strictPort"], cwd=WEB,
            env={**os.environ, "VITE_USE_MOCKS": "false", "VITE_API_BASE_URL": f"{availability_api[0]}/api/v1"},
            stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        url = f"http://127.0.0.1:{port}"
        try:
            wait_for_url(url)
            yield url
        finally:
            stop_process_tree(process)


def metric(page, label):
    return page.locator(".metric-card").filter(has=page.locator(".metric-card__label", has_text=label))


@pytest.mark.parametrize("availability_api", ["mixed"], indirect=True)
@pytest.mark.parametrize("viewport", [(390, 844), (768, 1024), (1440, 1000)])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_month_ready_pages_show_monthly_commission_and_keep_billing_actions(
    browser, availability_web, availability_api, tmp_path, viewport, theme,
):
    context = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]})
    context.add_init_script(f"localStorage.setItem('dydata.theme.preference', '{theme}')")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        with page.expect_response(lambda r: "/store-ranking/commission?" in r.url) as response:
            page.goto(f"{availability_web}/ranking?periodKey=2026-09")
        assert response.value.status == 200
        data = response.value.json()["data"]
        assert data["dataStatus"] == "READY"
        assert data["totals"] == {
            "salesCommissionBaseCent": 135795,
            "verifiedCommissionBaseCent": 123450,
            "promotionMonthFeeCent": 12345,
        }
        expect(metric(page, "分佣销售基数")).to_contain_text("1,357.95")
        expect(metric(page, "分佣核销基数")).to_contain_text("1,234.50")
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")
        expect(page.locator(".metric-card")).to_have_count(3)
        expect(page.locator("main")).not_to_contain_text("累计")
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("th").first.evaluate("node => getComputedStyle(node).position") == "sticky"
        assert page.locator("tbody td").first.evaluate("node => getComputedStyle(node).position") == "sticky"
        page.get_by_role("button", name="排行依据", exact=True).click()
        expect(page.get_by_role("option", name="当期推广服务费", exact=True)).to_be_enabled()
        expect(page.get_by_role("option", name="分佣核销基数", exact=True)).to_be_enabled()
        page.keyboard.press("Escape")
        expect(page.get_by_role("button", name="统计方式", exact=True)).to_have_count(0)
        assert "periodType" not in response.value.url
        page.screenshot(path=str(tmp_path / f"monthly-ranking-{theme}.png"))

        with page.expect_response(lambda r: "/monthly-settlement?" in r.url) as response:
            page.goto(f"{availability_web}/settlement?storeId=fee-store&month=2026-09")
        assert response.value.status == 200
        assert response.value.json()["data"]["computedCumulative"] == {
            "promotionNetFeeCent": None, "managementNetFeeCent": None,
        }
        for label in ("当期推广服务费", "当期管理服务费"):
            expect(metric(page, label)).to_contain_text("123.45")
        for label in ("累计推广服务费", "累计管理服务费"):
            expect(metric(page, label)).to_contain_text("暂不可用")
        expect(page.get_by_role("button", name="确认推广服务费", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="确认管理服务费", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="发起账单异议", exact=True)).to_be_enabled()
        page.screenshot(path=str(tmp_path / "monthly-settlement-partial-cumulative.png"))
        assert errors == []
    finally:
        context.close()


@pytest.mark.parametrize("availability_api", ["mixed"], indirect=True)
def test_cumulative_deep_link_opens_corresponding_monthly_basis_on_same_publication(
    browser, availability_web, availability_api,
):
    context = browser.new_context()
    page = context.new_page()
    try:
        with page.expect_response(lambda r: "/store-ranking/commission?" in r.url) as response:
            page.goto(f"{availability_web}/ranking?periodKey=2026-09&rankingBasis=PROMOTION_FEE_CUMULATIVE")
        assert response.value.status == 200
        assert response.value.json()["meta"]["publication"]["id"] == availability_api[1]
        assert "rankingBasis=PROMOTION_FEE_MONTH" in response.value.url
        assert "rankingBasis=PROMOTION_FEE_MONTH" in page.url
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")
        expect(page.get_by_role("button", name="统计方式", exact=True)).to_have_count(0)
        expect(page.get_by_role("alert")).to_have_count(0)
    finally:
        context.close()


@pytest.mark.parametrize("availability_api", ["complete"], indirect=True)
def test_monthly_sort_keeps_numeric_zero_and_period(browser, availability_web):
    context = browser.new_context()
    page = context.new_page()
    try:
        page.goto(f"{availability_web}/ranking?periodKey=2026-09")
        expect(page.locator("tbody tr").filter(has_text="zero-store")).to_contain_text("0.00")
        page.get_by_role("button", name="排行依据", exact=True).click()
        with page.expect_response(lambda r: "/store-ranking/commission?" in r.url
                                  and "rankingBasis=VERIFIED_BASE_MONTH" in r.url) as response:
            page.get_by_role("option", name="分佣核销基数", exact=True).click()
        assert response.value.status == 200
        data = response.value.json()["data"]
        assert data["periodKey"] == "2026-09"
        assert data["totals"]["verifiedCommissionBaseCent"] == 123450
        assert data["list"][0]["promotionMonthFeeCent"] == 12345
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")
        expect(page.locator(".metric-card")).to_have_count(3)
        page.goto(f"{availability_web}/settlement?storeId=zero-store&month=2026-09")
        expect(metric(page, "累计推广服务费")).to_contain_text("0.00")
        expect(metric(page, "累计管理服务费")).to_contain_text("0.00")
        expect(page.get_by_text("暂不可用", exact=True)).to_have_count(0)
    finally:
        context.close()


@pytest.mark.parametrize("availability_api", ["mixed", "complete"], indirect=True)
def test_legacy_cumulative_url_is_normalized_without_using_stored_cumulative_filters(
    browser, availability_web, availability_api,
):
    context = browser.new_context()
    page = context.new_page()
    context.add_init_script("localStorage.setItem('ranking', JSON.stringify({periodType:'CUMULATIVE',rankingBasis:'PROMOTION_FEE_CUMULATIVE'}))")
    responses = []
    page.on("response", lambda response: responses.append(response) if "/store-ranking/commission?" in response.url else None)
    try:
        page.goto(f"{availability_web}/ranking?periodKey=2026-09&periodType=CUMULATIVE&rankingBasis=PROMOTION_FEE_CUMULATIVE&sortBy=SALES_AMOUNT")
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")
        assert responses
        assert all("periodType" not in response.url for response in responses)
        assert all("rankingBasis=PROMOTION_FEE_MONTH" in response.url for response in responses)
        assert "periodType" not in page.url
        assert "rankingBasis=PROMOTION_FEE_MONTH" in page.url
        expect(page.get_by_role("button", name="统计方式", exact=True)).to_have_count(0)
        page.reload()
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")
        assert all("periodType" not in response.url for response in responses)
    finally:
        context.close()


@pytest.mark.parametrize("availability_api", ["pagination"], indirect=True)
def test_monthly_ranking_pagination_search_and_drilldown_share_period(browser, availability_web):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    responses = []
    page.on("response", lambda response: responses.append(response) if "/store-ranking/commission?" in response.url else None)
    try:
        with page.expect_response(lambda response: "/store-ranking/commission?" in response.url) as initial:
            page.goto(f"{availability_web}/ranking?periodKey=2026-09&periodType=CUMULATIVE")
        assert initial.value.status == 200
        assert initial.value.json()["data"]["total"] == 24
        expect(page.get_by_role("navigation", name="表格分页")).to_contain_text("共 24 条")
        with page.expect_response(lambda response: "/store-ranking/commission?" in response.url and "page=2" in response.url) as second:
            page.get_by_role("button", name="下一页", exact=True).click()
        assert second.value.status == 200
        assert second.value.json()["data"]["page"] == 2
        assert second.value.json()["data"]["totals"]["promotionMonthFeeCent"] == 12345
        expect(page.get_by_role("navigation", name="表格分页")).to_contain_text("显示 21-24")
        with page.expect_response(lambda response: "/store-ranking/commission?" in response.url and "q=fee-store" in response.url) as searched:
            page.get_by_label("搜索门店", exact=True).fill("fee-store")
        assert searched.value.json()["data"]["page"] == 1
        assert searched.value.json()["data"]["total"] == 1
        assert all("periodType" not in response.url for response in responses)
        link = page.locator('tbody tr[role="link"]').filter(has_text="fee-store")
        with page.expect_response(lambda response: "/monthly-settlement?" in response.url) as drilled:
            link.click()
        assert drilled.value.status == 200
        assert drilled.value.json()["data"]["month"] == "2026-09"
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")
    finally:
        context.close()


@pytest.mark.parametrize("availability_api", ["mixed"], indirect=True)
def test_menu_default_month_and_legacy_scope_are_read_only_in_real_api(
    browser, availability_web, availability_api,
):
    """The real API accepts completed-month reads and refuses an unready month."""
    context = browser.new_context()
    page = context.new_page()
    mutations = []
    page.on("request", lambda request: mutations.append(request.url)
            if request.method not in {"GET", "HEAD", "OPTIONS"} else None)
    try:
        page.clock.install(time=datetime.fromisoformat("2026-10-01T00:00:00+08:00"))
        with page.expect_response(lambda response: "/store-ranking/commission?" in response.url) as read:
            page.goto(f"{availability_web}/ranking?productScope=obsolete&product_scope=obsolete")
        assert read.value.status == 200
        assert "periodKey=2026-09" in read.value.url
        assert "productScope=" not in read.value.url
        assert "product_scope=" not in read.value.url
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")
        assert "productScope=" not in page.url

        with page.expect_response(lambda response: "/store-ranking/commission?" in response.url) as normalized:
            page.goto(f"{availability_web}/ranking?periodKey=2026-09&product_type=obsolete&q={'x' * 270}")
        assert normalized.value.status == 200
        assert normalized.value.json()["data"]["productType"] == "all"
        assert f"q={'x' * 255}&" in normalized.value.url
        expect(page.get_by_text("原商品类型当前不可用，已切换为全部商品。", exact=True)).to_be_visible()
        page.get_by_label("搜索门店", exact=True).fill("")
        expect(metric(page, "当期推广服务费")).to_contain_text("123.45")

        with page.expect_response(lambda response: "/store-ranking/commission?" in response.url) as unready:
            page.goto(f"{availability_web}/ranking?periodKey=2026-08")
        assert unready.value.status == 503
        expect(page.get_by_text("本账期分佣数据尚未准备完成，可切换账期查看。", exact=True)).to_be_visible()
        expect(page.locator(".metric-card__value")).to_have_text(["—"] * 3)
        with page.expect_response(lambda response: "/store-ranking/commission?" in response.url) as refreshed:
            page.reload()
        assert refreshed.value.status == 503
        assert "periodKey=2026-08" in refreshed.value.url
        assert mutations == []
    finally:
        context.close()
