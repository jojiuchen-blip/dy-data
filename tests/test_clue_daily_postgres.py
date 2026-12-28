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
