"""No external requests. Exercise the authenticated routes, calendar and receipt transitions."""

from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from playwright.sync_api import expect
from sqlalchemy.orm import sessionmaker
from test_api_access_control import _login, client  # noqa: F401
from test_clue_daily import HOOK, KEY, PATH
from test_clue_daily_browser import _stub
from test_visual_smoke import api_payload, browser, vite_real_api_base_url  # noqa: F401

from apps.api.dy_api.cloud_push import business, config, posters, runner, sales, sms
from apps.api.dy_api.cloud_push.source import PRODUCTS, TZ, DataError
from apps.api.dy_api.models import User
from apps.api.dy_api.routes.clue_daily import CloudChange

URL = PATH + "/cloud"
FORM = dict(version=0, group="核对群", webhook=HOOK + KEY, enabled=True)
NOW = datetime.now(TZ).replace(hour=7, minute=0)
DAY = NOW.date()


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("DY_CLUE_DAILY_SECRET", "test-only" * 5)

    def refuse(*args, **kwargs):
        raise AssertionError("network disabled")

    monkeypatch.setattr(runner.delivery, "_post", refuse)


@pytest.mark.parametrize("username", ["store-user", "db-admin"])
def test_denied(client, db_session, username):
    if username == "db-admin":
        db_session.get(User, username).store_scope_mode = "specified"
        db_session.commit()
    _login(client, username)
    assert client.get(URL).status_code == 403
    assert client.post(URL + "/preview/sales").status_code == 403
    assert client.get(URL + "/preview/gz/sample").status_code == 403
    assert client.put(URL + "/sms", json=FORM).status_code == 403


def test_readback_key_isolation_and_conflicts(client, db_session):
    _login(client, "system-admin", "test-password")
    assert client.put(URL + "/sales", json=FORM).status_code == 200
    response = client.get(URL)
    assert KEY not in response.text and response.headers["cache-control"] == "no-store"
    targets = response.json()["data"]["targets"]
    assert len(targets) == 8 and targets[0]["enabled"]
    assert sum(len(r["areas"]) for r in targets) == 17
    assert KEY not in db_session.get(config.Robot, "sales").encrypted_key
    assert client.get(PATH).json()["data"]["robots"] == []
    for target in ["sms", "gz", "sales", "live"]:
        assert client.put(URL + "/" + target, json=FORM).status_code == 409
    assert (
        client.put(
            URL + "/sms", json=dict(FORM, webhook="https://example.org")
        ).status_code
        == 409
    )
    assert (
        client.put(
            URL + "/sales", json=dict(FORM, webhook=None, version=1, enabled=False)
        ).status_code
        == 200
    )
    assert not client.get(URL).json()["data"]["targets"][0]["enabled"]


def test_clock_and_independent_jobs(db_session):
    s = db_session
    config.save(s, "sales", CloudChange(**FORM), "admin", now=NOW)
    assert not runner.due(s, "sales", NOW)
    assert runner.due(s, "sales", NOW.replace(hour=9))
    assert not runner.due(s, "surge", NOW.replace(hour=14, minute=59))
    assert runner.due(s, "surge", NOW.replace(hour=15))
    assert not runner.due(s, "sales", NOW.replace(hour=15))
    assert not runner.due(s, "notice", NOW.replace(hour=17))


def test_sms_cutover_then_downtime(db_session):
    s = db_session
    config.save(s, "sms", CloudChange(**FORM), "admin", now=NOW.replace(hour=10))
    assert not runner.due(s, "day7", NOW.replace(hour=11))
    assert runner.due(s, "notice", NOW.replace(hour=17))[0] == DAY
    assert runner.due(s, "day7", NOW + timedelta(days=4))[0] == DAY + timedelta(days=1)


@pytest.mark.parametrize("status", ["unknown", "failed", "accepted"])
def test_restarts_never_duplicate_reserved_messages(db_session, monkeypatch, status):
    factory = sessionmaker(db_session.get_bind())
    config.save(db_session, "sales", CloudChange(**FORM), "admin", now=NOW)
    captured = []
    monkeypatch.setattr(runner, "send", lambda key, msg: captured.append(msg) or status)
    for _ in range(2):
        runner.finish(factory, "sales", DAY, 1, KEY, ["text", b"image"], DAY)
    assert captured == (["text", b"image"] if status == "accepted" else ["text"])
    with factory() as s:
        assert not runner.due(s, "sales", NOW.replace(hour=10))
        assert runner.due(s, "surge", NOW.replace(hour=15))


def test_config_change_while_collecting(db_session):
    factory = sessionmaker(db_session.get_bind())
    config.save(db_session, "sales", CloudChange(**FORM), "admin", now=NOW)
    config.save(
        db_session,
        "sales",
        CloudChange(**dict(FORM, enabled=False, version=1)),
        "admin",
        now=NOW,
    )
    runner.finish(factory, "sales", DAY, 1, KEY, ["do not send"], DAY)
    assert not db_session.query(config.Receipt).count()


@pytest.mark.parametrize(
    "n,amount,yes",
    [(150, 150, True), (149, 150, False), (150, 149, False), (200, 160, True)],
)
def test_surge_threshold(n, amount, yes):
    assert sales.qualifies(dict(n=n, amount=amount), dict(n=100, amount=100)) == yes


def test_surge_half_open(monkeypatch):
    calls = []

    def orders(start, end):
        calls.append((start, end))
        row = dict(
            create_order_time=start,
            pay_time=start + 1,
            products=[{"product_id": min(PRODUCTS)}],
            receipt_amount=100,
        )
        return [
            dict(row, order_id="a"),
            dict(row, order_id="b", create_order_time=end),
            dict(row, order_id="c", pay_time=end),
        ]

    monkeypatch.setattr(business, "Api", lambda: SimpleNamespace(orders=orders))
    assert not business.surge(DAY)
    assert calls[0][1] - calls[0][0] == 54000 and calls[0][0] - calls[1][0] == 86400
    assert (
        sales.receipt(
            dict(receipt_amount=90, discounts=[{"platform_discount_amount": 10}])
        )
        == 100
    )


def test_windows_and_excel():
    start, end = sms.order_window(DAY, TZ, "order_notice")
    assert start.hour == end.hour == 17 and end - start == timedelta(days=1)
    assert sms.order_window(DAY, TZ, "day7")[0].date() == DAY - timedelta(days=6)
    assert len(sms.clue_windows(NOW, DAY)) == 7
    assert sms.clue_windows(NOW, DAY)[-1][1] == NOW - timedelta(minutes=10)
    number = "139" + "0" * 8
    book = load_workbook(BytesIO(sms.workbook([number])))
    assert list(book.active.values) == [("电话号码",), (number,)]
    with pytest.raises(ValueError):
        sms.validate_page(
            dict(page_number=1, page_size=100, page_total=1, total=2), 1, 1, 1
        )


def test_invalid_contact_held_and_total_failure_blocks():
    phone = "139" + "0" * 8

    def answer(*args, **kwargs):
        return {
            "data": {
                "results": [dict(is_success=True, cipher_text="a", plain_text=phone)]
            }
        }

    fake = SimpleNamespace(
        credentials=SimpleNamespace(account_id="demo"),
        _post_json=answer,
        _token_headers=lambda: {},
    )
    result, summary = sms.resolve(fake, {"1": {"a"}, "2": {"a", "b"}})
    assert result == {phone: ["1"]} and summary == {"unresolved": 1, "skipped": 1}
    with pytest.raises(DataError):
        sms.resolve(fake, {"1": {"b"}})


def test_regional_report_separates_report_day_and_cohorts():
    path = config.PATHS["gz"][0]
    counts = dict.fromkeys(
        "assigned asof_followed asof_pending todo due_soon numerator denominator cumulative".split(), 0
    )
    counts.update(region=path, received=100, verified=8, linked_verified=13)
    report = dict(
        snapshot_at="2027-01-01T09:30:00+08:00", activity_date="2026-12-31",
        ranking_date="2026-12-30", regions=[counts], stores=[],
    )
    html = posters.area_html(report, path, "负责人甲", {})
    assert "2027-01-01 日报" in html
    assert "12月31日下发" in html and "12月30日下发" in html
    assert "参考" not in html and "两列跟进率" not in html
    import re
    headers = re.sub(r"<[^>]+>", "", html.split("<thead>")[1].split("</thead>")[0])
    assert headers.endswith("24小时跟进率（考核）累计跟进率线索自店核销率（考核）线索核销率")
    notes = html.split('<div class="area-notes">')[1].split('<p class="scope">')[0]
    assert notes.count("<p>") == 2 and "本区接收" not in notes
    assert "门店只计本店核销，区域只计接收后在本区核销" in notes
    assert "不限门店或区域" in notes
    assert "<strong>8.0%</strong>" in html and "<strong>13.0%</strong>" in html
    counts.update(received=0, verified=0, linked_verified=0)
    assert "<strong>—</strong>" in posters.area_html(report, path, "负责人甲", {})


def test_strict_path_and_no_cross_group_name():
    path = config.PATHS["gz"][0]
    counts = dict.fromkeys(
        "assigned asof_followed asof_pending todo due_soon numerator denominator cumulative verified received".split(),
        1,
    )
    report = dict(
        snapshot_at=NOW.isoformat(),
        activity_date=str(DAY),
        ranking_date=str(DAY),
        regions=[dict(counts, region=path)],
        stores=[
            dict(counts, store_id="a", region=path, name="甲店"),
            dict(
                counts,
                store_id="b",
                region="异地 / " + path.split(" / ", 1)[1],
                name="乙店",
            ),
        ],
    )
    html = posters.area_html(report, path, "负责人甲", {"a": 1, "b": 2})
    assert "甲店" in html and "乙店" not in html and "负责人甲" in html
    with pytest.raises(DataError):
        posters.area_html(report, path, None, {})


@pytest.mark.parametrize("width", [390, 1280])
def test_cloud_admin_smoke(browser, vite_real_api_base_url, width, db_session):
    with browser.new_context(viewport={"width": width, "height": 930}) as context:
        page = context.new_page()
        _stub(page, state={"images": True, "configured": True, "snapshot": True})

        def handle(route):
            if "/preview/" in route.request.url:
                if route.request.method == "POST":
                    result = {"account": "sample", "ticket": "ticket"}
                else:
                    result = dict(account="sample", status="ready", at="2026-12-29 10:35", note="仅供预览",
                                  parts=[dict(title=x, text=x+"正文", image=None) for x in ("广州三区", "广州二区")])
                route.fulfill(content_type="application/json", body=api_payload(result))
            elif route.request.method == "PUT":
                config.save(
                    db_session,
                    "sales",
                    CloudChange(**route.request.post_data_json),
                    "admin",
                )
                route.fulfill(
                    content_type="application/json", body=api_payload({"saved": True})
                )
            else:
                route.fulfill(
                    content_type="application/json",
                    body=api_payload(
                        {"account": "sample", "targets": config.describe(db_session)}
                    ),
                )

        page.route("**/api/v1/admin/clue-daily/cloud**", handle)
        page.goto(vite_real_api_base_url + "/admin/clue-daily")
        page.get_by_role("tab", name="企微日报").click()
        expect(page.get_by_text("15:00　爆单监测")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        for label in ("预览经营日报", "预览爆单提醒", "预览广州大区日报"):
            page.get_by_role("button", name=label, exact=True).click()
            dialog = page.get_by_role("dialog")
            expect(dialog.get_by_text("广州三区正文")).to_be_visible()
            dialog.get_by_role("tab", name="广州二区").click()
            expect(dialog.get_by_text("广州二区正文")).to_be_visible()
            assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 2")
            dialog.get_by_role("button", name="完成").click()
        page.get_by_placeholder("填写企微群名称").first.fill("模拟开发群")
        page.locator("input[type=password]").first.fill(HOOK + KEY)
        page.get_by_role("button", name="保存配置").first.click()
        page.get_by_role("button", name="确认保存").click()
        expect(page.get_by_text("已停用", exact=True)).to_be_visible()
        expect(page.get_by_placeholder("填写企微群名称").first).to_have_value(
            "模拟开发群"
        )
        assert KEY not in page.content()
        page.get_by_role("tab", name="短信名单").click()
        expect(page.get_by_text("17:00　下单提醒")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


@pytest.mark.parametrize(
    "campaign,label", [("day7", "第7天促核销"), ("order_notice", "下单提醒")]
)
def test_sms_file_and_final_refund_filter(campaign, label):
    day = DAY - timedelta(days=2)
    start, end = sms.order_window(day, TZ, campaign)
    product = min(PRODUCTS)

    def order(key):
        return dict(
            order_id=key,
            pay_time=1,
            order_status="201",
            products=[dict(product_id=product)],
            create_order_time=int(start.timestamp()),
            certificate=[dict(item_status="100", certificate_id=key)],
        )

    class Fake:
        credentials = SimpleNamespace(account_id="test")
        calls = 0

        def orders(self, a, b):
            yield order("one")
            yield order("refunded")
            yield dict(order("late"), create_order_time=b)

        def _get_json(self, url, params):
            self.calls += 1
            rec = order(params["order_id"])
            if self.calls > 2 and rec["order_id"] == "refunded":
                rec["certificate"][0]["item_status"] = "301"
            return {"data": {"orders": [rec]}}

        def query_certificates(self, order_id):
            return {
                "data": {
                    "certificates": [
                        dict(
                            certificate_id=order_id,
                            status=1,
                            start_time=0,
                            expire_time=int(NOW.timestamp()) + 86400,
                        )
                    ]
                }
            }

        def query_clues(self, a, b, page):
            rows = (
                [
                    dict(
                        order_id=oid, product_id=product, enc_telephone=oid, clue_id=oid
                    )
                    for oid in ["one", "refunded", "late"]
                ]
                if a == start
                else []
            )
            return {
                "data": {
                    "clue_data": rows,
                    "page": dict(
                        total=len(rows), page_number=1, page_total=1, page_size=100
                    ),
                }
            }

        def _post_json(self, url, body, headers):
            return {
                "data": {
                    "results": [
                        dict(
                            is_success=True,
                            cipher_text=k,
                            plain_text=("138" if k == "one" else "139") + "0" * 8,
                        )
                        for k in body["cipher_texts"]
                    ]
                }
            }

        def _token_headers(self):
            return {}

    api = Fake()
    api.client = api
    name, blob, tokens, stats, _ = sms.prepare(
        api, day, campaign, set(), lambda p: p[:3]
    )
    assert name == f"精诚养车_{label}_{day:%Y%m%d}.xlsx"
    assert list(load_workbook(BytesIO(blob)).active.values) == [
        ("电话号码",),
        ("138" + "0" * 8,),
    ]
    assert tokens == ["138"] and stats["count"] == 1


def test_surge_positive_and_negative_receipts_are_independent(db_session, monkeypatch):
    factory = sessionmaker(db_session.get_bind())
    config.save(db_session, "sales", CloudChange(**FORM), "admin", now=NOW)
    runner.finish(factory, "surge", DAY, 1, KEY, [], DAY)
    with factory() as s:
        assert config.setting(s, "result.surge")["status"] == "quiet"
        assert runner.due(s, "sales", NOW.replace(hour=9))
        assert not runner.due(s, "surge", NOW.replace(hour=15))
    with pytest.raises(DataError):
        sales.qualifies(dict(n=1, amount=1), dict(n=0, amount=1))


def test_post_redemption_refund_requires_same_order_voucher_and_completed_period():
    cutoff = datetime.combine(DAY, datetime.min.time(), TZ)
    redeemed = cutoff - timedelta(hours=2)
    row = dict(order_id="order", coupon_id="voucher", verify_time=redeemed)
    paid = cutoff - timedelta(hours=1)
    sale = dict(row, refund_completed_at=paid, completed="0")
    others = [
        dict(sale, coupon_id="sibling"),
        dict(sale, order_id="another"),
        dict(sale, completed=str(int(cutoff.timestamp()))),
        dict(sale, completed=str(int(cutoff.timestamp()) * 1000)),
        dict(sale, refund_completed_at=redeemed - timedelta(seconds=1)),
    ]
    assert business.after_redemption(business.successful_refunds(others, cutoff), row) is None
    actions = business.successful_refunds([sale, *others], cutoff)
    assert business.after_redemption(actions, row) == paid
    assert business.after_redemption(actions, dict(row, verify_time=cutoff)) is None


def test_admin_preview_only_uses_templates_and_never_needs_webhook(client, db_session, monkeypatch):
    from apps.api.dy_api.cloud_push import preview

    _login(client, "system-admin", "test-password")
    factory = sessionmaker(db_session.get_bind())
    monkeypatch.setattr(business, "daily", lambda factory, day: ["昨日文字", b"PNG"])
    for bad in ("day7", "notice", "sms", "live", "unknown"):
        assert client.post(URL + "/preview/" + bad).status_code == 409
    endpoint = URL + "/preview/sales"
    ticket = client.post(endpoint).json()["data"]["ticket"]
    assert client.post(endpoint).json()["data"]["ticket"] == ticket
    path = endpoint + "/" + ticket
    assert client.get(path).json()["data"]["status"] == "pending"
    preview.process_one(factory)
    response = client.get(path)
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["data"]["parts"][0] == dict(title="昨日经营图文", text="昨日文字", image="UE5H")
    assert not db_session.query(config.Robot).count() and not db_session.query(config.Receipt).count()
    assert not config.setting(db_session, "next.sales")
    assert "昨日文字" not in config.setting(db_session, "preview.sales.body")
    assert client.get(URL + "/preview/gz/" + ticket).status_code == 409
    with pytest.raises(preview.delivery.Refused):
        preview.read_preview(db_session, "sales", ticket, datetime.now(TZ) + timedelta(minutes=12))
    assert client.post(endpoint).json()["data"]["ticket"] != ticket
    assert client.get(path).status_code == 409


@pytest.mark.parametrize("job", list(config.REGIONS))
def test_region_preview_uses_only_its_own_ordered_parts(db_session, monkeypatch, job):
    from apps.api.dy_api.cloud_push import preview
    factory = sessionmaker(db_session.get_bind())
    ed = SimpleNamespace(revision=4, content={"snapshot_at": NOW.isoformat()})
    monkeypatch.setattr(preview.clue_daily, "latest", lambda *args: ed)
    parts = [v for path in config.PATHS[job] for v in (path, b"PNG")]
    monkeypatch.setattr(posters, "regional", lambda factory, day, target: (4, parts))
    data = preview.generate(factory, job, NOW)
    assert [p["text"] for p in data["parts"]] == config.PATHS[job]
    assert [p["title"] for p in data["parts"]] == [p.split(" / ")[-1] for p in config.PATHS[job]]
    ed.revision += 1
    with pytest.raises(DataError):
        preview.generate(factory, job, NOW)


@pytest.mark.parametrize("hh,mm,seconds", [(9, 7, 32820), (15, 0, 54000), (18, 37, 54000)])
def test_surge_preview_uses_same_elapsed_minutes_and_formal_message(monkeypatch, hh, mm, seconds):
    calls = []
    current = dict(n=15, amount=1500, channels={"直播": 15}, products={"品": 15})
    prior = dict(n=10, amount=1000, channels={"直播": 10}, products={"品": 10})
    def compare(day, span):
        calls.append(span)
        return current, prior
    monkeypatch.setattr(business, "_comparison", compare)
    stamp = NOW.replace(hour=hh, minute=mm)
    note, message = business.preview_surge(stamp)
    assert calls == [seconds]
    if hh < 15:
        assert "试算" in note and "00:00–09:07" in message
    else:
        assert message == business.surge(DAY)[0]
    current["amount"] = 1499
    note, message = business.preview_surge(stamp)
    assert "不会推送" in note and "触发后消息模板（示意）" in message
    assert business.surge(DAY) == []


def test_same_day_order_rate_keeps_refunds_without_reinstating_net_volume():
    stores = SimpleNamespace(resolve=lambda _: None, labels={})
    orders = {key: dict(create_order_time=10, pay_time=11, receipt_amount=200) for key in ("a", "b", "c")}
    events = [
        dict(verify_id=cert, certificate_id=cert, status="2" if cert == "void" else "1",
             sku={"sku_id": next(iter(PRODUCTS))}, verify_time=12,
             amount=dict(coupon_pay_amount=200, platform_discount_amount=0))
        for cert in ("returned", "second", "used", "void")
    ]
    links = {"returned": ("a", "301", 14), "second": ("a", "301", 15),
             "used": ("b", "401", 0), "void": ("c", "301", 16)}
    result = sales.summarize(orders, events, links, stores, 0, 20)
    assert (result["same"], result["n"]) == (2, 3)
    assert (result["verified"], result["coupons"], result["redeemed"]) == (1, 1, 200)
