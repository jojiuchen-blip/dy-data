"""Switch periods in the finance UI without ever mixing a bill and the original."""
import csv
from urllib.parse import parse_qs, urlsplit

import pytest
from test_visual_smoke import (  # noqa: F401
    api_payload, browser, install_api_routes, live_admin_fastapi_base_url,
    vite_base_url, vite_live_admin_api_base_url,
)
from test_finance_store_archive import archive, promo_proof  # noqa: F401


def test_live_finance_archive_filtered_download(browser, vite_live_admin_api_base_url, promo_proof):
    """Use the real FastAPI handlers, including the request for the CSV file."""
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(45000)
    page.set_default_navigation_timeout(90000)
    try:
        page.goto(vite_live_admin_api_base_url + "/finance/promotion?month=2026-08", wait_until="domcontentloaded")
        page.locator(".finance-page strong:visible", has_text="销售店").first.wait_for()
        assert "0.35" in page.locator(".finance-page").inner_text()
        assert "核销店" in page.locator(".finance-page").inner_text()
        assert "00123456789012345678" in page.locator(".finance-page").inner_text()
        assert "2026-09-11" in page.locator(".finance-page").inner_text()
        assert "原表行号" not in page.locator(".finance-page").inner_text()
        with page.expect_response(lambda r: "registered-fees?" in r.url and "&q=" in r.url):
            page.locator(".finance-page input[type=search]").fill("00123456789012345678")
        with page.expect_download() as event:
            page.get_by_role("button", name="导出当前筛选结果").click()
        with event.value.path().open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        assert len(rows) == 1 and rows[0]["推广费（元）"] == "0.35"
        assert "原表行号" not in rows[0]
        assert rows[0]["推广服务费发票号码"] == "'00123456789012345678"
        page.get_by_role("button", name="查看原账单与发票").click()
        page.get_by_text("正式账单推广费总额", exact=True).first.wait_for()
        page.get_by_role("button", name="返回财务登记").click()
        page.locator(".finance-page strong:visible", has_text="核销店").first.wait_for()
    finally:
        context.close()


@pytest.mark.parametrize("width", [1440, 768, 390])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_history_switch_and_download(browser, vite_base_url, tmp_path, width, theme):
    context = browser.new_context(viewport={"width": width, "height": 850}, color_scheme=theme)
    context.add_init_script(f"localStorage.setItem('dydata.theme.preference','{theme}')")
    page = context.new_page()
    page.set_default_navigation_timeout(90000)
    page.set_default_timeout(45000)
    install_api_routes(page)
    errors = []
    bills = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: bills.append(req.url) if "/admin/finance/summary?" in req.url else None)

    def history(route):
        params = parse_qs(urlsplit(route.request.url).query)
        month = params["month"][0]
        fee = params["feeDirection"][0]
        assert params["includeStoreHistory"] == ["true"]
        amount = 1287 if month == "2026-10" else 918
        store = {"sourceRows": "3、5", "statementMonth": month, "storeId": "shop-A",
                 "subject": "示例财务主体", "storeName": "示例销售门店", "amountCent": amount}
        data = {"available": True, "version": "a"*64, "source": "STORE_HISTORY", "feeDirection": fee,
                "metricScope": "MONTH", "month": month, "amountCent": amount, "list": [store],
                "page": 1, "pageSize": 50, "total": 1, "q": ""}
        route.fulfill(status=200, content_type="application/json", body=api_payload(data))

    def download(route):
        params = parse_qs(urlsplit(route.request.url).query)
        assert params["version"] == ["a"*64] and params["month"] == ["2026-10"]
        assert params["includeStoreHistory"] == ["true"]
        route.fulfill(status=200, headers={"Content-Disposition": "attachment; filename=fees.csv"},
                      content_type="text/csv", body="示例销售门店,12.87")

    page.route("**/admin/finance/registered-fees?*", history)
    page.route("**/admin/finance/registered-fees/export?*", download)
    try:
        page.goto(vite_base_url + "/finance/promotion?month=2026-10", wait_until="domcontentloaded")
        page.locator(".finance-page strong:visible", has_text="示例销售门店").first.wait_for()
        assert "12.87" in page.locator(".finance-page").inner_text()
        assert "3、5" not in page.locator(".finance-page").inner_text()
        assert "原表行号" not in page.locator(".finance-page").inner_text()
        assert "待开票金额" not in page.locator(".finance-page").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.screenshot(path=tmp_path / f"finance-{width}-{theme}.png")
        with page.expect_download() as captured:
            page.get_by_role("button", name="导出当前筛选结果").click()
        assert "12.87" in captured.value.path().read_text(encoding="utf-8")
        page.locator(".finance-page input[type=month]").fill("2026-11")
        page.get_by_text("9.18", exact=False).first.wait_for()
        assert "2026-11" in page.url
        assert "12.87" not in page.locator(".finance-page").inner_text()
        assert not bills
        page.goto(vite_base_url + "/finance/management?month=2026-11", wait_until="domcontentloaded")
        page.locator(".finance-page strong:visible", has_text="示例销售门店").first.wait_for()
        assert "财务原表管理费总额" in page.locator(".finance-page").inner_text()
        assert "原表行号" not in page.locator(".finance-page").inner_text()
        assert "3、5" not in page.locator(".finance-page").inner_text()
        assert not bills
        with page.expect_request("**/admin/finance/summary?*"):
            page.locator(".finance-page input[type=month]").fill("2026-12")
        assert "month=2026-12" in bills[-1]
        assert not errors
    finally:
        context.close()
