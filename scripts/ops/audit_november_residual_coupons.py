"""Targeted source and posting-scope review for the sixteen non-regional November coupons."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import timedelta
from functools import lru_cache
from hashlib import sha256
import json
import re
import signal
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import and_, func, or_, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DataQualityIssue, DimStore, JobRun, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinRefundRecord,
    SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement,
    SettlementStatementEntry,
)
from apps.worker import monthly_close_scope as scope_rules, settlement
from apps.worker.account_qualification import (
    AccountQualificationError, _candidate_store_ids, _frozen_name_candidates, _frozen_roster_index,
    _qualified_merchant_records, _store_evidence, frozen_version, qualified_sale_match,
)
from apps.worker.collectors.normalizers import data_items, first, source_datetime, text as source_text
from apps.worker.collectors.orders import (
    ORDER_SALE_ROLE_PATHS, _coupon_rows, order_douyin_id_source, order_owner_account_source, order_sale_channel_source,
)
from apps.worker.missing_fee_repair import NewFeeQuote, NewFeeQuoteError
from apps.worker.pipeline import build_douyin_client_from_env
from apps.worker.receipt_amounts import SubOrderReceipts, load_order_attributions, parse_receipt_amount_cent, resolve_coupon_receipt_cent
from apps.worker.sale_identity import SaleIdentityError, order_seller
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month
from src.dy_data.douyin_client import ORDER_QUERY_URL


MONTH = "2026-11"
SELLER_ISSUE = "dual_fee_monthend_account_qualification"
SELLER_REASONS = {"qualification_name_multiple_accounts", "qualification_sale_name_unmatched"}
FINANCIAL_ISSUES = {"dual_fee_refund_event_evidence_missing", "dual_fee_missing_coupon_amount"}
REFUND_DETAIL_URL = "https://open.douyin.com/goodlife/v1/akte/after_sale/order_detail/get/"
COUPON_LEDGER_URL = "https://open.douyin.com/goodlife/v1/settle/ledger/query_record_by_cert/"


def day(value):
    return settlement._business_date(value).isoformat() if value else None


def clock_text(value):
    return settlement._as_utc(value).astimezone(settlement.SHANGHAI).isoformat() if value else None


def account_match(session, version, order):
    try:
        result = qualified_sale_match(session, version=version, order=order)
    except AccountQualificationError as exc:
        return {"result": str(exc), "scoped_store_count": len(exc.candidate_store_ids or ()),
                "proven_seller": exc.verified_seller is not None}
    return {"result": "qualified", "scoped_store_count": 1, "proven_seller": result.verified_seller is not None,
            "store_id": result.store_id}


def get_upstream(operation):
    try:
        return operation(), {"status": "success"}
    except Exception as exc:
        match = re.search(r"(?:error_code|err_no|HTTP)\s*[:= ]+['\"]?(\d+)", str(exc))
        return {}, {"status": "error", "error_type": type(exc).__name__, "upstream_code": match.group(1) if match else None}


def fresh_order_view(order, payload):
    return SimpleNamespace(
        raw_payload=payload, order_id=order.order_id, id=order.id,
        owner_douyin_uid=order_douyin_id_source(payload)[1], owner_account_id=source_text(order_owner_account_source(payload)[1]),
        owner_account_name=source_text(first(payload, "owner_account_name", "sale_info.transfer_nickName",
            "sale_info.transfer_nickname", "order_sale_info.transfer_nickName", "order_sale_info.transfer_nickname")),
        pay_time=order.pay_time, sale_time=order.sale_time, sale_role=source_text(first(payload, *ORDER_SALE_ROLE_PATHS)),
    )


def certificate_matches(order_payload, coupon_id):
    return [item for item in _coupon_rows(order_payload)
            if source_text(first(item, "coupon_id", "certificate_id", "code")) == coupon_id]


def receipt_detail(session, order, coupon, fresh, fresh_coupons):
    payment = {
        "current_receipt_cent": resolve_coupon_receipt_cent(session, order, coupon),
        "order_pay_cent": order.order_paid_amount_cent,
        "coupon_count": len(list(session.scalars(select(RawDouyinOrderCoupon.coupon_id).where(
            RawDouyinOrderCoupon.raw_order_id == order.id,
        )))),
        "known_order_receipt_field": parse_receipt_amount_cent((order.raw_payload or {}).get("receipt_amount")),
        "known_coupon_receipt_field": parse_receipt_amount_cent((coupon.raw_payload or {}).get("receipt_amount")),
    }
    if len(fresh_coupons) == 1:
        matched = fresh_coupons[0]
        metadata = load_order_attributions(session, (order.id,))[order.id]
        raw_view = SimpleNamespace(raw_payload=matched,
            order_item_id=source_text(first(matched, "order_item_id", "item_id")) or coupon.order_item_id)
        if metadata.coupon_count == len(_coupon_rows(fresh)):
            payment["fresh_proven_receipt_cent"] = resolve_coupon_receipt_cent(
                session, fresh_order_view(order, fresh), raw_view, attribution=metadata,
            )
        payment["fresh_order_receipt_field"] = parse_receipt_amount_cent(fresh.get("receipt_amount"))
        payment["fresh_coupon_receipt_field"] = parse_receipt_amount_cent(matched.get("receipt_amount"))
        payment["fresh_suborder_count"] = len(fresh.get("sub_order_amount_infos") or [])
        payment["fresh_order_quantity"] = parse_receipt_amount_cent(fresh.get("count"))
        payment["fresh_order_certificate_count"] = len(_coupon_rows(fresh))
        sub_receipts = SubOrderReceipts.from_payload(fresh)
        payment["fresh_suborder_complete_total_cent"] = sub_receipts.complete_total
        payment["fresh_suborder_has_conflict"] = sub_receipts.corrupt
        payment["fresh_suborder_unusable_count"] = len(sub_receipts.unusable)
        payment["certificate_order_item_id_present"] = raw_view.order_item_id is not None
        payment["receipt_for_cert_item_cent"] = sub_receipts.unique.get(raw_view.order_item_id)
        payment["suborder_receipts_cent"] = sorted(sub_receipts.unique.values())
        payment["fresh_coupon_refund_amount"] = matched.get("refund_amount")
        payment["fresh_coupon_refund_time"] = clock_text(source_datetime(matched.get("refund_time")))
        payment["fresh_coupon_status"] = source_text(first(matched, "item_status", "coupon_status", "certificate_status"))
    return payment


def source_refund_rows(payloads, order_id, coupon_id):
    output = {}
    for parent in payloads:
        parent_order = source_text(first(parent, "order_id", "order.order_id", "trade_order_id"))
        if parent_order and parent_order != order_id:
            continue
        if not isinstance(parent.get("refund_info_list"), list):
            continue
        for child in parent["refund_info_list"]:
            if not isinstance(child, dict) or source_text(first(child, "certificate_id", "coupon_id")) != coupon_id:
                continue
            reference = source_text(first(child, "refund_id")) or source_text(first(parent, "after_sale_id"))
            row = {
                "has_refund_id": source_text(first(child, "refund_id")) is not None,
                "parent_order_matches": parent_order == order_id,
                "parent_status": source_text(parent.get("status")),
                "child_status": source_text(child.get("refund_status")),
                "completed_at": clock_text(source_datetime(first(child, "complete_time", "refund_completed_at"))),
                "parent_completed_at": clock_text(source_datetime(first(parent, "complete_time", "refund_completed_at"))),
                "amounts": {key: child[key] for key in ("real_refund_amount", "user_refund_amount",
                    "total_refund_amount", "refund_amount", "market_refund_amount", "platform_market_refund_amount",
                    "deduct_fee_amount", "user_deduct_fee_amount", "merchant_deduct_fee_amount") if child.get(key) is not None},
                "has_times_card_items": bool(child.get("times_card_refund_info_list")),
            }
            output[(reference, row["child_status"], row["completed_at"])] = row
    return list(output.values())


def refund_detail(session, client, order, coupon, fresh):
    raw_refunds = session.scalars(select(RawDouyinRefundRecord).where(RawDouyinRefundRecord.order_id == order.order_id)).all()
    recorded = settlement._resolved_refund_events(session, coupon=coupon)
    payload, api = get_upstream(lambda: client._get_json(REFUND_DETAIL_URL, {
        "account_id": client.credentials.account_id, "order_id": order.order_id, "certificate_id": coupon.coupon_id,
    }))
    parents = data_items(payload, "after_sale_order_list")
    coupon_raw = coupon.raw_payload or {}
    return {
        "api": api, "official_sale_orders": len(parents),
        "official_matching_refunds": source_refund_rows(parents, order.order_id, coupon.coupon_id),
        "stored_raw_parents": len(raw_refunds),
        "stored_raw_matching_refunds": source_refund_rows([r.raw_payload for r in raw_refunds], order.order_id, coupon.coupon_id),
        "local_refund_snapshot_cent": settlement._coupon_refunded_amount(coupon),
        "local_refund_snapshot_time": clock_text(source_datetime(first(coupon_raw, "refund_time", "coupon_refund_time"))),
        "stored_success_events": [{"amount_cent": r.refund_amount_cent, "refund_type": r.refund_type,
                                   "occurred_at": clock_text(r.occurred_at)} for r in recorded],
        "order_status": settlement._dual_order_status(order),
        "fresh_certificate_count": len(certificate_matches(fresh, coupon.coupon_id)) if fresh else None,
    }


def seller_sources(session, version, order, fresh, root_account_id):
    observed = order.raw_payload or {}
    fresh_view = fresh_order_view(order, fresh) if fresh else None
    freshest = fresh or observed
    references = {
        "room": source_text(freshest.get("room_id")),
        "content": source_text(first(freshest, "order_sale_info.aweme_id", "sale_info.aweme_id")),
    }
    roster = _frozen_roster_index(session, version)[3]
    try:
        candidates = _frozen_name_candidates(session, version=version, order=order, allow_conflicting_names=True)
    except AccountQualificationError:
        candidates = []
    identities = defaultdict(list)
    for row in candidates:
        identities[(row.get("account_id"), row.get("douyin_id"))].append(row)
    possibilities = []
    saved_store_mapping = _store_evidence(session, version)
    for identity_rows in identities.values():
        try:
            eligible = _qualified_merchant_records(identity_rows)
            stores = _candidate_store_ids(session, eligible, evidence=saved_store_mapping)
        except AccountQualificationError as exc:
            label, stores = str(exc), exc.candidate_store_ids or frozenset()
        else:
            label = "qualified" if len(stores) == 1 else "multiple_stores"
        possibilities.append({"roles": sorted({row["account_type"] for row in identity_rows}),
                              "states": sorted({row["binding_status"] for row in identity_rows}),
                              "eligibility": label, "stores": sorted(stores)})
    transfer_uid = source_text(first(freshest, "order_sale_info.transfer_uid", "sale_info.transfer_uid"))
    merchant_id = source_text(first(freshest, "merchant_info.account_id"))
    result = {
        "local_match": account_match(session, version, order),
        "fresh_match": account_match(session, version, fresh_view) if fresh_view is not None else None,
        "sale_role": order.sale_role, "fresh_role": fresh_view.sale_role if fresh_view else None,
        "fresh_stable_douyin_id_present": bool(fresh_view and fresh_view.owner_douyin_uid),
        "fresh_transfer_uid_present": bool(fresh and first(fresh, "order_sale_info.transfer_uid", "sale_info.transfer_uid")),
        "local_stable_douyin_id_present": bool(order.owner_douyin_uid),
        "frozen_name_accounts": len({(row.get("account_id"), row.get("douyin_id")) for row in candidates}),
        "frozen_account_candidates": possibilities,
        "transfer_uid_is_placeholder": transfer_uid in (None, "0", "-1"),
        "transfer_uid_matches_platform_root": bool(transfer_uid and transfer_uid == root_account_id),
        "transfer_uid_matches_order_merchant": bool(transfer_uid and transfer_uid == merchant_id),
        "transfer_uid_matches_candidate_account_id": sum(bool(transfer_uid and key[0] == transfer_uid) for key in identities),
    }
    sale = settlement._first_datetime(order.pay_time, order.sale_time)
    for ref, identifier in references.items():
        if not identifier or identifier == "0" or sale is None:
            result[ref] = {"reference_present": False}
            continue
        model = RawDouyinOrder
        if ref == "room":
            exact_reference = model.raw_payload["room_id"].as_string() == identifier
        else:
            exact_reference = or_(model.raw_payload[("order_sale_info", "aweme_id")].as_string() == identifier,
                                  model.raw_payload[("sale_info", "aweme_id")].as_string() == identifier)
        rows = session.scalars(select(model).where(exact_reference,
            model.order_id != order.order_id, model.owner_douyin_uid.is_not(None),
            func.coalesce(model.pay_time, model.sale_time) >= sale - timedelta(days=1),
            func.coalesce(model.pay_time, model.sale_time) < sale + timedelta(days=1),
        ).limit(201)).all()
        handles = set()
        for peer in rows:
            try:
                seller = order_seller(peer)
            except SaleIdentityError:
                continue
            if seller is not None:
                handles.add(seller.douyin_id)
        result[ref] = {"reference_present": True, "peer_orders_with_id": len(rows), "verified_peer_handles": len(handles),
                      "peer_handles_in_month_end_roster": len(handles & roster.keys()), "peer_check_truncated": len(rows) == 201}
    return result


def verified_full_refund(case):
    refunds = case["refund"]["official_matching_refunds"]
    amount = case["receipt"].get("fresh_proven_receipt_cent")
    if len(refunds) != 1 or not amount:
        return False
    row, = refunds
    completed = row["completed_at"] or row["parent_completed_at"]
    return bool(row["parent_order_matches"] and row["has_refund_id"] and not row["has_times_card_items"]
                and row["parent_status"] == "50" and row["child_status"] == "500"
                and completed and completed[:7] == MONTH and completed >= case["verified_time"]
                and case["receipt"].get("fresh_coupon_status") == "301"
                and row["amounts"].get("deduct_fee_amount") == 0
                and row["amounts"].get("user_refund_amount") == amount)


def count_verified_new_stores(session, scope):
    candidate_scope = replace(scope, verified_amounts_approval_id="read-only-refund-evidence-preview")
    source = settlement._sparse_authority_source((MONTH,), monthly_scope=candidate_scope)
    existing = select(SettlementStatement.store_id).where(SettlementStatement.statement_month == MONTH)
    totals = session.execute(select(source.c.store_id, source.c.fee_direction, func.sum(source.c.fee_amount_cent)).join(
        DimStore, DimStore.store_id == source.c.store_id,
    ).where(~source.c.store_id.in_(existing)).group_by(source.c.store_id, source.c.fee_direction))
    return len({store for store, _direction, fee_amount in totals if fee_amount})


def audit(session):
    close = session.get(SettlementMonthClose, MONTH)
    assert close is not None
    version = frozen_version(session, MONTH)
    job = session.get(JobRun, close.source_job_id)
    metadata = job.metadata_json or {}
    assert metadata.get("calculation_input_sha256") == close.source_input_sha256
    assert standalone_close_month(session, version.version_id) == MONTH
    session.info[APPROVAL_KEY] = MONTH
    session.info["monthly_store_evidence_version_id"] = metadata["store_evidence_version_id"]

    issues = list(session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == close.source_job_id, DataQualityIssue.severity == "error",
        or_(DataQualityIssue.issue_type.in_(FINANCIAL_ISSUES), and_(DataQualityIssue.issue_type == SELLER_ISSUE,
            DataQualityIssue.raw_context_json["reason_code"].as_string().in_(SELLER_REASONS))),
    )))
    by_coupon = defaultdict(list)
    for issue in issues:
        if issue.coupon_id:
            by_coupon[issue.coupon_id].append(issue)
    cohort = {}
    skipped = Counter()
    for coupon_id, grouped in by_coupon.items():
        verify, uncertain = settlement._monthly_verify_for_close(session, coupon_id, MONTH)
        if verify is None or uncertain is not None or settlement._business_month(verify.verify_time) != MONTH:
            skipped["not_effective_in_month"] += 1
            continue
        if verify.cancel_time is not None and settlement._business_month(verify.cancel_time) == MONTH:
            skipped["withdrawn_in_month"] += 1
            continue
        result, current = SettlementFeeResult, SettlementFeeResultCurrent
        existing = session.scalar(select(result.fee_result_id).join(current, current.fee_result_id == result.fee_result_id).where(
            result.coupon_id == coupon_id, result.original_business_month == MONTH, result.result_status == settlement.ACTIVE_FEE_RESULT,
        ).limit(1))
        entry, statement = SettlementStatementEntry, SettlementStatement
        bill = session.scalar(select(entry.statement_entry_id).join(statement, statement.statement_id == entry.statement_id).where(
            statement.is_current.is_(True), statement.statement_month == MONTH, entry.source_type == 1,
            entry.coupon_id == coupon_id, entry.original_business_month == MONTH,
        ).limit(1))
        if existing or bill:
            skipped["existing_monthly_fee_or_bill"] += 1
            continue
        coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == coupon_id))
        order = settlement._raw_order_for_coupon(session, coupon) if coupon is not None else None
        if order is None:
            skipped["unlinked_original_order"] += 1
            continue
        cohort[coupon_id] = (grouped, coupon, order, verify)

    locate = lru_cache(maxsize=None)(scope_rules._exact_issue_stores)
    all_coupons = settlement.select_coupon_ids_by_verify_business_month(session, MONTH, monthly=True)
    args = dict(month=MONTH, calculation_run_id=job.job_id, qualification_version_id=version.version_id, coupon_ids=all_coupons)
    original_confirmation = scope_rules._is_confirmed_exclusion
    with patch.object(scope_rules, "_exact_issue_stores", locate):
        baseline = scope_rules.inspect_month_close_scope(session, **args)
        with patch.object(scope_rules, "_is_confirmed_exclusion",
                          lambda issue: issue.coupon_id in cohort or original_confirmation(issue)):
            sensitivity = scope_rules.inspect_month_close_scope(session, **args)
        preview_context = {"__name__": "november_verified_preview"}
        exec(compile(verified_preview_source, "<verified-amount-read-only-preview>", "exec"), preview_context)
        verified_preview = preview_context["preview"](session)

    client = build_douyin_client_from_env()
    client.timeout_seconds = 8
    client.retry_attempts = 1

    @lru_cache(maxsize=32)
    def fetch_order(order_id):
        payload, status = get_upstream(lambda: client._get_json(ORDER_QUERY_URL, {
            "account_id": client.credentials.account_id, "order_id": order_id,
        }))
        matching = [order for order in data_items(payload, "orders", "order_list", "list")
                    if source_text(order.get("order_id")) == order_id]
        status["exact_order_count"] = len(matching)
        return (matching[0] if len(matching) == 1 else {}), status

    cases = []
    direct_stores = set()
    net_zero_refunds = set()
    for _, (grouped, coupon, order, verify) in sorted(cohort.items(), key=lambda item:(item[1][3].verify_time, item[1][2].order_id)):
        fresh, order_api = fetch_order(order.order_id)
        match_cert = certificate_matches(fresh, coupon.coupon_id)
        reasons = sorted({(issue.raw_context_json or {}).get("reason_code") or issue.issue_type for issue in grouped})
        affected = defaultdict(set)
        for issue in grouped:
            raw = issue.raw_context_json or {}
            direction = raw.get("fee_direction")
            if direction in (1, 2):
                affected[direction].update(locate(session, coupon.coupon_id, direction, month=MONTH, verify_id=raw.get("verify_id")) or ())
        direct_stores.update(store for stores in affected.values() for store in stores)
        rule = settlement._match_fee_rule(session, order.sku_id, settlement._business_date(verify.verify_time))
        case = {
            "key": sha256(f"november-residual:20261207:{coupon.coupon_id}".encode()).hexdigest(),
            "order_tail": order.order_id[-6:], "paid_day": day(order.pay_time or order.sale_time), "verified_time": clock_text(verify.verify_time),
            "channel": order.sale_channel_normalized or order_sale_channel_source(order.raw_payload or {}),
            "sku_promotion_rate": str(rule.promotion_service_fee_rate) if rule is not None else None,
            "reasons": reasons, "order_api": order_api,
            "issue_store_counts": {direction: len(stores) for direction, stores in affected.items()},
        }
        if SELLER_REASONS.intersection(reasons):
            case["seller"] = seller_sources(session, version, order, fresh, client.credentials.account_id)
        if FINANCIAL_ISSUES.intersection(reasons):
            case["receipt"] = receipt_detail(session, order, coupon, fresh, match_cert)
            if "dual_fee_refund_event_evidence_missing" in reasons:
                case["refund"] = refund_detail(session, client, order, coupon, fresh)
                if verified_full_refund(case):
                    net_zero_refunds.add(coupon.coupon_id)
                    case["refund"]["november_net_fee_zero_proven"] = True
            else:
                payload, status = get_upstream(lambda: client.query_certificates(order_id=order.order_id))
                certs = data_items(payload, "certificates", "certificates_v2", "list")
                same = [record for record in certs
                        if source_text(first(record, "coupon_id", "certificate_id", "code")) == coupon.coupon_id]
                status["exact_certificate_count"] = len(same)
                status["official_receipt_amount_fields"] = [
                    {name: first(row, name) for name in ("receipt_amount", "amount.receipt_amount")
                     if first(row, name) is not None} for row in same
                ]
                status["item_link_fields"] = [
                    {name: {"present": bool(first(row, name)),
                            "matches_order_coupon_item": bool(coupon.order_item_id and source_text(first(row, name)) == coupon.order_item_id)}
                     for name in ("order_item_id", "sub_order_id")} for row in same
                ]
                case["certificate_api"] = status
                ledger_payload, ledger_api = get_upstream(lambda: client._get_json(COUPON_LEDGER_URL, {"certificate_ids": coupon.coupon_id}))
                ledger = data_items(ledger_payload, "records", "ledger_records")
                ledger_api["total_rows"] = len(ledger)
                ledger_api["exact_rows"] = [
                    {name: row.get(name) for name in ("status", "amount", "fund_amount")} for row in ledger
                    if source_text(row.get("certificate_id")) == coupon.coupon_id
                    and source_text(row.get("order_id")) == order.order_id and source_text(row.get("verify_id")) == verify.verify_id
                ]
                case["ledger_api"] = ledger_api
        cases.append(case)

    with patch.object(scope_rules, "_exact_issue_stores", locate):
        with patch.object(scope_rules, "_is_confirmed_exclusion", lambda issue: (
            issue.coupon_id in net_zero_refunds and issue.issue_type == "dual_fee_refund_event_evidence_missing"
        ) or original_confirmation(issue)):
            after_refund_evidence = scope_rules.inspect_month_close_scope(session, **args)

    return {
        "cases": cases, "skipped_issue_codes": skipped, "source_receipt_confirmed": (
            baseline.unscoped_issue_count == close.unscoped_issue_count
            and baseline.blocked_store_ids == frozenset(close.blocked_store_ids)
        ),
        "standard_scope": {"can_publish": baseline.can_publish, "unscoped_items": baseline.unscoped_issue_count,
                           "located_hold_stores": len(baseline.blocked_store_ids), "unlinked_issues": baseline.has_unlinked_issues},
        "scope_without_selected_cases": {"can_publish": sensitivity.can_publish,
                                         "unscoped_items": sensitivity.unscoped_issue_count,
                                         "located_hold_stores": len(sensitivity.blocked_store_ids)},
        "stores_named_by_selected_cases": len(direct_stores),
        "stores_held_only_by_selected_cases": len(baseline.blocked_store_ids - sensitivity.blocked_store_ids),
        "confirmed_same_month_full_refunds": len(net_zero_refunds),
        "after_refund_evidence_preview": {
            "standard_can_publish": after_refund_evidence.can_publish,
            "unscoped_items": after_refund_evidence.unscoped_issue_count,
            "known_hold_stores": len(after_refund_evidence.blocked_store_ids),
            "stores_released_from_known_holds": len(baseline.blocked_store_ids - after_refund_evidence.blocked_store_ids),
            "verified_amount_new_nonzero_stores": count_verified_new_stores(session, after_refund_evidence),
        },
        "verified_amount_preview": verified_preview,
    }


def quote_known_suborder_receipt(session):
    close = session.get(SettlementMonthClose, MONTH)
    version = frozen_version(session, MONTH)
    job = session.get(JobRun, close.source_job_id)
    assert standalone_close_month(session, version.version_id) == MONTH
    assert close.qualification_version_id == version.version_id
    session.info[APPROVAL_KEY] = MONTH
    session.info["monthly_store_evidence_version_id"] = job.metadata_json["store_evidence_version_id"]
    issue = DataQualityIssue
    coupon_id, = session.scalars(select(issue.coupon_id).where(
        issue.source_run_id == close.source_job_id, issue.issue_type == "dual_fee_missing_coupon_amount",
        issue.coupon_id.is_not(None),
    ).distinct()).all()
    coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == coupon_id))
    order = settlement._raw_order_for_coupon(session, coupon)
    verify, uncertain = settlement._monthly_verify_for_close(session, coupon_id, MONTH)
    assert order is not None and verify is not None and uncertain is None
    assert settlement._business_month(verify.verify_time) == MONTH and verify.cancel_time is None

    client = build_douyin_client_from_env()
    client.timeout_seconds = 8
    client.retry_attempts = 1
    payload, order_api = get_upstream(lambda: client._get_json(ORDER_QUERY_URL, {
        "account_id": client.credentials.account_id, "order_id": order.order_id,
    }))
    assert order_api["status"] == "success", "Exact order detail did not return"
    fresh, = [item for item in data_items(payload, "orders", "order_list", "list")
              if source_text(item.get("order_id")) == order.order_id]
    fresh_coupon, = certificate_matches(fresh, coupon.coupon_id)
    item_id = source_text(first(fresh_coupon, "order_item_id", "item_id"))
    assert item_id and item_id == coupon.order_item_id, "Coupon and original sub-order identity did not match"
    assert source_text(first(fresh, "sku_id", "sku.sku_id", "sku_info.sku_id")) == order.sku_id
    order_attribution = load_order_attributions(session, (order.id,))[order.id]
    assert order_attribution.item_share_count(item_id) == 1
    receipts = SubOrderReceipts.from_payload(fresh)
    assert not receipts.corrupt and item_id in receipts.unique, "There is no unique sub-order receipt"
    amount = receipts.unique[item_id]
    assert amount > 0 and receipts.complete_total == parse_receipt_amount_cent(fresh.get("receipt_amount"))
    assert resolve_coupon_receipt_cent(session, order, coupon) is None

    payload, ledger_api = get_upstream(lambda: client._get_json(COUPON_LEDGER_URL, {"certificate_ids": coupon.coupon_id}))
    assert ledger_api["status"] == "success", "Platform coupon ledger did not return"
    exact_ledger = [row for row in data_items(payload, "records", "ledger_records")
                    if source_text(row.get("certificate_id")) == coupon.coupon_id
                    and source_text(row.get("order_id")) == order.order_id and source_text(row.get("verify_id")) == verify.verify_id]
    assert exact_ledger and {parse_receipt_amount_cent(first(item, "amount.pay")) for item in exact_ledger} == {amount}
    receipt_reader = settlement._direction_source_amount

    def with_suborder_evidence(session_arg, order_arg, coupon_arg, verify_arg):
        if (order_arg.order_id == order.order_id and coupon_arg.coupon_id == coupon.coupon_id
                and verify_arg is not None and verify_arg.verify_id == verify.verify_id
                and verify_arg.verify_time == verify.verify_time):
            return amount
        return receipt_reader(session_arg, order_arg, coupon_arg, verify_arg)

    quotes = {}
    with patch.object(settlement, "_direction_source_amount", with_suborder_evidence):
        for direction in (settlement.PROMOTION_FEE, settlement.MANAGEMENT_FEE):
            try:
                result = settlement._materialize_dual_fee_direction(
                    session, order=order, coupon=coupon, direction=direction, calculation_run_id="read-only-suborder-quote",
                    current=None, quote_only=True, accounting_month=MONTH,
                )
            except NewFeeQuoteError as exc:
                quotes[direction] = {"status": "blocked", "reason": str(exc)}
                continue
            assert isinstance(result, NewFeeQuote)
            store_id = result.sale_store_id if direction == settlement.PROMOTION_FEE else result.verify_store_id
            store = session.get(DimStore, store_id)
            bill = session.scalar(select(SettlementStatement).where(SettlementStatement.store_id == store_id,
                SettlementStatement.statement_month == MONTH, SettlementStatement.is_current.is_(True)))
            quotes[direction] = {
                "status": "positive" if result.fee_amount_cent > 0 else "zero", "fee_cent": result.fee_amount_cent,
                "fee_base_cent": result.fee_base_cent, "rate": str(result.fee_rate),
                "responsible_store_id": store_id, "responsible_store_name": store.store_name if store else None,
                "has_current_statement": bill is not None, "current_statement_status": bill.statement_status if bill else None,
            }
    return {
        "order_tail": order.order_id[-6:], "verified_at": clock_text(verify.verify_time), "receipt_cent": amount,
        "matching_platform_ledger_rows": len(exact_ledger), "fee_directions": quotes,
    }


def main():
    signal.alarm(270)
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '34s'"))
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        quote_only = globals().get("quote_confirmed_receipt_only", False)
        output = quote_known_suborder_receipt(session) if quote_only else audit(session)
        assert not (session.new or session.dirty or session.deleted)
        session.rollback()
    key = "november_confirmed_receipt_quote" if quote_only else "november_residual_coupon_review"
    print(json.dumps({key: output}, ensure_ascii=True, default=str))
    signal.alarm(0)


if __name__ == "__main__":
    main()
