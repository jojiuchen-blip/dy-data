"""One-off preview and guarded re-entry of untouched product leads. No scheduler."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from time import sleep
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from apps.api.dy_api.models import (
    ClueAllocationAuditLog, ClueAllocationRuleVersion, ClueAssignmentRound, ClueCenterOrder,
    ClueFollowUpRecord, ClueLeadRuleVersionBinding, ClueMasterLead, ClueProductRoutingConfig,
    RawDouyinClue, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinRefundRecord,
    RawDouyinVerifyRecord,
)
from apps.worker.clue_allocation import (
    _coupon_statuses_by_order, _resolve_status, _verified_at_by_order, load_terminal_evidence,
)
from apps.worker.clue_allocation_engine import _allocate_product_routing_locked
from apps.worker.clue_follow_up_state import _close_for_reassignment
from apps.worker.clue_rule_versions import rule_version_snapshot
from apps.worker.order_status import ACTIVE_COUPON_STATUSES

SINCE = datetime(2026, 12, 16, tzinfo=ZoneInfo("Asia/Shanghai"))
BATCH = "follow-priority-20261216"
REOPENABLE = {"first_sla_expired", "product_routing_no_candidate"}


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _stamp(data):
    return sha256(json.dumps(data, default=str, sort_keys=True).encode()).hexdigest()


def _limit(session):
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        session.execute(text("SET LOCAL statement_timeout = '10s'"))


def _selection(session, products, until):
    return select(ClueMasterLead.lead_key).join(
        RawDouyinClue, RawDouyinClue.clue_row_key == ClueMasterLead.source_clue_row_key,
    ).where(
        RawDouyinClue.create_time_detail >= SINCE.astimezone(timezone.utc),
        RawDouyinClue.create_time_detail < until,
        ClueMasterLead.routing_product_id.in_(products),
    ).order_by(ClueMasterLead.lead_key)


def _load_evidence(session, leads, now):
    """Use bounded sets for previews; apply repeats all checks under the master lock."""
    orders = {lead.order_id for lead in leads if lead.order_id}
    keys = [lead.lead_key for lead in leads]
    source_keys = [lead.source_clue_row_key for lead in leads]
    products = {lead.routing_product_id for lead in leads}

    def index(model, key, values):
        return {getattr(obj, key.key): obj for obj in session.scalars(select(model).where(key.in_(values)))}

    configs = index(ClueProductRoutingConfig, ClueProductRoutingConfig.product_id, products)
    versions = index(ClueAllocationRuleVersion, ClueAllocationRuleVersion.rule_version_id,
                     {config.rule_version_id for config in configs.values() if config.rule_version_id})
    rounds = defaultdict(list)
    for row in session.scalars(select(ClueAssignmentRound).where(
            ClueAssignmentRound.order_id.in_(orders), ClueAssignmentRound.execution_mode.in_(("formal", "legacy")),
    ).order_by(ClueAssignmentRound.round_no)):
        rounds[row.order_id].append(row)
    coupons = defaultdict(list)
    for row in session.scalars(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.order_id.in_(orders))):
        coupons[row.order_id].append(row)
    verified = set(session.scalars(select(RawDouyinOrderCoupon.order_id).join(
        RawDouyinVerifyRecord, RawDouyinVerifyRecord.coupon_id == RawDouyinOrderCoupon.coupon_id,
    ).where(RawDouyinOrderCoupon.order_id.in_(orders), RawDouyinVerifyRecord.cancel_time.is_(None),
            RawDouyinVerifyRecord.verify_time.is_not(None))))
    return {
        "raw": index(RawDouyinClue, RawDouyinClue.clue_row_key, source_keys),
        "lead_counts": Counter(session.scalars(select(ClueMasterLead.order_id).where(
            ClueMasterLead.order_id.in_(orders)))),
        "bindings": index(ClueLeadRuleVersionBinding, ClueLeadRuleVersionBinding.lead_key, keys),
        "configs": configs, "versions": versions, "rounds": rounds, "coupons": coupons,
        "followed": set(session.scalars(select(ClueFollowUpRecord.order_id).where(
            ClueFollowUpRecord.order_id.in_(orders)))),
        "centers": index(ClueCenterOrder, ClueCenterOrder.order_id, orders),
        "orders": index(RawDouyinOrder, RawDouyinOrder.order_id, orders),
        "after_sale": set(session.scalars(select(RawDouyinRefundRecord.order_id).where(
            RawDouyinRefundRecord.order_id.in_(orders)))),
        "verified": verified, "verified_at": _verified_at_by_order(session, orders, now=now),
        "states": _coupon_statuses_by_order(session, orders),
        "terminal": load_terminal_evidence(session, orders, observed_through=now),
    }


def _eligible(lead, products, until, now, facts):
    if not lead or lead.routing_product_id not in products or not lead.order_id or lead.master_kind != 1:
        return None, "outside_scope"
    oid = lead.order_id
    raw = facts["raw"].get(lead.source_clue_row_key)
    if (not raw or raw.order_id != oid or raw.product_id != lead.routing_product_id
            or not raw.create_time_detail or not SINCE <= _utc(raw.create_time_detail) < until):
        return None, "source_changed"
    if lead.routing_mode != "flow" or lead.normalized_order_status != "active":
        return None, "not_active_product"
    if lead.lifecycle_status != "active" and lead.closed_reason not in REOPENABLE:
        return None, "terminal_or_manual_stop"
    if facts["lead_counts"][oid] != 1:
        return None, "ambiguous_order"
    binding = facts["bindings"].get(lead.lead_key)
    config = facts["configs"].get(lead.routing_product_id)
    if not binding or not config or not config.routing_enabled or not config.active_list_version_id:
        return None, "missing_binding_or_list"
    current = binding.rule_version_snapshot or {}
    if current.get("routing_profile") in ("single", "relay") or current.get("reentry_batch"):
        return None, "already_new"
    version = facts["versions"].get(config.rule_version_id)
    if (not version or version.status != "published" or (version.snapshot or {}).get("routing_profile")
            != products[lead.routing_product_id] or not version.snapshot.get("score_run_id")
            or version.first_follow_up_sla_hours != 48 or version.snapshot.get("product_scope") != "jingcheng"):
        return None, "new_profile_not_ready"
    # Any historic submission, even a subsequently withdrawn one, blocks automatic re-contact.
    if oid in facts["followed"]:
        return None, "ever_followed"
    rows = facts["rounds"][oid]
    if any(r.is_followed or r.followed_at or r.appointment_at or r.follow_result not in (None, "pending")
           or r.verified_at or r.terminal_reason in ("request_store_change", "follow_lost") for r in rows):
        return None, "prior_contact_or_terminal"
    if any(r.lead_key != lead.lead_key or r.round_no not in (0, 1, 2) for r in rows):
        return None, "ambiguous_rounds"
    active = [r.assignment_round_id for r in rows if not r.closed_at]
    if active != ([lead.current_assignment_round_id] if lead.current_assignment_round_id else []):
        return None, "state_conflict"
    center = facts["centers"].get(oid)
    if center and (center.is_followed or center.verified_at or
                   center.follow_result not in (None, "pending")):
        return None, "center_contact_or_terminal"
    order = facts["orders"].get(oid)
    if not order or not order.pay_time or _utc(order.pay_time) > now:
        return None, "payment_unconfirmed"
    if oid in facts["after_sale"]:
        return None, "after_sale"
    coupons = facts["coupons"][oid]
    if not coupons or any(c.coupon_refunded_cent or c.coupon_refunded_amount_cent or c.coupon_refund_time
                          or c.latest_refund_at for c in coupons):
        return None, "missing_coupon_or_refund"
    if oid in facts["verified"]:
        return None, "verified"
    verified = facts["verified_at"].get(oid)
    states = facts["states"].get(oid, [])
    if not states or not set(states).issubset(ACTIVE_COUPON_STATUSES):
        return None, "coupon_not_available"
    resolution = _resolve_status(raw, order, verified, now, states)
    terminal = facts["terminal"].get(oid)
    if resolution.normalized_status != "active" or (terminal and terminal.is_terminal):
        return None, "order_not_active"
    stamp = _stamp([lead.lead_key, oid, raw.create_time_detail, binding.rule_version_id,
                    config.rule_version_id, config.active_list_version_id, lead.current_assignment_round_id,
                    [(r.assignment_round_id, r.round_status, r.assigned_store_id) for r in rows]])
    return {"key": lead.lead_key, "stamp": stamp}, "eligible"


def preview(factory, products, until):
    counts = Counter()
    items = []
    last = None
    while True:
        with factory() as session:
            _limit(session)
            stmt = _selection(session, products, until)
            if last is not None:
                stmt = stmt.where(ClueMasterLead.lead_key > last)
            keys = list(session.scalars(stmt.limit(50)))
            if not keys:
                break
            now = datetime.now(timezone.utc)
            leads = list(session.scalars(select(ClueMasterLead).where(ClueMasterLead.lead_key.in_(keys))
                                         .order_by(ClueMasterLead.lead_key)))
            facts = _load_evidence(session, leads, now)
            for lead in leads:
                item, reason = _eligible(lead, products, until, now, facts)
                counts[reason] += 1
                if item:
                    items.append(item)
            last = keys[-1]
        sleep(0.2)
    return {"batch": BATCH, "products": products, "until": until.isoformat(),
            "counts": dict(counts), "items": items}

class NoReplacement(Exception):
    """Roll back old ownership if the new selection cannot be completed."""


def apply_one(factory, plan, candidate, actor, backup_reference):
    until = datetime.fromisoformat(plan["until"])
    if (plan["batch"] != BATCH or not actor.strip() or not backup_reference.strip()
            or until.tzinfo is None or until > datetime.now(timezone.utc)):
        raise ValueError("invalid guarded re-entry request")
    try:
        with factory.begin() as session:
            _limit(session)
            lead = session.scalar(select(ClueMasterLead).where(
                ClueMasterLead.lead_key == candidate["key"]).with_for_update(skip_locked=True))
            if not lead:
                return "missing_or_busy"
            now = datetime.now(timezone.utc)
            config = session.get(ClueProductRoutingConfig, lead.routing_product_id, with_for_update={"read": True})
            item, reason = _eligible(lead, plan["products"], until, now, _load_evidence(session, [lead], now))
            if not item:
                return reason
            if item != candidate:
                return "changed_since_preview"
            binding = session.get(ClueLeadRuleVersionBinding, lead.lead_key, with_for_update=True)
            version = session.get(ClueAllocationRuleVersion, config.rule_version_id)
            previous_id = lead.current_assignment_round_id
            before = {"version": binding.rule_version_id, "bound_at": binding.bound_at.isoformat(),
                      "round": previous_id, "lifecycle": lead.lifecycle_status,
                      "close_reason": lead.closed_reason, "preview": item["stamp"]}
            if previous_id:
                row = session.get(ClueAssignmentRound, previous_id, with_for_update=True)
                if row.round_status != "active_unfollowed" or row.is_followed or row.followed_at:
                    return "changed_since_preview"
                _close_for_reassignment(lead, row, "product_reentry", now, session)
            binding.rule_version_id = config.rule_version_id
            binding.rule_version_snapshot = {
                **rule_version_snapshot(session, version), "product_id": lead.routing_product_id,
                "product_scope": "jingcheng", "reentry_batch": BATCH,
            }
            binding.scope_resolution_snapshot = {
                **binding.scope_resolution_snapshot, "pre_reentry": before,
                "rule_id": version.rule_id, "rule_version_id": config.rule_version_id,
            }
            binding.bound_at = now
            lead.lifecycle_status, lead.allocation_state, lead.pool_location = "active", "pending", None
            lead.ended_without_assignment = False
            lead.closed_at = lead.closed_reason = None
            session.flush()
            result = _allocate_product_routing_locked(
                session, lead, now=now, actor=actor, transition_key=BATCH, allow_headquarters=True,
            )
            if result.status != "assigned" or not result.assignment_round_id:
                raise NoReplacement()
            session.add(ClueAllocationAuditLog(
                audit_log_id="reentry-" + _stamp([BATCH, lead.lead_key]), actor=actor,
                event_type="product_reentry", request_id=BATCH, reason_code="untouched_only",
                before_snapshot=before, after_snapshot={"round": result.assignment_round_id,
                "version": config.rule_version_id, "backup": backup_reference}, created_at=now,
            ))
            return "assigned"
    except NoReplacement:
        return "not_replaced"


def main(argv=None):
    from apps.api.dy_api.db import get_session_factory

    parser = argparse.ArgumentParser()
    parser.add_argument("--products", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    parser.add_argument("--actor")
    parser.add_argument("--backup-reference")
    parser.add_argument("--digest")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=20, choices=range(1, 51))
    args = parser.parse_args(argv)
    products = json.loads(args.products.read_text("utf-8-sig"))
    if (not isinstance(products, dict) or Counter(products.values()) != {"single": 2, "relay": 7}
            or not all(key.isdecimal() for key in products)):
        parser.error("require the approved nine-product scope")
    factory = get_session_factory()
    if not factory:
        parser.error("missing database configuration")
    if args.preview:
        result = preview(factory, products, datetime.now(timezone.utc))
        with args.preview.open("x", encoding="utf8") as handle:
            json.dump(result, handle)
        print(json.dumps({"counts": result["counts"], "digest": _stamp(result)}))
        return
    plan = json.loads(args.apply.read_text("utf8"))
    if (not args.actor or not args.backup_reference or args.offset < 0 or _stamp(plan) != args.digest
            or products != plan["products"] or plan["counts"].get("new_profile_not_ready")):
        parser.error("check preview, versions, actor, digest and backup")
    counts = Counter()
    for item in plan["items"][args.offset:args.offset + args.limit]:
        counts[apply_one(factory, plan, item, args.actor, args.backup_reference)] += 1
        sleep(0.25)
    print(json.dumps({"counts": counts, "next_offset": args.offset + sum(counts.values())}))


if __name__ == "__main__":
    main()
