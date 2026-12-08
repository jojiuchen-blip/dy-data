"""Post the reviewed November first-time fees through the existing billing writers."""

from base64 import b64decode
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
import signal
from time import monotonic, sleep
from unittest.mock import patch

from sqlalchemy import func, select, text, tuple_
from sqlalchemy.exc import OperationalError

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    FinanceOperationAudit, JobRun, RawDouyinOrder, RawDouyinOrderCoupon,
    RawDouyinVerifyRecord, SettlementFeeAdjustment, SettlementFeeResult,
    SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement,
    SettlementStatementEntry,
)
from apps.api.dy_api.routes.dashboard import _visible_billing_statement_condition
from apps.worker import settlement
from apps.worker.historical_fee_correction import _request_lock, evidence_sha256
from apps.worker.missing_fee_repair import NewFeeQuote
from apps.worker.monthly_fee_corrections import (
    OPERATION, _audit_id, apply_monthly_fee_corrections, preview_monthly_fee_corrections,
)
from apps.worker.receipt_amounts import SubOrderReceipts, load_order_attributions, parse_receipt_amount_cent
from apps.worker.settlement_rebuild import HEAVY_SYNC_CLAIM_LOCK_KEY
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month


MONTH = "2026-11"
PROCESSING_MONTH = "2026-12"
REQUEST_ID = "dydata104-202611-reviewed-32-fee-completion-v1"
APPROVER = "ops:codex-dydata-104"
APPROVAL_REFERENCE = "2026-12-08 用户确认：将逐笔核验的32张补上，已有正式账单单独补差。"
SCOPE_SHA = "38bddd6ac97db6b5a937ae5996c75666bf061c5762820121294df51e60f45b49"
BATCH_OPERATION = "NOVEMBER_REVIEWED_32_FEE_COMPLETION"
EXPECTED_TOTAL = {(1, True): 47119, (2, True): 40918, (2, False): 1610}


class ReviewedFeeError(ValueError):
    """A reviewed fact has changed or a ledger invariant would be violated."""


class WriterBusyError(RuntimeError):
    """Allow an existing writer to finish before retrying the same operation."""


@dataclass(frozen=True)
class ReviewedDirection:
    row: dict
    order: RawDouyinOrder
    coupon: RawDouyinOrderCoupon
    verify: RawDouyinVerifyRecord
    quote: NewFeeQuote
    bill: SettlementStatement | None

    @property
    def store_id(self):
        return self.quote.sale_store_id if self.row["d"] == 1 else self.quote.verify_store_id


def _require(condition, reason):
    if not condition:
        raise ReviewedFeeError(reason)


def _key(value):
    return sha256(str(value).encode()).hexdigest()[:24] if value else None


def _approved_scope(encoded):
    body = b64decode(encoded, validate=True)
    _require(sha256(body).hexdigest() == SCOPE_SHA, "The 32-coupon approval scope has changed")
    scope = json.loads(body)
    rows = scope["rows"]
    _require((scope["month"], scope["processing_month"]) == (MONTH, PROCESSING_MONTH), "Invalid accounting period")
    _require(len(rows) == 51 and len({row["coupon"] for row in rows}) == 32
             and len({(row["coupon"], row["d"]) for row in rows}) == 51, "Invalid exact direction scope")
    totals = Counter()
    for row in rows:
        totals[row["d"], row["published"]] += row["fee"]
    _require(totals == EXPECTED_TOTAL, "Reviewed posting amounts changed")
    return scope


def _configure(session, *, writing=False):
    session.autoflush = False
    if not writing:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    session.execute(text("SET LOCAL lock_timeout = '2s'"))
    session.execute(text("SET LOCAL statement_timeout = '20s'"))
    session.execute(text("SET LOCAL idle_in_transaction_session_timeout = '45s'"))


def _resolve_sources(session, rows, *, lock=False):
    coupon = RawDouyinOrderCoupon
    hashed_id = func.left(func.encode(func.sha256(func.convert_to(coupon.coupon_id, "UTF8")), "hex"), 24)
    keys = {row["coupon"] for row in rows}
    query = select(RawDouyinOrder, coupon).join(coupon, coupon.raw_order_id == RawDouyinOrder.id).where(
        hashed_id.in_(keys),
    ).order_by(coupon.coupon_id)
    if lock:
        query = query.with_for_update()
    found = {_key(item.coupon_id): (order, item) for order, item in session.execute(query)}
    _require(set(found) == keys, "An approved coupon is missing")

    close = session.get(SettlementMonthClose, MONTH)
    job = session.get(JobRun, close.source_job_id) if close else None
    version = (job.metadata_json or {}).get("store_evidence_version_id") if job else None
    _require(close is not None and version and standalone_close_month(session, close.qualification_version_id) == MONTH,
             "The certified November store and qualification evidence is unavailable")
    session.info[APPROVAL_KEY] = MONTH
    session.info["monthly_store_evidence_version_id"] = version
    evidence = (close.source_input_sha256, close.source_job_id, close.qualification_version_id, version)

    verified = {}
    overrides = {}
    attribution = load_order_attributions(session, (order.id for order, _ in found.values()))
    for row in rows:
        order, item = found[row["coupon"]]
        _require(order.order_id == item.order_id and _key(order.order_id) == row["order"],
                 "Reviewed coupon/order link changed")
        if item.coupon_id not in verified:
            verify, reason = settlement._monthly_verify_for_close(session, item.coupon_id, MONTH)
            _require(verify is not None and reason is None and verify.cancel_time is None, "Final valid redemption changed")
            if lock:
                verify = session.get(RawDouyinVerifyRecord, verify.verify_id, with_for_update=True)
            verified[item.coupon_id] = verify
        verify = verified[item.coupon_id]
        _require(_key(verify.verify_id) == row["verify"]
                 and verify.verify_time == datetime.fromisoformat(row["verify_at"])
                 and verify.sku_id == order.sku_id == row["sku"] and verify.cancel_time is None,
                 "Reviewed redemption identity, time or SKU changed")
        if proof := row["receipt_proof"]:
            raw = SubOrderReceipts.from_payload(order.raw_payload)
            expected = row["receipt"]
            _require(proof["method"] == "exact_product_suborder_and_coupon_ledger_agree"
                     and proof["upstream_run"] == "47982351006"
                     and proof["same_item"] is True and proof["item_count"] == 1
                     and proof["ledger_count"] > 0 and proof["ledger_pay"] == [expected]
                     and proof["sub_receipt"] == expected and not raw.corrupt
                     and item.order_item_id and attribution[order.id].item_share_count(item.order_item_id) == 1
                     and raw.unique.get(item.order_item_id) == expected
                     and raw.complete_total == proof["sub_total"] == proof["order_receipt"]
                     == parse_receipt_amount_cent(order.raw_payload.get("receipt_amount")),
                     "The approved suborder and coupon-ledger receipt proof no longer matches")
            overrides[(order.order_id, item.coupon_id, verify.verify_id)] = expected
    _require(len(overrides) == 7, "Expected seven exact receipt overrides")
    return found, verified, overrides, evidence


def _receipt_reader(overrides):
    original = settlement._direction_source_amount

    def read(session, order, coupon, verify):
        key = (order.order_id, coupon.coupon_id, verify.verify_id if verify else None)
        if key in overrides:
            return overrides[key]
        return original(session, order, coupon, verify)

    return patch.object(settlement, "_direction_source_amount", read)


def _assert_no_existing_direction(session, pairs):
    for model in (SettlementFeeResult, SettlementFeeResultCurrent, SettlementFeeAdjustment, SettlementStatementEntry):
        _require(session.scalar(select(model.id).where(
            tuple_(model.coupon_id, model.fee_direction).in_(pairs),
        ).limit(1)) is None, "An approved missing direction already has fee or billing history")


def _collect_plan(session, scope, sources):
    found, verified, _, close_evidence = sources
    pairs = [(found[row["coupon"]][1].coupon_id, row["d"]) for row in scope["rows"]]
    _assert_no_existing_direction(session, pairs)
    cases = []
    manifest_rows = []
    attachments = {}
    for row in scope["rows"]:
        order, coupon = found[row["coupon"]]
        verify = verified[coupon.coupon_id]
        quote = settlement._materialize_dual_fee_direction(session, order=order, coupon=coupon,
            direction=row["d"], current=None, calculation_run_id="reviewed-32-quote", quote_only=True,
            accounting_month=MONTH)
        _require(isinstance(quote, NewFeeQuote), "The regular calculator did not return an eligible fee quote")
        _require((quote.original_business_month, quote.qualifying_verify_id, quote.sku_id, quote.rule_version,
                  quote.fee_direction, quote.account_qualification_version_id) ==
                 (MONTH, verify.verify_id, row["sku"], row["rule"], row["d"], close_evidence[2]),
                 "Approved fee month, qualification or effective rule changed")
        _require((_key(quote.sale_store_id), _key(quote.verify_store_id), quote.source_amount_cent,
                  quote.fee_base_cent, quote.fee_rate, quote.fee_amount_cent) ==
                 (row["sale_store"], row["verify_store"], row["receipt"], row["base"], Decimal(row["rate"]), row["fee"]),
                 "Approved receiving store, receipt, rate or fee changed")
        store_id = quote.sale_store_id if row["d"] == 1 else quote.verify_store_id
        bill = session.scalar(select(SettlementStatement).where(
            SettlementStatement.store_id == store_id, SettlementStatement.statement_month == MONTH,
            SettlementStatement.is_current.is_(True),
        ))
        _require(bool(bill) == row["published"], "A destination store's reviewed November bill status changed")
        cases.append(ReviewedDirection(row, order, coupon, verify, quote, bill))
        if bill is None:
            _require(not settlement._is_fee_result_locked(session, store_id=store_id, month=MONTH),
                     "The unpublished November store has financial protection")
            continue
        attachment = json.dumps({
            "approval_scope": SCOPE_SHA, "review": row, "reference_audit_run": scope["audit_run"],
            "original_statement": bill.statement_id, "version": bill.version_no,
            "close_evidence": close_evidence, "approval_reference": APPROVAL_REFERENCE,
        }, sort_keys=True, ensure_ascii=False).encode()
        attachment_sha = sha256(attachment).hexdigest()
        attachments[attachment_sha] = attachment
        manifest_rows.append({
            "case_id": f"dydata104-202611-{row['coupon']}-{row['d']}", "coupon_id": coupon.coupon_id,
            "order_id": order.order_id, "store_id": store_id, "fee_direction": row["d"],
            "original_statement_id": bill.statement_id, "original_statement_version": bill.version_no,
            "original_business_month": MONTH, "original_entry_id": None, "expected_fee_cent": 0,
            "corrected_fee_cent": row["fee"], "evidence_sha256": attachment_sha,
        })
    _require(len(manifest_rows) == 50, "Expected exactly 50 protected adjustment directions")
    regular, = [case for case in cases if case.bill is None]
    manifest = {"request_id": REQUEST_ID, "processing_month": PROCESSING_MONTH,
                "rows": manifest_rows, "schema_version": 1}
    preview = preview_monthly_fee_corrections(session, manifest, evidence=attachments)
    attestation = evidence_sha256({
        "approved_scope": SCOPE_SHA, "correction_preview": preview["preview_sha256"],
        "ordinary_november_fee": asdict(regular.quote), "close_evidence": close_evidence,
    })
    return cases, regular, manifest, attachments, preview, attestation


def _original_bills(session, *, ids=None):
    query = select(SettlementStatement).where(SettlementStatement.statement_month == MONTH,
        SettlementStatement.is_current.is_(True), _visible_billing_statement_condition(),
    ).order_by(SettlementStatement.statement_id)
    if ids is not None:
        query = query.where(SettlementStatement.statement_id.in_(ids))
    bills = [(bill.statement_id, bill.store_id, bill.version_no, bill.promotion_net_fee_cent,
              bill.management_net_fee_cent, bill.monthly_close_input_sha256) for bill in session.scalars(query)]
    ids = [bill[0] for bill in bills]
    entry = SettlementStatementEntry.__table__
    entries = [dict(row) for row in session.execute(select(entry).where(
        entry.c.statement_id.in_(ids),
    ).order_by(entry.c.statement_entry_id)).mappings()]
    return {
        "fingerprint": evidence_sha256({"bills": bills, "entries": entries}), "count": len(bills), "ids": ids,
        "promotion": sum(row[3] for row in bills), "management": sum(row[4] for row in bills),
    }


def _fee_tuple(row):
    return (row.coupon_id, row.order_id, row.fee_direction, row.original_business_month,
            row.qualifying_verify_id, row.sale_store_id, row.verify_store_id, row.source_amount_cent,
            row.fee_base_cent, row.fee_rate, row.fee_amount_cent, row.rule_version)


def _november_amounts(session):
    current = {(fee.coupon_id, fee.fee_direction): fee.fee_amount_cent for fee in session.scalars(
        select(SettlementFeeResult).join(SettlementFeeResultCurrent,
            SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
        ).where(SettlementFeeResult.original_business_month == MONTH, SettlementFeeResult.result_status == 1))}
    posted = defaultdict(int)
    for coupon, direction, fee in session.execute(select(SettlementStatementEntry.coupon_id,
            SettlementStatementEntry.fee_direction, SettlementStatementEntry.fee_amount_cent,
        ).join(SettlementStatement, SettlementStatement.statement_id == SettlementStatementEntry.statement_id)
        .where(SettlementStatement.statement_month == MONTH, SettlementStatement.is_current.is_(True),
               SettlementStatementEntry.original_business_month == MONTH, _visible_billing_statement_condition())):
        posted[coupon, direction] += fee
    totals = Counter()
    for (_, direction), value in {**current, **posted}.items():
        totals[direction] += value
    return {str(direction): totals[direction] for direction in (1, 2)}


def _readback(session, scope, *, compare_bills=True):
    batch = session.scalar(select(FinanceOperationAudit).where(FinanceOperationAudit.audit_id == REQUEST_ID))
    _require(batch is not None and batch.operation_type == BATCH_OPERATION and batch.result_status == 1
             and batch.before_snapshot["scope_sha256"] == SCOPE_SHA, "The authorized batch is not recorded")
    before = batch.before_snapshot
    after = batch.after_snapshot
    live = _original_bills(session, ids=before["original_bills"]["ids"])
    if compare_bills:
        _require(live == before["original_bills"], "November's previously issued bills differ from the recorded baseline")
    audited = list(session.execute(select(FinanceOperationAudit, SettlementFeeAdjustment, SettlementFeeResult)
        .join(SettlementFeeAdjustment, SettlementFeeAdjustment.adjustment_id == FinanceOperationAudit.target_id)
        .join(SettlementFeeResult, SettlementFeeResult.fee_result_id == SettlementFeeAdjustment.original_fee_result_id)
        .where(FinanceOperationAudit.request_id == REQUEST_ID, FinanceOperationAudit.operation_type == OPERATION,
               FinanceOperationAudit.result_status == 1)))
    expected = {(row["coupon"], row["d"]): row for row in scope["rows"] if row["published"]}
    supplements = Counter()
    for audit, adjustment, fee in audited:
        row = expected.pop((_key(adjustment.coupon_id), adjustment.fee_direction), None)
        _require(row is not None and _key(adjustment.order_id) == row["order"]
                 and adjustment.original_business_month == MONTH
                 and adjustment.adjustment_posting_month == PROCESSING_MONTH and adjustment.adjustment_type == 4
                 and adjustment.adjustment_fee_cent == row["fee"]
                 and _key(fee.qualifying_verify_id) == row["verify"] and fee.rule_version == row["rule"]
                 and fee.fee_amount_cent == row["fee"] and fee.source_amount_cent == row["receipt"]
                 and fee.fee_base_cent == row["base"] and fee.fee_rate == Decimal(row["rate"])
                 and fee.result_status == settlement.SUPERSEDED_FEE_RESULT
                 and audit.after_snapshot["approval_reference"] == APPROVAL_REFERENCE
                 and audit.after_snapshot["preview_sha256"] == after["correction_preview"],
                 "An approved correction's accounting month, evidence or amount changed")
        bill = session.scalar(select(SettlementStatement).where(
            SettlementStatement.statement_id == audit.after_snapshot["original_statement_id"],
            SettlementStatement.is_current.is_(True)))
        store_id = fee.sale_store_id if row["d"] == 1 else fee.verify_store_id
        _require(bill is not None and bill.store_id == store_id and bill.statement_month == MONTH
                 and bill.version_no == audit.after_snapshot["original_statement_version"],
                 "An adjustment does not lead back to its original current statement version")
        _require(session.scalar(select(SettlementFeeResultCurrent.id).where(
            SettlementFeeResultCurrent.coupon_id == fee.coupon_id,
            SettlementFeeResultCurrent.fee_direction == fee.fee_direction,
        ).limit(1)) is None, "A protected adjustment direction was also made current")
        supplements[adjustment.fee_direction] += adjustment.adjustment_fee_cent
    _require(not expected and len(audited) == 50 and supplements == {1: 47119, 2: 40918},
             "The 50 protected corrections did not reconcile")

    regular, = [row for row in scope["rows"] if not row["published"]]
    fee = session.scalar(select(SettlementFeeResult).join(SettlementFeeResultCurrent,
        SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
    ).where(SettlementFeeResult.fee_result_id == after["ordinary_result"]))
    _require(fee is not None and _key(fee.coupon_id) == regular["coupon"] and _key(fee.order_id) == regular["order"]
             and _key(fee.verify_store_id) == regular["verify_store"] and fee.qualifying_verify_id
             and _key(fee.qualifying_verify_id) == regular["verify"] and fee.calculation_run_id == REQUEST_ID
             and fee.original_business_month == MONTH and fee.fee_direction == 2
             and fee.result_status == 1 and fee.fee_amount_cent == 1610
             and fee.source_amount_cent == regular["receipt"] and fee.fee_base_cent == regular["base"],
             "The ordinary November management charge did not reconcile")
    ordinary_bill = session.scalar(select(SettlementStatement.statement_id).join(SettlementStatementEntry,
        SettlementStatementEntry.statement_id == SettlementStatement.statement_id,
    ).where(SettlementStatement.statement_month == MONTH, SettlementStatement.is_current.is_(True),
            SettlementStatementEntry.source_type == 1, SettlementStatementEntry.source_record_id == fee.fee_result_id))
    amounts = _november_amounts(session)
    total = {str(i): amounts[str(i)] + supplements[i] for i in (1, 2)}
    return {
        "request": REQUEST_ID, "attestation": after["attestation"], "coupons": 32, "directions": 51,
        "correction_rows": len(audited), "separate_december_cent": dict(supplements), "ordinary_november_cent": 1610,
        "ordinary_statement_id": ordinary_bill, "ordinary_store": fee.verify_store_id,
        "ordinary_result_id": fee.fee_result_id, "before_november_cents": before["november_cents"],
        "november_current_cents": amounts, "november_including_linked_corrections_cent": total,
        "remaining_gap_cents": {direction: scope["reference_each_cent"] - value for direction, value in total.items()},
        "original_bills": {field: value for field, value in live.items() if field != "ids"},
        "observed_at": session.scalar(select(func.now())).isoformat(),
    }


def _apply_in_transaction(session, scope, *, expected_attestation=None, rehearsal=False):
    _configure(session, writing=True)
    # Queue behind shared publication holders, so repeated readers cannot
    # continually overtake this bounded correction transaction.
    session.execute(text("SET LOCAL lock_timeout = '38s'"))
    session.execute(text("SET LOCAL statement_timeout = '42s'"))
    try:
        session.execute(select(func.pg_advisory_xact_lock(HEAVY_SYNC_CLAIM_LOCK_KEY)))
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", getattr(exc.orig, "pgcode", None)) != "55P03":
            raise
        raise WriterBusyError("Waiting behind the existing settlement publication writer") from exc
    session.execute(text("SET LOCAL lock_timeout = '2s'"))
    session.execute(text("SET LOCAL statement_timeout = '20s'"))
    _request_lock(session, REQUEST_ID)
    saved = session.scalar(select(FinanceOperationAudit).where(FinanceOperationAudit.audit_id == REQUEST_ID))
    if saved is not None:
        _require(not rehearsal and saved.after_snapshot["attestation"] == expected_attestation,
                 "This request already has a different or unreviewed receipt")
        return {"status": "already_committed", **_readback(session, scope)}
    sources = _resolve_sources(session, scope["rows"], lock=True)
    before = {"scope_sha256": SCOPE_SHA, "original_bills": _original_bills(session),
              "november_cents": _november_amounts(session)}
    with _receipt_reader(sources[2]):
        cases, regular, manifest, attachments, preview, attestation = _collect_plan(session, scope, sources)
        _require(rehearsal or attestation == expected_attestation, "Reviewed preview fingerprint changed")
        applied = apply_monthly_fee_corrections(session, manifest, evidence=attachments,
            expected_preview_sha256=preview["preview_sha256"], approved_by=APPROVER, approval_reference=APPROVAL_REFERENCE)
        _require(applied["adjustment_count"] == 50 and not applied["already_applied"],
                 "Unexpected independent correction count")
        written = settlement._materialize_dual_fee_direction(session, order=regular.order,
            coupon=regular.coupon, current=None, direction=regular.row["d"], calculation_run_id=REQUEST_ID,
            accounting_month=MONTH, monthly_verify=regular.verify)
        _require(written is True, "The ordinary November fee writer refused the exact uncovered direction")
    session.flush()
    ordinary = session.scalar(select(SettlementFeeResult).join(SettlementFeeResultCurrent,
        SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
    ).where(SettlementFeeResult.coupon_id == regular.coupon.coupon_id,
            SettlementFeeResult.fee_direction == regular.row["d"]))
    _require(ordinary is not None and _fee_tuple(ordinary) == _fee_tuple(regular.quote),
             "The ordinary November fee does not match the approved quote")
    session.add(FinanceOperationAudit(
        audit_id=REQUEST_ID, operation_type=BATCH_OPERATION, target_type="EXACT_COUPON_BATCH", target_id=MONTH,
        operator_id=APPROVER, operator_role=1, result_status=1, request_id=REQUEST_ID,
        request_payload_sha256=attestation, before_snapshot=before,
        after_snapshot={"attestation": attestation, "correction_preview": preview["preview_sha256"],
                        "ordinary_result": ordinary.fee_result_id, "approval_reference": APPROVAL_REFERENCE,
                        "approval_scope": scope, "close_evidence": sources[3], "exact_quote_directions": len(cases)},
    ))
    session.flush()
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    readback = _readback(session, scope)
    _require(readback["november_current_cents"] == {
        "1": before["november_cents"]["1"], "2": before["november_cents"]["2"] + 1610,
    }, "Unexpected change to November's normal accounting amounts")
    return {"status": "rolled_back_rehearsal" if rehearsal else "committed", **readback}


def _run(factory, scope, mode, attestation=None):
    if mode == "readback":
        with factory() as session:
            _configure(session)
            return {"status": "durable_readback", **_readback(session, scope)}
    if mode == "preview":
        with factory() as session:
            _configure(session)
            sources = _resolve_sources(session, scope["rows"])
            with _receipt_reader(sources[2]):
                cases, regular, _, _, preview, approved = _collect_plan(session, scope, sources)
            return {"status": "preview", "attestation": approved, "directions": len(cases),
                    "protected_preview": preview["preview_sha256"], "ordinary_november_cent": regular.quote.fee_amount_cent}
    _require(mode in ("rehearsal", "apply"), "Unsupported review operation")
    deadline = monotonic() + 165
    while True:
        try:
            with factory() as session:
                result = _apply_in_transaction(session, scope, expected_attestation=attestation, rehearsal=mode == "rehearsal")
                if mode == "rehearsal":
                    session.rollback()
                else:
                    session.commit()
                return result
        except WriterBusyError:
            if monotonic() >= deadline:
                raise
            sleep(3)


if __name__ == "__main__":
    signal.alarm(235)
    print(json.dumps({"november_reviewed_32": _run(get_session_factory(), _approved_scope(approved_fee_scope),
          approved_fee_operation, globals().get("approved_fee_attestation"))}, ensure_ascii=True))
