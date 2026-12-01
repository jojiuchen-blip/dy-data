"""Preview or register a private, approved current roster for one closed month."""
from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import text

from apps.api.dy_api.db import get_session_factory
from apps.worker.account_qualification import AccountQualificationError
from apps.worker.standalone_month_close import register_standalone_month_close


def main() -> int:
    """Read a private JSON capture from stdin and emit a receipt without raw data."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", required=True)
    parser.add_argument("--approval-ref", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--preview-sha256")
    args = parser.parse_args()
    if args.apply != bool(args.preview_sha256):
        parser.error("--apply and --preview-sha256 must be supplied together")
    try:
        capture = json.load(sys.stdin)
        if not isinstance(capture, dict):
            raise ValueError()
    except (ValueError, UnicodeError):
        parser.error("invalid private capture")
    factory = get_session_factory()
    if factory is None:
        parser.error("database_not_configured")
    try:
        with factory() as session, session.begin():
            if session.get_bind().dialect.name == "postgresql":
                if not args.apply:
                    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                session.execute(text("SET LOCAL lock_timeout = '3s'"))
            result = register_standalone_month_close(
                session, capture, month=args.month, approval_ref=args.approval_ref,
                expected_preview_sha256=args.preview_sha256,
            )
    except AccountQualificationError as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps({**result, "applied": args.apply}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
