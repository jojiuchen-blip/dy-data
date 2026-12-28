"""Frozen WeCom metrics. Only aggregate counts and organizational ranks leave the publisher."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from hashlib import sha256

from sqlalchemy import func, or_, select

from .clue_task_metrics_sources import load_effective_verifications, utc
from .models import (
    ClueDailyDelivery as Receipt, ClueDailyEdition as Edition, DimSkuProductRule as Rule,
    DimStorePoiMapping as Mapping, RawDouyinOrder as Order, RawDouyinOrderCoupon as Coupon,
    SettlementOrderDetail as Detail,
)

WINDOW = 30
DAY = timedelta(days=1)
LEVELS = ("centers", "districts")


def window_revision(generations):
    """All 29 adjacent pairs are required; changing any daily generation invalidates the pair of images."""
    if len(generations) != WINDOW - 1:
        return None
    return sha256("|".join(generations[day] for day in sorted(generations)).encode()).hexdigest()


def previous_revision(session, day):
    """Only a complete, accepted pair from yesterday's live group can be the baseline."""
    return session.scalar(select(Receipt.revision).where(
        Receipt.report_date == day - DAY, Receipt.target == "live",
        Receipt.status == "accepted", Receipt.part.in_((1, 2)),
    ).group_by(Receipt.revision, Receipt.content_digest, Receipt.key_digest)
        .having(func.count() == 2).order_by(Receipt.revision.desc()).limit(1))


def _previous(session, day):
    revision = previous_revision(session, day)
    if revision:
        prior = session.get(Edition, (day - DAY, revision))
        summary = prior and prior.content.get("wecom_v33")
        if summary and summary.get("window_end") == (day - 2 * DAY).isoformat():
            return summary["ranks"]
    return {level: {} for level in LEVELS}


def _lead_counts():
    return {"leads": 0, "followed": 0}


def _order_counts():
    return {"total": 0, "verified": 0, "open": 0, "refunded": 0}


def _paths(roster, store_id):
    path = roster.get(store_id, ("", ""))[1]
    return path.partition(" / ")[0], path.rpartition(" / ")[0]


def _ranks(paths, orders):
    def key(path):
        row = orders.get(path, _order_counts())
        total = row["total"]
        return (-Fraction(row["verified"], total) if total else 1, -total, path)

    return {name: i for i, name in enumerate(sorted(paths, key=key), 1)}


@dataclass(slots=True)
class _Lead:
    last: tuple[datetime, str, str]
    credited: tuple[datetime, str, str] | None = None
    followed: bool = False


class RollingReport:
    def __init__(self, end):
        self.end = end
        self.start = end - WINDOW * DAY
        self.leads: dict[str, _Lead] = {}

    def observe(self, fact):
        # Called with the dashboard's formal Jingcheng facts, in arbitrary partition order.
        if not self.start <= fact.assigned_at < self.end:
            return
        key = (fact.assigned_at, fact.assignment_round_id, fact.store_id)
        lead = self.leads.setdefault(fact.order_id, _Lead(key))
        lead.last = max(lead.last, key)
        if fact.verification_numerator and (not lead.credited or key < lead.credited):
            lead.credited = key
        lead.followed |= bool(fact.follow_any_numerator)

    def build(self, session, cutoff, roster, content, source):
        data = {
            "window_start": self.start.date().isoformat(), "window_end": (self.end - DAY).date().isoformat(),
            "source": source, "total": _lead_counts(), "unmapped_leads": 0,
            "orders_30d": _order_counts(), "orders_30d_unmapped": _order_counts(),
            "ranks": {}, "previous_ranks": _previous(session, self.end.date()),
        }
        for level in LEVELS:
            data[level] = defaultdict(_lead_counts)
            data["orders_30d_" + level] = defaultdict(_order_counts)
        for lead in self.leads.values():
            center, district = _paths(roster, (lead.credited or lead.last)[2])
            rows = [data["total"]]
            if center and district:
                rows.extend((data["centers"][center], data["districts"][district]))
            else:
                data["unmapped_leads"] += 1
            for row in rows:
                row["leads"] += 1
                row["followed"] += int(lead.followed)

        for store_id, status in self._orders(session, cutoff):
            center, district = _paths(roster, store_id)
            rows = [data["orders_30d"]]
            if center and district:
                rows.extend((data["orders_30d_centers"][center], data["orders_30d_districts"][district]))
            else:
                rows.append(data["orders_30d_unmapped"])
            for row in rows:
                row["total"] += 1
                row[status] += 1

        for level in LEVELS:
            orders = data["orders_30d_" + level]
            paths = {r["region"] for r in content[level] if r["region"]} | set(orders) | set(data[level])
            data["ranks"][level] = _ranks(paths, orders)
        return data

    def _orders(self, session, cutoff):
        # Raw orders have a unique order_id. Do not join on coupons or require a lead.
        # A SKU can have a display type different from its dashboard product scope.
        query = select(Order.order_id, Order.intention_poi_id).where(
            Order.sku_id.in_(select(Rule.sku_id).where(Rule.product_scope == "精诚养车")),
            Order.pay_time >= utc(self.start), Order.pay_time < utc(self.end), Order.order_status != "101",
            or_(Order.source_observed_at.is_(None), Order.source_observed_at <= cutoff),
        )
        for batch in session.execute(query.execution_options(yield_per=500)).partitions(500):
            ids = [r.order_id for r in batch]
            statuses = defaultdict(set)
            for oid, state in session.execute(select(Coupon.order_id, Coupon.coupon_status_normalized).where(
                Coupon.order_id.in_(ids), or_(Coupon.source_observed_at.is_(None), Coupon.source_observed_at <= cutoff),
            )):
                statuses[oid].add(state)
            events = load_effective_verifications(session, ids, observed_through=cutoff)
            verified, sales = {}, {}
            for row in session.execute(select(
                Detail.order_id, Detail.sale_store_id, Detail.verify_store_id, Detail.verify_time, Detail.is_verified,
            ).where(Detail.order_id.in_(ids), Detail.is_refund_excluded.is_not(True))
                    .order_by(Detail.order_id, Detail.verify_time, Detail.coupon_id)):
                if row.sale_store_id:
                    sales.setdefault(row.order_id, row.sale_store_id)
                if row.is_verified and row.verify_store_id and row.verify_time and utc(row.verify_time) <= cutoff:
                    verified.setdefault(row.order_id, row.verify_store_id)
            pois = {r.intention_poi_id for r in batch if r.intention_poi_id}
            intent = dict(session.execute(select(Mapping.poi_id, func.min(Mapping.store_id)).where(
                Mapping.poi_id.in_(pois)).group_by(Mapping.poi_id)
                .having(func.count(func.distinct(Mapping.store_id)) == 1)).all()) if pois else {}
            for oid, poi in batch:
                states = statuses[oid]
                if states & {"closed", "cancelled"} and not states & {"verified", "refunded", "available"}:
                    continue
                status = "verified" if "verified" in states else "refunded" if "refunded" in states else "open"
                store = None
                if status == "verified":
                    store = verified.get(oid) or next((v.store_id for v in events[oid] if v.store_id), None)
                last = self.leads[oid].last[2] if oid in self.leads else None
                yield store or last or sales.get(oid) or intent.get(poi), status
