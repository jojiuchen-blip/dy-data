"""Publisher-only data for the current report. Historical jobs never read today's pool."""
from __future__ import annotations

from datetime import timedelta
from itertools import batched

from sqlalchemy import and_, select

from .clue_task_metrics import load_clue_task_facts
from .clue_task_metrics_sources import utc
from .dashboard_publications.clues import VISIBLE_START
from .models import ClueAssignmentRound as Round, ClueMasterLead as Lead, DimStore, User, UserStoreScope


def initialized_store_ids(session, store_ids):
    """Same store-level definition for account administration and daily editions."""
    filters = (User.role == "store", User.is_initialized.is_(True))
    scoped = select(UserStoreScope.store_id).join(User, User.user_id == UserStoreScope.user_id).where(
        *filters, UserStoreScope.store_id.in_(store_ids))
    direct = select(User.external_account_id).where(*filters, User.external_account_id.in_(store_ids))
    return set(session.scalars(scoped.union(direct)))


def activation_roster(session):
    stores = dict(session.execute(select(DimStore.store_id, DimStore.store_name)
                                  .where(DimStore.is_active.is_(True))).all())
    return stores, initialized_store_ids(session, tuple(stores)) if stores else set()


def current_pool(session, cutoff):
    # The operational owner is the master lead, even when the order projection is stale.
    query = select(
        Round.assignment_round_id, Round.order_id, Round.assigned_at, Round.assigned_store_name,
        Round.is_followed, Round.follow_result, Round.first_sla_expires_at, Round.expires_at,
        Round.protection_expires_at, Round.auto_expiry_enabled, Lead.routing_mode,
    ).join_from(Round, Lead, and_(
        Lead.lead_key == Round.lead_key, Lead.current_assignment_round_id == Round.assignment_round_id,
    )).where(
        Round.execution_mode == "formal", Round.round_status.in_(("active_followed", "active_unfollowed")),
        Round.assigned_at <= cutoff, Round.assigned_store_id != "",
        Lead.lifecycle_status == "active", Lead.normalized_order_status == "active",
        Lead.pool_location == "store_follow_up_pool",
    )
    return {row.assignment_round_id: row for row in session.execute(query)}


def older_pool_facts(session, pool, cutoff):
    # The overview only scans assignments since September. A protected task may predate it.
    older = [rid for rid, item in pool.items() if utc(item.assigned_at) < VISIBLE_START]
    for batch in batched(older, 500):
        facts = load_clue_task_facts(session, {pool[rid].order_id for rid in batch}, observed_through=cutoff)
        for rid in batch:
            if rid in facts and facts[rid].is_jingcheng:
                yield facts[rid], pool[rid].assigned_store_name


def _in_round(event, fact, cutoff, first_follow, limits):
    if (event.effective_assignment_round_id != fact.assignment_round_id or event.is_back_credit
            or not event.counts_for_store_verification_rate
            or not fact.assigned_at <= event.verified_at <= cutoff):
        return False
    if not limits or not limits[2]:
        return True
    # A verification can arrive after an SLA expired but before the worker closed the round.
    # Never extend that SLA using a late follow or a follow recorded after the verification.
    first_due, protected_until, _ = limits
    protected = (first_follow is not None and first_follow < event.verified_at
                 and (not first_due or first_follow < first_due))
    end = protected_until if protected else first_due
    return end is None or event.verified_at < end


def add_snapshot(row, fact, current, cutoff, midnight, month_start, *, first_follow=None, limits=None):
    assigned = fact.assigned_at
    if assigned >= VISIBLE_START:
        row["received"] += fact.verification_denominator
        row["verified"] += int(any(
            _in_round(event, fact, cutoff, first_follow, limits) for event in fact.verification_facts
        ))
        if month_start <= assigned < midnight - timedelta(days=1):
            row["month_numerator"] += fact.follow_24h_numerator
            row["month_cumulative"] += fact.follow_any_numerator
            row["month_denominator"] += fact.follow_denominator
        if midnight - timedelta(days=2) <= assigned < midnight - timedelta(days=1):
            row["cumulative"] += fact.follow_any_numerator

    closed = fact.closed_at is not None and fact.closed_at <= cutoff
    unknown = fact.reason_code == "terminal_time_unknown"
    deadline = None
    if current and current.auto_expiry_enabled and current.routing_mode in (None, "flow"):
        deadline = utc(current.protection_expires_at if current.is_followed else
                       current.first_sla_expires_at or current.expires_at)
    expired = deadline is not None and deadline <= cutoff
    active = current is not None and not (unknown or closed or expired)
    if midnight - timedelta(days=1) <= assigned < midnight:
        if fact.follow_any_numerator:
            row["asof_followed"] += 1
        elif closed or expired:
            row["asof_ended"] += 1
        elif active and not current.is_followed:
            row["asof_pending"] += 1
        else:
            # Neither a closed round nor an actionable assignment is evidenced.
            row["asof_unresolved"] += 1

    if not active:
        return
    if not current.is_followed:
        bucket = "waiting_first"
    elif current.follow_result == "appointment":
        row["open_appointments"] += 1
        return
    elif current.follow_result == "unreachable":
        bucket = "waiting_contact"
    elif current.follow_result in ("further_follow_up", "continue_following"):
        bucket = "waiting_more"
    else:
        return
    row[bucket] += 1
    row["todo"] += 1
    if deadline and deadline <= cutoff + timedelta(days=1):
        row["due_soon"] += 1
