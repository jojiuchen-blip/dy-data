"""Shared scoped reporting facts. Assignment/scoring keep the original task facts."""
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import case, func

from ..clue_task_metrics import ClueTaskMetric


SCOPE_DEFINITIONS = {
    "follow_24h_rate": "门店从本轮分配、管理层从首次正式分配起计24小时，转派不重置管理层时钟。管理层按辖区内订单去重，门店按轮次。24小时内全额退款或失效且无有效跟进的任务排除。核销本身不算跟进。",
    "follow_any_rate": "有效跟进的样本数÷跟进分母，含超过24小时的有效提交。管理层在辖区内按订单去重，门店按轮次。",
    "verification_rate": "门店按实际接收轮次，管理层按辖区内去重线索。仅计轮次内自店核销，整条线索关单后可补计原承接店，一单最多计一次。",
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


def aggregate_tasks(columns, *, store: bool, ranking: bool = False):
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
        "verification_numerator": count(columns[prefix + "verification_numerator"]),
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

    def include(self, task: ClueTaskMetric, flags: ReportFlags):
        order = task.order_id
        if task.verification_denominator:
            self.received.add(order)
        if flags.verification_numerator:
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
                    verification_numerator=len(self.verified), verification_denominator=len(self.received))
