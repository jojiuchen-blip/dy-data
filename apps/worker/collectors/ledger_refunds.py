"""Resolve completed voucher refunds against an exact redemption ledger."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.dy_api.models import DouyinRefundEvent, RawDouyinOrderCoupon, RawDouyinRefundRecord, RawDouyinVerifyRecord
from apps.worker.collectors.normalizers import source_datetime, text
from apps.worker.receipt_amounts import parse_receipt_amount_cent, verified_ledger_basis_cent
from apps.worker.repositories import payload_fingerprint, upsert_refund_event


def _ledger_components(verify: RawDouyinVerifyRecord, order_id: str) -> tuple[int, int] | None:
    gross = verified_ledger_basis_cent(verify, coupon_id=verify.coupon_id, order_id=order_id)
    if gross is None:
        return None
    evidence = verify.settlement_ledger
    records = evidence.get("records")
    if not isinstance(records, dict) or sorted(records) != evidence.get("ledger_ids"):
        return None
    paid = []
    for record in records.values():
        amount = record.get("amount") if isinstance(record, dict) else None
        value = parse_receipt_amount_cent(amount.get("pay")) if isinstance(amount, dict) else None
        if value is None:
            return None
        paid.append(value)
    aggregation = evidence.get("aggregation")
    if aggregation == "single_record" and len(paid) == 1:
        buyer = paid[0]
    elif (aggregation == "split_fund_allocation" and len(paid) == 2) or (
        aggregation == "multi_item_redemption" and len(paid) > 1
    ):
        buyer = sum(paid)
    else:
        return None
    return (buyer, gross - buyer) if gross >= buyer else None


def _refund_completed_at(child: dict, payload: dict) -> datetime | None:
    try:
        at = child.get("complete_time")
        completed_at = source_datetime(payload.get("complete_time") if at in (None, "", 0, "0") else at)
    except (OverflowError, OSError, ValueError):
        return None
    return completed_at.astimezone(timezone.utc) if completed_at is not None else None


def _refund_components(child: dict, original: tuple[int, int]) -> tuple[int, int, int] | None:
    buyer = parse_receipt_amount_cent(child.get("user_refund_amount"))
    platform = parse_receipt_amount_cent(child.get("platform_market_refund_amount"))
    if buyer is None or platform is None or buyer > original[0] or platform > original[1] or buyer + platform == 0:
        return None
    if (buyer, platform) == original:
        return 2, buyer, platform
    if parse_receipt_amount_cent(child.get("real_refund_amount")) == buyer + platform:
        return 1, buyer, platform
    return None


def ledger_refund_matches_verify(
    event: DouyinRefundEvent, verify_id: str | None, verify_time: datetime | None,
) -> bool:
    """Older attested events remain coupon-scoped. Native evidence has an exact redemption."""
    evidence = (event.raw_payload or {}).get("ledger_refund_evidence")
    if not isinstance(evidence, dict):
        return True
    return (
        verify_id is not None and verify_time is not None
        and evidence.get("verify_id") == verify_id
        and source_datetime(evidence.get("verify_time")) == source_datetime(verify_time)
    )


def record_native_ledger_refunds(
    session: Session, raw: RawDouyinRefundRecord, *, source_run_id: str | None,
) -> int:
    """Persist successful child events with exact coupon and money evidence."""
    from apps.worker.settlement import VALID_VERIFY_STATUSES

    payload = raw.raw_payload or {}
    children = payload.get("refund_info_list")
    if (
        raw.normalized_refund_status != 2 or not isinstance(children, list)
        or text(payload.get("order_id")) != raw.order_id
        or text(payload.get("after_sale_id")) != raw.source_record_key
    ):
        return 0
    # Both the refund collector and ledger collector can observe this evidence.
    # Serialize using the same persisted source row before inspecting prior events.
    if session.get_bind().dialect.name == "postgresql":
        session.execute(select(RawDouyinRefundRecord.id).where(
            RawDouyinRefundRecord.id == raw.id,
        ).with_for_update())

    child_rows: dict[tuple[str, str], dict[str, Any]] = {}
    conflicts: set[tuple[str, str]] = set()
    for child in children:
        if not isinstance(child, dict):
            continue
        coupon_id = text(child.get("certificate_id"))
        refund_id = text(child.get("refund_id"))
        if not coupon_id or not refund_id:
            continue
        key = (coupon_id, refund_id)
        if child_rows.setdefault(key, child) != child:
            conflicts.add(key)
    successful = {
        key: child for key, child in child_rows.items()
        if key not in conflicts and text(child.get("refund_status")) == "500"
    }
    if not successful:
        return 0

    coupon_ids = {key[0] for key in successful}
    verifies = defaultdict(list)
    for verify in session.scalars(select(RawDouyinVerifyRecord).join(
        RawDouyinOrderCoupon, RawDouyinOrderCoupon.coupon_id == RawDouyinVerifyRecord.coupon_id,
    ).where(
        RawDouyinOrderCoupon.order_id == raw.order_id,
        RawDouyinOrderCoupon.coupon_id.in_(coupon_ids),
        RawDouyinVerifyRecord.settlement_ledger.is_not(None),
    )):
        verifies[verify.coupon_id].append(verify)

    existing = list(session.scalars(select(DouyinRefundEvent).where(
        DouyinRefundEvent.order_id == raw.order_id,
        DouyinRefundEvent.refund_status == 2,
    )))
    accepted = 0
    for (coupon_id, refund_id), child in sorted(successful.items()):
        completed_at = _refund_completed_at(child, payload)
        if completed_at is None:
            continue
        active_verifies = [
            verify for verify in verifies[coupon_id]
            if verify.verify_time is not None and source_datetime(verify.verify_time) <= completed_at
            and (
                source_datetime(verify.cancel_time) > completed_at if verify.cancel_time is not None
                else (verify.verify_status or "").strip().lower() in VALID_VERIFY_STATUSES
            )
        ]
        if len(active_verifies) != 1:
            continue
        verify = active_verifies[0]
        original = _ledger_components(verify, raw.order_id)
        components = _refund_components(child, original) if original is not None else None
        if components is None:
            continue
        scope, buyer, platform = components
        event_id = "douyin-certificate-refund:" + payload_fingerprint({
            "order_id": raw.order_id, "certificate_id": coupon_id, "refund_id": refund_id,
        })
        prior = [event for event in existing if event.coupon_id in (None, coupon_id)]
        same_event = next((event for event in prior if event.refund_event_id == event_id), None)
        if same_event is not None:
            accepted += int(
                same_event.refund_type == scope and same_event.refund_amount_cent == buyer + platform
                and source_datetime(same_event.occurred_at) == completed_at
                and ledger_refund_matches_verify(same_event, verify.verify_id, verify.verify_time)
            )
            continue
        # An earlier unlinked attestation may already represent the same refund.
        if any(not (event.raw_payload or {}).get("ledger_refund_evidence") for event in prior):
            continue
        if _would_exceed_ledger(prior, verify, original, buyer, platform):
            continue
        evidence = {
            "verify_id": verify.verify_id,
            "verify_time": source_datetime(verify.verify_time).isoformat(),
            "ledger_ids": verify.settlement_ledger["ledger_ids"],
            "after_sale_id": raw.source_record_key,
            "refund_id": refund_id,
            "user_refund_amount": buyer,
            "platform_market_refund_amount": platform,
        }
        existing.append(upsert_refund_event(
            session, event_id, order_id=raw.order_id, coupon_id=coupon_id, refund_type=scope,
            refund_status=2, refund_amount_cent=buyer + platform, occurred_at=completed_at,
            source_run_id=source_run_id, source_observed_at=raw.source_observed_at or completed_at,
            payload_fingerprint=raw.payload_hash, observation_key=f"source:{raw.payload_hash}",
            raw_payload={"ledger_refund_evidence": evidence},
        ))
        accepted += 1
    return accepted


def _would_exceed_ledger(
    prior: list[DouyinRefundEvent], verify: RawDouyinVerifyRecord, original: tuple[int, int],
    buyer: int, platform: int,
) -> bool:
    for event in prior:
        if not ledger_refund_matches_verify(event, verify.verify_id, verify.verify_time):
            continue
        if event.refund_type == 2:
            return True
        evidence = event.raw_payload["ledger_refund_evidence"]
        buyer += evidence["user_refund_amount"]
        platform += evidence["platform_market_refund_amount"]
    return buyer > original[0] or platform > original[1]
