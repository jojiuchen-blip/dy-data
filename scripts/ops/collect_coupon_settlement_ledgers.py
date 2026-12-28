"""Preview or persist Douyin's coupon-level settlement amounts by business date."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.api.dy_api.db import get_session_factory
from apps.worker.collectors.coupon_ledgers import collect_coupon_ledgers
from apps.worker.pipeline import build_douyin_client_from_env


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="First Shanghai business date")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="Exclusive Shanghai business date")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.start < args.end:
        parser.error("--end must follow --start")
    factory = get_session_factory()
    if factory is None:
        parser.error("a configured database is required")
    client = build_douyin_client_from_env()
    shanghai = ZoneInfo("Asia/Shanghai")
    total: Counter[str] = Counter()
    for offset in range((args.end - args.start).days):
        day = args.start + timedelta(days=offset)
        start = datetime.combine(day, time.min, tzinfo=shanghai)
        with factory.begin() as session:
            counts = collect_coupon_ledgers(
                session, client, start=start, end=start + timedelta(days=1), apply=args.apply,
            )
        total.update(counts)
        print(json.dumps({"date": day.isoformat(), "applied": args.apply, **counts}), flush=True)
    print(json.dumps({"totals": dict(total), "applied": args.apply}), flush=True)


if __name__ == "__main__":
    main()
