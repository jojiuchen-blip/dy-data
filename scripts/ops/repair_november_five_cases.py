"""Source-bound November repair for the four approved full refunds and one missed fee."""

from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
import signal
from time import monotonic, sleep
from unittest.mock import patch

from sqlalchemy import func, select, text

from apps.api.dy_api.dashboard_publications.lifecycle import PublicationError
from apps.api.dy_api.dashboard_publications.sources import assert_sources_ready, writer_lock_keys
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DataQualityIssue, DimStore, DouyinRefundEvent, FinanceOperationAudit, JobRun, RawDouyinOrder,
    RawDouyinOrderCoupon, RawDouyinRefundRecord, RawDouyinVerifyRecord, SettlementFeeAdjustment,
    SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement,
    SettlementStatementEntry,
)
from apps.worker import settlement
from apps.worker.account_qualification import frozen_version, qualified_sale_match
from apps.worker.collectors import refunds
from apps.worker.collectors.normalizers import data_items, first, source_datetime, text as source_text
from apps.worker.pipeline import build_douyin_client_from_env
from apps.worker.receipt_amounts import SubOrderReceipts, load_order_attributions
from apps.worker.repositories import finish_job_run, payload_fingerprint, start_job_run
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month
from src.dy_data.douyin_client import ORDER_QUERY_URL


MONTH = "2026-11"
APPROVED_TARGETS = "725d18503c3879523778c5120b2c4092c356a6405a74af65bb0c9c9c06fe6a2a"
APPROVAL_REFERENCE = "https://linear.app/keith-lim/issue/DYDATA-125#comment-768ebc00-61ef-498a-bc34-9a215e42ce6d"
OPERATION_ID = "dydata-125-november-five-evidence-v1"
REFUND_ISSUE = "dual_fee_refund_event_evidence_missing"
RECEIPT_ISSUE = "dual_fee_missing_coupon_amount"
EXPECTED_REFUND_RECEIPTS = (12800, 21190, 26700, 26800)


class ActiveWriterError(RuntimeError):
    pass


def audit_namespace():
    return load_report(audit_november_residual_coupons_source, "residual_evidence")


def load_report(source, name):
    scope = {"__name__": "existing_residual_evidence"}
    exec(compile(source, f"<{name}>", "exec"), scope)
    return scope


def encoded_digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode()).hexdigest()


def bound_source_context(session):
    close = session.get(SettlementMonthClose, MONTH)
    assert close is not None and not close.is_complete, "November must still have a partial receipt"
    job = session.get(JobRun, close.source_job_id)
    assert job is not None and job.status == "success", "November calculation did not finish"
    metadata = job.metadata_json or {}
    version = frozen_version(session, MONTH)
    assert version.version_id == close.qualification_version_id, "November qualification changed"
    assert metadata.get("calculation_input_sha256") == close.source_input_sha256, "November receipt changed"
    assert standalone_close_month(session, version.version_id) == MONTH, "Scoped November approval missing"
    evidence_version = metadata.get("store_evidence_version_id")
    assert evidence_version, "Store attribution evidence missing"
    session.info[APPROVAL_KEY] = MONTH
    session.info["monthly_store_evidence_version_id"] = evidence_version
    return close, version, job, evidence_version


def case_key(coupon_id):
    return sha256(f"november-residual:20261207:{coupon_id}".encode()).hexdigest()


def fetch_batch(session, job_id):
    issue = DataQualityIssue
    ids = session.execute(select(issue.coupon_id, issue.issue_type).where(
        issue.source_run_id == job_id, issue.severity == "error",
        issue.coupon_id.is_not(None), issue.issue_type.in_((REFUND_ISSUE, RECEIPT_ISSUE)),
    ).distinct()).all()
    relevant = {}
    for coupon_id, issue_type in ids:
        verify, uncertain = settlement._monthly_verify_for_close(session, coupon_id, MONTH)
        if (verify is None or uncertain is not None or verify.cancel_time is not None
                or settlement._business_month(verify.verify_time) != MONTH):
            continue
        assert coupon_id not in relevant, "A case has two materially different reasons"
        relevant[coupon_id] = (issue_type, verify)
    assert len(relevant) == 5 and encoded_digest(sorted(case_key(id_) for id_ in relevant)) == APPROVED_TARGETS, (
        "Current source does not match the five approved coupons"
    )
    return relevant


def current_statements(session, stores):
    return {
        row.store_id: row for row in session.scalars(select(SettlementStatement).where(
            SettlementStatement.statement_month == MONTH, SettlementStatement.is_current.is_(True),
            SettlementStatement.store_id.in_(tuple(stores)),
        ))
    }


def financial_state(session, coupon_id, order_id):
    fee, pointer = SettlementFeeResult, SettlementFeeResultCurrent
    prior = session.execute(select(fee.fee_result_id, fee.original_business_month, fee.fee_direction, fee.result_status,
        fee.fee_amount_cent, pointer.fee_result_id.is_not(None),
    ).outerjoin(pointer, pointer.fee_result_id == fee.fee_result_id).where(fee.coupon_id == coupon_id)).all()
    adjusted = session.scalar(select(SettlementFeeAdjustment.id).where(
        SettlementFeeAdjustment.coupon_id == coupon_id,
    ).limit(1)) is not None
    billed = session.scalar(select(SettlementStatementEntry.id).where(
        SettlementStatementEntry.coupon_id == coupon_id,
    ).limit(1)) is not None
    refund_ids = list(session.scalars(select(DouyinRefundEvent.refund_event_id).where(
        DouyinRefundEvent.order_id == order_id,
    ).order_by(DouyinRefundEvent.refund_event_id)))
    return {"fees": [list(row) for row in prior], "any_adjustment": adjusted, "any_formal_entry": billed,
            "refund_event_ids": refund_ids}


def raw_refund_proposal(session, helpers, client, *, order, coupon, verify, fresh, receipt):
    result = helpers["refund_detail"](session, client, order, coupon, fresh)
    proof_case = {"refund": result, "receipt": receipt, "verified_time": helpers["clock_text"](verify.verify_time)}
    assert helpers["verified_full_refund"](proof_case), "Full same-month refund proof has changed"
    raw_model = RawDouyinRefundRecord
    observed_rows = session.scalars(select(raw_model).where(raw_model.order_id == order.order_id)).all()
    matches = [(row, helpers["source_refund_rows"]([row.raw_payload], order.order_id, coupon.coupon_id))
               for row in observed_rows]
    raw, = [row for row, sources in matches if sources == result["official_matching_refunds"]]
    original_payload = raw.raw_payload
    stable_id = refunds._stable_refund_id(original_payload)
    assert stable_id == raw.source_record_key and raw.refund_id in (None, stable_id)
    assert payload_fingerprint(original_payload) == raw.payload_hash
    child, = original_payload["refund_info_list"]
    assert source_text(first(child, "certificate_id", "coupon_id")) == coupon.coupon_id
    assert raw.normalized_refund_status == settlement.SUCCESSFUL_REFUND
    assert raw.refund_amount_cent in (None, receipt["fresh_proven_receipt_cent"])
    completed = source_datetime(first(child, "complete_time", "refund_completed_at")) or raw.refund_completed_at
    assert completed is not None and settlement._business_month(completed) == MONTH
    assert raw.source_observed_at is not None and raw.source_observed_at >= completed
    new_amount = receipt["fresh_proven_receipt_cent"]
    assert new_amount == result["official_matching_refunds"][0]["amounts"]["user_refund_amount"]
    return {
        "id": stable_id,
        "child_id": source_text(child.get("refund_id")),
        "cent": new_amount,
        "occurred_at": completed,
        "source_observed_at": raw.source_observed_at,
        "payload_hash": raw.payload_hash,
        "raw_id": raw.id,
    }


def receipt_proposal(session, helpers, client, *, order, coupon, verify, fresh, fresh_coupon):
    item_id = source_text(first(fresh_coupon, "order_item_id", "item_id"))
    assert item_id and item_id == coupon.order_item_id
    assert source_text(first(fresh, "sku_id", "sku.sku_id", "sku_info.sku_id")) == order.sku_id
    attribution = load_order_attributions(session, (order.id,))[order.id]
    assert attribution.item_share_count(item_id) == 1
    receipts = SubOrderReceipts.from_payload(fresh)
    assert not receipts.corrupt and receipts.complete_total == 59800
    amount = receipts.unique[item_id]
    assert amount == 29900 and len(receipts.unique) == 2
    payload, ledger_status = helpers["get_upstream"](lambda: client._get_json(
        helpers["COUPON_LEDGER_URL"], {"certificate_ids": coupon.coupon_id},
    ))
    exact = [row for row in data_items(payload, "records", "ledger_records")
             if source_text(row.get("order_id")) == order.order_id
             and source_text(row.get("certificate_id")) == coupon.coupon_id
             and source_text(row.get("verify_id")) == verify.verify_id]
    assert ledger_status["status"] == "success" and exact and {first(row, "amount.pay") for row in exact} == {amount}
    payload, cert_status = helpers["get_upstream"](lambda: client.query_certificates(order_id=order.order_id))
    certs = data_items(payload, "certificates", "certificates_v2", "list")
    distinct_cert_ids = {source_text(first(row, "certificate_id", "coupon_id", "code")) for row in certs} - {None}
    return {"cent": amount, "coupon_order_item_id": item_id, "ledger_proof_rows": len(exact),
            "verified_certs_in_platform_query": len(distinct_cert_ids) if cert_status["status"] == "success" else None,
            "verified_certs_in_order_query": len(helpers["_coupon_rows"](fresh))}


def make_plan(session):
    helpers = audit_namespace()
    close, version, job, store_evidence = bound_source_context(session)
    targets = fetch_batch(session, job.job_id)
    client = build_douyin_client_from_env()
    client.timeout_seconds = 8
    client.retry_attempts = 1
    plan = []
    for coupon_id, (reason, verify) in sorted(targets.items()):
        coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == coupon_id))
        order = settlement._raw_order_for_coupon(session, coupon) if coupon is not None else None
        assert order is not None
        state = financial_state(session, coupon_id, order.order_id)
        assert not state["any_adjustment"] and not state["any_formal_entry"] and not state["refund_event_ids"]
        assert all(row[1] < MONTH and row[3] == settlement.SUPERSEDED_FEE_RESULT and not row[5] for row in state["fees"])
        sale = qualified_sale_match(session, version=version, order=order)
        mapping = settlement._find_poi_mapping(session, verify.poi_id)
        assert mapping is not None and session.get(DimStore, mapping.store_id) is not None
        statements = current_statements(session, {sale.store_id, mapping.store_id})
        payload, api = helpers["get_upstream"](lambda: client._get_json(ORDER_QUERY_URL, {
            "account_id": client.credentials.account_id, "order_id": order.order_id,
        }))
        assert api["status"] == "success"
        fresh, = [row for row in data_items(payload, "orders", "order_list", "list")
                  if source_text(row.get("order_id")) == order.order_id]
        fresh_coupon, = helpers["certificate_matches"](fresh, coupon_id)
        amount_proof = helpers["receipt_detail"](session, order, coupon, fresh, [fresh_coupon])
        if reason == REFUND_ISSUE:
            source = raw_refund_proposal(session, helpers, client, order=order, coupon=coupon, verify=verify,
                                         fresh=fresh, receipt=amount_proof)
            amount = source["cent"]
        else:
            assert order.order_id.endswith("817275")
            source = receipt_proposal(session, helpers, client, order=order, coupon=coupon, verify=verify,
                                      fresh=fresh, fresh_coupon=fresh_coupon)
            amount = source["cent"]
        rule = settlement._match_fee_rule(session, order.sku_id, settlement._business_date(verify.verify_time))
        assert rule is not None
        directions = [
            {"direction": direction, "store_id": store_id, "rate": str(rate),
             "positive_cent": settlement._commission_cent(amount, Decimal(rate)),
             "current_statement": statements[store_id].statement_id if store_id in statements else None,
             "current_statement_status": statements[store_id].statement_status if store_id in statements else None}
            for direction, store_id, rate in ((1, sale.store_id, rule.promotion_service_fee_rate),
                                               (2, mapping.store_id, rule.management_service_fee_rate))
        ]
        plan.append({
            "reason": reason, "case_key": case_key(coupon_id), "coupon_id": coupon_id, "order_id": order.order_id,
            "raw_coupon_id": coupon.id, "raw_order_id": order.id, "verify_id": verify.verify_id,
            "verify_time": verify.verify_time, "source": source,
            "rule_version": rule.rule_version, "directions": directions,
            "financial_state": state,
        })
    assert sorted(row["source"]["cent"] for row in plan if row["reason"] == REFUND_ISSUE) == list(EXPECTED_REFUND_RECEIPTS)
    receipt, = [row for row in plan if row["reason"] == RECEIPT_ISSUE]
    assert [row["positive_cent"] for row in receipt["directions"]] == [2990, 2990]
    result = {"month": MONTH, "operation": OPERATION_ID, "approval": APPROVAL_REFERENCE,
              "calculation": job.job_id, "inputs": close.source_input_sha256, "store_evidence": store_evidence, "cases": plan}
    return result


def summary(plan):
    return {
        "attestation": encoded_digest(plan), "approved_case_count": len(plan["cases"]),
        "calculation": plan["calculation"],
        "cases": [{"tail": row["order_id"][-6:], "reason": row["reason"], "cent": row["source"]["cent"],
                   "existing_fee_history": len(row["financial_state"]["fees"]),
                   "official_certificate_count": row["source"].get("verified_certs_in_platform_query"),
                   "direction_proofs": [{"direction": d["direction"], "already_issued": d["current_statement_status"],
                                         "amount_before_refund_cent": d["positive_cent"]} for d in row["directions"]]}
                  for row in plan["cases"]],
    }


def configure(session, *, write=False):
    session.autoflush = False
    if not write:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    session.execute(text("SET LOCAL statement_timeout = '28s'"))
    session.execute(text("SET LOCAL lock_timeout = '2s'"))
    session.execute(text("SET LOCAL idle_in_transaction_session_timeout = '30s'"))


def verify_plan_under_lock(session, plan):
    close, _, job, store_evidence = bound_source_context(session)
    assert (job.job_id, close.source_input_sha256, store_evidence) == (
        plan["calculation"], plan["inputs"], plan["store_evidence"],
    ), "Reviewed calculation changed"
    targets = fetch_batch(session, job.job_id)
    store_ids = sorted({direction["store_id"] for case in plan["cases"] for direction in case["directions"]})
    for case in plan["cases"]:
        coupon = session.get(RawDouyinOrderCoupon, case["raw_coupon_id"], with_for_update=True)
        order = session.get(RawDouyinOrder, case["raw_order_id"], with_for_update=True)
        verify = session.get(RawDouyinVerifyRecord, case["verify_id"], with_for_update=True)
        assert coupon is not None and order is not None and verify is not None
        assert (coupon.coupon_id, coupon.order_id, coupon.raw_order_id, order.order_id) == (
            case["coupon_id"], case["order_id"], order.id, case["order_id"],
        )
        assert targets[coupon.coupon_id] == (case["reason"], verify)
        assert verify.verify_time == case["verify_time"] and verify.cancel_time is None
        assert financial_state(session, coupon.coupon_id, order.order_id) == case["financial_state"]
        if case["reason"] == RECEIPT_ISSUE:
            source = case["source"]
            original = SubOrderReceipts.from_payload(order.raw_payload)
            assert not original.corrupt and original.complete_total == 59800 and len(original.unique) == 2
            assert coupon.order_item_id == source["coupon_order_item_id"]
            assert original.unique[coupon.order_item_id] == source["cent"]
            assert load_order_attributions(session, (order.id,))[order.id].item_share_count(coupon.order_item_id) == 1
    for store_id in store_ids:
        settlement._lock_settlement_slot(session, store_id, MONTH)
    assert not current_statements(session, store_ids), "A reviewed store slot already has a current statement"


def record_refund(session, case):
    source = case["source"]
    raw = session.get(RawDouyinRefundRecord, source["raw_id"], with_for_update=True)
    assert raw is not None and (raw.order_id, raw.source_record_key) == (case["order_id"], source["id"])
    assert raw.source_observed_at == source["source_observed_at"]
    assert raw.normalized_refund_status == settlement.SUCCESSFUL_REFUND
    assert payload_fingerprint(raw.raw_payload) == raw.payload_hash == source["payload_hash"]
    assert session.scalar(select(DouyinRefundEvent.id).where(
        DouyinRefundEvent.refund_event_id.in_((source["id"], source["child_id"])),
    ).limit(1)) is None, "A linked normalized refund already exists"
    refunds._upsert_refund_event(
        session, refund_event_id=source["id"], order_id=case["order_id"], coupon_id=case["coupon_id"],
        refund_type=2, refund_status=settlement.SUCCESSFUL_REFUND, refund_amount_cent=source["cent"],
        occurred_at=source["occurred_at"], source_run_id=OPERATION_ID, source_observed_at=source["source_observed_at"],
        payload_fingerprint=source["payload_hash"], observation_key=f"source:{source['payload_hash']}", raw_payload=raw.raw_payload,
    )


def persisted_results(session, plan, *, before_billing=False):
    fee_model = SettlementFeeResult
    pointer = SettlementFeeResultCurrent
    report = []
    for case in plan["cases"]:
        coupon_id, order_id = case["coupon_id"], case["order_id"]
        source = case["source"]
        is_refund = case["reason"] == REFUND_ISSUE
        events = list(session.scalars(select(DouyinRefundEvent).where(DouyinRefundEvent.order_id == order_id)))
        if is_refund:
            event, = events
            assert (event.refund_event_id, event.coupon_id, event.refund_type, event.refund_status,
                    event.refund_amount_cent, event.payload_fingerprint) == (
                source["id"], coupon_id, 2, settlement.SUCCESSFUL_REFUND, source["cent"], source["payload_hash"],
            ), "Persisted refund does not match evidence"
            assert event.occurred_at == datetime.fromisoformat(str(source["occurred_at"]))
        else:
            assert not events, "Unexpected refund for the recovered receipt"
        fees = list(session.scalars(select(fee_model).join(pointer, pointer.fee_result_id == fee_model.fee_result_id).where(
            fee_model.coupon_id == coupon_id,
        ).order_by(fee_model.fee_direction)))
        adjustments = list(session.scalars(select(SettlementFeeAdjustment).where(
            SettlementFeeAdjustment.coupon_id == coupon_id,
        ).order_by(SettlementFeeAdjustment.fee_direction)))
        assert len(fees) == 2 and len(adjustments) == (2 if is_refund else 0), "Unreconciled fee or adjustment count"
        state = financial_state(session, coupon_id, order_id)
        assert sorted(row for row in state["fees"] if row[1] != MONTH) == sorted(case["financial_state"]["fees"])
        if before_billing:
            assert not state["any_formal_entry"], "Formal statement entries changed during the repair"
        directions = []
        for fee, expected in zip(fees, case["directions"], strict=True):
            store_id = fee.sale_store_id if fee.fee_direction == settlement.PROMOTION_FEE else fee.verify_store_id
            assert (fee.fee_direction, store_id, fee.fee_amount_cent, fee.source_amount_cent, fee.fee_base_cent) == (
                expected["direction"], expected["store_id"], expected["positive_cent"], source["cent"], source["cent"],
            ), "Fee amount, basis or store diverged from evidence"
            assert (fee.order_id, fee.original_business_month, fee.rule_version, fee.qualifying_verify_id,
                    fee.result_status, fee.calculation_run_id) == (
                order_id, MONTH, case["rule_version"], case["verify_id"], settlement.ACTIVE_FEE_RESULT, OPERATION_ID,
            )
            assert fee.fee_rate == Decimal(expected["rate"]) and fee.refunded_amount_cent == 0
            reduction = 0
            if is_refund:
                adjustment = adjustments[fee.fee_direction - 1]
                assert (adjustment.fee_direction, adjustment.original_fee_result_id, adjustment.refund_event_id,
                        adjustment.original_business_month, adjustment.adjustment_posting_month, adjustment.adjustment_type,
                        adjustment.adjustment_base_cent, adjustment.adjustment_fee_cent) == (
                    fee.fee_direction, fee.fee_result_id, source["id"], MONTH, MONTH, 2,
                    -source["cent"], -expected["positive_cent"],
                ), "A full refund did not reverse the November fee"
                reduction = adjustment.adjustment_fee_cent
            directions.append({"direction": fee.fee_direction, "rate": str(fee.fee_rate),
                               "gross_cent": fee.fee_amount_cent, "refund_cent": reduction,
                               "net_cent": fee.fee_amount_cent + reduction})
        report.append({"tail": order_id[-6:], "reason": case["reason"], "receipt_cent": source["cent"], "fees": directions})
    return report


def apply_repair(session, plan):
    verify_plan_under_lock(session, plan)
    digest = encoded_digest(plan)
    assert session.get(JobRun, OPERATION_ID) is None, "An earlier repair job has no completion audit"
    start_job_run(session, OPERATION_ID, "november_reviewed_fee_evidence", metadata_json={
        "business_month": MONTH, "approval_reference": APPROVAL_REFERENCE, "plan_sha256": digest,
    })
    for case in plan["cases"]:
        if case["reason"] == REFUND_ISSUE:
            record_refund(session, case)
    receipt, = [case for case in plan["cases"] if case["reason"] == RECEIPT_ISSUE]
    original = settlement._direction_source_amount

    def approved_receipt(session, order, coupon, verify):
        if (coupon.coupon_id, order.order_id, verify.verify_id if verify is not None else None) == (
            receipt["coupon_id"], receipt["order_id"], receipt["verify_id"],
        ):
            return receipt["source"]["cent"]
        return original(session, order, coupon, verify)

    with patch.object(settlement, "_direction_source_amount", approved_receipt):
        stats = settlement.rebuild_dual_fee_results(session, calculation_run_id=OPERATION_ID,
            coupon_ids=tuple(case["coupon_id"] for case in plan["cases"]), accounting_month=MONTH)
    assert (stats.result_count, stats.adjustment_count, stats.blocked_count) == (10, 8, 0), (
        f"Unexpected scoped fee calculation counts: {stats.result_count}, {stats.adjustment_count}, {stats.blocked_count}"
    )
    finish_job_run(session, OPERATION_ID, status="success", success_count=5)
    case_results = persisted_results(session, plan, before_billing=True)
    session.add(FinanceOperationAudit(
        audit_id=OPERATION_ID, operation_type="NOVEMBER_FIVE_REVIEWED_FEE_EVIDENCE", target_type="EXACT_COUPON_BATCH",
        target_id=MONTH, operator_id="codex-dydata-125-approved", operator_role=1,
        before_snapshot={"approved_case_count": 5, "plan_sha256": digest},
        after_snapshot={"plan": json.loads(json.dumps(plan, default=str)), "verified_results": case_results},
        result_status=1, request_id=OPERATION_ID, idempotency_key_hash=encoded_digest(OPERATION_ID), request_payload_sha256=digest,
    ))
    session.flush()
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert persisted_results(session, plan, before_billing=True) == case_results
    assert not (session.new or session.dirty or session.deleted)


def saved_plan(session):
    audit = session.scalar(select(FinanceOperationAudit).where(FinanceOperationAudit.audit_id == OPERATION_ID))
    if audit is None:
        return None
    assert audit.result_status == 1 and audit.target_id == MONTH
    plan = audit.after_snapshot["plan"]
    assert encoded_digest(plan) == audit.request_payload_sha256
    assert encoded_digest(sorted(case_key(case["coupon_id"]) for case in plan["cases"])) == APPROVED_TARGETS
    return plan


def readback(session, plan):
    job = session.get(JobRun, OPERATION_ID)
    assert job is not None and job.status == "success" and job.success_count == 5 and job.failed_count == 0
    cases = persisted_results(session, plan)
    repaired = {(case["coupon_id"], case["order_id"], case["reason"]) for case in plan["cases"]}
    preview = load_report(preview_verified_november_posting_source, "verified_amount_preview")["preview"]
    confirmations = load_report(audit_november_sku_release_source, "store_confirmations")["confirmation_state"]
    eligible = preview(session, approved_repairs=repaired)
    page = confirmations(session, MONTH)
    assert eligible["currently_issued"] == page["issued_stores"]
    return {"status": "persisted", "attestation": encoded_digest(plan), "cases": cases,
            "refunded_coupons": sum(case["reason"] == REFUND_ISSUE for case in cases),
            "fee_results": sum(len(case["fees"]) for case in cases), "refund_adjustments": 8,
            "eligible": eligible, "page": page}


def apply_when_ready(factory, plan):
    deadline = monotonic() + 210
    while True:
        try:
            with factory.begin() as session:
                configure(session, write=True)
                for lock_key in sorted(writer_lock_keys()):
                    if not session.scalar(select(func.pg_try_advisory_xact_lock(lock_key))):
                        raise ActiveWriterError("Source writer claim lock is busy")
                try:
                    assert_sources_ready(session)
                except PublicationError as error:
                    if error.code != "PUBLICATION_SOURCE_BUSY":
                        raise
                    raise ActiveWriterError("Source job remains active") from error
                existing = saved_plan(session)
                if existing is None:
                    apply_repair(session, plan)
                else:
                    assert encoded_digest(existing) == repair_attestation
            return
        except ActiveWriterError:
            if monotonic() >= deadline:
                with factory() as session:
                    configure(session)
                    jobs = session.execute(select(JobRun.job_name, JobRun.job_kind, JobRun.status,
                        JobRun.current_stage, JobRun.started_at, JobRun.next_retry_at, JobRun.heartbeat_at,
                    ).where(JobRun.status.in_(("running", "retry_wait"))).order_by(JobRun.started_at.desc()).limit(8)).all()
                    print(json.dumps({"november_five_case_repair": {
                        "status": "source_busy", "active_jobs": [dict(job._mapping) for job in jobs],
                    }}, default=str, ensure_ascii=True))
                raise
            sleep(8)


def main():
    signal.alarm(325)
    factory = get_session_factory()
    assert factory is not None
    if repair_mode == "apply":
        with factory() as session:
            configure(session)
            existing = saved_plan(session)
            plan = existing or make_plan(session)
            assert encoded_digest(plan) == repair_attestation, "Approved evidence digest changed"
            assert not (session.new or session.dirty or session.deleted)
        if existing is None:
            apply_when_ready(factory, plan)
    with factory() as session:
        configure(session)
        if repair_mode == "preview":
            result = summary(make_plan(session))
        else:
            assert repair_mode in ("apply", "readback")
            plan = saved_plan(session)
            assert plan is not None, "No committed five-case repair"
            result = readback(session, plan)
        assert not (session.new or session.dirty or session.deleted)
    print(json.dumps({"november_five_case_repair": result}, ensure_ascii=True))
    signal.alarm(0)


if __name__ == "__main__":
    main()
