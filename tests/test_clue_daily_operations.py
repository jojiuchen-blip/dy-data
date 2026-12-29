"""Current pool, effective attribution, scope and transient responsibility contracts."""
from datetime import timedelta

from sqlalchemy import insert

from apps.api.dy_api import clue_daily as reports, clue_daily_delivery as delivery, clue_daily_directory as directory
from apps.api.dy_api.clue_task_metrics import load_clue_task_facts
from apps.api.dy_api.dashboard_publications import clues
from apps.api.dy_api.dashboard_publications.schema import metadata, runs
from apps.api.dy_api.models import (
    ClueAssignmentRound, ClueMasterLead, DimStore, DimStoreOrgAssignment, User, UserStoreScope,
)
from test_api_access_control import _login, client  # noqa: F401
from test_clue_daily import DAY, NOW, MIDNIGHT, PATH, _follow, _publish_day
from test_clue_daily_directory import _page, _row
from test_clue_task_metrics import AT, _close_lead, _follow as _fact_follow, _order, _task, _verify


def _active(s, rid, store="A", hour=-10, *, result=None, due=12, auto=True, pool="store_follow_up_pool",
            scope="精诚养车"):
    # The display type alone must never qualify an order for the Jingcheng partition.
    _order(s, rid, scope=scope, product_type="精诚养车")
    key = "lead-" + rid
    s.add(ClueMasterLead(lead_key=key, order_id=rid, source_clue_row_key=rid, source_identity_key=rid,
                         normalized_order_status="active", lifecycle_status="active", pool_location=pool,
                         current_assignment_round_id=rid, routing_mode="flow" if auto else "direct"))
    s.flush()
    deadline = NOW + timedelta(hours=due)
    s.add(ClueAssignmentRound(
        assignment_round_id=rid, order_id=rid, lead_key=key, assigned_store_id=store, assigned_at=MIDNIGHT + timedelta(hours=hour),
        execution_mode="formal", round_status="active_followed" if result else "active_unfollowed",
        auto_expiry_enabled=auto, is_followed=bool(result), follow_result=result or "pending",
        first_sla_expires_at=MIDNIGHT if result else deadline, protection_expires_at=deadline if result else None,
    ))
    if result:
        _follow(s, rid, store, 5 if hour >= -24 else hour + 30, result)


def _ready(s):
    _publish_day(s, DAY - 2 * reports.DAY)
    _publish_day(s, DAY - reports.DAY)
    metadata.create_all(s.get_bind())
    for code in "ABC":
        s.add(DimStore(store_id=code, store_name="模拟" + code, service_store_code=code))
        s.add(DimStoreOrgAssignment(service_store_code=code, service_center_name="中心",
                                    district_name="大区", area_name="一区", service_store_name="模拟" + code))
    s.flush()


def _publish(s, tag="one", cutoff=NOW):
    s.flush()
    s.execute(insert(runs).values(id=tag, module="clue-overview", status="building", created_at=cutoff, cutoff=cutoff))
    clues.build(s, tag, cutoff)
    s.commit()
    return reports.latest(s, DAY)


def test_daily_uses_dashboard_partition_for_all_periods_and_keeps_whole_activation_roster(db_session):
    s = db_session
    _ready(s)
    _active(s, "included")
    _active(s, "other", "B", result="unreachable", scope="其他")
    _active(s, "mixed", "A", hour=-40, result="appointment", scope=None)
    _active(s, "historical", "C", hour=-3000, auto=False, scope="其他")
    data = _publish(s).content
    assert data["product_scope"] == "jingcheng"
    total = data["total"]
    assert total["eligible"] == 3 and total["activated"] == 0
    assert total["assigned"] == total["received"] == total["todo"] == total["inactive_assigned"] == 1
    assert total["actions"] == total["denominator"] == total["month_denominator"] == total["cumulative"] == 0
    assert data["previous"]["assigned"] == 0 and data["lead_store_counts"] == [[["A"], 1]]
    assert [r["store_id"] for r in data["stores"] if r["assigned"]] == ["A"]
    assert sorted(s.scalars(clues.rounds.select().with_only_columns(clues.rounds.c.is_jingcheng))) == [False, False, True]


def test_same_batch_live_status_and_cross_day_inventory(db_session):
    s = db_session
    _ready(s)
    _active(s, "fresh")
    _active(s, "late", hour=-0.1, result="further_follow_up", due=24)
    _active(s, "finished", due=0)
    _active(s, "appointment", result="appointment")
    _active(s, "old", "B", -190, result="unreachable", due=25)
    _active(s, "today", "B", 2, auto=False, due=-10)
    _active(s, "previous", "B", -47, result="further_follow_up", due=96)
    _active(s, "before-sept", "B", -3000, auto=False, due=-1)
    _active(s, "not-owned", "B", -142, pool="headquarters_pool")
    s.add(User(user_id="active", username="active", external_account_id="B", display_name="private",
               role="store", is_initialized=True))
    s.flush()
    s.add(UserStoreScope(user_id="active", store_id="B"))
    edition = _publish(s)
    data = edition.content
    by_id = {r["store_id"]: r for r in data["stores"]}
    a, b, c = (by_id[k] for k in "ABC")
    assert (a["assigned"], a["followed"], a["asof_followed"], a["asof_pending"], a["asof_ended"]) == (4, 0, 2, 1, 1)
    assert (a["waiting_first"], a["waiting_more"], a["open_appointments"], a["todo"], a["due_soon"]) == (1, 1, 1, 2, 2)
    assert (b["assigned"], b["todo"], b["waiting_first"], b["waiting_contact"], b["due_soon"]) == (0, 4, 2, 1, 0)
    assert (b["numerator"], b["cumulative"], b["denominator"]) == (0, 1, 1)
    assert (b["month_numerator"], b["month_cumulative"], b["month_denominator"]) == (0, 2, 3)
    assert b["received"] == 3 and b["activated"] == 1
    assert c["todo"] == c["activated"] == 0 and c["eligible"] == 1
    assert (data["total"]["eligible"], data["total"]["activated"]) == (3, 1)
    assert len(data["centers"]) == len(data["districts"]) == len(data["regions"]) == 1
    for level in ("centers", "districts", "regions"):
        group = data[level][0]
        assert group["todo"] == data["total"]["todo"] == 6
        assert group["inactive_leads"] == group["existing_only"] == 1
        assert (group["inactive_new_stores"], group["inactive_assigned"], group["inactive_todo"]) == (1, 4, 2)
    assert not delivery.blocked_reason(s, DAY, edition)
    parts = delivery.messages(edition, "test", False)
    assert all(len(part.encode()) <= 2048 for part in parts)
    group_text = "".join(parts)
    assert "有效待办 6" in group_text and "近 30 天线索自店核销率" in group_text and "线索核销率（参考）" in group_text and "区域 第1名" in group_text
    assert "模拟A" not in group_text and "private" not in group_text and "before-sept" not in str(data)
    assert _publish(s, "same", NOW + timedelta(minutes=5)).revision == 1
    shifted = _publish(s, "shift", NOW + timedelta(hours=1))
    assert shifted.revision == 2 and shifted.content["total"]["due_soon"] == 3
    s.get(User, "active").is_initialized = False
    assert _publish(s, "activation", NOW + timedelta(hours=1)).content["total"]["activated"] == 0


def test_verification_backcredits_closed_received_order_only_once(db_session):
    s = db_session
    for order in ("late", "own", "cross"):
        _order(s, order)
        _task(s, order, order_id=order)
    _close_lead(s, order_id="late", hour=9)
    _verify(s, "v1", order_id="late", hour=12)
    _verify(s, "v2", order_id="own", hour=2)
    _verify(s, "v3", order_id="own", hour=2)
    _verify(s, "v4", order_id="cross", store="B")
    s.flush()
    facts = load_clue_task_facts(s, ["late", "own", "cross"], observed_through=NOW)
    assert facts["late"].verification_numerator == 1
    daily = reports.DailyRollup(DAY - 10 * reports.DAY, "ready")
    daily.capture(s, NOW - 10 * reports.DAY)
    for fact in facts.values():
        daily._observe(fact)
    assert daily.today["A"]["received"] == 3 and daily.today["A"]["verified"] == 2


def test_strict_verification_honors_deadline_even_if_closure_worker_is_late(db_session):
    s = db_session
    _publish_day(s, DAY - 2 * reports.DAY)
    _publish_day(s, DAY - reports.DAY)
    metadata.create_all(s.get_bind())
    for name in ("expired", "protected", "direct"):
        _order(s, name)
        row = _task(s, name, order_id=name, hour=240)
        row.auto_expiry_enabled = name != "direct"
        row.first_sla_expires_at = AT + timedelta(hours=288)
        if name == "protected":
            row.protection_expires_at = AT + timedelta(days=17)
            _fact_follow(s, task=name, order_id=name, hour=241)
        _verify(s, name, order_id=name, hour=289)
    s.flush()
    facts = load_clue_task_facts(s, ["expired", "protected", "direct"], observed_through=NOW)
    assert sum(f.verification_numerator for f in facts.values()) == 3
    data = _publish(s).content
    assert (data["total"]["verified"], data["total"]["received"]) == (3, 3)
    assert sum(row["verified"] for row in data["stores"]) == 2


def test_inactive_store_with_no_activity_still_counts_without_blocking_region_delivery(db_session):
    _ready(db_session)
    _active(db_session, "fresh")
    db_session.add(DimStore(store_id="unmapped", store_name="模拟空白门店"))
    edition = _publish(db_session)
    assert edition.content["total"]["eligible"] == 4
    assert not delivery.region_blocked(edition)


def test_owners_independent_of_mail_transient_and_revision_bound(client, db_session, monkeypatch):
    s = db_session
    _ready(s)
    _active(s, "fresh")
    edition = _publish(s)
    params = dict(report_date=str(DAY), revision=edition.revision, publication_id=edition.publication_id)
    first = _row("A", company="模拟A", supervisor="示例督导", person="示例经理", director="不可公开")
    monkeypatch.setattr(directory, "_download", lambda: _page(first))
    _login(client, "store-user")
    assert client.get(PATH + "/owners", params=params).status_code == 403
    _login(client, "db-admin")
    response = client.get(PATH + "/owners", params=params)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["data"]["names"] == {"中心 / 大区": "示例督导", "中心 / 大区 / 一区": "示例经理"}
    assert all(k not in response.text for k in ("@", "不可公开", "SENSITIVE"))
    recipients = client.get(PATH + "/recipients", params=params)
    assert recipients.status_code == 200
    mail = recipients.json()["data"]["mail"]
    assert mail["owners"] == response.json()["data"]["names"]
    assert [r["store_id"] for r in mail["ranking"]] == ["A"]
    assert "不可公开" not in recipients.text
    assert "示例经理" not in str(edition.content)
    assert "示例经理" not in client.get(PATH, params={"report_date": str(DAY)}).text
    assert client.get(PATH + "/owners", params=params | {"revision": 8}).status_code == 409
    conflicting = _row("B", company="模拟B", supervisor="示例督导", person="冲突经理")
    monkeypatch.setattr(directory, "_download", lambda: _page(first, conflicting))
    assert client.get(PATH + "/owners", params=params).json()["data"]["names"] == {"中心 / 大区": "示例督导"}


def test_historical_rebuild_does_not_invent_live_inventory(db_session):
    s = db_session
    _ready(s)
    _active(s, "future")
    daily, = reports.publication_days(s, DAY + reports.DAY, NOW + reports.DAY)
    daily.today["A"].update(assigned=1, pending=1)
    daily.publish(s, "historical", [])
    s.commit()
    edition = reports.latest(s, DAY)
    assert edition.content["backfill_only"] and "snapshot_at" not in edition.content
    assert "缺少同期" in delivery.report_blocked(s, DAY, edition)
