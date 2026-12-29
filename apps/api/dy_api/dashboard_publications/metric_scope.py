"""Shared scoped reporting facts. Assignment/scoring keep the original task facts."""
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import case, func

from ..clue_task_metrics import ClueTaskMetric


SCOPE_DEFINITIONS = {
    "follow_24h_rate": "门店从本轮分配、管理层从首次正式分配起计24小时，转派不重置管理层时钟。管理层按辖区内订单去重，门店按轮次。24小时内全额退款或失效且无有效跟进的任务排除。核销本身不算跟进。",
    "follow_any_rate": "有效跟进的样本数÷跟进分母，含超过24小时的有效提交。管理层在辖区内按订单去重，门店按轮次。",
    "verification_rate": "门店按承接轮次和自店有效核销考核，保留原店回补。管理层按本辖区正式接收订单去重，接收后在辖区任一门店有效核销即计一次。核销后退款仍计，撤核记录不计。",
    "linked_verification_rate": "按接收线索看关联订单的最终有效核销状态，不限核销门店或辖区。与线索自店核销率共用分母，仅供参考。",
    "order_verification_rate": "按下单日和销售归属统计。售出且有效核销的订单数÷售出订单数，含未入池订单，允许跨店、跨期核销，观察截至数据更新时间。",
}


class ReportFlags(NamedTuple):
    management_follow_24h: int
    verification_numerator: int


def verification_winners(facts: Mapping[str, ClueTaskMetric]) -> dict[str, tuple[datetime, str, str]]:
    """Pick a unique reporting event without altering operational task credit."""
    credit: dict[str, tuple[datetime, str, str]] = {}
    for task_id, task in facts.items():
        key = task.order_id
        # More than one coupon can be verified for a single order. Pick only
        # the first eligible credit globally, not one winner per visible store.
        for event in task.verification_facts:
            if not event.counts_for_store_verification_rate:
                continue
            # A slow expiry worker cannot extend an automatic assignment.
            # Explicit post-closure credit is independent of this deadline.
            first = task.first_valid_follow_at
            due = task.reporting_due
            if first and first < event.verified_at and (not due or first < due):
                due = task.reporting_protection
            if event.is_back_credit or due is None or event.verified_at < due:
                candidate = (event.verified_at, event.verify_id, task_id)
                credit[key] = min(credit.get(key, candidate), candidate)

    return credit


def report_flags(facts: Mapping[str, ClueTaskMetric]) -> dict[str, ReportFlags]:
    """Input must contain full formal history for the batch, before scope/date filters."""
    credit = verification_winners(facts)
    first: dict[str, datetime] = {}
    for task in facts.values():
        key = task.order_id
        first[key] = min(first.get(key, task.assigned_at), task.assigned_at)
    result = {}
    for task_id, task in facts.items():
        at = task.first_valid_follow_at
        start = first[task.order_id]
        winner = credit.get(task.order_id)
        result[task_id] = ReportFlags(
            int(bool(task.follow_denominator and task.follow_any_numerator and at is not None
                     and start <= at <= start + timedelta(hours=24))),
            int(winner is not None and winner[2] == task_id),
        )
    return result


def verified_stores(task):
    """A receipt can count even when a different shop handles a later round."""
    return {v.verified_store_id for v in task.verification_facts
            if v.verified_store_id and v.verified_at >= task.assigned_at}


def aggregate_tasks(columns, *, store: bool, ranking: bool = False, verified_in_scope=None):
    """SQL measures on the already authorized cohort. Totals always use store=False."""
    def count(flag):
        if store:
            return func.coalesce(func.sum(flag), 0)
        return func.count(func.distinct(case((flag == 1, columns.order_id))))

    prefix = "task_" if ranking else ""
    timely = columns[prefix + "follow_24h_numerator"] if store else columns.management_follow_24h
    return {
        "follow_24h_numerator": count(timely),
        "follow_any_numerator": count(columns[prefix + "follow_any_numerator"]),
        "follow_denominator": count(columns.follow_denominator),
        "verification_numerator": (
            count(columns[prefix + "verification_numerator"]) if store or verified_in_scope is None
            else func.count(func.distinct(case(((columns.verification_denominator == 1) & verified_in_scope,
                                                columns.order_id))))
        ),
        "linked_verification_numerator": count(columns.linked_verification_numerator),
        "verification_denominator": count(columns.verification_denominator),
    }

class Coverage:
    """Independent per-order counts for in-memory report and export consumers."""

    def __init__(self):
        self.received = set()
        self.eligible = set()
        self.timely = set()
        self.followed = set()
        self.verified = set()
        self.linked = set()

    def include(self, task: ClueTaskMetric, flags: ReportFlags, *, in_scope):
        order = task.order_id
        if task.verification_denominator:
            self.received.add(order)
            if task.linked_verification_numerator:
                self.linked.add(order)
        if task.verification_denominator and any(in_scope(sid) for sid in verified_stores(task)):
            self.verified.add(order)
        if task.follow_denominator:
            self.eligible.add(order)
            if flags.management_follow_24h:
                self.timely.add(order)
            if task.follow_any_numerator:
                self.followed.add(order)

    def counts(self):
        return dict(follow_numerator=len(self.timely), follow_denominator=len(self.eligible),
                    follow_any_numerator=len(self.followed), follow_any_denominator=len(self.eligible),
                    linked_verification_numerator=len(self.linked),
                    verification_numerator=len(self.verified), verification_denominator=len(self.received))
