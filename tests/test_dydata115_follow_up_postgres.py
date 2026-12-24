"""Real PostgreSQL locks around rescheduling, due consumption and terminal facts."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dy_api.models import (
    Base, ClueAssignmentRound, ClueFollowUpRecord, ClueMasterLead,
    RawDouyinOrder, RawDouyinOrderCoupon,
)
from apps.worker import clue_allocation_engine, clue_follow_up_state
from test_clue_follow_up_postgres import _assert_waiting
from test_dydata115_follow_up import START, next_store, seed_product_task, submit
from test_product_routing_allocation import NOW
from test_product_routing_allocation_postgres import product_factory
from test_clue_allocation_engine import _add_sale_store


@pytest.fixture()
def product_postgres_engine():
    url = os.getenv("DYDATA_CLUE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("set DYDATA_CLUE_TEST_DATABASE_URL to an isolated local PostgreSQL test database")
    parsed = make_url(url)
    assert parsed.host in {"localhost", "127.0.0.1"} and parsed.database.endswith("_test")
    schema = "followup_115_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-c search_path={schema} -c lock_timeout=5000"})
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            seed_product_task(session)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_reschedule_holding_master_lock_prevents_stale_due_handoff(product_postgres_engine, monkeypatch):
    engine = product_postgres_engine
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(clue_allocation_engine, "continue_product_routing", next_store, raising=False)
    now = START + timedelta(days=2)
    with Session(engine) as rescheduler:
        row = rescheduler.get(ClueAssignmentRound, "round-one")
        result = submit(rescheduler, row, "appointment", appointment_at=START + timedelta(days=20), now=now)
        assert result.status == "ok"
        # A due consumer skips the uncommitted owner instead of acting on its
        # stale pre-reschedule deadline or blocking the entire batch.
        with ThreadPoolExecutor(max_workers=1) as executor:
            assert executor.submit(clue_follow_up_state.run_product_follow_up_batch, factory, now=now).result(timeout=5)["processed"] == 0
        rescheduler.commit()
    assert clue_follow_up_state.run_product_follow_up_batch(factory, now=now)["processed"] == 0
    with Session(engine) as check:
        assert check.scalar(select(func.count()).select_from(ClueAssignmentRound)) == 1
        assert check.get(ClueAssignmentRound, "round-one").round_status == "active_followed"


def pause_due(monkeypatch):
    locked, release = Event(), Event()
    original = clue_follow_up_state._process_product_due_round
    def paused(session, lead, row, now):
        locked.set()
        assert release.wait(5), "due transaction was not released"
        return original(session, lead, row, now)
    monkeypatch.setattr(clue_follow_up_state, "_process_product_due_round", paused)
    return locked, release


def test_due_winner_rejects_waiting_reschedule_and_only_one_consumer_allocates(product_postgres_engine, monkeypatch):
    engine = product_postgres_engine
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(clue_allocation_engine, "continue_product_routing", next_store, raising=False)
    locked, release = pause_due(monkeypatch)
    ready, pids = Event(), []
    now = START + timedelta(days=2)
    def reschedule():
        with Session(engine, autoflush=False) as session:
            row = session.get(ClueAssignmentRound, "round-one")
            session.get(ClueMasterLead, "lead-one")  # deliberately cache old ownership
            pids.append(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            ready.set()
            result = submit(session, row, "appointment", appointment_at=START + timedelta(days=20), now=now)
            session.commit()
            return result.status
    with ThreadPoolExecutor(max_workers=2) as executor:
        due = executor.submit(clue_follow_up_state.run_product_follow_up_batch, factory, now=now)
        assert locked.wait(5)
        waiting_submit = executor.submit(reschedule)
        assert ready.wait(5)
        _assert_waiting(engine, pids[0])
        assert clue_follow_up_state.run_product_follow_up_batch(factory, now=now)["processed"] == 0
        release.set()
        assert due.result(timeout=5)["assigned"] == 1
        assert waiting_submit.result(timeout=5) == "conflict"
    assert clue_follow_up_state.run_product_follow_up_batch(factory, now=now)["processed"] == 0
    with Session(engine) as check:
        rows = check.scalars(select(ClueAssignmentRound)).all()
        assert len(rows) == 2
        assert sum(row.round_status in {"active_unfollowed", "active_followed"} for row in rows) == 1
        assert check.scalar(select(func.count()).select_from(ClueFollowUpRecord)) == 0


def test_terminal_committed_after_due_selection_wins_before_continuation(product_postgres_engine, monkeypatch):
    engine = product_postgres_engine
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(clue_allocation_engine, "continue_product_routing", lambda *a, **k: pytest.fail("terminal order was reassigned"), raising=False)
    locked, release = pause_due(monkeypatch)
    now = START + timedelta(days=2)
    with ThreadPoolExecutor(max_workers=1) as executor:
        due = executor.submit(clue_follow_up_state.run_product_follow_up_batch, factory, now=now)
        assert locked.wait(5)
        # Source collection commits independently of master/task locks.
        with Session(engine) as source:
            source.add(RawDouyinOrder(order_id="order-one", order_status="201", updated_at=START))
            source.flush()
            source.add(RawDouyinOrderCoupon(order_id="order-one", coupon_id="full-refund",
                coupon_status="301", coupon_status_normalized="refunded",
                latest_refund_at=START + timedelta(hours=2), source_observed_at=START + timedelta(hours=3)))
            source.commit()
        release.set()
        assert due.result(timeout=5)["terminal_closed"] == 1
    with Session(engine) as check:
        assert check.get(ClueMasterLead, "lead-one").normalized_order_status == "refunded"
        row = check.get(ClueAssignmentRound, "round-one")
        assert row.round_status == "closed_order_refunded"
        assert row.closed_at == START + timedelta(hours=2)
        assert check.scalar(select(func.count()).select_from(ClueAssignmentRound)) == 1


def test_real_due_worker_runs_zero_one_two_then_closes_with_retries(product_factory):
    """Use the real allocation service and PostgreSQL transactions end to end."""

    factory, state = product_factory
    state["stores"] = {"sale", "near", "far"}
    with factory() as session:
        _add_sale_store(session, order_id="order-1", store_id="sale", coupon_id="sale-order")
        session.flush()
        first = clue_allocation_engine.allocate_lead(session, "lead-1", now=NOW)
        assert session.get(ClueAssignmentRound, first.assignment_round_id).round_no == 0
        session.commit()
    for day in (1, 2):
        due_at = NOW + timedelta(days=day)
        result = clue_follow_up_state.run_product_follow_up_batch(factory, now=due_at)
        assert result["assigned"] == result["sla_expired"] == 1
        assert clue_follow_up_state.run_product_follow_up_batch(factory, now=due_at)["processed"] == 0
    due_at = NOW + timedelta(days=3)
    assert clue_follow_up_state.run_product_follow_up_batch(factory, now=due_at)["closed"] == 1
    assert clue_follow_up_state.run_product_follow_up_batch(factory, now=due_at)["processed"] == 0
    with factory() as session:
        rows = session.scalars(select(ClueAssignmentRound).order_by(ClueAssignmentRound.round_no)).all()
        assert [row.round_no for row in rows] == [0, 1, 2]
        assert len({row.assigned_store_id for row in rows}) == 3
        assert [row.closed_at for row in rows] == [NOW + timedelta(days=day) for day in (1, 2, 3)]
        assert all(row.round_status not in {"active_unfollowed", "active_followed"} for row in rows)
        assert session.get(ClueMasterLead, "lead-1").allocation_state == "closed"


def test_scoring_does_not_block_unrelated_statement_counter(product_factory, monkeypatch):
    factory, _ = product_factory
    with factory() as session:
        clue_allocation_engine.allocate_lead(session, "lead-1", now=NOW)
        # Reproduce the publication trigger's shared row in this disposable schema.
        session.execute(text("CREATE TABLE change_probe (version bigint NOT NULL)"))
        session.execute(text("INSERT INTO change_probe VALUES (0)"))
        session.execute(text("""
            CREATE FUNCTION bump_probe() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                UPDATE change_probe SET version = version + 1;
                RETURN NULL;
            END;
            $$
        """))
        session.execute(text("""
            CREATE TRIGGER shared_counter AFTER UPDATE ON clue_assignment_rounds
            FOR EACH STATEMENT EXECUTE FUNCTION bump_probe()
        """))
        session.commit()

    original = clue_allocation_engine.load_product_store_scores
    observed = []
    def score(*args, **kwargs):
        with factory() as other:
            other.execute(text("SET LOCAL lock_timeout = '500ms'"))
            # A statement trigger fires even if no lead row is changed.
            other.execute(text("UPDATE clue_assignment_rounds SET round_no = round_no WHERE FALSE"))
            observed.append(other.scalar(text("SELECT version FROM change_probe")))
            other.commit()
        return original(*args, **kwargs)

    monkeypatch.setattr(clue_allocation_engine, "load_product_store_scores", score)
    stats = clue_follow_up_state.run_product_follow_up_batch(factory, now=NOW + timedelta(days=1))
    assert observed == [1]
    assert stats["assigned"] == 1 and stats["failed"] == 0
    with factory() as session:
        assert session.scalar(text("SELECT version FROM change_probe")) > 1


def test_competing_real_due_consumers_create_only_one_next_task(product_factory, monkeypatch):
    factory, _ = product_factory
    with factory() as session:
        first = clue_allocation_engine.allocate_lead(session, "lead-1", now=NOW)
        session.commit()
    locked, release = pause_due(monkeypatch)
    due_at = NOW + timedelta(days=1)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first_due = executor.submit(clue_follow_up_state.run_product_follow_up_batch, factory, now=due_at)
        assert locked.wait(5)
        try:
            assert clue_follow_up_state.run_product_follow_up_batch(factory, now=due_at)["processed"] == 0
        finally:
            release.set()
        assert first_due.result(timeout=5)["assigned"] == 1
    assert clue_follow_up_state.run_product_follow_up_batch(factory, now=due_at)["processed"] == 0
    with factory() as session:
        rows = session.scalars(select(ClueAssignmentRound)).all()
        assert len(rows) == 2
        assert sum(row.round_status in {"active_unfollowed", "active_followed"} for row in rows) == 1
        assert session.get(ClueAssignmentRound, first.assignment_round_id).closed_at == due_at


def test_terminal_discovered_by_real_continuation_is_committed_without_retry(product_factory, monkeypatch):
    factory, _ = product_factory
    with factory() as session:
        first = clue_allocation_engine.allocate_lead(session, "lead-1", now=NOW)
        session.commit()
    original = clue_allocation_engine.continue_product_routing
    def terminal_before_continuation(session, lead_key, **kwargs):
        with factory() as source:
            source.add(RawDouyinOrder(order_id="order-1", order_status="201", updated_at=NOW))
            source.flush()
            source.add(RawDouyinOrderCoupon(order_id="order-1", coupon_id="late-terminal",
                coupon_status="301", coupon_status_normalized="refunded",
                latest_refund_at=NOW + timedelta(hours=2), source_observed_at=NOW + timedelta(hours=3)))
            source.commit()
        return original(session, lead_key, **kwargs)
    monkeypatch.setattr(clue_allocation_engine, "continue_product_routing", terminal_before_continuation)
    result = clue_follow_up_state.run_product_follow_up_batch(factory, now=NOW + timedelta(days=1))
    assert result["terminal_closed"] == 1 and result["failed"] == result["assigned"] == 0
    with factory() as session:
        assert session.query(ClueAssignmentRound).count() == 1
        row = session.get(ClueAssignmentRound, first.assignment_round_id)
        assert row.round_status == "closed_order_refunded"
        assert row.closed_at == NOW + timedelta(hours=2)
        assert row.reassigned_at is None and row.reassign_reason is None
        assert session.get(ClueMasterLead, "lead-1").allocation_state == "closed"


@pytest.mark.parametrize("has_next", [True, False])
def test_live_expiry_observes_refund_newer_than_batch_cutoff(product_factory, monkeypatch, has_next):
    factory, state = product_factory
    with factory.begin() as session:
        first = clue_allocation_engine.allocate_lead(session, "lead-1", now=NOW)
    if not has_next:
        state["stores"] = {first.selected_store_id}
        policy = clue_follow_up_state._product_follow_up_policy
        monkeypatch.setattr(clue_follow_up_state, "_product_follow_up_policy",
                            lambda *args: {**policy(*args), "routing_profile": "relay"})
    batch = NOW + timedelta(days=1)
    clock = [batch]
    monkeypatch.setattr(clue_allocation_engine, "utcnow", lambda: clock[0])
    aware = clue_follow_up_state._aware
    monkeypatch.setattr(clue_follow_up_state, "_aware", lambda value: aware(value or clock[0]))
    prepare = clue_allocation_engine.prepare_continuation_scores

    def refund_while_scoring(*args, **kwargs):
        scores = prepare(*args, **kwargs)
        assert scores.no_remaining_store == (not has_next)
        clock[0] += timedelta(seconds=5)
        with factory.begin() as source:
            source.add(RawDouyinOrder(order_id="order-1", order_status="201", updated_at=NOW))
            source.flush()
            source.add(RawDouyinOrderCoupon(order_id="order-1", coupon_id="batch-refund",
                coupon_status="301", coupon_status_normalized="refunded",
                latest_refund_at=clock[0], source_observed_at=clock[0]))
        return scores

    monkeypatch.setattr(clue_allocation_engine, "prepare_continuation_scores", refund_while_scoring)
    result = clue_follow_up_state.run_product_follow_up_batch(factory)
    assert result["terminal_closed"] == 1 and result["failed"] == result["assigned"] == 0
    with factory() as session:
        assert session.query(ClueAssignmentRound).one().assignment_round_id == first.assignment_round_id
        assert session.get(ClueMasterLead, "lead-1").normalized_order_status == "refunded"
