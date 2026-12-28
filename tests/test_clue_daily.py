"""Offline report, permission, target isolation and delivery tests. No outbound network."""
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import insert
from sqlalchemy.orm import sessionmaker

from apps.api.dy_api import clue_daily as report
from apps.api.dy_api import clue_daily_delivery as delivery
from apps.api.dy_api.clue_daily_directory import with_impact
from apps.api.dy_api.dashboard_publications import clues
from apps.api.dy_api.dashboard_publications.schema import metadata, runs
from apps.api.dy_api.models import (
    ClueAssignmentRound, ClueDailyEdition, ClueDailyRobot, ClueFollowUpRecord, DimStore,
    DimStoreOrgAssignment, User, UserStoreScope,
)
from test_api_access_control import _login, client  # noqa: F401
from test_clue_task_metrics import _order
from test_job_recovery_and_evidence import _publish_day

DAY = date(2026, 12, 23)
MIDNIGHT = datetime(2026, 12, 22, 16, tzinfo=UTC)
NOW = MIDNIGHT + timedelta(hours=9)
PATH = "/api/v1/admin/clue-daily"
KEY = "simulated_only_012345"
HOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="
PARAMS = {"report_date": str(DAY), "target": "live"}


def _round(session, rid, store, hours, *, sla=None, mode="formal", order=None, reassigned=None):
    if not order:
        _order(session, rid)
    session.add(ClueAssignmentRound(
        assignment_round_id=rid, assigned_store_id=store, assigned_store_name="店" + store,
        order_id=order or rid, assigned_at=MIDNIGHT + timedelta(hours=hours), round_no=1,
        first_sla_expires_at=MIDNIGHT + timedelta(hours=sla) if sla else None,
        reassigned_at=MIDNIGHT + timedelta(hours=reassigned) if reassigned else None,
        execution_mode=mode, round_status="active_unfollowed",
    ))


def _follow(session, rid, store, hours, result="appointment", deleted=False):
    at = MIDNIGHT + timedelta(hours=hours)
    session.add(ClueFollowUpRecord(
        follow_up_record_id=f"{rid}/{hours}", assignment_round_id=rid, round_no=1, order_id=rid,
        assigned_store_id=store, created_at=at, follow_result=result, operator_user_id="operator",
        note="must not appear", deleted_at=at if deleted else None,
    ))


def test_publication_rolls_up_day_end_actions_and_owning_generations(db_session):
    s = db_session
    assert report.source_revision(s, DAY) is None
    _publish_day(s, DAY - 2 * report.DAY)
    assert report.source_revision(s, DAY) is None
    _publish_day(s, DAY - report.DAY)
    assert report.source_revision(s, DAY)
    metadata.create_all(s.get_bind())
    for store in "ABC":
        s.add(DimStore(store_id=store, store_name="门店" + store, service_store_code=store))
        s.add(DimStoreOrgAssignment(service_store_code=store, service_center_name="中心", service_store_name="另一个名称",
                                    district_name="大区" + ("1" if store != "C" else "2"), area_name="同名区"))
    _round(s, "late", "A", -24 - 1/6)
    _follow(s, "late", "A", -16)
    _round(s, "boundary", "B", -48)
    _follow(s, "boundary", "B", -24)
    _round(s, "new", "C", -1/6)
    _follow(s, "new", "C", 8)
    _round(s, "old", "C", -82, sla=-23)
    _follow(s, "old", "C", -20)
    _follow(s, "old", "C", -18)
    _follow(s, "old", "C", -11, "unreachable")
    _follow(s, "old", "C", -10, deleted=True)
    _round(s, "excluded", "A", -40, mode="shadow")
    _round(s, "moved", "A", -10, reassigned=-4)
    _round(s, "transferred", "B", -4, order="moved")
    _round(s, "backlog", "B", -70)
    _round(s, "tomorrow", "A", 0)
    s.flush()
    for pub in ("p1", "p2"):
        s.execute(insert(runs).values(id=pub, module="clue-overview", status="building",
                                      created_at=NOW, cutoff=NOW))
        clues.build(s, pub, NOW)
        s.commit()
    edition = report.latest(s, DAY)
    assert edition.revision == 1
    content = edition.content
    assert (content["ranking_date"], content["activity_date"]) == ("2026-12-21", "2026-12-22")
    a, b, c = content["stores"]
    assert [row["service_store_code"] for row in (a, b, c)] == ["A", "B", "C"]
    assert [row["name"] for row in (a, b, c)] == ["门店A", "门店B", "门店C"]
    assert [row["rank"] for row in (a, b, c)] == [1, 1, None]
    assert [row["denominator"] for row in (a, b, c)] == [1, 1, 0]
    assert a["numerator"] == b["numerator"] == 1
    assert (a["actions"], a["assigned"], a["ended"], a["backlog"]) == (1, 1, 1, 0)
    assert (b["pending"], b["backlog"], b["assigned"]) == (1, 2, 1)
    assert (c["assigned"], c["pending"], c["followed"], c["actions"], c["tasks"]) == (1, 1, 0, 3, 1)
    assert c["unreachable"] == c["overdue"] == c["backlog"] == 1
    assert len(content["regions"]) == 2
    assert content["total"]["actions"] == sum(r["actions"] for r in content["regions"]) == 5
    assert "must not appear" not in str(content)
    assert "门店A" not in str(delivery.messages(edition, "live", False))
    # "moved" contributes once globally and once to each of A and B. Three submissions on
    # "old" count once for C. Shadow and future assignments never enter the impact counts.
    groups = content["lead_store_counts"]
    assert groups == [[["A"], 1], [["A", "B"], 1], [["B"], 2], [["C"], 2]]
    for keys, expected in (("", 0), ("AB", 4), ("AC", 4), ("ABC", 6)):
        impact = with_impact({"issues": [dict(store_id=k) for k in keys]}, groups)
        assert impact["total_leads"] == 6 and impact["affected_leads"] == expected
        assert [row["lead_count"] for row in impact["issues"]] == sorted(
            [3 if k == "B" else 2 for k in keys], reverse=True)


def test_impact_only_counts_current_eligible_orders_once_per_store():
    daily = report.DailyRollup(DAY, "source")

    def add(order, assigned, *, denominator=1, closed=-40, actions=(), deadline=None):
        at = lambda h: MIDNIGHT + timedelta(hours=h)
        fact = SimpleNamespace(store_id="one", order_id=order, assigned_at=at(assigned),
                               closed_at=at(closed) if closed else None, reason_code="",
                               follow_24h_numerator=0, follow_denominator=denominator)
        daily.add(fact, [(at(h), str(h), "appointment") for h in actions], at(deadline) if deadline else None)

    add("ranking-only", -48)
    add("excluded-from-ranking", -46, denominator=0)
    add("prior-day-only", -72, actions=(-41,))
    add("action-only", -80, actions=(-23, -22), closed=-15)
    add("overdue-only", -55, deadline=-20, closed=-18)
    add("pending-only", -90, closed=None)
    add("same-order", -22, closed=-19)
    add("same-order", -18, closed=None)
    assert set(daily.lead_stores) == {"ranking-only", "action-only", "overdue-only", "pending-only", "same-order"}
    assert all(stores == {"one"} for stores in daily.lead_stores.values())


def _edition(session, count=3, revision=1):
    daily = report.DailyRollup(DAY, "ready")
    roster = {}
    for i in range(count):
        key = str(i)
        daily.today[key].update(assigned=3, pending=2, followed=1, overdue=i, numerator=1, denominator=i+1)
        roster[key] = ("虚构门店" + key, "中心 / 大区 / 区域" + key)
    edition = ClueDailyEdition(report_date=DAY, revision=revision, publication_id=f"fake-{revision}",
                                source_revision="ready", content=daily.content(roster))
    session.add(edition)
    session.commit()
    return edition


def _config(key=KEY, **changes):
    return {"name": "日报", "group_name": "模拟群", "version": 0, "webhook": HOOK + key, "enabled": True} | changes


@pytest.fixture
def offline(monkeypatch, db_session):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)
    monkeypatch.setattr(delivery, "datetime", Clock)
    monkeypatch.setenv("DY_CLUE_DAILY_SECRET", "x" * 40)
    monkeypatch.setattr(report, "source_revision", lambda session, day: "ready")
    monkeypatch.setattr(delivery, "post_text", lambda *_: pytest.fail("unapproved send"))
    return sessionmaker(bind=db_session.get_bind(), autoflush=False)


@pytest.mark.parametrize("user", ["store-user", "db-admin"])
def test_admin_view_and_global_only_delivery(client, db_session, user):
    if user == "db-admin":
        db_session.get(User, user).store_scope_mode = "specified"
        db_session.commit()
    _login(client, user)
    assert client.get(PATH, params=PARAMS).status_code == (200 if user == "db-admin" else 403)
    assert client.get(PATH + "/recipients", params=PARAMS).status_code == 403
    assert client.put(PATH + "/robots/test", json=_config()).status_code == 403
    assert client.post(PATH + "/send/live", json={}).status_code == 403


@pytest.mark.parametrize("scope", [[], ["1"]])
def test_scoped_admin_never_sees_global_ranks_or_delivery_data(client, db_session, offline, scope):
    edition = _edition(db_session)
    db_session.get(User, "db-admin").store_scope_mode = "specified"
    for key in scope:
        db_session.add(UserStoreScope(user_id="db-admin", store_id=key))
    db_session.commit()
    _login(client, "db-admin")
    response = client.get(PATH, params=PARAMS)
    assert response.status_code == 200
    data = response.json()["data"]
    assert not any(data[k] for k in ("secret_ready", "preview", "receipts", "robots"))
    visible = data["report"]
    assert [r["store_id"] for r in visible["stores"]] == scope
    assert visible["total"]["assigned"] == 3 * len(scope)
    assert all(r["rank"] == 1 for r in visible["stores"])
    assert "previous" not in response.text and "lead_store_counts" not in response.text
    for key in ("regions", "districts", "centers"):
        assert len(visible[key]) == len(scope)
        assert sum(r["assigned"] for r in visible[key]) == 3 * len(scope)
    assert "虚构门店0" not in response.text and "区域2" not in response.text
    assert edition.content["stores"][1]["rank"] == 2
    _login(client, "system-admin", "test-password")
    nationwide = client.get(PATH, params=PARAMS).json()["data"]
    assert nationwide["report"]["total"]["assigned"] == 9 and nationwide["preview"]


def test_no_publication_and_no_secret_exposure(client, db_session, offline):
    _login(client, "db-admin")
    response = client.get(PATH, params=PARAMS).json()["data"]
    assert response["blocked"] and response["report"] is None and response["preview"] is None
    url = PATH + "/robots/live"
    for value in [HOOK + KEY + "&extra=1", "http://other.test/" + KEY, {"key": KEY}]:
        response = client.put(url, json=_config(webhook=value))
        assert response.status_code in (409, 422) and KEY not in response.text
    response = client.put(url, json=_config())
    assert response.status_code == 200 and KEY not in response.text
    assert KEY not in db_session.get(ClueDailyRobot, "live").encrypted_key
    assert client.put(PATH + "/robots/test", json=_config()).status_code == 409
    assert KEY not in client.get(PATH, params=PARAMS).text
    assert client.put(url, json=_config()).status_code == 409
    assert client.put(url, json=_config(version=1, webhook=None, group_name="新群")).status_code == 409
    assert client.put(url, json=_config(version=1, webhook=None, enabled=False)).status_code == 200


def _send_body(data):
    return {"report_date": str(DAY), "revision": data["report"]["revision"], "version": 1,
            "digest": data["preview"]["digest"], "action": "send", "confirm": True}


def test_queue_finishes_original_after_new_snapshot_between_parts(client, db_session, monkeypatch, offline):
    _login(client, "db-admin")
    _edition(db_session, 22)
    assert client.put(PATH + "/robots/live", json=_config()).status_code == 200
    view = client.get(PATH, params=PARAMS).json()["data"]
    parts = view["preview"]["parts"]
    assert len(parts) > 1 and client.post(PATH + "/send/live", json=_send_body(view)).status_code == 200
    calls = []
    monkeypatch.setattr(delivery, "post_text", lambda key, text: calls.append(text) or "accepted")
    delivery.tick(offline, NOW)
    assert calls == parts[:1]
    _edition(db_session, 21, 2)
    for _ in parts:
        delivery.tick(offline, NOW)
    assert calls == parts


def test_queue_preview_partial_failure_and_no_duplicate(client, db_session, monkeypatch, offline):
    _login(client, "db-admin")
    _edition(db_session, 22)
    assert client.put(PATH + "/robots/live", json=_config(send_at="08:00")).status_code == 200
    view = client.get(PATH, params=PARAMS).json()["data"]
    parts = view["preview"]["parts"]
    assert len(parts) >= 3
    assert all(len(text.encode()) <= 2048 and "虚构门店" not in text for text in parts)
    assert "【试发】" in client.get(PATH, params=PARAMS | {"target": "test"}).json()["data"]["preview"]["parts"][0]
    body = _send_body(view)
    url = PATH + "/send/live"
    assert client.post(url, json=body | {"digest": "0"*64}).status_code == 409
    assert client.post(url, json=body | {"confirm": False}).status_code == 422
    assert client.post(url, json=body).status_code == 200
    assert client.post(url, json=body).status_code == 409
    calls = []

    def simulated(key, text):
        assert key == KEY
        calls.append(text)
        return {1: "failed", 2: "unknown"}.get(len(calls), "accepted")

    monkeypatch.setattr(delivery, "post_text", simulated)
    for _ in range(len(parts) + 2):
        delivery.tick(offline, NOW)
    assert calls == parts
    assert client.post(url, json=body | {"action": "retry"}).status_code == 200
    delivery.tick(offline, NOW)
    assert calls == [*parts, parts[0]]
    assert client.post(url, json=body | {"action": "retry"}).status_code == 409
    _edition(db_session, 21, 2)
    delivery.tick(offline, NOW)
    changed = client.get(PATH, params=PARAMS).json()["data"]
    assert "【更正】" in changed["preview"]["parts"][0]
    assert client.post(url, json=_send_body(changed) | {"action": "correct"}).status_code == 409
    assert calls == [*parts, parts[0]]


def test_schedule_checks_source_and_stale_configuration(client, db_session, offline, monkeypatch):
    _login(client, "db-admin")
    _edition(db_session)
    url = PATH + "/robots/live"
    assert client.put(url, json=_config(send_at="09:00")).status_code == 200
    delivery.tick(offline, NOW - timedelta(minutes=1))
    data = client.get(PATH, params=PARAMS).json()["data"]
    assert not data["receipts"]
    monkeypatch.setattr(report, "source_revision", lambda session, day: None)
    delivery.tick(offline, NOW)
    assert client.post(PATH + "/send/live", json=_send_body(data)).status_code == 409
    monkeypatch.setattr(report, "source_revision", lambda session, day: "ready")
    calls = []
    monkeypatch.setattr(delivery, "post_text", lambda key, text: calls.append(text) or "accepted")
    delivery.tick(offline, NOW)
    delivery.tick(offline, NOW)
    assert calls == data["preview"]["parts"]
    assert client.put(url, json=_config(version=1, webhook=None, enabled=False)).status_code == 200
    assert client.post(PATH + "/send/live", json=_send_body(data)).status_code == 409


@pytest.mark.parametrize(("response", "expected"), [(b'{"errcode":0}', "accepted"),
                            (b'{"errcode":93000}', "failed"), (b'{"errcode":false}', "unknown"),
                            (b"bad", "unknown")])
def test_receipt_requires_explicit_acceptance(monkeypatch, response, expected):
    conn = SimpleNamespace(request=lambda *args: None, close=lambda: None, getresponse=lambda:
                           SimpleNamespace(status=200, read=lambda n: response))
    monkeypatch.setattr(delivery.http.client, "HTTPSConnection", lambda *args, **kwargs: conn)
    assert delivery.post_text(KEY, "模拟") == expected


def test_late_generation_repair_and_missing_terminal_state(db_session, monkeypatch):
    day_later = DAY + report.DAY
    monkeypatch.setattr(report, "source_window", lambda session, day, count=7: {DAY: "one"})
    daily, = report.publication_days(db_session, day_later)
    assert daily.day == DAY
    mystery = SimpleNamespace(store_id="A", order_id="unknown", assigned_at=MIDNIGHT - timedelta(hours=14),
                              closed_at=None, reason_code="terminal_time_unknown")
    daily.add(mystery, [], MIDNIGHT - timedelta(hours=8))
    row = daily.today["A"]
    assert row["assigned"] == row["unresolved"] == 1
    assert row["backlog"] == row["overdue"] == row["pending"] == 0
    org = SimpleNamespace(store_id="A", store_name="虚构", service_store_code="BYD01", service_center_name="中心",
                          district_name="大区", area_name="待补充归属")
    daily.publish(db_session, "first", [org])
    db_session.commit()
    assert not report.publication_days(db_session, day_later)
    assert "终止时间" in delivery.blocked_reason(db_session, DAY, report.latest(db_session, DAY))
    monkeypatch.setattr(report, "source_window", lambda session, day, count=7: {DAY: "two"})
    corrected, = report.publication_days(db_session, day_later)
    corrected.today["A"]["assigned"] = 2
    corrected.publish(db_session, "second", [org])
    db_session.commit()
    fixed = report.latest(db_session, DAY)
    assert fixed.revision == 2 and "组织路径" in delivery.blocked_reason(db_session, DAY, fixed)


def test_unweighted_ties_aggregate_numerators_and_denominators():
    daily = report.DailyRollup(DAY, "revision")
    for key, n, d in (("A", 1, 1), ("B", 4, 4), ("C", 1, 5), ("D", 0, 0)):
        daily.today[key].update(numerator=n, denominator=d, actions=1)
    data = daily.content({key: (key, "中心 / 大区 / 同一区") for key in "ABCD"})
    assert [r["rank"] for r in data["stores"]] == [1, 1, 3, None]
    region, = data["regions"]
    assert (region["numerator"], region["denominator"]) == (6, 10)


def test_change_of_robot_or_edition_cannot_redirect_queued_parts(client, db_session, offline):
    _login(client, "db-admin")
    _edition(db_session)
    assert client.put(PATH + "/robots/live", json=_config()).status_code == 200
    view = client.get(PATH, params=PARAMS).json()["data"]
    assert client.post(PATH + "/send/live", json=_send_body(view)).status_code == 200
    assert client.put(PATH + "/robots/live", json=_config(key="changed_example_98",
                                                          version=1, group_name="另一群")).status_code == 200
    delivery.tick(offline, NOW)
    assert client.post(PATH + "/send/live", json=_send_body(view) | {"action": "retry", "version": 2}).status_code == 409
    _edition(db_session, 5, 2)
    delivery.tick(offline, NOW)
    assert client.post(PATH + "/send/live", json=_send_body(view) | {"version": 2}).status_code == 409
