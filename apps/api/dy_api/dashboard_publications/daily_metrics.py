"""Build intersections for any visible set of stores, without saving customer/order IDs."""
from collections import Counter, defaultdict
from datetime import timedelta

from .metric_scope import verified_stores

DAY = timedelta(days=1)
MEASURES = ("numerator", "denominator", "cumulative", "month_numerator", "month_denominator",
            "month_cumulative", "received", "verified", "linked_verified")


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
            add("linked_verified", fact.linked_verification_numerator)
            if fact.verification_denominator:
                for actual in verified_stores(fact):
                    self._orders[fact.order_id]["routes"].add((fact.store_id, actual))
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

    def buckets(self, roster):
        counts = defaultdict(Counter)
        routes = Counter()
        for measures in self._orders.values():
            for key, stores in measures.items():
                if key == "routes":
                    # Preserve paired endpoints across transfers. Independent sets
                    # would wrongly credit a shop that received only AFTER redemption.
                    routes[tuple(sorted(stores))] += 1
                else:
                    counts[tuple(sorted(stores))][key] += 1
        result = [[list(stores), dict(row)] for stores, row in sorted(counts.items())]
        for pairs, count in sorted(routes.items()):
            paths = [[source, dest, roster.get(dest, ("", ""))[1]] for source, dest in pairs]
            result.append([sorted({src for src, _ in pairs}), {"verified": count}, paths])
        return result


def scoped_counts(rows, coverage, *, path=None, allowed=None):
    if coverage is None:
        return {}
    visible = {row["store_id"] for row in rows}
    counts = Counter(dict.fromkeys(MEASURES, 0))
    for stores, measures, *route in coverage:
        if visible.isdisjoint(stores):
            continue
        # Older editions only have two fields and retain their original credit.
        if route and not any(
            source in visible and (allowed is None or dest in allowed)
            and (path is None or bool(path) and (region == path or region.startswith(path + " / ")))
            for source, dest, region in route[0]
        ):
            continue
        counts.update(measures)
    return dict(counts)
