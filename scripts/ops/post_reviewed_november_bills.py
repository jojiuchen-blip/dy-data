"""Post the user-approved second November batch using frozen settlement sources."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
import json
from types import SimpleNamespace

from sqlalchemy import func, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DimStore, DouyinRefundEvent, JobRun, SettlementFeeAdjustment, SettlementFeeResult,
    SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement,
)
from apps.worker import settlement


MONTH = "2026-11"
BATCH_ID = "dydata-125-november-verified-second-batch"
APPROVAL_REFERENCE = "https://linear.app/keith-lim/issue/DYDATA-125#comment-2143c59e-bd58-4c4c-a851-c69d92f2ebba"
EXPECTED = {"stores": 347, "sources": 1213, "promotion_cent": 1658656, "management_cent": 1170235}
REVIEWED_AT = datetime.fromisoformat("2026-12-07T05:49:50.800387+00:00")
FIVE_CASE_ATTESTATION = "4f54548eb610f3dd457b45b6f834067ba49bd48cfc8979e705e3e98ac81a5500"


class BatchReviewError(ValueError):
    """The proposed batch differs from the reviewed financial scope."""


@dataclass(frozen=True)
class ReviewedSource:
    source_type: int
    source_id: str
    store_id: str
    month: str
    direction: int
    order_id: str
    base_cent: int
    fee_cent: int
    rule_version: str | None
    rate: str | None


def _digest(payload):
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def batch_source_digest(sources: tuple[ReviewedSource, ...]) -> str:
    ordered = sorted(sources, key=lambda source: (source.source_type, source.source_id, source.store_id))
    return _digest([asdict(source) for source in ordered])


def select_batch_sources(sources: tuple[ReviewedSource, ...], existing_stores: set[str]) -> tuple[ReviewedSource, ...]:
    store_totals = defaultdict(Counter)
    seen = set()
    unissued = []
    for row in sources:
        identity = (row.source_type, row.source_id)
        if identity in seen:
            raise BatchReviewError("duplicate billing source")
        seen.add(identity)
        if row.store_id in existing_stores:
            continue
        if not row.store_id or row.month != MONTH or row.source_type not in (1, 2) or row.direction not in (1, 2):
            raise BatchReviewError("invalid billing source")
        unissued.append(row)
        store_totals[row.store_id][row.direction] += row.fee_cent
    return tuple(row for row in unissued if any(store_totals[row.store_id].values()))


def validate_captured_sources(expected: tuple[ReviewedSource, ...], actual: tuple[ReviewedSource, ...]) -> None:
    if len(expected) != len(actual) or batch_source_digest(expected) != batch_source_digest(actual):
        raise BatchReviewError("billing source drift")


def _injected(name):
    namespace = {"__name__": f"reviewed_november_{name}"}
    exec(compile(globals()[f"{name}_source"], f"<{name}>", "exec"), namespace)
    return SimpleNamespace(**namespace)


def _existing_rows(session):
    statement = SettlementStatement
    return list(session.execute(select(statement.store_id, statement.statement_id, statement.is_current,
        statement.statement_status, statement.monthly_close_input_sha256, statement.promotion_net_fee_cent,
        statement.management_net_fee_cent,
    ).where(statement.statement_month == MONTH).order_by(statement.store_id, statement.statement_id)))


def _existing_signature(rows):
    return _digest([(row.store_id, row.statement_id, row.is_current, row.monthly_close_input_sha256,
                     row.promotion_net_fee_cent, row.management_net_fee_cent) for row in rows])


def _reviewed_plan(session):
    repair = _injected("repair_november_five_cases")
    plan = repair.saved_plan(session)
    if plan is None or repair.encoded_digest(plan) != FIVE_CASE_ATTESTATION:
        raise BatchReviewError("the approved five-case repair is missing")
    return repair, plan


def _diagnostic(session):
    mend, plan = _reviewed_plan(session)
    close = session.get(SettlementMonthClose, MONTH)
    job = session.get(JobRun, close.source_job_id) if close is not None else None
    source = settlement._sparse_authority_source((MONTH,))
    reports = []
    for case in plan["cases"]:
        coupon_id, order_id = case["coupon_id"], case["order_id"]
        fee, current, adjustment = SettlementFeeResult, SettlementFeeResultCurrent, SettlementFeeAdjustment
        fees = list(session.execute(select(fee.result_version, fee.fee_direction, fee.original_business_month,
            fee.result_status, fee.source_amount_cent, fee.fee_amount_cent, fee.calculation_run_id, fee.updated_at,
            current.fee_result_id.is_not(None).label("current"),
        ).outerjoin(current, current.fee_result_id == fee.fee_result_id).where(fee.coupon_id == coupon_id)
          .order_by(fee.fee_direction, fee.result_version)).mappings())
        corrections = list(session.execute(select(adjustment.original_business_month, adjustment.adjustment_posting_month,
            adjustment.adjustment_fee_cent, adjustment.fee_direction, adjustment.created_at, adjustment.created_by,
        ).where(adjustment.coupon_id == coupon_id).order_by(adjustment.id)).mappings())
        events = list(session.execute(select(DouyinRefundEvent.refund_type, DouyinRefundEvent.refund_status,
            DouyinRefundEvent.refund_amount_cent, DouyinRefundEvent.source_run_id, DouyinRefundEvent.updated_at,
        ).where(DouyinRefundEvent.order_id == order_id)).mappings())
        active = list(session.execute(select(source.c.fee_direction, func.sum(source.c.fee_amount_cent), func.count())
            .where(source.c.order_id == order_id).group_by(source.c.fee_direction)))
        reports.append({"tail": order_id[-6:], "fees": [dict(row) for row in fees],
                        "adjustments": [dict(row) for row in corrections], "refund_events": [dict(row) for row in events],
                        "effective_fee_rows": [list(row) for row in active]})
    return {"close": None if close is None else {"source": close.source_job_id, "updated_at": close.updated_at,
        "unscoped": close.unscoped_issue_count, "blocked": len(close.blocked_store_ids), "complete": close.is_complete,
        "job_status": job.status if job else None}, "cases": reports,
        "existing_formal": sum(row.is_current and row.statement_status in (2, 3, 4) for row in _existing_rows(session))}


def _authority_rows(session, scope):
    source = settlement._sparse_authority_source((MONTH,), monthly_scope=scope)
    return tuple(ReviewedSource(1 if row.source_kind == "result" else 2, row.source_id, row.store_id, row.month,
        row.fee_direction, row.order_id, row.base_amount_cent, row.fee_amount_cent, row.source_rule_version,
        str(row.source_fee_rate) if row.source_fee_rate is not None else None,
    ) for row in session.execute(select(source)))


def _source_totals(rows):
    amounts = Counter()
    for row in rows:
        amounts[row.direction] += row.fee_cent
    return {"stores": len({row.store_id for row in rows}), "sources": len(rows),
            "promotion_cent": amounts[1], "management_cent": amounts[2]}


def _prepare(session):
    repair, plan = _reviewed_plan(session)
    repair.persisted_results(session, plan)
    corrected = {(case["coupon_id"], case["order_id"], case["reason"]) for case in plan["cases"]}
    context = _injected("preview_verified_november_posting")
    close, job, coupons, scope = context.review_context(session, approved_repairs=corrected)
    if (len({coupon for coupon, _ in scope.held_fee_keys}), scope.unscoped_issue_count,
            len(scope.blocked_store_ids)) != (27, 22, 27):
        raise BatchReviewError("the isolated exceptions differ from the reviewed November batch")
    reviewed_scope = replace(scope, verified_amounts_approval_id=BATCH_ID)
    existing = _existing_rows(session)
    existing_stores = {row.store_id for row in existing}
    if len(existing) != 144 or len(existing_stores) != 144 or not all(
        row.is_current and row.statement_status in (2, 3, 4) and row.monthly_close_input_sha256 for row in existing
    ):
        raise BatchReviewError("the existing 144 formal statements differ from the review")
    chosen = select_batch_sources(_authority_rows(session, reviewed_scope), existing_stores)
    totals = _source_totals(chosen)
    if totals != EXPECTED:
        raise BatchReviewError(f"the approved store count or totals changed: {totals}")
    stores = {row.store_id for row in chosen}
    known = set(session.scalars(select(DimStore.store_id).where(DimStore.store_id.in_(sorted(stores)))))
    if known != stores:
        raise BatchReviewError("an approved store is missing from the store master")
    body = {"batch_id": BATCH_ID, "month": MONTH, "approval": APPROVAL_REFERENCE, "reviewed_at": REVIEWED_AT.isoformat(),
            "source_job": job.job_id, "source_calculation": close.source_input_sha256,
            "qualification": scope.qualification_version_id, "store_evidence": scope.store_evidence_version_id,
            "source_digest": batch_source_digest(chosen), "prior_statement_digest": _existing_signature(existing),
            "held_digest": _digest([sorted(scope.blocked_store_ids), sorted(scope.held_fee_keys), sorted(scope.held_order_ids)]),
            "source_totals": totals}
    return reviewed_scope, chosen, body


def _main():
    factory = get_session_factory()
    if factory is None:
        raise BatchReviewError("production database unavailable")
    with factory() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '28s'"))
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        if reviewed_batch_mode == "diagnostic":
            result = _diagnostic(session)
        elif reviewed_batch_mode == "preview":
            _, _, body = _prepare(session)
            result = {"attestation": _digest(body), **body}
        else:
            raise BatchReviewError("this command requires an approved batch")
        if session.new or session.dirty or session.deleted:
            raise BatchReviewError("the read-only batch check has pending writes")
    print(json.dumps({"november_reviewed_batch": result}, sort_keys=True, default=str))


if __name__ == "__main__":
    _main()
