"""Stable identity for per-store, per-period, per-direction finance holds."""
import hashlib
import json

HOLD_OPERATION = "BILLING_CONFIRMATION_HOLD"
HOLD_TARGET = "BILLING_CONFIRMATION_SLOT"


def hold_target(store_id: str, month: str, direction: int) -> str:
    payload = json.dumps([store_id, month, direction], separators=(",", ":")).encode("utf-8")
    return "billing-slot-" + hashlib.sha256(payload).hexdigest()[:40]
