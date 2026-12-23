"""A single immutable set of pre-launch aggregates for both product profiles."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.dy_api.clue_task_metrics import load_store_task_totals
from apps.api.dy_api.models import DimStore, StoreScoreSnapshotRun

TRIAL_KEY = "jingcheng:follow-priority:202612"
TRIAL_MODE = "product_follow_baseline"


def ensure_trial_baseline(session: Session, actor: str) -> str:
    """Called under the product publication lock, never during task processing."""
    existing = session.scalar(select(StoreScoreSnapshotRun.snapshot_run_id).where(
        StoreScoreSnapshotRun.scheduled_key == TRIAL_KEY,
        StoreScoreSnapshotRun.run_mode == TRIAL_MODE,
    ))
    if existing:
        return existing
    from apps.worker.clue_allocation import _is_candidate_eligible

    cutoff = datetime.now(timezone.utc)
    start = cutoff - timedelta(days=30)
    ids = {store.store_id: store.city_code or "" for store in session.scalars(select(DimStore))
           if _is_candidate_eligible(store)}
    totals = load_store_task_totals(session, ids, start, cutoff - timedelta(hours=24),
                                    product_scope="jingcheng", observed_through=cutoff)
    # Store only counts and the original city, no order, contact or coupon data.
    rows = {sid: [ids[sid], v.follow_24h_numerator, v.follow_any_numerator, v.follow_24h_denominator]
            for sid, v in totals.items() if v.follow_24h_denominator}
    run_id = f"follow-priority-{uuid4().hex}"
    session.add(StoreScoreSnapshotRun(
        snapshot_run_id=run_id, scheduled_key=TRIAL_KEY, run_mode=TRIAL_MODE,
        snapshot_date=cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date(),
        window_start=start, window_end=cutoff, computed_at=cutoff, triggered_by=actor,
        candidate_store_count=len(ids), snapshot_count=0, config_json={"store_counts": rows},
    ))
    session.flush()
    return run_id


def load_trial_scores(session: Session, stores, run_id: str, rule_version_id: str):
    """Read one compact aggregate instead of loading nationwide task history."""
    from apps.api.dy_api.models import StoreScoreSnapshot
    from apps.api.dy_api.clue_task_metrics import TASK_METRIC_VERSION
    from collections import Counter, defaultdict
    from decimal import Decimal

    run = session.get(StoreScoreSnapshotRun, run_id)
    if not run or run.run_mode != TRIAL_MODE or run.scheduled_key != TRIAL_KEY:
        raise ValueError("商品评分依据不可用")
    rows = run.config_json["store_counts"]
    cities = defaultdict(Counter)
    overall = Counter()
    for city, timely, cumulative, count in rows.values():
        values = {"timely": timely, "any": cumulative, "count": count}
        cities[city].update(values)
        overall.update(values)
    result = {}
    for store in stores:
        city, timely, cumulative, count = rows.get(store.store_id, (store.city_code or "", 0, 0, 0))
        own = {"timely": timely, "any": cumulative, "count": count}
        for source, pool in (("store", own), ("city", cities[city]), ("global", overall)):
            if pool["count"] >= 5:
                primary = Decimal(pool["timely"]) / Decimal(pool["count"])
                secondary = Decimal(pool["any"]) / Decimal(pool["count"])
                break
        else:
            source = "cold_start_empty"
            primary = secondary = Decimal(0)
        result[store.store_id] = StoreScoreSnapshot(
            snapshot_id=None, snapshot_run_id=run_id, snapshot_date=run.snapshot_date,
            store_id=store.store_id, city_code=store.city_code, window_start=run.window_start,
            window_end=run.window_end, conversion_numerator=0, conversion_denominator=0,
            conversion_rate=Decimal(0), conversion_value_source="unused", conversion_weight=Decimal(0),
            follow_24h_numerator=timely, follow_24h_denominator=count, follow_24h_rate=primary,
            follow_24h_value_source=source, follow_24h_weight=Decimal(1), store_weight=Decimal(1),
            composite_score=primary, computed_at=run.computed_at,
            config_json={"rule_version_id": rule_version_id, "product_scope": "jingcheng",
                         "metric_version": TASK_METRIC_VERSION, "min_samples": 5,
                         "score_run_id": run_id, "follow_any_rate": float(secondary),
                         "follow_any_numerator": cumulative, "follow_any_source": source},
        )
    return result
