"""Synthetic cross-scope tests against the two frozen publications."""
from datetime import timedelta

from apps.api.dy_api.dashboard_publications import clues, ranking
from test_clue_task_metrics import AT, CUTOFF, _follow, _order, _task, _verify
from test_clue_task_publications import seed_dimensions, freeze_both


def test_transfer_keeps_global_clock_and_independent_scope(db_session):
    seed_dimensions(db_session)
    _order(db_session)
    _task(db_session, "a", status="expired_pending_reassign", handoff=48)
    _task(db_session, "b", store="B", hour=48)
    _follow(db_session, task="b", store="B", hour=49)
    _verify(db_session, store="B", hour=50)
    db_session.commit()
    pubs = freeze_both(db_session)

    def report(level="store", start=AT, **kwargs):
        return ranking.read_report(db_session, pubs["douyin-ranking"].id, period_start=start,
                                   period_end=CUTOFF, level=level, **kwargs)

    def summary(**filters):
        return clues.read(db_session, pubs["clue-overview"].id, filters)

    by_store = {r["key"]: r for r in report()["rows"]}
    assert by_store["B"]["follow_24h_rate"] == 1
    assert by_store["A"]["follow_any_rate"] == 0
    for level in ("group", "service_center", "district", "area", "store"):
        data = report(level, page_size=1)
        total = data["totals"]
        assert total["follow_denominator"] == total["verification_denominator"] == 1
        assert total["verification_numerator"] == total["follow_any_numerator"] == 1
        assert total["follow_numerator"] == 0
    assert report("area", start=AT + timedelta(days=2), scope_store_ids=("B",))["totals"]["follow_numerator"] == 0
    assert report(scope_store_ids=("A",))["totals"]["verification_numerator"] == 0
    assert summary()["follow_denominator"] == summary()["verification_denominator"] == 1
    assert summary()["received_task_count"] == 2
    assert summary()["follow_24h_rate"] == 0
    assert summary(assigned_store_id="B")["follow_24h_rate"] == 1
    assert summary(organization_store_ids=("B",))["follow_24h_rate"] == 0
    assert summary(organization_store_ids=("A",))["follow_any_rate"] == 0


def test_sales_use_seller_all_orders_and_later_redemption(db_session):
    from apps.api.dy_api.dashboard_publications.schema import metadata
    from apps.api.dy_api.ranking_schema_v1 import metadata as ranking_metadata
    from apps.worker.ranking_preview_fixture import AT as sold, CUTOFF as cutoff, seed_preview
    from apps.api.dy_api.dashboard_publications.lifecycle import publish_module
    from sqlalchemy.orm import sessionmaker

    ranking_metadata.create_all(db_session.bind)
    metadata.create_all(db_session.bind)
    seed_preview(db_session)
    db_session.commit()
    publication = publish_module(sessionmaker(db_session.bind, expire_on_commit=False),
                                 "douyin-ranking", ranking.build, now=cutoff)
    result = ranking.read_report(db_session, publication.id, period_start=sold,
                                 period_end=sold + timedelta(days=1), level="store",
                                 sort_by="order_verification_rate")
    by_store = {r["key"]: r for r in result["rows"]}
    # A sold O1-O4. O4 never entered the pool. O2 has two coupons at B.
    # O3 was reversed. All effective verifications are after the sales day.
    assert by_store["A"]["order_verification_numerator"] == 3
    assert by_store["A"]["order_verification_denominator"] == 4
    assert by_store["A"]["order_verification_rate"] == .75
    assert by_store["B"]["order_verification_rate"] == 0
    assert by_store["C"]["order_verification_rate"] is None
    assert result["totals"]["order_verification_rate"] == .3
    assert result["totals"]["verification_denominator"] == 3
    assert result["totals"]["verification_numerator"] == 2
    assert result["totals"]["self_store_verification_count"] == 0


def test_management_boundary_cross_area_and_single_sale_credit(db_session):
    from test_clue_task_metrics import _close_lead

    seed_dimensions(db_session)
    _order(db_session)
    _task(db_session, "a", status="expired_pending_reassign", handoff=12)
    _task(db_session, "b", store="B", hour=12, status="closed_no_candidate", handoff=27)
    _follow(db_session, task="b", store="B", hour=24)
    _close_lead(db_session, hour=27, reason="lost")
    _verify(db_session, "first", store="A", hour=31)
    _verify(db_session, "second", store="B", hour=33)
    db_session.commit()
    pubs = freeze_both(db_session)
    identifier = pubs["douyin-ranking"].id
    kw = dict(period_start=AT, period_end=CUTOFF)

    area = ranking.read_report(db_session, identifier, level="area", **kw)
    rows = {r["name"]: r for r in area["rows"]}
    assert rows["Area A"]["follow_numerator"] == 0
    assert rows["Area B"]["follow_numerator"] == 1
    assert rows["Area A"]["verification_numerator"] == 1
    assert rows["Area B"]["verification_numerator"] == 0
    assert area["totals"]["follow_denominator"] == area["totals"]["follow_numerator"] == 1
    assert area["totals"]["verification_numerator"] == 1
    assert area["totals"]["self_store_verification_count"] == 2
    assert clues.read(db_session, pubs["clue-overview"].id, {"assigned_store_id": "B"})["verification_numerator"] == 0
    group = ranking.read_report(db_session, identifier, level="group", **kw)["rows"][0]
    assert group["follow_denominator"] == group["verification_denominator"] == 1
    assert group["follow_24h_rate"] == group["verification_rate"] == 1
    from apps.api.dy_api.clue_verification_facts import enrich_verification_facts
    detail = [dict(order_id="O", assignment_round_id="b", assigned_store_id="B")]
    enrich_verification_facts(db_session, detail, CUTOFF)
    assert detail[0]["verification_numerator"] == 0
    assert not any(event["counts_for_store_verification_rate"] for event in detail[0]["verification_facts"])


def test_daily_dedup_recomputes_local_credit_and_keeps_original_clock(db_session):
    from test_clue_daily_operations import _ready, _publish
    from apps.api.dy_api.clue_daily import scoped_content, mail_summary
    from apps.api.dy_api.clue_daily_wecom import RollingReport
    from test_clue_daily import MIDNIGHT, NOW
    from apps.api.dy_api.clue_task_metrics import load_clue_task_facts

    from apps.api.dy_api.models import DimStorePoiMapping
    _ready(db_session)
    db_session.add(DimStorePoiMapping(store_id="B", poi_id="poi-B"))
    oid = "transfer-without-customer-data"
    _order(db_session, oid)
    h = int((MIDNIGHT - AT).total_seconds() / 3600)
    _task(db_session, "a", order_id=oid, hour=h-48, status="expired_pending_reassign", handoff=h-32)
    _task(db_session, "b", order_id=oid, store="B", hour=h-32)
    _follow(db_session, task="b", order_id=oid, store="B", hour=h-23)
    _verify(db_session, order_id=oid, store="B", hour=h-21)
    data = _publish(db_session).content
    assert oid not in str(data)
    rows = {row["store_id"]: row for row in data["stores"]}
    assert rows["B"]["numerator"] == 1
    assert rows["A"]["denominator"] == rows["B"]["denominator"] == 1
    for row in (data["total"], data["centers"][0], data["districts"][0], data["regions"][0],
                mail_summary(data["stores"], data["metric_store_counts"])["total"]):
        assert (row["numerator"], row["denominator"], row["cumulative"]) == (0, 1, 1)
        assert (row["verified"], row["received"]) == (1, 1)
    only_a = scoped_content(data, ["A"])
    assert "metric_store_counts" not in only_a
    assert only_a["total"]["cumulative"] == only_a["total"]["verified"] == 0
    assert scoped_content(data, ["B"])["total"]["numerator"] == 0
    rolling = RollingReport(MIDNIGHT)
    for fact in load_clue_task_facts(db_session, [oid], observed_through=NOW).values():
        rolling.observe(fact)
    both = rolling.build(db_session, NOW, {"A": ("A", "M / X / A"), "B": ("B", "M / Y / B")}, data, "r")
    assert both["total"] == both["centers"]["M"] == {"leads": 1, "followed": 1}
    assert both["districts"]["M / X"] == {"leads": 1, "followed": 0}
    assert both["districts"]["M / Y"] == {"leads": 1, "followed": 1}
