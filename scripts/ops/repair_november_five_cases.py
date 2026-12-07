"""Source-bound November repair for the four approved full refunds and one missed fee."""

from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
import signal

from sqlalchemy import and_, or_, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DataQualityIssue, DimStore, DouyinRefundEvent, FinanceOperationAudit, JobRun, RawDouyinOrderCoupon,
    RawDouyinRefundRecord, SettlementFeeAdjustment, SettlementFeeResult, SettlementFeeResultCurrent,
    SettlementMonthClose, SettlementStatement, SettlementStatementEntry,
)
from apps.worker import settlement
from apps.worker.account_qualification import frozen_version, qualified_sale_match
from apps.worker.collectors import refunds
from apps.worker.collectors.normalizers import data_items, first, source_datetime, text as source_text
from apps.worker.pipeline import build_douyin_client_from_env
from apps.worker.receipt_amounts import SubOrderReceipts, load_order_attributions, parse_receipt_amount_cent
from apps.worker.repositories import payload_fingerprint
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month
from src.dy_data.douyin_client import ORDER_QUERY_URL


MONTH = "2026-11"
APPROVED_TARGETS = "725d18503c3879523778c5120b2c4092c356a6405a74af65bb0c9c9c06fe6a2a"
APPROVAL_REFERENCE = "https://linear.app/keith-lim/issue/DYDATA-125#comment-768ebc00-61ef-498a-bc34-9a215e42ce6d"
OPERATION_ID = "dydata-125-november-five-evidence-v1"
REFUND_ISSUE = "dual_fee_refund_event_evidence_missing"
RECEIPT_ISSUE = "dual_fee_missing_coupon_amount"
EXPECTED_REFUND_RECEIPTS = (12800, 21190, 26700, 26800)


def audit_namespace():
    scope = {"__name__": "existing_residual_evidence"}
    exec(compile(audit_november_residual_coupons_source, "<residual-evidence>", "exec"), scope)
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


def main():
    signal.alarm(175)
    assert repair_mode == "preview", "Economic mutation requires the audited write path"
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '24s'"))
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        result = summary(make_plan(session))
        assert not (session.new or session.dirty or session.deleted)
    print(json.dumps({"november_five_case_repair": result}, ensure_ascii=True))
    signal.alarm(0)


if __name__ == "__main__":
    main()
