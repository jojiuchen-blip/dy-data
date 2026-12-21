"""Readiness probes for an operator inside the existing worker container."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import select

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    AccountQualificationObservation, JobRun, SettlementMonthClose, SettlementStatement, SettlementStatementVisibility,
)
from apps.worker import account_qualification as qualification
from apps.worker.billing_auto_confirmation import auto_confirmation_enabled
from apps.worker.priority_scheduler import PRIORITY_DAILY_MODE, resolve_scheduler_mode
from apps.worker.receipt_amounts import settlement_ledger_basis_required
from apps.worker.sale_identity import DAILY_ROSTER_POLICY, DAILY_ROSTER_SOURCE
from apps.worker.scheduler import _truthy
from src.dy_data.settlement_schedule import monthly_settlement_enabled
from .batch import SH, bounds, digest, enabled, folder, proof
from .collect import export_month


def _roster_status(session, month):
    observation = AccountQualificationObservation
    snapshot = qualification.Snapshot
    start, end = bounds(month)
    last_daily = session.scalar(select(observation.ended_at).join(
        snapshot, snapshot.content_sha256 == observation.proof_json["full_content_sha256"].as_string(),
    ).where(
        observation.source_type == DAILY_ROSTER_SOURCE, observation.complete.is_(True),
        observation.state == "success", snapshot.policy_version == DAILY_ROSTER_POLICY,
        snapshot.record_count > 0, observation.ended_at >= qualification.utc(start),
        observation.ended_at < qualification.utc(end),
    ).order_by(observation.ended_at.desc()).limit(1))
    frozen = session.scalar(select(qualification.Version.version_id).where(
        qualification.Version.business_month == month))
    reason = None
    if not frozen:
        try:
            qualification.monthend_observation(session, month)
        except qualification.AccountQualificationError as exc:
            reason = str(exc)
    return {
        "latest_full_daily_at": qualification.utc(last_daily).astimezone(SH).isoformat() if last_daily else None,
        "roster_frozen": bool(frozen), "roster_observed": reason is None, "roster_error": reason,
    }


def status(session, month):
    capture = proof(month)
    close = session.get(SettlementMonthClose, month)
    job = session.get(JobRun, close.source_job_id) if close else None
    report = (job.metadata_json or {}).get("laike_export") if job else None
    current = select(SettlementStatement.statement_id).where(
        SettlementStatement.statement_month == month, SettlementStatement.is_current.is_(True))
    bills = list(session.scalars(current))
    visible = session.scalars(select(SettlementStatementVisibility.statement_id).where(
        SettlementStatementVisibility.statement_id.in_(current))).all()
    result = {
        "month": month, "configured": enabled(month), "monthly_mode": monthly_settlement_enabled(),
        "ledger_mode": settlement_ledger_basis_required(), **_roster_status(session, month),
        "worker_continuous_mode": resolve_scheduler_mode() == PRIORITY_DAILY_MODE and not _truthy(os.getenv("WORKER_RUN_ONCE")),
        "auto_confirm": auto_confirmation_enabled(),
        "browser_configured": bool(os.getenv("BROWSER_CDP_URL")) and all(
            os.getenv(key, "").isdecimal() for key in ("LAIKE_CLOSE_GROUP_ID", "LAIKE_CLOSE_MERCHANT_ID")),
        "sources_sealed": capture is not None, "month_complete": bool(close and close.is_complete),
        "current_statements": len(bills), "visible_statements": len(visible), "report_ready": False,
    }
    if report and capture:
        path = folder(month) / f"fees-{close.source_input_sha256}.xlsx"
        if (capture[1] != report["source_sha256"] or digest(path) != report["report_sha256"]
                or not bills or job.status != "success"):
            raise ValueError("unverified month report")
        result["report_ready"] = True
        result["report_sha256"] = report["report_sha256"]
        return result, path
    return result, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("probe", "status", "daily-status", "copy-report"))
    parser.add_argument("--month", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    root = folder(args.month)
    if args.command == "probe":
        now = datetime.now(SH)
        if now < bounds(args.month)[1]:
            parser.error("probe accepts only a closed calendar month")
        # Never write a manifest or touch billing state in a preflight.
        root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=root.parent) as tmp:
            export_month(args.month, Path(tmp), now=now)
        print("authorised export and independent counts verified")
        return
    factory = get_session_factory()
    with factory() as session:
        if args.command == "daily-status":
            from .audit import check_store_access
            print(json.dumps(check_store_access(session, args.month), sort_keys=True))
            return
        result, path = status(session, args.month)
        if args.command == "copy-report":
            if args.out is None or path is None or not result["month_complete"] or not args.out.is_absolute():
                parser.error("committed verified report and absolute destination required")
            if args.out.is_relative_to(root):
                parser.error("destination must be outside the evidence directory")
            with path.open("rb") as src, os.fdopen(os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                                                     "wb") as dest:
                shutil.copyfileobj(src, dest)
            if digest(args.out) != result["report_sha256"]:
                raise ValueError("report copy did not verify")
        print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
