"""Exercise the product switch, intake, both schedulers, and the collection API together."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import sessionmaker

from apps.api.dy_api.models import (
    ClueAssignmentRound, ClueHeadquartersPoolEntry, ClueMasterLead,
    DimSkuProductRule, DimStorePoiMapping, RawDouyinClue,
)
from apps.worker.clue_allocation import materialize_clue_master_leads
from apps.worker.clue_center import refresh_clue_center_projection
from apps.worker.clue_follow_up_state import run_product_follow_up_batch
from apps.worker.formal_allocation_runtime import run_formal_allocation_batch
from test_api_clue_allocation_m3 import client, _login
from test_clue_allocation_engine import _store


PRODUCT = "product-lifecycle"
BATCH = "/api/v1/admin/clue-routing/products/batch"
POOL = "/api/v1/admin/clue-allocation/headquarters-pool"


def configure_stores(session):
    session.add_all([
        DimSkuProductRule(sku_id="sku-lifecycle", product_id=PRODUCT, product_name="试点商品",
                          product_scope="本品"),
        _store("original"), _store("nearby", longitude="121.48"), _store("far", longitude="122.1"),
        DimStorePoiMapping(poi_id="original-poi", store_id="original"),
    ])
    session.commit()


def change_product(client, action, **fields):
    body = {"product_ids": [PRODUCT], "action": action, **fields}
    preview = client.post(BATCH, json={**body, "preview": True})
    assert preview.status_code == 200, preview.text
    item = preview.json()["data"]["results"][0]
    assert item["status"] == "preview"
    if action in {"enable", "publish_rule"}:
        body["expected_list_versions"] = {PRODUCT: item["before"]["list_version"]}
    result = client.post(BATCH, json={**body, "preview": False}, headers={"Idempotency-Key": uuid4().hex})
    assert result.status_code == 200, result.text
    assert result.json()["data"]["failed"] == 0, result.json()
    return result.json()["data"]["results"][0]["after"]


def ingest(session, order_id, now, poi="original-poi"):
    raw = RawDouyinClue(clue_row_key=f"row-{order_id}", clue_id=f"clue-{order_id}",
                        order_id=order_id, product_id=PRODUCT, order_status="201",
                        follow_poi_id=poi, create_time_detail=now, fetched_at=now, raw_payload={})
    session.add(raw)
    session.flush()
    materialize_clue_master_leads(session, raw_clues=[raw], now=now)
    refresh_clue_center_projection(session, order_ids={order_id}, now=now)
    session.commit()


def rounds(session, order_id):
    session.expire_all()
    return list(session.scalars(select(ClueAssignmentRound).where(
        ClueAssignmentRound.order_id == order_id, ClueAssignmentRound.execution_mode == "formal",
    ).order_by(ClueAssignmentRound.assigned_at, ClueAssignmentRound.round_no)))


def test_switch_and_expiry_keep_the_original_assignment_contract(client, db_session, monkeypatch):
    configure_stores(db_session)
    _login(client)
    start = datetime.now(timezone.utc) - timedelta(days=3)
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    ingest(db_session, "before-list", start)
    change_product(client, "publish_list", store_ids=["nearby", "far"])
    ingest(db_session, "before-enable", start + timedelta(minutes=1))
    change_product(client, "enable", authorization_note="测试业务负责人已确认适用门店名单")
    ingest(db_session, "enabled", start + timedelta(minutes=2))
    change_product(client, "disable")
    ingest(db_session, "after-disable", start + timedelta(minutes=3))

    first_time = start + timedelta(minutes=4)
    first = run_formal_allocation_batch(factory, now=first_time)
    assert first["assigned"] == 4, first
    for order_id in ("before-list", "before-enable", "after-disable"):
        direct, = rounds(db_session, order_id)
        assert direct.assigned_store_id == "original"
        assert direct.auto_expiry_enabled is False

    initial, = rounds(db_session, "enabled")
    assert (initial.round_no, initial.assigned_store_id) == (1, "nearby")
    old_task = initial.assignment_round_id
    due_at = first_time + timedelta(hours=24, seconds=1)
    from apps.worker import clue_allocation_engine as engine

    # Statement triggers lock shared publication counters on the first write.
    # The nationwide score read must finish before even a skipped decision flushes.
    writes, writes_at_score = [], []
    def track_write(conn, cursor, statement, params, context, many):
        if context.isinsert or context.isupdate or context.isdelete:
            writes.append(statement.split()[0])

    original = engine.load_product_store_scores
    def score(*args, **kwargs):
        result = original(*args, **kwargs)
        writes_at_score.append((kwargs["now"], list(writes)))
        return result

    monkeypatch.setattr(engine, "load_product_store_scores", score)
    event.listen(db_session.get_bind(), "before_cursor_execute", track_write)
    try:
        assert run_product_follow_up_batch(factory, now=due_at)["assigned"] == 1
        assert run_product_follow_up_batch(factory, now=due_at)["processed"] == 0
    finally:
        event.remove(db_session.get_bind(), "before_cursor_execute", track_write)
    assert writes and writes_at_score == [(due_at, [])]
    first_round, second_round = rounds(db_session, "enabled")
    assert first_round.closed_at is not None
    assert (second_round.round_no, second_round.assigned_store_id) == (2, "far")
    for order_id in ("before-list", "before-enable", "after-disable"):
        assert len(rounds(db_session, order_id)) == 1

    endpoint = "/api/v1/clues/orders/enabled/follow-up"
    assert client.post(endpoint, json={"assignment_round_id": old_task, "follow_result": "lost"}).status_code == 409
    response = client.post(endpoint, json={
        "assignment_round_id": second_round.assignment_round_id, "follow_result": "request_store_change",
    })
    assert response.status_code == 200, response.text
    db_session.expire_all()
    lead = db_session.scalar(select(ClueMasterLead).where(ClueMasterLead.order_id == "enabled"))
    assert lead.closed_at is not None and lead.current_assignment_round_id is None
    assert len(rounds(db_session, "enabled")) == 2


@pytest.mark.parametrize(("mode", "expected_round", "expected_store"), [
    ("direct", 0, "original"), ("flow", 1, "nearby"),
])
def test_headquarters_resume_after_mapping_repair_creates_one_task(
    client, db_session, mode, expected_round, expected_store,
):
    configure_stores(db_session)
    _login(client)
    if mode == "flow":
        change_product(client, "publish_list", store_ids=["nearby", "far"])
        change_product(client, "enable", authorization_note="测试业务负责人已确认适用门店名单")
    now = datetime.now(timezone.utc)
    ingest(db_session, "missing-anchor", now, poi="repaired-poi")
    inventory = client.get(POOL).json()["data"]["rows"]
    entry, = [row for row in inventory if row["order_id"] == "missing-anchor"]
    assert (entry["routing_product_id"], entry["pending_round_no"], entry["can_resume"]) == (PRODUCT, 0, True)
    assert not rounds(db_session, "missing-anchor")
    db_session.add(DimStorePoiMapping(poi_id="repaired-poi", store_id="original"))
    db_session.flush()
    db_session.commit()

    url = f"{POOL}/{entry['headquarters_pool_entry_id']}/resume"
    resumed = client.post(url)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["data"]["status"] == "assigned"
    assert client.post(url).status_code == 409
    only_round, = rounds(db_session, "missing-anchor")
    assert (only_round.round_no, only_round.assigned_store_id) == (expected_round, expected_store)
    assert db_session.get(ClueHeadquartersPoolEntry, entry["headquarters_pool_entry_id"]).status != "active"


@pytest.mark.parametrize(("profile", "stores", "first_round", "last_round"), [
    ("single", ["nearby", "far"], 1, 1),
    ("single", ["far"], 2, 2),
    ("relay", ["nearby", "far"], 1, 2),
    ("relay", ["nearby"], 1, 1),
    ("relay", ["far"], 2, 2),
])
def test_follow_priority_profiles(client, db_session, profile, stores, first_round, last_round):
    configure_stores(db_session)
    _login(client)
    sku = db_session.scalar(select(DimSkuProductRule).where(DimSkuProductRule.product_id == PRODUCT))
    sku.product_scope = "精诚养车"
    db_session.commit()
    change_product(client, "publish_list", store_ids=stores)
    change_product(client, "enable", authorization_note="已确认测试适用门店")
    start = datetime.now(timezone.utc) - timedelta(days=3)
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    ingest(db_session, "old", start)
    published = change_product(client, "publish_rule", rules={"routing_profile": profile, "first_follow_up_sla_hours": 48})
    assert published["score_run_id"] and published["published_at"]
    assert published["auto_expiry_enabled"] == (profile == "relay")
    assert (published["follow_24h_weight"], published["conversion_weight"]) == (1, 0)
    assert (published["lookback_days"], published["min_samples"]) == (30, 5)
    ingest(db_session, "new", start)
    from apps.worker.clue_allocation import _score_rule_version_ids_for_refresh
    assert published["rule_version_id"] not in _score_rule_version_ids_for_refresh(db_session)
    assert run_formal_allocation_batch(factory, now=start)["assigned"] == 2
    first, = rounds(db_session, "new")
    assert first.round_no == first_round
    assert first.auto_expiry_enabled == (profile == "relay" and first_round < 2)
    old, = rounds(db_session, "old")
    assert old.first_follow_up_sla_hours == 24 and old.auto_expiry_enabled
    assert run_product_follow_up_batch(factory, now=start + timedelta(hours=24))["processed"] == 1
    assert len(rounds(db_session, "new")) == 1
    assert run_product_follow_up_batch(factory, now=start + timedelta(hours=47))["processed"] == 0
    due = run_product_follow_up_batch(factory, now=start + timedelta(hours=48))
    assert not due["failed"]
    last = rounds(db_session, "new")[-1]
    assert last.round_no == last_round
    assert not last.auto_expiry_enabled and last.closed_at is None and last.expires_at is None
    assert run_product_follow_up_batch(factory, now=start + timedelta(days=12))["processed"] == 0
    response = client.post("/api/v1/clues/orders/new/follow-up", json={
        "assignment_round_id": last.assignment_round_id, "follow_result": "further_follow_up",
    })
    assert response.status_code == 200, response.text
    assert run_product_follow_up_batch(factory, now=start + timedelta(days=20))["processed"] == 0
    assert rounds(db_session, "new")[-1].closed_at is None


def test_direct_follow_up_still_displays_the_protection_deadline(client, db_session):
    configure_stores(db_session)
    _login(client)
    start = datetime.now(timezone.utc) - timedelta(hours=1)
    ingest(db_session, "direct", start)
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    assert run_formal_allocation_batch(factory, now=start)["assigned"] == 1
    task, = rounds(db_session, "direct")
    assert not task.auto_expiry_enabled
    response = client.post("/api/v1/clues/orders/direct/follow-up", json={
        "assignment_round_id": task.assignment_round_id, "follow_result": "further_follow_up",
    })
    assert response.status_code == 200, response.text
    updated, = rounds(db_session, "direct")
    assert updated.expires_at == updated.protection_expires_at is not None


def test_follow_priority_rejects_stale_lists_and_implicit_24_hours(client, db_session):
    configure_stores(db_session)
    _login(client)
    db_session.scalar(select(DimSkuProductRule)).product_scope = "精诚养车"
    db_session.commit()
    previous = change_product(client, "publish_list", store_ids=["nearby"])
    enabled = change_product(client, "enable", authorization_note="测试已确认")
    body = {"product_ids": [PRODUCT], "action": "publish_rule", "rules": {"routing_profile": "relay"}}
    assert client.post(BATCH, json={**body, "preview": True}).json()["data"]["failed"] == 1
    body["rules"]["first_follow_up_sla_hours"] = 48
    assert client.post(BATCH, json={**body, "preview": True}).json()["data"]["failed"] == 0
    change_product(client, "publish_list", store_ids=["far"])
    response = client.post(BATCH, json={**body, "preview": False,
        "expected_list_versions": {PRODUCT: previous["list_version"]}},
        headers={"Idempotency-Key": uuid4().hex})
    item = response.json()["data"]["results"][0]
    assert item["status"] == "failed" and item["after"]["rule_version_id"] == enabled["rule_version_id"]
    assert "LIST_VERSION_CHANGED" in response.text


def test_trial_ranking_uses_exact_rates_then_cumulative_then_distance(db_session):
    from apps.api.dy_api.models import StoreScoreSnapshotRun
    from apps.worker.clue_allocation_engine import _rank_eligible_candidates, _score_snapshot_payload
    from apps.worker.clue_trial_scores import TRIAL_KEY, TRIAL_MODE, load_trial_scores

    now = datetime.now(timezone.utc)
    counts = {"late": ["X", 2, 5, 10], "timely": ["X", 3, 3, 10],
              "near": ["X", 2, 2, 10], "far": ["X", 2, 2, 10]}
    db_session.add(StoreScoreSnapshotRun(
        snapshot_run_id="baseline", snapshot_date=now.date(), run_mode=TRIAL_MODE,
        scheduled_key=TRIAL_KEY, window_start=now - timedelta(days=30), window_end=now,
        config_json={"store_counts": counts}, computed_at=now,
    ))
    db_session.flush()
    queries = []

    def track(conn, cursor, statement, params, context, many):
        queries.append(statement)

    event.listen(db_session.get_bind(), "before_cursor_execute", track)
    try:
        scores = load_trial_scores(db_session, [_store(k) for k in counts], "baseline", "v1")
    finally:
        event.remove(db_session.get_bind(), "before_cursor_execute", track)
    assert len(queries) == 1 and "store_score_snapshot_runs" in queries[0]
    ranked = _rank_eligible_candidates([
        {"store_id": key, "eligible": True, "distance_km": distance,
         "score": _score_snapshot_payload(scores[key], used_for_ranking=True)}
        for key, distance in zip(counts, (8, 9, 2, 3))
    ])
    assert [row["store_id"] for row in ranked] == ["timely", "late", "near", "far"]


def test_untouched_reentry_keeps_old_tasks_and_rechecks_live_state(client, db_session, monkeypatch):
    from apps.api.dy_api.models import ClueCenterOrder, RawDouyinOrder, RawDouyinOrderCoupon
    from apps.worker import clue_product_reentry as reentry

    configure_stores(db_session)
    _login(client)
    sku = db_session.scalar(select(DimSkuProductRule).where(DimSkuProductRule.product_id == PRODUCT))
    sku.product_scope = "精诚养车"
    db_session.commit()
    change_product(client, "publish_list", store_ids=["nearby", "far"])
    change_product(client, "enable", authorization_note="测试已确认")
    start = datetime.now(timezone.utc) - timedelta(hours=2)
    monkeypatch.setattr(reentry, "SINCE", start - timedelta(minutes=1))
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    for oid in ("untouched", "contact", "refund", "early", "verified", "expired", "incomplete",
                "conflict", "also-hq", "mismatch"):
        db_session.add_all([
            RawDouyinOrder(order_id=oid, order_status="201", pay_time=start, sale_time=start),
            RawDouyinOrderCoupon(order_id=oid, coupon_id=oid, coupon_status="201", source_observed_at=start),
        ])
        ingest(db_session, oid, start if oid != "early" else start - timedelta(days=1))
    assert run_formal_allocation_batch(factory, now=start)["assigned"] == 10
    hq, = rounds(db_session, "also-hq")
    db_session.add(ClueHeadquartersPoolEntry(headquarters_pool_entry_id="conflict", lead_key=hq.lead_key,
                                             reason="inconsistent"))
    db_session.flush()
    mismatched, = rounds(db_session, "mismatch")
    mismatched.rule_version_id = None
    db_session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "incomplete")).raw_payload = {
        "coupons": [{"coupon_id": "incomplete", "status": "201"}, {"status": "301", "refund_time": "1"}],
    }
    db_session.scalar(select(ClueCenterOrder).where(ClueCenterOrder.order_id == "conflict")).current_assignment_round_id = None
    db_session.commit()
    ingest(db_session, "pending", start)
    change_product(client, "publish_rule", rules={"routing_profile": "relay", "first_follow_up_sla_hours": 48})
    incomplete = reentry.preview(factory, {PRODUCT: "relay", "empty-product": "single"}, datetime.now(timezone.utc))
    assert incomplete["counts"]["new_profile_not_ready"] and not incomplete["items"]
    plan = reentry.preview(factory, {PRODUCT: "relay"}, datetime.now(timezone.utc))
    assert plan["counts"] == {"eligible": 5, "state_conflict": 4, "missing_coupon_or_refund": 1}, plan["counts"]
    old, = rounds(db_session, "contact")
    response = client.post("/api/v1/clues/orders/contact/follow-up", json={
        "assignment_round_id": old.assignment_round_id, "follow_result": "further_follow_up",
    })
    assert response.status_code == 200
    db_session.scalar(select(RawDouyinOrderCoupon).where(
        RawDouyinOrderCoupon.order_id == "refund")).coupon_refunded_cent = 1
    db_session.scalar(select(RawDouyinOrderCoupon).where(
        RawDouyinOrderCoupon.order_id == "verified")).coupon_status = "401"
    db_session.scalar(select(RawDouyinOrder).where(
        RawDouyinOrder.order_id == "expired")).order_status = "closed"
    db_session.commit()
    results = [reentry.apply_one(factory, plan, item, "test", "fixture") for item in plan["items"]]
    assert sorted(results) == ["assigned", "coupon_not_available", "ever_followed", "missing_coupon_or_refund", "order_not_active"], results
    again = [reentry.apply_one(factory, plan, item, "test", "fixture") for item in plan["items"]]
    assert "assigned" not in again
    for oid in ("contact", "refund", "early", "verified", "expired"):
        assert len(rounds(db_session, oid)) == 1
    before, after = rounds(db_session, "untouched")
    assert before.closed_at and before.terminal_reason == "product_reentry"
    assert before.rule_version_id != after.rule_version_id and after.assigned_at_source == "product_reentry"
    assert after.round_no == 4 and after.closed_at is None
    assert run_product_follow_up_batch(factory, now=start + timedelta(hours=51))["failed"] == 0
    final = rounds(db_session, "untouched")[-1]
    assert final.round_no == 5 and final.auto_expiry_enabled is False
    saved = client.post("/api/v1/clues/orders/untouched/follow-up", json={
        "assignment_round_id": final.assignment_round_id, "follow_result": "further_follow_up",
    })
    assert saved.status_code == 200 and saved.json()["data"]["round_no"] == 2
    change_product(client, "publish_list", store_ids=["far"])
    with pytest.raises(ValueError, match="configuration changed"):
        reentry.apply_one(factory, plan, plan["items"][0], "test", "fixture")


@pytest.mark.parametrize("profile", ["single", "relay"])
def test_sales_first_and_timely_handoff_protection(client, db_session, profile):
    from test_clue_allocation_engine import _add_sale_store

    configure_stores(db_session)
    _login(client)
    db_session.scalar(select(DimSkuProductRule).where(
        DimSkuProductRule.product_id == PRODUCT)).product_scope = "精诚养车"
    db_session.commit()
    change_product(client, "publish_list", store_ids=["original", "nearby", "far"])
    change_product(client, "enable", authorization_note="已确认测试适用门店")
    change_product(client, "publish_rule", rules={"routing_profile": profile, "first_follow_up_sla_hours": 48})
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    start = datetime.now(timezone.utc) - timedelta(hours=47)
    for oid in ("late", "pending"):
        _add_sale_store(db_session, order_id=oid, store_id="original", coupon_id=oid)
        ingest(db_session, oid, start)
    assert run_formal_allocation_batch(factory, now=start)["assigned"] == 2
    first, = rounds(db_session, "late")
    assert first.round_no == 0 and first.assigned_store_id == "original"
    response = client.post("/api/v1/clues/orders/late/follow-up", json={
        "assignment_round_id": first.assignment_round_id, "follow_result": "further_follow_up",
    })
    assert response.status_code == 200, response.text
    result = run_product_follow_up_batch(factory, now=start + timedelta(hours=48))
    assert result["failed"] == 0 and result["assigned"] == int(profile == "relay")
    assert len(rounds(db_session, "late")) == 1
    run_product_follow_up_batch(factory, now=start + timedelta(hours=96))
    series = rounds(db_session, "pending")
    assert [r.round_no for r in series] == ([0, 1, 2] if profile == "relay" else [0])
    assert not series[-1].auto_expiry_enabled
    assert run_product_follow_up_batch(factory, now=start + timedelta(hours=214))["processed"] == 0
    result = run_product_follow_up_batch(factory, now=start + timedelta(hours=216))
    assert result["assigned"] == int(profile == "relay")
