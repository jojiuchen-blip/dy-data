"""Collect the Douyin settlement amount for an exact coupon redemption."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from itertools import islice
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apps.api.dy_api.models import RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinRefundRecord, RawDouyinVerifyRecord
from apps.worker.collectors.ledger_refunds import record_native_ledger_refunds
from apps.worker.collectors.normalizers import source_datetime
from apps.worker.receipt_amounts import (
    INTERFACE_COUNT_FIELD,
    RECEIPT_AMOUNT_FIELD,
    OrderAttribution,
    SubOrderReceipts,
    load_order_attributions,
    parse_receipt_amount_cent,
    settlement_ledger_basis_required,
    verified_ledger_basis_cent,
)
from src.dy_data.douyin_client import COUPON_LEDGER_BATCH_SIZE, DouyinOpenApiClient


_MAX_CENTS = 2_147_483_647
_LEDGER_DELAY = timedelta(hours=1)


def _amount(record: dict[str, Any], section: str, name: str) -> int | None:
    values = record.get(section)
    amount = parse_receipt_amount_cent(values.get(name)) if isinstance(values, dict) else None
    return amount if amount is not None and amount <= _MAX_CENTS else None


def _order_item_receipt(
    order: RawDouyinOrder, coupon: RawDouyinOrderCoupon, attribution: OrderAttribution,
) -> int | None:
    if not coupon.order_item_id or attribution.item_share_counts.get(coupon.order_item_id) != 1:
        return None
    payload = order.raw_payload or {}
    receipts = SubOrderReceipts.from_payload(payload)
    order_receipt = parse_receipt_amount_cent(payload.get(RECEIPT_AMOUNT_FIELD))
    if receipts.corrupt or order_receipt is None or receipts.complete_total != order_receipt:
        return None
    return receipts.unique.get(coupon.order_item_id)


def _amount_for_entries(
    entries: list[dict[str, Any]], order: RawDouyinOrder, coupon: RawDouyinOrderCoupon,
    verify: RawDouyinVerifyRecord, attribution: OrderAttribution,
) -> tuple[int | None, str]:
    totals = [_amount(row, "amount", "ledger_total") for row in entries]
    if any(amount is None for amount in totals):
        return None, "missing_ledger_total"
    if len(entries) == 1:
        return totals[0], "single_record"

    paid = [_amount(row, "amount", "pay") for row in entries]
    declared = parse_receipt_amount_cent((order.raw_payload or {}).get(INTERFACE_COUNT_FIELD))
    item_receipt = _order_item_receipt(order, coupon, attribution)
    if declared == len(entries) and attribution.coupon_count == 1 and item_receipt is not None:
        # A single certificate may redeem every item together. Equal face
        # amounts do not make distinct ledger IDs duplicate transactions.
        receipts = SubOrderReceipts.from_payload(order.raw_payload)
        balanced = all(
            goods is not None and commission is not None and goods + commission == amount
            for row, amount in zip(entries, totals)
            for goods, commission in [(
                _amount(row, "fund_amount", "goods"), _amount(row, "fund_amount", "total_commission"),
            )]
        )
        if (
            balanced and all(str(row.get("status")) == "2" for row in entries)
            and None not in paid and sorted(paid) == sorted(receipts.unique.values())
            and verify.paid_amount_cent is not None
            and verify.paid_amount_cent == coupon.coupon_paid_amount_cent == order.order_paid_amount_cent
            and verify.paid_amount_cent <= sum(totals) <= _MAX_CENTS
        ):
            return sum(totals), "multi_item_redemption"

    # In a two-part settlement the provider can allocate funds across two
    # merchant ledgers. Require independent evidence of one coupon and that
    # the two amounts reconcile both to allocated funds and coupon payment.
    if (len(entries) == 2 and declared == attribution.coupon_count == 1
            and None not in paid and verify.paid_amount_cent is not None):
        funds = [
            (_amount(row, "fund_amount", "goods"), _amount(row, "fund_amount", "total_commission"))
            for row in entries
        ]
        if all(goods is not None and commission is not None for goods, commission in funds):
            allocated = [goods + commission for goods, commission in funds]
            if allocated == totals and sum(paid) == verify.paid_amount_cent:
                total = sum(totals)
                if total <= _MAX_CENTS:
                    return total, "split_fund_allocation"
    return None, "ambiguous_ledger_entries"


def normalize_ledger_entries(
    records: list[dict[str, Any]], order: RawDouyinOrder, coupon: RawDouyinOrderCoupon,
    verify: RawDouyinVerifyRecord, attribution: OrderAttribution,
) -> tuple[dict[str, Any] | None, str]:
    identity = (coupon.coupon_id, order.order_id, verify.verify_id)
    verify_time = source_datetime(verify.verify_time)
    if verify_time is None:
        return None, "missing_verify_time"
    entries: dict[str, dict[str, Any]] = {}
    for record in records:
        record_identity = tuple(str(record.get(key) or "") for key in ("certificate_id", "order_id", "verify_id"))
        if record_identity != identity:
            continue
        try:
            record_time = source_datetime(record.get("verify_time"))
        except (OverflowError, OSError, ValueError):
            return None, "invalid_ledger_verify_time"
        if record_time != verify_time:
            continue
        ledger_id = str(record.get("ledger_id") or "")
        entry = {key: record.get(key) for key in ("amount", "fund_amount", "status")}
        if not ledger_id or (ledger_id in entries and entries[ledger_id] != entry):
            return None, "conflicting_ledger_identity"
        entries[ledger_id] = entry
    if not entries:
        return None, "missing_exact_ledger"
    result, basis = _amount_for_entries(list(entries.values()), order, coupon, verify, attribution)
    if result is None:
        return None, basis
    return {
        "certificate_id": coupon.coupon_id,
        "order_id": order.order_id,
        "verify_id": verify.verify_id,
        "verify_time": verify_time.astimezone(timezone.utc).isoformat(),
        "ledger_total": result,
        "ledger_ids": sorted(entries),
        "aggregation": basis,
        "records": entries,
    }, basis


def coupon_ledger_targets(start: datetime, end: datetime, *, now: datetime | None = None):
    from apps.worker.settlement import VALID_VERIFY_STATUSES

    verify = RawDouyinVerifyRecord
    coupon = RawDouyinOrderCoupon
    order = RawDouyinOrder
    mature_at = (now or datetime.now(timezone.utc)) - _LEDGER_DELAY
    return (
        select(verify, coupon, order)
        .join(coupon, coupon.coupon_id == verify.coupon_id)
        .join(order, order.id == coupon.raw_order_id)
        .where(
            verify.verify_time >= start, verify.verify_time < end, verify.verify_time <= mature_at,
            func.lower(func.trim(verify.verify_status)).in_(sorted(VALID_VERIFY_STATUSES)),
            coupon.order_id == order.order_id,
        )
        .order_by(verify.verify_time, verify.verify_id)
    )


def _recover_refunds(session: Session, batch: list) -> None:
    """An after-sale can arrive before its redemption ledger, or on a retry."""
    session.flush()
    order_ids = sorted({order.order_id for verify, _, order in batch if verify.settlement_ledger})
    if not order_ids:
        return
    refunds = session.scalars(select(RawDouyinRefundRecord).where(
        RawDouyinRefundRecord.order_id.in_(order_ids),
        RawDouyinRefundRecord.normalized_refund_status == 2,
    ).order_by(RawDouyinRefundRecord.id))
    for raw in refunds:
        record_native_ledger_refunds(session, raw, source_run_id=raw.source_run_id)


def collect_coupon_ledgers(
    session: Session, client: DouyinOpenApiClient, *, start: datetime, end: datetime,
    now: datetime | None = None, apply: bool = False,
) -> Counter[str]:
    """Collect ledger amounts for a bounded half-open redemption window."""
    if start >= end:
        raise ValueError("Coupon ledger collection requires a forward time window")
    if apply and session.get_bind().dialect.name == "postgresql":
        locked = session.scalar(select(func.pg_try_advisory_xact_lock(
            func.hashtextextended("coupon-ledger:" + start.astimezone(timezone.utc).isoformat(), 0)
        )))
        if not locked:
            raise RuntimeError("Coupon ledger collection is already running for this date")
    stats: Counter[str] = Counter()
    targets = coupon_ledger_targets(start, end, now=now)
    rows = iter(session.execute(targets.execution_options(yield_per=COUPON_LEDGER_BATCH_SIZE)))
    while batch := list(islice(rows, COUPON_LEDGER_BATCH_SIZE)):
        stats["candidates"] += len(batch)
        pending = []
        for verify, coupon, order in batch:
            if verified_ledger_basis_cent(verify, coupon_id=coupon.coupon_id, order_id=order.order_id) is not None:
                stats["already_collected"] += 1
            else:
                pending.append((verify, coupon, order))
        if not pending:
            if apply and settlement_ledger_basis_required():
                _recover_refunds(session, batch)
            continue
        ids = sorted({coupon.coupon_id for _, coupon, _ in pending})
        response = client.query_coupon_ledgers(ids)
        data = response.get("data")
        records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
            raise ValueError("Coupon ledger source returned an invalid record list")
        by_coupon: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in records:
            by_coupon[str(record.get("certificate_id") or "")].append(record)
        attributes = load_order_attributions(session, (order.id for _, _, order in pending))
        for verify, coupon, order in pending:
            evidence, status = normalize_ledger_entries(
                by_coupon[coupon.coupon_id], order, coupon, verify, attributes[order.id],
            )
            stats[status] += 1
            if evidence is not None:
                stats["resolved"] += 1
                if apply:
                    verify.settlement_ledger = evidence
        if apply and settlement_ledger_basis_required():
            _recover_refunds(session, batch)
    return stats
