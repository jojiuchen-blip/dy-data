"""Test the migration and concurrent scheduled/manual claims against a local test schema."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from alembic import command
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from apps.api.dy_api import clue_daily as report
from apps.api.dy_api import clue_daily_delivery as delivery
from apps.api.dy_api.models import ClueDailyDelivery
from test_clue_daily import DAY, _config, _edition
from dy_api.routes.clue_daily import RobotChange
from test_dashboard_publication_migration import full_pg_stack  # noqa: F401


def test_postgres_only_one_pending_copy_per_part(full_pg_stack, monkeypatch):
    config, engine = full_pg_stack
    command.upgrade(config, "head")
    monkeypatch.setenv("DY_CLUE_DAILY_SECRET", "y"*40)
    monkeypatch.setattr(report, "source_revision", lambda session, stamp: "ready")
    factory = sessionmaker(bind=engine)
    with factory() as session:
        assert session.scalar(text("select is_allowed from role_page_permissions where page_key='D11' and role='store'")) is False
        edition = _edition(session, 26)
        preview = delivery.preview(edition, "live", [])
        delivery.save_robot(session, "live", RobotChange(**_config(send_at="08:00")), "admin")
    ready = Barrier(2)

    def submit(automatic):
        with factory() as session:
            ready.wait(timeout=10)
            try:
                delivery.enqueue(session, DAY, "live", revision=1, version=1, digest=preview["digest"],
                                 action="send", operator="test", automatic=automatic)
            except delivery.Refused:
                return False
            return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(submit, [True, False])) == [False, True]
    with factory() as session:
        rows = session.scalars(select(ClueDailyDelivery)).all()
        assert len(rows) == len(preview["parts"])
        assert {row.status for row in rows} == {"queued"}
    command.downgrade(config, "20261221_0079")
    with factory() as session:
        assert not session.scalar(text("select count(*) from access_pages where page_key='D11'"))


def test_daily_generation_publishes_after_two_finalizers(full_pg_stack):
    from datetime import timedelta
    from apps.api.dy_api.dashboard_publications import clues
    from apps.worker.dashboard_publications import run_tick
    from test_clue_daily import NOW, _round, _follow
    from test_job_recovery_and_evidence import _publish_day

    config, engine = full_pg_stack
    command.upgrade(config, "head")
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as session:
        _publish_day(session, DAY - 2 * report.DAY)
        _round(session, "night", "A", -24.1)
        _follow(session, "night", "A", -16)
        session.commit()
    registry = {"clue-overview": clues.build}
    assert run_tick(factory, registry, now=NOW, snapshot=True) == {"clue-overview": "published"}
    with factory() as session:
        assert report.latest(session, DAY) is None
        _publish_day(session, DAY - report.DAY)
    assert run_tick(factory, registry, now=NOW + timedelta(minutes=10), snapshot=True) == {"clue-overview": "published"}
    with factory() as session:
        edition = report.latest(session, DAY)
        assert edition.content["total"]["actions"] == edition.content["total"]["numerator"] == 1
        assert edition.content["total"]["assigned"] == 0


def test_postgres_rolling_publication_with_coupon_and_concurrent_claims(full_pg_stack, monkeypatch):
    from apps.api.dy_api.dashboard_publications import clues
    from apps.worker.dashboard_publications import run_tick
    from test_clue_daily import NOW, _publish_day
    from test_clue_daily_operations import _active
    from test_clue_daily_wecom import _paid
    from apps.api.dy_api.models import DimStore, DimStoreOrgAssignment

    config, engine = full_pg_stack
    command.upgrade(config, "head")
    monkeypatch.setenv("DY_CLUE_DAILY_SECRET", "x" * 40)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as session:
        for offset in range(30, 0, -1):
            _publish_day(session, DAY - offset * report.DAY)
        session.add(DimStore(store_id="A", store_name="模拟门店", service_store_code="A"))
        session.add(DimStoreOrgAssignment(service_store_code="A", service_center_name="中心",
                                         district_name="大区", area_name="一区", service_store_name="模拟门店"))
        _active(session, "single", result="appointment")
        from apps.api.dy_api.models import DimAwemeAccount, RawDouyinOrder
        from test_clue_task_metrics import _verify
        _paid(session, "no-lead", "verified", "refunded")
        session.add(DimAwemeAccount(account_id="seller", store_id="A", binding_status="active"))
        session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "no-lead")).owner_account_id = "seller"
        _verify(session, order_id="no-lead", coupon_id="no-lead-0", hour=36*24 + 1)
        session.commit()
    assert run_tick(factory, {"clue-overview": clues.build}, now=NOW, snapshot=True) == {"clue-overview": "published"}
    with factory() as session:
        edition = report.latest(session, DAY)
        stats = edition.content["wecom_v33"]
        assert stats["orders_30d_unmapped"]["total"] == 0
        assert stats["orders_30d"] == dict(total=1, verified=1, open=0, refunded=0)
        assert stats["total"] == dict(leads=1, followed=1)
        linked = stats["linked_orders_30d"]
        assert linked["total"] == dict(total=1, verified=0, open=1, refunded=0)
        assert linked["centers"]["中心"] == linked["districts"]["中心 / 大区"] == linked["total"]
        assert stats["ranks"]["centers"] == {"中心": 1}
        doc = delivery.preview(edition, "live", [])
        assert doc["mode"] == "image"
        delivery.save_robot(session, "live", RobotChange(**_config(send_at="09:00")), "admin")
        delivery.enqueue(session, DAY, "live", revision=edition.revision, version=1, digest=doc["digest"],
                         action="send", operator="test")
    captures = []
    monkeypatch.setattr(delivery.poster, "render_poster_png", lambda html: b"1" if "中心总览）" in html.split("</title>")[0] else b"2")
    monkeypatch.setattr(delivery, "post_image", lambda key, png: captures.append(png) or "accepted")
    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(lambda _: delivery.tick(factory, NOW), range(2)))
    delivery.tick(factory, NOW)
    assert captures == [b"1", b"2"]


def test_postgres_automatic_pair_rebases_atomically_with_two_consumers(full_pg_stack, monkeypatch):
    from test_clue_daily import NOW
    from test_clue_daily_wecom import _img_edition

    config, engine = full_pg_stack
    command.upgrade(config, "head")
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setenv("DY_CLUE_DAILY_SECRET", "y"*40)
    monkeypatch.setattr(report, "source_revision", lambda *_: "ready")
    monkeypatch.setattr(report, "wecom_revision", lambda *_: "ready")
    with factory() as session:
        edition = _img_edition(session, 14)
        delivery.save_robot(session, "test", RobotChange(**_config()), "admin")
        delivery.enqueue(session, DAY, "test", revision=14, version=1,
                         digest=delivery.preview(edition, "test", [])["digest"],
                         action="send", operator="timer", automatic=True)
        fresh = _img_edition(session, 15)
        digest = delivery.preview(fresh, "test", [])["digest"]
        docs = [delivery.poster_html(fresh, "test", False, part) for part in (1, 2)]
    captured = []
    monkeypatch.setattr(delivery.poster, "render_poster_png", lambda doc: doc.encode())
    monkeypatch.setattr(delivery, "post_image", lambda key, body: captured.append(body.decode()) or "accepted")
    ready = Barrier(2)

    def consume(_):
        ready.wait(timeout=10)
        delivery.tick(factory, NOW)

    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(consume, range(2)))
    delivery.tick(factory, NOW)
    assert captured == docs
    with factory() as session:
        rows = delivery.receipts(session, DAY, "test")
        assert [(r.revision, r.part, r.status, r.content_digest, r.attempts) for r in rows] == [
            (15, p, "accepted", digest, 1) for p in (1, 2)]
