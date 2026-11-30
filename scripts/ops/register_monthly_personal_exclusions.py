"""Preview or register private, exact personal-seller exclusions for one month."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.api.dy_api.db import get_session_factory
from apps.worker.monthly_personal_exclusions import (
    PersonalCouponExclusionError,
    preview_personal_coupon_exclusions,
    register_personal_coupon_exclusions,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="Private UTF-8 JSON file. Defaults to standard input.")
    parser.add_argument("--reviewed-by", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--preview-sha256")
    args = parser.parse_args(argv)
    if args.apply != bool(args.preview_sha256):
        parser.error("--apply and the reviewed --preview-sha256 must be supplied together")
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig") if args.manifest else sys.stdin.read())
    except (OSError, UnicodeError, ValueError):
        parser.error("invalid private exclusion manifest")
    factory = get_session_factory()
    if factory is None:
        parser.error("database_not_configured")
    try:
        with factory() as session, session.begin():
            if session.get_bind().dialect.name == "postgresql":
                if not args.apply:
                    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                session.execute(text("SET LOCAL lock_timeout = '2s'"))
            if args.apply:
                result = register_personal_coupon_exclusions(
                    session, manifest, reviewed_by=args.reviewed_by, expected_preview_sha256=args.preview_sha256,
                )
            else:
                result = preview_personal_coupon_exclusions(session, manifest, reviewed_by=args.reviewed_by)
        print(json.dumps({**result, "applied": args.apply}, sort_keys=True))
        return 0
    except PersonalCouponExclusionError as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
