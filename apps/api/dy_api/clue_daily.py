"""Daily editions built inside the clue publication transaction, never on a GET."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from hashlib import sha256
from zoneinfo import ZoneInfo

from sqlalchemy import inspect, select

from .dashboard_publications.daily_metrics import DailyCoverage, scoped_counts
from .clue_daily_wecom import WINDOW, RollingReport, window_revision
from .clue_task_metrics_sources import utc
from .clue_daily_snapshot import activation_roster, add_snapshot, current_pool, older_pool_facts
from .models import ClueDailyEdition, ClueFollowUpRecord

SHANGHAI = ZoneInfo("Asia/Shanghai")
DAY = timedelta(days=1)
OUTCOMES = ("appointment", "further_follow_up", "unreachable", "lost", "request_store_change")
COUNTS = ("assigned", "followed", "pending", "ended", "actions", "tasks", "backlog", "overdue",
          "numerator", "denominator", "unresolved", *OUTCOMES, "legacy",
          "asof_followed", "asof_ended", "asof_pending", "asof_unresolved",
          "waiting_first", "waiting_more", "waiting_contact", "open_appointments", "todo", "due_soon",
          "cumulative", "month_numerator", "month_cumulative", "month_denominator",
          "verified", "linked_verified", "received", "eligible", "activated")


RECOVERY_DAYS = 7


def source_window(session, day: date, count: int = RECOVERY_DAYS) -> dict[date, str]:
    """One bounded query for both mandatory daily generations and recent late arrivals."""
    from apps.worker.priority_scheduler import priority_day_states

    if not inspect(session.connection()).has_table("job_runs"):
        return {}
    days = tuple(day - offset * DAY for offset in range(count + 1, 0, -1))
    ready = {}
    for actual, state in priority_day_states(session, days):
        final = [r.job_id for r in state.rows if r.job_kind == "finalize"]
        if state.state == "success" and len(final) == 1:
            ready[actual] = final[0]
    # Never reuse an all-product edition for the Jingcheng report.
    return {b + DAY: sha256(f"jingcheng-v6|{ready[a]}|{ready[b]}".encode()).hexdigest()
            for a, b in zip(days, days[1:]) if a in ready and b in ready}


def source_revision(session, day: date) -> str | None:
    return source_window(session, day, 1).get(day)


def wecom_revision(session, day):
    return window_revision(source_window(session, day, WINDOW - 1))


def publication_days(session, day: date, cutoff=None):
    # Do not continuously recalculate history. Repair a missing or superseded generation.
    pending = []
    for stamp, source in source_window(session, day).items():
        if stamp != day:
            last = session.scalar(select(ClueDailyEdition.source_revision)
                                  .where(ClueDailyEdition.report_date == stamp)
                                  .order_by(ClueDailyEdition.revision.desc()).limit(1))
            if last == source:
                continue
        daily = DailyRollup(stamp, source)
        if stamp == day and cutoff:
            daily.capture(session, utc(cutoff))
        elif cutoff:
            daily.backfill = True
        pending.append(daily)
    return pending


def latest(session, day: date):
    return session.scalar(select(ClueDailyEdition).where(ClueDailyEdition.report_date == day)
                          .order_by(ClueDailyEdition.revision.desc()).limit(1))


def _empty():
    return dict.fromkeys(COUNTS, 0)


def _total(rows, coverage=None, *, path=None, allowed=None):
    inactive = [r for r in rows if r.get("eligible") and not r.get("activated")]
    counts = {key: sum(row.get(key, 0) for row in rows) for key in COUNTS}
    counts.update(scoped_counts(rows, coverage, path=path, allowed=allowed))
    if any("linked_verified" not in row for row in rows):
        # Earlier editions did not freeze a final-state numerator.
        counts.pop("linked_verified", None)
    return counts | {
        "stores": len(rows), "affected": sum(row["overdue"] > 0 for row in rows),
        "inactive_leads": sum(bool(r["assigned"] or r.get("todo")) for r in inactive),
        "inactive_new_stores": sum(r["assigned"] > 0 for r in inactive),
        "inactive_assigned": sum(r["assigned"] for r in inactive),
        "inactive_todo": sum(r["todo"] for r in inactive),
        "existing_only": sum(bool(not r["assigned"] and r.get("todo")) for r in rows),
    }


def _ratio(row):
    return Fraction(row["numerator"], row["denominator"]) if row["denominator"] else Fraction(-1)


def _rank(rows, key="store_id"):
    rows.sort(key=lambda r: (-_ratio(r), r[key]))
    previous = None
    rank = None
    for index, row in enumerate(rows, 1):
        rate = _ratio(row)
        if rate != previous:
            rank = index if row["denominator"] else None
        row["rank"] = rank
        previous = rate


def mail_summary(stores: list[dict], coverage=None) -> dict:
    """Rank confirmed stores without changing the published rows used by regional reports."""
    rows = [dict(store) for store in stores]
    _rank(rows)
    return {"total": _total(rows, coverage),
            "ranking": [{"store_id": row["store_id"], "rank": row["rank"]} for row in rows]}


def scoped_content(content, store_ids):
    """Recompute every level from visible stores. Never reuse nationwide ranks or comparisons."""
    allowed = set(store_ids)
    current = [dict(row) for row in content["stores"] if row["store_id"] in allowed]
    dates = {key: content[key] for key in ("activity_date", "ranking_date", "month_start", "snapshot_at",
                                          "backfill_only", "product_scope") if key in content}
    return dates | DailyRollup.summarize(current, coverage=content.get("metric_store_counts"), allowed=allowed)


class DailyRollup:
    """Reuse the publication's exact valid record IDs, including pre-sync credit."""

    def __init__(self, day: date, source: str):
        self.day = day
        self.end = datetime.combine(day, time.min, SHANGHAI)
        self.source = source
        self.cutoff = None
        self.rolling = RollingReport(self.end)
        self.coverage = DailyCoverage()
        self.backfill = False
        self.pool = {}
        self.month_start = (self.end - 2 * DAY).replace(day=1)
        self.today = defaultdict(_empty)
        self.previous = defaultdict(_empty)
        self.names = {}
        self.lead_stores: dict[str, set[str]] = defaultdict(set)

    def capture(self, session, cutoff):
        self.cutoff = cutoff
        self.pool = current_pool(session, cutoff)
        for fact, name in older_pool_facts(session, self.pool, cutoff):
            self.names[fact.store_id] = name or fact.store_id
            self._observe(fact)

    def _observe(self, fact, *, credit=None):
        add_snapshot(self.today[fact.store_id], fact, self.pool.get(fact.assignment_round_id),
                     self.cutoff, self.end, self.month_start,
                     credit=fact.verification_numerator if credit is None else credit)

    @staticmethod
    def add_batch(rollups, session, values, facts, deadlines, flags):
        # A partition holds at most 500 rounds. Never load notes or operator identities.
        # Apply the same partition as the clue dashboard, without narrowing its shared publication.
        values = [row for row in values if (fact := facts.get(row["assignment_round_id"])) and fact.is_jingcheng]
        record = ClueFollowUpRecord
        ids = [r["assignment_round_id"] for r in values if facts[r["assignment_round_id"]].follow_any_record_ids]
        actions = {}
        if ids:
            for row in session.execute(select(record.follow_up_record_id, record.created_at, record.follow_result)
                                       .where(record.assignment_round_id.in_(ids))):
                actions[row.follow_up_record_id] = (utc(row.created_at), row.follow_up_record_id, row.follow_result)
        for row in values:
            rid = row["assignment_round_id"]
            fact = facts[rid]
            valid = sorted(actions[key] for key in fact.follow_any_record_ids)
            for daily in rollups:
                daily.coverage.observe(fact, flags[rid], end=daily.end, month_start=daily.month_start,
                                       snapshot=daily.cutoff is not None)
                if daily.cutoff:
                    daily.rolling.observe(fact)
                    daily._observe(fact, credit=flags[rid].verification_numerator)
                if daily.cutoff or fact.assigned_at < daily.end:
                    daily.names[fact.store_id] = row["assigned_store_name"] or fact.store_id
                if fact.assigned_at < daily.end:
                    daily.add(fact, valid, deadlines[rid])

    def add(self, fact, valid, deadline):
        store = fact.store_id
        for offset, totals in ((0, self.today), (1, self.previous)):
            end = self.end - offset * DAY
            start = end - DAY
            if fact.assigned_at >= end:
                continue
            row = totals[store]
            ranked = not offset and start - DAY <= fact.assigned_at < start
            if ranked:
                row["numerator"] += fact.follow_24h_numerator
                row["denominator"] += fact.follow_denominator
            first = valid[0][0] if valid else None
            followed = first is not None and first < end
            closed = fact.closed_at is not None and fact.closed_at < end
            assigned = fact.assigned_at >= start
            pending = not followed and not closed
            # Never manufacture a pending state or SLA breach from an undated refund.
            unresolved = pending and fact.reason_code == "terminal_time_unknown"
            overdue = (not unresolved and deadline and start <= deadline < end and (not first or first > deadline)
                       and (not fact.closed_at or fact.closed_at >= deadline))
            submissions = [result for at, _, result in valid if start <= at < end]
            if not offset and (assigned or (ranked and fact.follow_denominator) or submissions
                               or (pending and not unresolved) or overdue):
                # Same distinct-order definition as the clue overview, including transfers across batches.
                self.lead_stores[fact.order_id].add(store)
            if assigned:
                row["assigned"] += 1
                outcome = "followed" if followed else "ended" if closed else "unresolved" if unresolved else "pending"
                row[outcome] += 1
            if pending and not unresolved:
                row["backlog"] += 1
            if overdue:
                row["overdue"] += 1
            if submissions:
                row["actions"] += len(submissions)
                row["tasks"] += 1
                last = submissions[-1]
                row[last if last in OUTCOMES else "legacy"] += 1

    def content(self, roster):
        current, prior = [], []
        for period, rows in ((self.today, current), (self.previous, prior)):
            for store_id, counts in period.items():
                if not any(counts.values()):
                    continue
                name, path = roster.get(store_id, (self.names.get(store_id, store_id), ""))
                rows.append(dict(counts, store_id=store_id, name=name or store_id, region=path))
        coverage = self.coverage.buckets(roster) or None
        return self.summarize(current, prior, coverage=coverage) | {
            "metric_store_counts": coverage,
            "product_scope": "jingcheng", "ranking_date": (self.day - 2 * DAY).isoformat(),
            "month_start": self.month_start.date().isoformat(), "activity_date": (self.day - DAY).isoformat()}

    @staticmethod
    def summarize(current, prior=None, *, coverage=None, allowed=None):
        _rank(current)
        paths = defaultdict(list)
        baseline = defaultdict(list)
        for rows, grouped in ((current, paths), (prior or [], baseline)):
            for row in rows:
                parts = row["region"].split(" / ") if row["region"] else []
                for depth in (1, 2, 3):
                    grouped[depth, " / ".join(parts[:depth])].append(row)
        levels = {1: [], 2: [], 3: []}
        for depth, path in sorted(paths.keys() | baseline.keys()):
            entry = dict(_total(paths[depth, path], coverage, path=path, allowed=allowed), region=path)
            if prior is not None:
                entry["previous"] = _total(baseline[depth, path])
            levels[depth].append(entry)
        for rows in levels.values():
            _rank(rows, "region")
            rows.sort(key=lambda r: (-r["overdue"], -r["todo"], -r["assigned"], r["region"]))
        summary = {"stores": current, "total": _total(current, coverage, allowed=allowed),
                   "centers": levels[1], "districts": levels[2], "regions": levels[3]}
        if prior is not None:
            summary["previous"] = _total(prior)
        return summary


    def publish(self, session, publication_id, organizations):
        roster = {}
        codes = {}
        for item in organizations:
            parts = [str(value or "").strip() for value in (
                item.service_center_name, item.district_name, item.area_name)]
            complete = all(part and part != "待补充归属" and not any(c in part for c in ("@", "＠", "\r", "\n", "://", " / "))
                           and len(part) <= 100 for part in parts)
            roster[item.store_id] = item.store_name, " / ".join(parts) if complete else ""
            codes[item.store_id] = (item.service_store_code or "").strip()
        if self.cutoff:
            stores, initialized = activation_roster(session)
            for store_id, name in stores.items():
                roster.setdefault(store_id, (name, ""))
                self.today[store_id].update(eligible=1, activated=int(store_id in initialized))
        content = self.content(roster)
        if self.cutoff:
            source = wecom_revision(session, self.day)
            if source:
                content["wecom_v33"] = self.rolling.build(session, self.cutoff, roster, content, source)
            else:
                content["wecom_pending"] = True
        if self.backfill:
            content["backfill_only"] = True
        # Store only group sizes, never order IDs. The live directory can change independently.
        groups = Counter(tuple(sorted(ids)) for ids in self.lead_stores.values())
        content["lead_store_counts"] = [[list(ids), count] for ids, count in sorted(groups.items())]
        for store in content["stores"]:
            store["service_store_code"] = codes.get(store["store_id"], "")
        last = latest(session, self.day)
        if last and last.source_revision == self.source:
            previous = {key: value for key, value in last.content.items() if key != "snapshot_at"}
            if previous == content and bool(self.cutoff) == ("snapshot_at" in last.content):
                return
        if self.cutoff:
            content["snapshot_at"] = self.cutoff.astimezone(SHANGHAI).isoformat()
        session.add(ClueDailyEdition(report_date=self.day, revision=last.revision + 1 if last else 1,
                                    source_revision=self.source, publication_id=publication_id, content=content))
