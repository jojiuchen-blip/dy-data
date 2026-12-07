"""Read-only onboarding routes for November stores that lack account coverage."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
from hashlib import sha256
import json
import signal

from sqlalchemy import or_, select, text
from sqlalchemy.orm import load_only

from apps.api.dy_api.access_control import effective_page_keys, required_page_keys_for_api_path, role_default_page_keys
from apps.api.dy_api.auth import account_identifier_aliases, user_store_ids
from apps.api.dy_api.dashboard_publications.finance import monthly
from apps.api.dy_api.dashboard_publications.schema import heads
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DimStore, DimStorePoiMapping, FinanceOperationAudit, RawAwemeBinding, SettlementStatement,
    SettlementStatementConfirmation, User, UserStoreScope,
)
from apps.api.dy_api.routes.auth import _activation_verification, _binding_account_type
from apps.api.dy_api.routes.dashboard import _visible_billing_statement_condition


MONTH = "2026-11"
BATCH_ID = "dydata-125-november-verified-second-batch"


def pending_visible_bills(session):
    active = session.scalar(select(heads.c.publication_id).where(heads.c.module == "settlement"))
    published = select(monthly.c.statement["statement_id"].as_string()).where(
        monthly.c.publication_id == active, monthly.c.month == MONTH,
        monthly.c.product_scope == "all", monthly.c.product_type == "all",
    )
    bills = list(session.scalars(select(SettlementStatement).where(
        SettlementStatement.statement_month == MONTH, SettlementStatement.is_current.is_(True),
        SettlementStatement.statement_status.in_((2, 3, 4)), SettlementStatement.statement_id.in_(published),
        _visible_billing_statement_condition(),
    )))
    confirmed = defaultdict(set)
    for bill_id, direction in session.execute(select(SettlementStatementConfirmation.statement_id,
        SettlementStatementConfirmation.fee_direction).where(
        SettlementStatementConfirmation.statement_id.in_([bill.statement_id for bill in bills]),
    )):
        confirmed[bill_id].add(direction)
    return len(bills), {bill.store_id for bill in bills if not {1, 2}.issubset(confirmed[bill.statement_id])}


def account_coverage(session, stores):
    assigned = select(UserStoreScope.user_id).where(UserStoreScope.store_id.in_(sorted(stores)))
    users = session.scalars(select(User).options(load_only(User.user_id, User.role, User.store_scope_mode, User.org_scope)).where(
        User.role == "store", or_(User.user_id.in_(assigned), User.store_scope_mode == "all", User.org_scope.is_not(None)),
    ))
    covered = set()
    for user in users:
        if user.store_scope_mode == "all":
            covered.update(stores)
        elif user.store_scope_mode == "specified":
            covered.update(stores.intersection(user_store_ids(session, user.user_id)))
    return covered


def onboarding_route(session, store, pois, confirmation_pages, default_pages):
    if not store.is_active:
        return "inactive_store", "store_disabled", None
    aliases = account_identifier_aliases(session, store.store_id)
    targets = session.execute(select(User, User.password_hash.is_not(None)).options(load_only(
        User.user_id, User.role, User.status, User.is_initialized, User.store_scope_mode, User.org_scope,
    )).where(User.external_account_id.in_(aliases))).all()
    if len(targets) > 1:
        return "admin_review", "multiple_identity_accounts", None
    user, has_password = targets[0] if targets else (None, False)
    if user is not None and (user.role != "store" or user.status != "active"):
        return "admin_review", "identity_account_role_or_status", None
    if user is not None and (user.is_initialized or has_password):
        if not user.is_initialized or not has_password:
            return "admin_review", "existing_account_login_incomplete", None
        return "existing_account", "verified_store_identity", bool(confirmation_pages & set(effective_page_keys(session, user)))

    permission = bool(confirmation_pages & (set(effective_page_keys(session, user)) if user is not None else default_pages))
    if not pois:
        return "admin_review", "no_poi_mapping", permission
    reasons = set()
    for poi_id in pois:
        matched, status = _activation_verification(session, store.store_id, poi_id)
        if matched is not None and matched.store_id == store.store_id and status.status == "ready":
            return "self_activation" if permission else "activation_needs_page_permission", "verified_activation_pair", permission
        reasons.add(status.reason_code or "verification_unavailable")
    return "admin_review", "certification_not_successful" if "certification_not_successful" in reasons else "+".join(sorted(reasons)), permission


def audit(session):
    total, pending = pending_visible_bills(session)
    awaiting = pending - account_coverage(session, pending)
    result = session.scalar(select(FinanceOperationAudit.after_snapshot).where(
        FinanceOperationAudit.audit_id == BATCH_ID, FinanceOperationAudit.result_status == 1,
    )) or {}
    new_stores = set(result.get("store_ids", ()))
    if not new_stores or total < len(new_stores):
        raise ValueError("The signed November batch is not fully visible")
    pages = set(required_page_keys_for_api_path("/api/v1/store-settlements/receipt/confirmations", "POST") or ())
    if not pages:
        raise ValueError("The store confirmation permission route is missing")
    defaults = set(role_default_page_keys(session, "store"))
    by_store = defaultdict(list)
    for store_id, poi_id in session.execute(select(DimStorePoiMapping.store_id, DimStorePoiMapping.poi_id).where(
        DimStorePoiMapping.store_id.in_(sorted(awaiting)),
    ).order_by(DimStorePoiMapping.is_primary.desc(), DimStorePoiMapping.poi_id)):
        by_store[store_id].append(poi_id)
    counts = defaultdict(Counter)
    reasons = Counter()
    rows = []
    stores = list(session.scalars(select(DimStore).where(DimStore.store_id.in_(sorted(awaiting))).order_by(DimStore.store_id)))
    if {store.store_id for store in stores} != awaiting:
        raise ValueError("A pending store is missing from the store master")
    for store in stores:
        method, reason, can_confirm = onboarding_route(session, store, by_store[store.store_id], pages, defaults)
        cohort = "second" if store.store_id in new_stores else "first"
        counts[cohort][method] += 1
        reasons[reason] += 1
        rows.append({"store_id": store.store_id, "store_name": store.store_name,
            "store_code": store.service_store_code, "province": store.standard_province,
            "city": store.standard_city, "batch": cohort, "method": method, "reason": reason,
            "confirm_permission": can_confirm})
    unsupported_ids = {row["store_id"] for row in rows if row["reason"] == "account_type_unsupported"}
    account_types = defaultdict(set)
    for binding in session.scalars(select(RawAwemeBinding).where(RawAwemeBinding.account_id.in_(sorted(unsupported_ids)))):
        if not binding.poi_id or binding.poi_id in by_store[binding.account_id]:
            account_type = _binding_account_type(binding)
            if not account_type:
                raise ValueError("An unsupported account has relevant binding evidence without an account type")
            account_types[binding.account_id].add(account_type)
    if set(account_types) != unsupported_ids:
        raise ValueError("The unsupported account group does not reconcile to its source bindings")
    type_counts = Counter(tuple(sorted(types)) for types in account_types.values())
    cohort_digest = sha256(json.dumps(sorted(unsupported_ids), separators=(",", ":")).encode()).hexdigest()
    return {"month": MONTH, "observed_at": datetime.now(UTC).isoformat(), "visible_bills": total,
        "pending_stores": len(pending), "missing_scoped_accounts": len(awaiting),
        "store_role_can_confirm_by_default": bool(pages & defaults),
        "by_batch": {key: dict(value) for key, value in counts.items()}, "by_reason": dict(reasons), "stores": rows,
        "unsupported_account_type_cohort": {"store_count": len(unsupported_ids), "sha256": cohort_digest,
            "groups": [{"type_labels": list(labels), "stores": count} for labels, count in sorted(type_counts.items())]}}


if __name__ == "__main__":
    signal.alarm(150)
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '12s'"))
        print(json.dumps({"november_store_onboarding": audit(session)}, sort_keys=True, ensure_ascii=True))
