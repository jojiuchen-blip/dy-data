"""Build intersections for any visible set of stores, without saving customer/order IDs."""
from collections import Counter, defaultdict
from datetime import timedelta

DAY = timedelta(days=1)
MEASURES = ("numerator", "denominator", "cumulative", "month_numerator", "month_denominator",
            "month_cumulative", "received", "verified")


class DailyCoverage:
    def __init__(self):
        self._orders = defaultdict(lambda: defaultdict(set))

    def observe(self, fact, flags, *, end, month_start, snapshot):
        at = fact.assigned_at
        if at >= end:
            return

        def add(metric, included):
            if included:
                self._orders[fact.order_id][metric].add(fact.store_id)

        if snapshot and end - 30 * DAY <= at:
            add("received", fact.verification_denominator)
            add("verified", flags.verification_numerator)
        if at >= end - DAY or not fact.follow_denominator:
            return
        if end - 2 * DAY <= at:
            add("denominator", True)
            add("numerator", flags.management_follow_24h)
            add("cumulative", snapshot and fact.follow_any_numerator)
        if snapshot and month_start <= at:
            add("month_denominator", True)
            add("month_numerator", flags.management_follow_24h)
            add("month_cumulative", fact.follow_any_numerator)

    def buckets(self):
        counts = defaultdict(Counter)
        for measures in self._orders.values():
            for key, stores in measures.items():
                counts[tuple(sorted(stores))][key] += 1
        return [[list(stores), dict(row)] for stores, row in sorted(counts.items())]


def scoped_counts(rows, coverage):
    if coverage is None:
        return {}
    visible = {row["store_id"] for row in rows}
    counts = Counter(dict.fromkeys(MEASURES, 0))
    for stores, measures in coverage:
        if not visible.isdisjoint(stores):
            counts.update(measures)
    return dict(counts)
