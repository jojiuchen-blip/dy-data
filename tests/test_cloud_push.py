"""No external requests. Exercise the authenticated routes, calendar and receipt transitions."""

from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from sqlalchemy.orm import sessionmaker
from apps.api.dy_api.cloud_push import business, config, posters, runner, sales, sms
from apps.api.dy_api.cloud_push.source import DataError, TZ, PRODUCTS
from apps.api.dy_api.routes.clue_daily import CloudChange
from apps.api.dy_api.models import User
from test_api_access_control import _login, client  # noqa: F401
from test_clue_daily import HOOK, KEY, PATH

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
