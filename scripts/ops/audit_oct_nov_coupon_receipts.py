"""Trace exact coupon amounts and quote recoverable receipts without posting fees."""

from base64 import b64decode
from collections import Counter, defaultdict
from datetime import UTC, datetime
from gzip import decompress
from hashlib import sha256
import json
import re
import signal
from types import SimpleNamespace
from unittest.mock import patch

from requests.exceptions import RequestException
from sqlalchemy import func, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    JobRun, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord, SettlementFeeResult,
    SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement, SettlementStatementEntry,
)
from apps.worker import settlement
from apps.worker.collectors.normalizers import data_items, first, get_path, text as source_text
from apps.worker.collectors.orders import _coupon_rows
from apps.worker.missing_fee_repair import NewFeeQuote, NewFeeQuoteError
from apps.worker.pipeline import build_douyin_client_from_env
from apps.worker.receipt_amounts import (
    OrderAttribution, SubOrderReceipts, load_order_attributions, parse_receipt_amount_cent,
    resolve_coupon_receipt_cent,
)
from src.dy_data.douyin_client import ORDER_QUERY_URL


MONTHS = ("2026-10", "2026-11")
DIRECTIONS = (settlement.PROMOTION_FEE, settlement.MANAGEMENT_FEE)
LEDGER_URL = "https://open.douyin.com/goodlife/v1/settle/ledger/query_record_by_cert/"


def key(value):
    return sha256(str(value).encode()).hexdigest()[:24] if value else None


def scope(encoded):
    raw = decompress(b64decode(encoded, validate=True))
    if len(raw) > 100_000:
        raise ValueError("Receipt audit scope too large")
    data = json.loads(raw)
    if not 1 <= len(data) <= 1_050:
        raise ValueError("Receipt audit scope size is invalid")
    rows = {}
    for suffix, coupon, order, group in data:
        if (suffix not in {"10", "11"} or type(group) is not int or group not in {0, 1, 2}
                or not all(re.fullmatch(r"[0-9a-f]{24}", value) for value in (coupon, order))):
            raise ValueError("Unrecognized receipt audit identifier")
        item = ("2026-" + suffix, coupon)
        if item in rows:
            raise ValueError("Duplicate coupon and verification month in the reference")
        rows[item] = (order, group)
    return rows


def clean_amounts(data):
    if not isinstance(data, dict):
        return {}
    return {name: amount for name, value in data.items()
            if (amount := parse_receipt_amount_cent(value)) is not None}


def receipt_trace(session, order, coupon, attribution):
    payload = order.raw_payload or {}
    raw_coupon = coupon.raw_payload or {}
    suborders = SubOrderReceipts.from_payload(payload)
    declared = parse_receipt_amount_cent(payload.get("count"))
    received = resolve_coupon_receipt_cent(session, order, coupon, attribution=attribution)
    if received is None:
        method = "declared_quantity_exceeds_local_coupons" if declared and declared > attribution.coupon_count else "receipt_unproven"
    elif "receipt_amount" in raw_coupon:
        method = "coupon_receipt_amount"
    elif attribution.coupon_count > 1:
        method = "unique_coupon_suborder_receipt"
    elif suborders.entries_present:
        method = "single_coupon_suborder_total"
    else:
        method = "single_coupon_order_receipt"
    return {"receipt_cent": received, "method": method, "order_receipt_cent": parse_receipt_amount_cent(payload.get("receipt_amount")),
        "coupon_receipt_cent": parse_receipt_amount_cent(raw_coupon.get("receipt_amount")),
        "order_paid_cent": parse_receipt_amount_cent(payload.get("pay_amount")),
        "amount_info": clean_amounts(payload.get("amount_info")), "declared_coupons": declared,
        "local_coupons": attribution.coupon_count, "item_share_count": attribution.item_share_count(coupon.order_item_id),
        "target_suborder_receipt_cent": suborders.unique.get(coupon.order_item_id), "all_suborder_receipts_cent": suborders.complete_total}


def recorded_fees(session, ids):
    result, current, entry, bill = SettlementFeeResult, SettlementFeeResultCurrent, SettlementStatementEntry, SettlementStatement
    latest = {(fee.original_business_month, fee.coupon_id, fee.fee_direction): fee
              for fee in session.scalars(select(result).join(current, current.fee_result_id == result.fee_result_id).where(
                  result.coupon_id.in_(ids), result.original_business_month.in_(MONTHS),
              ))}
    signed = defaultdict(list)
    for row, basis in session.execute(select(entry, result).join(bill, bill.statement_id == entry.statement_id).outerjoin(
        result, result.fee_result_id == entry.original_fee_result_id,
    ).where(entry.coupon_id.in_(ids), bill.statement_month.in_(MONTHS), bill.is_current.is_(True),
            bill.statement_status.in_((2, 3, 4)), entry.original_business_month == bill.statement_month)
            .order_by(entry.source_type, entry.id)):
        signed[row.statement_posting_month, row.coupon_id, row.fee_direction].append((row, basis))
    output = {}
    for slot in latest.keys() | signed.keys():
        entries = signed[slot]
        basis = next((basis for _, basis in entries if basis is not None), latest.get(slot))
        if basis is None:
            raise ValueError("Signed target has no historical calculation source")
        fee = sum(row.fee_amount_cent for row, _ in entries) if entries else basis.fee_amount_cent
        output[slot] = {"receipt_cent": basis.source_amount_cent, "base_cent": basis.fee_base_cent,
            "fee_cent": fee, "original_fee_cent": basis.fee_amount_cent, "rate": str(basis.fee_rate),
            "refund_cent": basis.refunded_amount_cent, "verify_id": basis.qualifying_verify_id,
            "sale_store": basis.sale_store_id, "verify_store": basis.verify_store_id,
            "source": "signed" if entries else "current", "signed_entries": len(entries)}
    return output


def request(call):
    try:
        payload = call()
    except (ValueError, RuntimeError, RequestException) as exc:
        code = re.search(r"error_code\s*[:= ]+['\"]?(\d+)", str(exc))
        return {}, code.group(1) if code else type(exc).__name__
    for obj in (payload, payload.get("data") or {}, payload.get("extra") or {}):
        code = obj.get("error_code") if isinstance(obj, dict) else None
        if code not in (None, 0, "0"):
            return payload, str(code)
    return payload, "success"


def batches(values, size=20):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def ledgers(client, coupon_ids, priority_ids):
    records = defaultdict(list)
    failed = {}
    choices = ("repeated", "comma", "json")
    encode = {"repeated": lambda ids: ids, "comma": ",".join, "json": json.dumps, "single": lambda ids: ids[0]}

    def load(ids, method):
        payload, status = request(lambda: client._get_json(LEDGER_URL, {"certificate_ids": encode[method](ids)}))
        matches = defaultdict(list)
        for row in data_items(payload, "records", "ledger_records"):
            identifier = source_text(row.get("certificate_id"))
            if identifier in ids:
                matches[identifier].append(row)
        return matches, status

    examples = priority_ids[:3] if len(priority_ids) >= 3 else coupon_ids[:3]
    mode = "single"
    for candidate in choices:
        found, status = load(examples, candidate)
        if status == "success" and len(found) >= 2:
            records.update(found)
            mode = candidate
            break
    if mode != "single":
        for group in batches([coupon for coupon in coupon_ids if coupon not in records]):
            found, status = load(group, mode)
            records.update(found)
            for coupon in set(group) - set(found):
                failed[coupon] = "record_missing" if status == "success" else status
    samples = [coupon for coupon in coupon_ids if coupon not in priority_ids][:6]
    for coupon in priority_ids + samples:
        if coupon in records:
            continue
        found, status = load([coupon], "single")
        records.update(found)
        if coupon not in found:
            failed[coupon] = "record_missing" if status == "success" else status
    return records, failed, mode


def exact_ledger(rows, order_id, verify_id):
    items = {}
    for row in rows:
        if source_text(row.get("order_id")) == order_id and source_text(row.get("verify_id")) == verify_id:
            identity = source_text(row.get("ledger_id")) or key(json.dumps(row, sort_keys=True))
            value = {"amount": clean_amounts(row.get("amount")), "fund_amount": clean_amounts(row.get("fund_amount")),
                     "status": row.get("status"), "bill_type": row.get("bill_trade_type")}
            if identity in items and items[identity] != value:
                return []
            items[identity] = value
    return list(items.values())


def official_amount(session, client, order, coupon, attribution, ledger):
    payload, order_status = request(lambda: client._get_json(ORDER_QUERY_URL, {
        "account_id": client.credentials.account_id, "order_id": order.order_id, "page_size": 1,
    }))
    matches = [item for item in data_items(payload, "orders", "order_list", "list")
               if source_text(item.get("order_id")) == order.order_id]
    evidence = {"order_api": order_status, "reason": "exact_order_unavailable", "receipt_cent": None}
    if len(matches) != 1:
        return evidence
    fresh = matches[0]
    certs = _coupon_rows(fresh)
    matching = [row for row in certs if source_text(first(row, "coupon_id", "certificate_id", "code")) == coupon.coupon_id]
    parsed = SubOrderReceipts.from_payload(fresh)
    order_receipt = parse_receipt_amount_cent(fresh.get("receipt_amount"))
    evidence.update(order_receipt_cent=order_receipt, order_paid_cent=parse_receipt_amount_cent(fresh.get("pay_amount")),
        declared_coupons=parse_receipt_amount_cent(fresh.get("count")), order_coupons=len(certs),
        suborder_total_cent=parsed.complete_total, reason="coupon_suborder_identity_unproven")
    if len(matching) != 1:
        return evidence
    match = matching[0]
    owner_item = source_text(first(match, "order_item_id", "item_id"))
    amount = parsed.unique.get(owner_item)
    evidence.update(coupon_receipt_cent=parse_receipt_amount_cent(match.get("receipt_amount")),
        exact_item_receipt_cent=amount, platform_item_matches=owner_item == coupon.order_item_id)
    fresh_sku = source_text(first(fresh, "sku_id", "sku.sku_id", "sku_info.sku_id"))
    if fresh_sku != order.sku_id:
        return {**evidence, "reason": "fresh_order_sku_mismatch"}
    if evidence["coupon_receipt_cent"] is not None:
        return {**evidence, "reason": "explicit_platform_coupon_receipt", "receipt_cent": evidence["coupon_receipt_cent"]}
    certificate_ids = {source_text(first(row, "coupon_id", "certificate_id", "code")) for row in certs}
    shared_items = Counter(source_text(first(row, "order_item_id", "item_id")) for row in certs)
    if len(certificate_ids) == len(certs) == evidence["declared_coupons"] and None not in certificate_ids:
        fresh_attr = OrderAttribution(coupon_count=len(certs), item_share_counts=shared_items)
        found = resolve_coupon_receipt_cent(session, SimpleNamespace(raw_payload=fresh),
            SimpleNamespace(raw_payload=match, order_item_id=owner_item), attribution=fresh_attr)
        if found is not None:
            return {**evidence, "reason": "complete_order_and_coupon_mapping", "receipt_cent": found}
    if (not owner_item or owner_item != coupon.order_item_id or attribution.item_share_count(owner_item) != 1
            or shared_items[owner_item] != 1 or parsed.corrupt or amount is None or order_receipt is None
            or parsed.complete_total != order_receipt):
        return evidence
    # A multiple-unit order may return one ledger row per billing line under
    # the same certificate and verification. Each row must independently
    # corroborate the identified suborder's receipt before quoting it once.
    if ledger and {row["amount"].get("pay") for row in ledger} == {amount}:
        return {**evidence, "reason": "exact_product_suborder_and_coupon_ledger_agree", "receipt_cent": amount}
    return {**evidence, "reason": "coupon_ledger_does_not_prove_suborder_receipt"}


def quote(session, month, order, coupon, verify, receipt):
    original = settlement._direction_source_amount

    def exact_receipt(db, raw_order, raw_coupon, raw_verify):
        if (receipt is not None and raw_order.order_id == order.order_id and raw_coupon.coupon_id == coupon.coupon_id
                and raw_verify is not None and verify is not None and raw_verify.verify_id == verify.verify_id):
            return receipt
        return original(db, raw_order, raw_coupon, raw_verify)

    result = {}
    with patch.object(settlement, "_direction_source_amount", side_effect=exact_receipt):
        for direction in DIRECTIONS:
            try:
                fee = settlement._materialize_dual_fee_direction(session, order=order, coupon=coupon, direction=direction,
                    accounting_month=month, calculation_run_id="exact-receipt-evidence-preview", current=None, quote_only=True)
            except NewFeeQuoteError as exc:
                result[direction] = {"reason": str(exc)}
                continue
            if not isinstance(fee, NewFeeQuote):
                raise ValueError("Coupon did not yield an expected monetary quote")
            result[direction] = {"reason": "eligible", "receipt_cent": fee.source_amount_cent, "fee_cent": fee.fee_amount_cent,
                "base_cent": fee.fee_base_cent, "rate": str(fee.fee_rate), "refund_cent": fee.refunded_amount_cent,
                "sale_store": fee.sale_store_id, "verify_store": fee.verify_store_id, "rule_version": fee.rule_version}
    return result


def audit(session, target):
    coupon = RawDouyinOrderCoupon
    hash_column = func.left(func.encode(func.sha256(func.convert_to(coupon.coupon_id, "UTF8")), "hex"), 24)
    candidates = {key(c.coupon_id): (o, c) for o, c in session.execute(select(RawDouyinOrder, coupon).join(
        coupon, coupon.raw_order_id == RawDouyinOrder.id,
    ).where(hash_column.in_({coupon_key for _, coupon_key in target}))) if o.order_id == c.order_id}
    if set(candidates) != {coupon_key for _, coupon_key in target}:
        raise ValueError("Some exact reference coupons are missing from the warehouse")
    attrs = load_order_attributions(session, (order.id for order, _ in candidates.values()))
    recorded = recorded_fees(session, {coupon.coupon_id for _, coupon in candidates.values()})
    items, priorities = {}, set()
    for slot, (order_key, group) in target.items():
        month, coupon_key = slot
        order, coupon = candidates[coupon_key]
        if key(order.order_id) != order_key:
            raise ValueError("A reference coupon points to a different original order")
        direction_rows = {d: recorded.get((month, coupon.coupon_id, d)) for d in DIRECTIONS}
        trace = receipt_trace(session, order, coupon, attrs[order.id])
        items[slot] = (order, coupon, group, trace, direction_rows)
        if group == 1 or trace["receipt_cent"] is None or any(
                row and row["receipt_cent"] != trace["receipt_cent"] for row in direction_rows.values()):
            priorities.add(coupon.coupon_id)

    client = build_douyin_client_from_env()
    client.retry_attempts = 1
    client.timeout_seconds = 8
    ledger_rows, ledger_errors, ledger_mode = ledgers(client, sorted({c.coupon_id for _, c in candidates.values()}), sorted(priorities))
    final = []
    for month in MONTHS:
        close = session.get(SettlementMonthClose, month)
        job = session.get(JobRun, close.source_job_id) if close else None
        version = (job.metadata_json or {}).get("store_evidence_version_id") if job else None
        if version:
            session.info["monthly_store_evidence_version_id"] = version
        for (period, coupon_key), (order, coupon, group, trace, directions) in items.items():
            if period != month:
                continue
            anchors = {row["verify_id"] for row in directions.values() if row and row["verify_id"]}
            if anchors and len(anchors) != 1:
                raise ValueError("Fee directions reference different qualifying verifications")
            verify = session.get(RawDouyinVerifyRecord, next(iter(anchors))) if anchors else None
            if verify is None:
                verify, _ = settlement._monthly_verify_for_close(session, coupon.coupon_id, month)
            exact = exact_ledger(ledger_rows.get(coupon.coupon_id, ()), order.order_id, verify.verify_id) if verify else []
            fresh = official_amount(session, client, order, coupon, attrs[order.id], exact) if coupon.coupon_id in priorities else None
            result = {}
            if group in (1, 2) and not any(directions.values()):
                result = quote(session, month, order, coupon, verify, fresh.get("receipt_cent") if fresh else None)
            paid = verify.paid_amount_cent if verify else None
            masked_directions = {direction: {**row, "verify_id": key(row["verify_id"])} if row else None
                                 for direction, row in directions.items()}
            final.append({"month": month, "coupon": coupon_key, "order": key(order.order_id), "group": group,
                "trace": trace, "recorded": masked_directions, "verify_paid_cent": paid,
                "ledger": exact, "ledger_state": "exact" if exact else ledger_errors.get(coupon.coupon_id, "no_exact_verify"),
                "fresh": fresh, "quote": result, "verify_at": verify.verify_time.isoformat() if verify and verify.verify_time else None})
        session.info.pop("monthly_store_evidence_version_id", None)
    return {"at": datetime.now(UTC).isoformat(), "rows": final, "ledger_query_mode": ledger_mode,
        "scope_size": len(target), "exact_order_lookups": len(priorities)}


if __name__ == "__main__":
    signal.alarm(260)
    with get_session_factory()(autoflush=False) as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '12s'"))
        print(json.dumps({"oct_nov_coupon_receipts": audit(session, scope(receipt_probe_scope))}, ensure_ascii=True))
