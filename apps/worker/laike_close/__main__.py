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
from apps.worker.receipt_amounts import settlement_ledger_basis_required
from apps.worker.account_qualification import MAX_AGE
from src.dy_data.settlement_schedule import monthly_settlement_enabled
from .batch import SH, bounds, digest, enabled, folder, proof
from .collect import export_month


def status(session, month):
    _, end = bounds(month)
    complete_observation = session.scalar(select(AccountQualificationObservation.observation_id).where(
        AccountQualificationObservation.complete.is_(True),
        AccountQualificationObservation.started_at >= end - MAX_AGE,
        AccountQualificationObservation.ended_at < end,
    ).limit(1))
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
        "ledger_mode": settlement_ledger_basis_required(), "roster_observed": bool(complete_observation),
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
    parser.add_argument("command", choices=("probe", "status", "copy-report"))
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
