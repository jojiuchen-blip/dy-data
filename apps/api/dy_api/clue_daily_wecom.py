"""Frozen WeCom metrics. Only aggregate counts and organizational ranks leave the publisher."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from fractions import Fraction
from hashlib import sha256

from sqlalchemy import func, or_, select

from .clue_task_metrics_sources import batches, load_effective_verifications, utc
from .models import (
    ClueDailyDelivery as Receipt, ClueDailyEdition as Edition, DimSkuProductRule as Rule,
    RawDouyinOrder as Order, RawDouyinOrderCoupon as Coupon,
)

WINDOW = 30
DAY = timedelta(days=1)
LEVELS = ("centers", "districts")


def window_revision(generations):
    """All 29 adjacent pairs are required; changing any daily generation invalidates the pair of images."""
    if len(generations) != WINDOW - 1:
        return None
    revision = "|".join(generations[day] for day in sorted(generations))
    return sha256(("lead-distribution-v3|" + revision).encode()).hexdigest()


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
        if summary and summary.get("metric_scope") == 3 and summary.get("window_end") == (day - 2 * DAY).isoformat():
            return summary["ranks"]
    return {level: {} for level in LEVELS}


def _lead_counts():
    return {"leads": 0, "followed": 0}


def _order_counts():
    return {"total": 0, "verified": 0, "open": 0, "refunded": 0}


def _paths(roster, store_id):
    path = roster.get(store_id, ("", ""))[1]
    return path.partition(" / ")[0], path.rpartition(" / ")[0]


def _sales_paths(session, start, roster):
    """Use the ranking board's period-start sales roster, independently of current lead ownership."""
    from .dashboard_publications.sources import effective_organization_version
    from .ranking_schema_v1 import org_history

    mode, version = effective_organization_version(session, start)
    if mode == "legacy":
        return {sid: _paths(roster, sid) for sid in roster if all(_paths(roster, sid))}
    if version is None:
        return {}
    # Area corrections never modify the two parent names used in the poster.
    org = org_history.c
    paths = {}
    for sid, center, district in session.execute(
        select(org.store_id, org.service_center_name, org.district_name).where(org.mapping_version == version)
    ):
        parts = [(value or "").strip() for value in (center, district)]
        valid = all(p and p != "待补充归属" and len(p) <= 100
                    and not any(c in p for c in ("@", "＠", "\r", "\n", "://", " / ")) for p in parts)
        paths[sid] = (parts[0], " / ".join(parts)) if valid else ("", "")
    return paths


def _ranks(paths, orders):
    def key(path):
        row = orders.get(path, _order_counts())
        total = row["total"]
        return (-Fraction(row["verified"], total) if total else 1, -total, path)

    return {name: i for i, name in enumerate(sorted(paths, key=key), 1)}


class RollingReport:
    def __init__(self, end):
        self.end = end
        self.start = end - WINDOW * DAY
        self.assigned: dict[str, set[str]] = defaultdict(set)
        self.leads: dict[str, dict[str, bool]] = defaultdict(dict)

    def observe(self, fact):
        # Called with the dashboard's formal Jingcheng facts, in arbitrary partition order.
        if not self.start <= fact.assigned_at < self.end:
            return
        # Even a formal assignment excluded from follow-up assessment has an outcome.
        self.assigned[fact.order_id].add(fact.store_id)
        if fact.follow_denominator:
            stores = self.leads[fact.order_id]
            stores[fact.store_id] = stores.get(fact.store_id, False) or bool(fact.follow_any_numerator)

    def build(self, session, cutoff, roster, content, source):
        data = {
            "metric_scope": 3, "window_start": self.start.date().isoformat(), "window_end": (self.end - DAY).date().isoformat(),
            "source": source, "total": _lead_counts(), "unmapped_leads": 0,
            "orders_30d": _order_counts(), "orders_30d_unmapped": _order_counts(),
            "ranks": {}, "previous_ranks": _previous(session, self.end.date()),
        }
        for level in LEVELS:
            data[level] = defaultdict(_lead_counts)
            data["orders_30d_" + level] = defaultdict(_order_counts)
        for stores in self.leads.values():
            data["total"]["leads"] += 1
            data["total"]["followed"] += int(any(stores.values()))
            coverage = defaultdict(bool)
            for store_id, followed in stores.items():
                paths = _paths(roster, store_id)
                if not all(paths):
                    continue
                for level, path in zip(LEVELS, paths):
                    coverage[level, path] |= followed
            for (level, path), followed in coverage.items():
                row = data[level][path]
                row["leads"] += 1
                row["followed"] += int(followed)

        # A reassignment contributes once per receiving jurisdiction, once nationwide.
        linked = {"total": _order_counts(), **{level: defaultdict(_order_counts) for level in LEVELS}}
        data["linked_orders_30d"] = linked
        for ids in batches(self.assigned):
            for oid, status in _outcomes(session, ids, cutoff).items():
                recipients = set()
                missing = False
                for sid in self.assigned[oid]:
                    parts = _paths(roster, sid)
                    if all(parts):
                        recipients.update(zip(LEVELS, parts))
                    else:
                        missing = True
                data["unmapped_leads"] += int(missing)
                _count(linked["total"], status)
                for level, path in recipients:
                    _count(linked[level][path], status)

        sales_paths = _sales_paths(session, self.start, roster)
        for store_id, status in self._orders(session, cutoff):
            center, district = sales_paths.get(store_id, ("", ""))
            # National outcomes partition all paid orders. Attribution only selects child rows.
            rows = [data["orders_30d"]]
            if center and district:
                rows.extend((data["orders_30d_centers"][center], data["orders_30d_districts"][district]))
            else:
                rows.append(data["orders_30d_unmapped"])
            for row in rows:
                _count(row, status)

        for level in LEVELS:
            orders = linked[level]
            paths = {r["region"] for r in content[level] if r["region"]} | set(orders) | set(data[level])
            data["ranks"][level] = _ranks(paths, orders)
        return data

    def _orders(self, session, cutoff):
        from .dashboard_publications.ranking_build import sales_index, sales_owner, sold_orders

        index, aliases, _ = sales_index(session, cutoff)
        at = func.coalesce(Order.sale_time, Order.pay_time)
        query = sold_orders(cutoff).where(
            Order.sku_id.in_(select(Rule.sku_id).where(Rule.product_scope == "精诚养车")),
            at >= utc(self.start), at < utc(self.end),
        )
        for batch in session.scalars(query.execution_options(yield_per=500)).partitions(500):
            ids = [r.order_id for r in batch]
            outcomes = _outcomes(session, ids, cutoff)
            for order in batch:
                yield sales_owner(order, index, aliases).store_id, outcomes[order.order_id]


def _count(row, status):
    row["total"] += 1
    row[status] += 1


def _outcomes(session, ids, cutoff):
    """Apply the same as-of status rules to independently selected order cohorts."""
    refunded = set(session.scalars(select(Coupon.order_id).where(
        Coupon.order_id.in_(ids), Coupon.coupon_status_normalized == "refunded",
        or_(Coupon.source_observed_at.is_(None), Coupon.source_observed_at <= cutoff),
    )))
    events = load_effective_verifications(session, ids, observed_through=cutoff)
    return {oid: "verified" if events.get(oid) else "refunded" if oid in refunded else "open" for oid in ids}
