"""No network, production accounts, messages or order extracts are used here."""
import base64
import hashlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from apps.api.dy_api import clue_daily as report, clue_daily_delivery as delivery, clue_daily_wecom as rolling
from apps.api.dy_api.models import (
    DimStorePoiMapping, RawDouyinOrder,
    RawDouyinOrderCoupon, SettlementOrderDetail, User,
)
from test_api_access_control import _login, client  # noqa: F401
from test_clue_daily import (
    DAY, KEY, MIDNIGHT, NOW, PARAMS, PATH, _config, _edition, _publish_day, _send_body, offline,  # noqa: F401
)
from test_clue_daily_operations import _active, _publish, _ready
from test_clue_daily_poster import _edition as sample
from test_clue_task_metrics import _order, _verify

END = MIDNIGHT.astimezone(report.SHANGHAI)
ROSTER = {"A": ("甲店", "甲 / 同名 / 一"), "B": ("乙店", "乙 / 同名 / 二"), "C": ("丙店", "丙 / 北 / 三")}


def _paid(s, oid, *states, poi=None, days=1, status="2", scope="精诚养车"):
    _order(s, oid, scope=scope, product_type="其他" if scope == "精诚养车" else "精诚养车")
    row = s.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == oid))
    row.pay_time, row.order_status, row.intention_poi_id = MIDNIGHT - timedelta(days=days), status, poi
    row.owner_account_id = {"multi": "B", "instant": "B", "sale": "A", "nolead": "C",
                            "old": "A", "new": "A", "no-pay": "A"}.get(oid)
    row.source_observed_at = row.pay_time
    for i, state in enumerate(states):
        s.add(RawDouyinOrderCoupon(order_id=oid, raw_order_id=row.id, coupon_id=f"{oid}-{i}",
                                    coupon_status_normalized=state, source_observed_at=row.pay_time))
    s.flush()


def _observe(model, oid, sid, hours, followed=0, verified=0):
    model.observe(SimpleNamespace(order_id=oid, store_id=sid, assigned_at=MIDNIGHT - timedelta(hours=hours),
                                  assignment_round_id=f"{oid}-{hours}", verification_numerator=verified,
                                  follow_denominator=1, follow_any_numerator=followed))


def test_rolling_orders_and_leads_have_independent_denominators(db_session):
    s = db_session
    _ready(s)
    s.add_all(DimStorePoiMapping(poi_id=f"p{x}", store_id=x) for x in ROSTER)
    from apps.api.dy_api.models import DimAwemeAccount
    s.add_all(DimAwemeAccount(account_id=x, store_id=x, binding_status="active") for x in ROSTER)
    window = rolling.RollingReport(END)
    _observe(window, "multi", "B", 5)
    _observe(window, "multi", "A", 12, followed=1, verified=1)
    _observe(window, "multi", "B", 16, followed=1)
    _observe(window, "boundary", "C", 720)
    _observe(window, "excluded", "C", 721)
    _observe(window, "today", "C", 0)
    _paid(s, "multi", "available", poi="pC")
    _paid(s, "instant", "verified", "refunded", "verified", poi="pC")
    _paid(s, "sale", "refunded", "closed", poi="pC", days=30)
    _paid(s, "nolead", "available", "closed", poi="pC")
    _paid(s, "without-store", "available")
    _paid(s, "no-pay", "verified", status="101")
    _paid(s, "void", "closed", "cancelled", status="101")
    _paid(s, "old", "verified", days=30.1)
    _paid(s, "new", "verified", days=0)
    _paid(s, "other", "available", scope="其他")
    _verify(s, "evt", order_id="instant", coupon_id="instant-0", store="A", hour=36*24 + 1)
    s.add(DimStorePoiMapping(store_id="A", poi_id="poi-A"))
    for oid in ("multi", "instant", "sale"):
        s.add(SettlementOrderDetail(coupon_id=oid+"-0", sale_store_id="A", order_id=oid, product_type="精诚养车"))
    s.flush()
    summary = window.build(s, NOW, ROSTER, {"centers": [], "districts": []}, "ready")
    assert summary["window_start"] == "2026-11-23" and summary["window_end"] == "2026-12-22"
    assert summary["total"] == dict(leads=2, followed=1)
    assert summary["centers"]["甲"] == dict(leads=1, followed=1)
    assert summary["orders_30d"] == dict(total=5, verified=1, refunded=1, open=3)
    assert summary["orders_30d_unmapped"]["total"] == 1
    assert summary["orders_30d_centers"]["甲"] == dict(total=1, verified=0, refunded=1, open=0)
    assert summary["orders_30d_centers"]["乙"] == dict(total=2, verified=1, refunded=0, open=1)
    assert summary["orders_30d_centers"]["丙"]["open"] == 1
    assert set(summary["ranks"]["districts"]) == {"甲 / 同名", "乙 / 同名", "丙 / 北"}
    assert "multi" not in json.dumps(summary)
    linked = summary["linked_orders_30d"]
    assert linked["total"] == dict(total=2, verified=0, refunded=0, open=2)
    assert {k: v["open"] for k, v in linked["centers"].items()} == {"甲": 1, "乙": 1, "丙": 1}
    assert linked["districts"]["甲 / 同名"]["open"] == linked["districts"]["乙 / 同名"]["open"] == 1


def test_distribution_uses_all_formal_assignments_not_sales_or_follow_eligibility(db_session):
    s = db_session
    _ready(s)
    window = rolling.RollingReport(END)
    roster = dict(ROSTER, D=("丁店", "甲 / 同名 / 四"), E=("戊店", "甲 / 其他 / 五"))
    _paid(s, "prior", "available", "refunded", days=45)
    _verify(s, "cross", order_id="prior", coupon_id="prior-0", store="C", hour=36*24 + 1)
    for store in ("A", "D", "E", "B", "B"):
        _observe(window, "prior", store, 48)
    _paid(s, "refund", "refunded")
    window.observe(SimpleNamespace(order_id="refund", store_id="B", assigned_at=MIDNIGHT - timedelta(hours=3),
                                   follow_denominator=0))
    _paid(s, "sale", "available")
    _observe(window, "sale", "B", 12)
    _paid(s, "nolead", "available")
    summary = window.build(s, NOW, roster, {"centers": [], "districts": []}, "ready")
    linked = summary["linked_orders_30d"]
    assert linked["total"] == dict(total=3, verified=1, refunded=1, open=1)
    assert linked["centers"]["乙"] == linked["total"]
    assert linked["centers"]["甲"] == dict(total=1, verified=1, refunded=0, open=0)
    assert set(linked["districts"]) == {"甲 / 同名", "甲 / 其他", "乙 / 同名"}
    assert linked["districts"]["甲 / 同名"] == linked["districts"]["甲 / 其他"] == linked["centers"]["甲"]
    assert summary["total"]["leads"] == 2
    assert summary["orders_30d"] == dict(total=3, verified=0, refunded=1, open=2)
    assert summary["ranks"]["centers"] == {"甲": 1, "乙": 2}
    assert "prior" not in json.dumps(summary)



def test_morning_order_rates_use_paid_cohort_without_losing_reverification(db_session):
    from apps.api.dy_api.cloud_push import business, sales
    from test_clue_task_metrics import AT

    s = db_session
    _ready(s)
    _paid(s, "cross", "refunded", "verified", days=30)
    _paid(s, "late", "verified", days=1)
    _paid(s, "unpaid", "available", status="101")
    _paid(s, "outside", "verified", days=60.1)
    _paid(s, "next", "available", days=0)
    _paid(s, "other", "verified", scope="其他")
    order = s.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "cross"))
    order.create_order_time = order.pay_time - timedelta(minutes=1)
    h = (MIDNIGHT - AT) / timedelta(hours=1)
    _verify(s, "cancelled", order_id="cross", coupon_id="cross-0", hour=h-15, cancel_hour=h-14)
    _verify(s, "valid", order_id="cross", coupon_id="cross-1", hour=h-12)
    _verify(s, "today", order_id="late", coupon_id="late-0", hour=h)
    s.flush()
    dates, verified = business.order_cohorts(s, END, NOW)
    assert dates == {"cross": "2026-11-23", "late": "2026-12-22"}
    assert verified == {"cross"}
    amounts = {str(DAY-timedelta(days=i)): 100 for i in range(1, 61)}
    trend_orders = {str(i): str(DAY-timedelta(days=i)) for i in range(1, 61)}
    data = sales.report(DAY-timedelta(days=1), dates, verified, amounts, trend_orders=trend_orders)
    assert [(row["n"], row["verified"]) for row in data["rates"]] == [(2, 1), (1, 1), (0, 0)]
    assert all(row["n"] == 1 for row in data["trend"])


def test_national_includes_unassigned_and_child_sales_follow_period_start_roster(db_session, monkeypatch):
    from apps.api.dy_api.ranking_schema_v1 import org_history

    s = db_session
    _ready(s)
    org_history.create(s.connection(), checkfirst=True)
    window = rolling.RollingReport(END)
    for version, delta, center, stores in (("start", 0, "原中心", "A"), ("later", 1, "新中心", "AB")):
        for sid in stores:
            s.execute(org_history.insert().values(
                mapping_version=version, store_id=sid, service_store_code=sid, store_name="门店" + sid,
                effective_from=(window.start + timedelta(days=delta)).astimezone(MIDNIGHT.tzinfo),
                service_center_name=center, district_name="大区", area_name="区域", source_hash="test"))
    monkeypatch.setattr(window, "_orders", lambda *_: [
        ("A", "verified"), ("A", "open"), ("B", "verified"), ("X", "refunded"), (None, "open")])
    _observe(window, "received", "B", 6, followed=1)
    summary = window.build(s, NOW, ROSTER, {"centers": [], "districts": []}, "ready")
    assert summary["orders_30d"] == dict(total=5, verified=2, refunded=1, open=2)
    assert summary["orders_30d_unmapped"] == dict(total=3, verified=1, refunded=1, open=1)
    child = dict(total=2, verified=1, refunded=0, open=1)
    assert summary["orders_30d_centers"] == {"原中心": child}
    assert summary["orders_30d_districts"] == {"原中心 / 大区": child}
    assert all(summary["orders_30d"][k] == child[k] + summary["orders_30d_unmapped"][k] for k in child)
    assert summary["centers"]["乙"] == dict(leads=1, followed=1)


def test_rank_ties_use_exact_ratio_then_volume_then_full_path():
    orders = {"B": dict(verified=5000, total=10000), "A": dict(verified=1, total=2),
              "C": dict(verified=5001, total=10000), "D": dict(verified=1, total=2),
              "E": dict(verified=0, total=100)}
    assert rolling._ranks(set(orders) | {"F"}, orders) == {"C": 1, "B": 2, "A": 3, "D": 4, "E": 5, "F": 6}


def test_publication_waits_for_thirty_days_but_never_blocks_mail(db_session):
    s = db_session
    _ready(s)
    _active(s, "included", result="appointment")
    _active(s, "exclude", scope="其他")
    version = _publish(s)
    assert version.content["wecom_pending"] and delivery.poster_blocked(s, DAY, version)
    assert not delivery.mail_blocked(version)
    for i in range(3, 31):
        _publish_day(s, DAY - i * report.DAY)
    new = _publish(s, "all")
    assert new.revision == version.revision + 1
    assert not delivery.poster_blocked(s, DAY, new)
    data = new.content["wecom_v33"]
    assert data["total"] == dict(leads=1, followed=1)
    assert data["ranks"]["centers"] == {"中心": 1}
    assert new.content["total"]["eligible"] == 3
    assert _publish(s, "again").revision == new.revision
    assert not rolling.window_revision({i: str(i) for i in range(28)})
    # Activity on much older tasks is absent from both charts. A missing lead owner is a hard stop.
    new.content["regions"].append({"region": "", "todo": 34})
    assert not delivery.region_blocked(new)
    new.content["wecom_v33"]["unmapped_leads"] = 1
    assert "归属" in delivery.region_blocked(new)


def _img_edition(s, revision=1):
    edition = _edition(s, revision=revision)
    example = sample()
    data = example["wecom_v33"]
    data.update(metric_scope=3, window_start="2026-11-23", window_end="2026-12-22", source="ready", unmapped_leads=0)
    edition.content = edition.content | {
        "wecom_v33": data, "snapshot_at": END.replace(hour=8, minute=51).isoformat(),
        "centers": example["centers"], "districts": example["districts"],
        "total": edition.content["total"] | example["total"],
    }
    s.commit()
    return edition


@pytest.fixture
def pair(client, db_session, monkeypatch, offline):
    monkeypatch.setattr(report, "wecom_revision", lambda session, day: "ready")
    _img_edition(db_session)
    _login(client, "db-admin")
    assert client.put(PATH + "/robots/live", json=_config(send_at="09:00")).status_code == 200
    view = client.get(PATH, params=PARAMS).json()["data"]
    assert view["preview"]["mode"] == "image" and not view["blocked"] and "wecom_v33" not in view["report"]
    assert view["preview"]["parts"] == ["中心总览", "大区明细"]
    calls, replies = [], ["accepted", "accepted"]
    def record(key, body):
        assert key == KEY
        calls.append(body)
        return replies.pop(0)
    monkeypatch.setattr(delivery, "post_image", record)
    monkeypatch.setattr(delivery.poster, "render_poster_png", lambda doc: hashlib.sha256(doc.encode()).digest())
    return SimpleNamespace(calls=calls, replies=replies, view=view, send=lambda: delivery.tick(offline, NOW),
                           body=_send_body(view), url=PATH + "/send/live")


def test_image_schedule_preview_confirmation_and_previous_day(client, db_session, pair, offline):
    preview = pair.view["preview"]
    params = PARAMS | dict(revision=1, part=1, digest=preview["digest"])
    docs = []
    for part in (1, 2):
        response = client.get(PATH + "/poster", params=params | dict(part=part))
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        doc = response.json()["data"]["html"]
        assert "【试发】" not in doc and "【更正】" not in doc and "模拟群" not in doc and KEY not in doc
        docs.append(hashlib.sha256(doc.encode()).digest())
    assert docs[0] != docs[1]
    assert client.get(PATH + "/poster", params=params | dict(part=3)).status_code == 422
    assert client.get(PATH + "/poster", params=params | dict(target="test")).status_code == 409
    assert client.post(pair.url, json=pair.body | dict(digest="0"*64)).status_code == 409
    delivery.tick(offline, NOW - timedelta(seconds=1))
    assert not pair.calls
    pair.send()
    assert pair.calls == docs[:1] and not rolling.previous_revision(db_session, DAY + report.DAY)
    _img_edition(db_session, 2)
    pair.send()
    pair.send()
    assert pair.calls == docs
    assert rolling.previous_revision(db_session, DAY + report.DAY) == 1
    assert rolling._previous(db_session, DAY + report.DAY) == sample()["wecom_v33"]["ranks"]
    assert rolling._previous(db_session, DAY + 2*report.DAY) == {"centers": {}, "districts": {}}
    assert client.get(PATH + "/poster", params=params).status_code == 409
    assert client.post(pair.url, json=pair.body).status_code == 409
    db_session.get(User, "db-admin").store_scope_mode = "specified"
    db_session.commit()
    assert client.get(PATH + "/poster", params=params | dict(revision=2)).status_code == 403


@pytest.mark.parametrize("reply", ["failed", "unknown"])
def test_failed_or_unknown_first_image_never_sends_second(client, pair, reply):
    pair.replies[:] = [reply, "accepted", "accepted"]
    pair.send()
    pair.send()
    assert len(pair.calls) == 1
    retry = client.post(pair.url, json=pair.body | dict(action="retry"))
    if reply == "unknown":
        assert retry.status_code == 409
    else:
        assert retry.status_code == 200
        pair.send()
        pair.send()
        assert pair.calls[0] == pair.calls[1] != pair.calls[2]


def test_second_image_retries_original_only_after_refresh(client, db_session, pair):
    pair.replies[:] = ["accepted", "failed", "accepted"]
    pair.send()
    _img_edition(db_session, 2)
    pair.send()
    view = client.get(PATH, params=PARAMS).json()["data"]
    assert view["report"]["revision"] == 2 and view["preview"]["revision"] == 1
    assert client.post(pair.url, json=pair.body | dict(action="retry")).status_code == 200
    pair.send()
    assert len(pair.calls) == 3 and pair.calls[0] != pair.calls[1] == pair.calls[2]
    assert client.post(pair.url, json=pair.body | dict(action="retry")).status_code == 409


def test_browser_busy_render_failure_and_robot_changes(client, pair, monkeypatch):
    def busy(doc):
        raise delivery.poster.BrowserBusyError()
    monkeypatch.setattr(delivery.poster, "render_poster_png", busy)
    pair.send()
    view = client.get(PATH, params=PARAMS).json()["data"]
    assert [r["status"] for r in view["receipts"]] == ["queued", "queued"]
    def failed(doc):
        raise RuntimeError("local error")
    monkeypatch.setattr(delivery.poster, "render_poster_png", failed)
    pair.send()
    assert not pair.calls
    assert client.put(PATH + "/robots/live", json=_config("new_key_for_test", version=1)).status_code == 200
    assert client.post(pair.url, json=pair.body | dict(action="retry", version=2)).status_code == 409


def test_changed_generation_prevents_first_post_and_does_not_send_text(client, pair, monkeypatch):
    assert client.post(pair.url, json=pair.body).status_code == 200
    monkeypatch.setattr(report, "wecom_revision", lambda s, date: "replaced")
    pair.send()
    assert not pair.calls
    view = client.get(PATH, params=PARAMS).json()["data"]
    assert "30 天" in view["blocked"] and not view["mail_blocked"]
    assert [r["status"] for r in view["receipts"]] == ["failed", "failed"]


def test_image_request_has_the_original_png_digest(monkeypatch):
    captured = []
    monkeypatch.setattr(delivery, "_post", lambda key, body: captured.append(body) or "accepted")
    assert delivery.post_image(KEY, b"example") == "accepted"
    assert delivery.post_image(KEY, b"x" * (2**21 + 1)) == "failed"
    assert captured == [{"msgtype": "image", "image": {
        "base64": base64.b64encode(b"example").decode(), "md5": hashlib.md5(b"example", usedforsecurity=False).hexdigest(),
    }}]


def _queue_image(session, target="live", automatic=True):
    original = report.latest(session, DAY)
    digest = delivery.preview(original, target, [])["digest"]
    delivery.enqueue(session, DAY, target, revision=original.revision, version=1, digest=digest,
                     action="send", operator="定时任务", automatic=automatic)


@pytest.mark.parametrize("target", ["live", "test"])
def test_unsent_schedule_switches_as_one_pair_only(client, db_session, pair, offline, monkeypatch, target):
    if target == "test":
        assert client.put(PATH + "/robots/test", json=_config("synthetic_second_789")).status_code == 200
    _queue_image(db_session, target)
    docs = []
    def send():
        with offline() as session:
            delivery._send_next(session, target, NOW)

    def render(doc):
        if not docs:
            docs.append(None)
            raise delivery.poster.BrowserBusyError()
        docs.append(doc)
        return b"png"

    monkeypatch.setattr(delivery.poster, "render_poster_png", render)
    monkeypatch.setattr(delivery, "post_image", lambda key, body: pair.calls.append(body) or "accepted")
    send()
    pending = _img_edition(db_session, 2)
    pending.content = pending.content | {"wecom_pending": True}
    db_session.commit()
    send()
    with offline() as check:
        assert [(r.revision, r.status) for r in delivery.receipts(check, DAY, target)] == [(1, "queued")] * 2
    assert not pair.calls
    edition = _img_edition(db_session, 3)
    expected = [delivery.poster_html(edition, target, False, p) for p in (1, 2)]
    digest = delivery.preview(edition, target, [])["digest"]
    view = client.get(PATH, params=PARAMS | {"target": target}).json()["data"]
    assert view["preview"]["digest"] == digest and not view["preview"]["correction"]
    send()
    _img_edition(db_session, 4)
    send()
    send()
    assert docs[1:] == expected and pair.calls == [b"png", b"png"]
    with offline() as check:
        rows = delivery.receipts(check, DAY, target)
        assert [(r.revision, r.part, r.status, r.attempts, r.content_digest) for r in rows] == [
            (3, p, "accepted", 1, digest) for p in (1, 2)]


@pytest.mark.parametrize("reason", ["manual", "expired", "digest", "changed-target", "retry"])
def test_schedule_never_replaces_confirmed_changed_or_expired_pair(
        client, db_session, pair, offline, reason):
    # A manual operator can have the same display name as the automated job.
    _queue_image(db_session, automatic=reason != "manual")
    if reason == "digest":
        for r in delivery.receipts(db_session, DAY, "live"):
            r.content_digest = "0" * 64
        db_session.commit()
    if reason == "changed-target":
        assert client.put(PATH + "/robots/live", json=_config("another_fake_key", version=1)).status_code == 200
    if reason == "retry":
        pair.replies[:] = ["failed", "accepted"]
        pair.send()
        assert pair.calls
        pair.calls.clear()
        assert client.post(pair.url, json=pair.body | dict(action="retry")).status_code == 200
    _img_edition(db_session, 2)
    delivery.tick(offline, NOW + timedelta(minutes=121 if reason == "expired" else 1))
    assert not pair.calls
    with offline() as check:
        rows = delivery.receipts(check, DAY, "live")
        assert [(r.revision, r.status) for r in rows] == [(1, "failed")] * 2


@pytest.mark.parametrize("change", ["publication", "source_revision", "wecom_revision"])
def test_auto_rechecks_both_sources_and_publication_after_render(pair, db_session, monkeypatch, change):
    def render(doc):
        if change == "publication":
            _img_edition(db_session, 2)
        else:
            monkeypatch.setattr(report, change, lambda *_: "rebuilding")
        return b"stale"

    with monkeypatch.context() as patch:
        patch.setattr(delivery.poster, "render_poster_png", render)
        pair.send()
    assert not pair.calls
    assert [(r.revision, r.status, r.attempts) for r in delivery.receipts(db_session, DAY, "live")] == [
        (1, "queued", 0)] * 2
    if change != "publication":
        monkeypatch.setattr(report, change, lambda *_: "ready")
    fresh = _img_edition(db_session, 3)
    pair.send()
    pair.send()
    expected = [delivery.poster_html(fresh, "live", False, p) for p in (1, 2)]
    assert pair.calls == [hashlib.sha256(doc.encode()).digest() for doc in expected]


def test_other_worker_waits_for_first_response_despite_new_edition(pair, db_session, monkeypatch):
    original = report.latest(db_session, DAY)
    expected = [delivery.poster_html(original, "live", False, p) for p in (1, 2)]
    calls = []

    def post(key, body):
        calls.append(body)
        if len(calls) == 1:
            _img_edition(db_session, 2)
            pair.send()
            assert len(calls) == 1
        return "accepted"

    monkeypatch.setattr(delivery, "post_image", post)
    pair.send()
    pair.send()
    assert calls == [hashlib.sha256(doc.encode()).digest() for doc in expected]
