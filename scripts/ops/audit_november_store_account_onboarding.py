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
    AccountQualificationVersion, DimStore, DimStorePoiMapping, FinanceOperationAudit,
    RawAwemeBinding, RawDouyinOrder, SettlementFeeResult, SettlementStatement,
    SettlementStatementConfirmation, SettlementStatementEntry, User, UserStoreScope,
)
from apps.api.dy_api.routes.auth import _activation_verification, _binding_account_type
from apps.api.dy_api.routes.dashboard import _visible_billing_statement_condition
from apps.worker.account_qualification import (
    AccountQualificationError, SALE_ACCOUNT_MATCH_POLICY, SALE_IDENTITY_MATCH_POLICY, SALE_NAME_PATHS,
    VERIFIED_ID_PATHS, _candidate_store_ids, _frozen_roster_index, _qualified_merchant_records,
    _qualified_sale_source, digest,
)
from apps.worker.monthly_store_evidence import StoreEvidenceError, frozen_store_evidence


MONTH = "2026-11"
BATCH_ID = "dydata-125-november-verified-second-batch"
PERSONAL_BINDING_COHORT = "3164bdd7b9edcc291ba9c4ff947eeb6ed7d79915616aaad4115eaf48839020f5"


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


def seller_pois(rows):
    return {str(row["poi_id"]).strip() for row in rows if row.get("poi_id")}


def billed_seller_type(session, result, version, identities):
    context = result.sale_account_match_json or {}
    if version is None or not context:
        return "missing_frozen_seller_evidence"
    if (version.business_month != result.original_business_month
            or context.get("qualification_version_id") != version.version_id
            or context.get("content_sha256") != version.content_sha256
            or context.get("store_id") != result.sale_store_id):
        return "inconsistent_frozen_seller_evidence"
    identity = (context.get("account_id"), context.get("douyin_id"))
    if not all(identity):
        return "missing_frozen_seller_identity"
    roster_rows = identities.get(identity)
    if not roster_rows:
        return "seller_missing_in_frozen_roster"
    source_field = context.get("source_field")
    if not ((context.get("policy") == SALE_ACCOUNT_MATCH_POLICY and source_field in SALE_NAME_PATHS)
            or (context.get("policy") == SALE_IDENTITY_MATCH_POLICY and source_field in VERIFIED_ID_PATHS
                and len(context.get("seller_source_sha256") or "") == 64)):
        return "invalid_frozen_seller_source"
    proof_pois = set(context.get("poi_ids", ()))
    matching_rows = [row for row in roster_rows if str(row.get("poi_id") or "").strip() in (proof_pois or {""})]
    store_context = context.get("store_evidence") or {}
    try:
        eligible = _qualified_merchant_records(matching_rows)
        if seller_pois(eligible) != proof_pois:
            return "frozen_seller_pois_not_eligible"
        evidence = None
        if store_context:
            evidence = frozen_store_evidence(session, qualification_version=version, version_id=store_context.get("version_id"))
            if evidence.as_context() != store_context:
                return "inconsistent_frozen_store_evidence"
        if _candidate_store_ids(session, eligible, evidence=evidence) != {result.sale_store_id}:
            return "inconsistent_frozen_sale_store"
    except (StoreEvidenceError, AccountQualificationError) as exc:
        return f"frozen_seller:{exc}"
    return "+".join(sorted({row["account_type"] for row in eligible}))


def seller_replay_comparison(session, context, version, order):
    if not context or version is None:
        return ("missing_evidence",)
    if order is None:
        return ("order_missing",)
    store_version = (context.get("store_evidence") or {}).get("version_id")
    if store_version:
        session.info["monthly_store_evidence_version_id"] = store_version
    try:
        rows, source_field, account_name, seller = _qualified_sale_source(session, version=version, order=order)
    except AccountQualificationError as exc:
        return (f"seller_replay:{exc}",)
    finally:
        session.info.pop("monthly_store_evidence_version_id", None)
    seller_digest = digest((seller.douyin_id, seller.source_field, seller.source_ids)) if seller else None
    actual = {"identity": {(row.get("account_id"), row.get("douyin_id")) for row in rows},
        "poi_ids": sorted(seller_pois(rows)), "source_field": source_field, "account_name": account_name,
        "policy": SALE_IDENTITY_MATCH_POLICY if seller else SALE_ACCOUNT_MATCH_POLICY,
        "seller_source_sha256": seller_digest}
    expected = {**context, "identity": {(context.get("account_id"), context.get("douyin_id"))}}
    return tuple(field for field, value in actual.items() if value != expected.get(field)) or ("exact_match",)


def trace_personal_binding_cohort(session, store_ids):
    bills = {bill.statement_id: bill for bill in session.scalars(select(SettlementStatement).where(
        SettlementStatement.statement_month == MONTH, SettlementStatement.is_current.is_(True),
        SettlementStatement.statement_status.in_((2, 3, 4)), SettlementStatement.store_id.in_(sorted(store_ids)),
    ))}
    if {bill.store_id for bill in bills.values()} != store_ids or len(bills) != len(store_ids):
        raise ValueError("The billed stores do not match the verified personal-binding cohort")
    entries = session.execute(select(SettlementStatementEntry, SettlementFeeResult).outerjoin(
        SettlementFeeResult, SettlementFeeResult.fee_result_id == SettlementStatementEntry.original_fee_result_id,
    ).where(SettlementStatementEntry.statement_id.in_(sorted(bills)))).all()
    version_ids = {result.account_qualification_version_id for _, result in entries
                   if result is not None and result.account_qualification_version_id}
    versions = {version.version_id: version for version in session.scalars(select(AccountQualificationVersion).where(
        AccountQualificationVersion.version_id.in_(sorted(version_ids)),
    ))}
    identities = {version.version_id: _frozen_roster_index(session, version)[2] for version in versions.values()}
    order_ids = {entry.order_id for entry, _ in entries if entry.fee_amount_cent > 0}
    orders = {order.order_id: order for order in session.scalars(select(RawDouyinOrder).where(
        RawDouyinOrder.order_id.in_(sorted(order_ids)),
    ))}
    amounts = Counter()
    positive = defaultdict(Counter)
    coupons = set()
    seller_ids = set()
    matched_personal_rows = 0
    replay_comparisons = Counter()
    checked = Counter()
    different_sale_store = set()
    for entry, result in entries:
        amounts[entry.statement_id, entry.fee_direction] += entry.fee_amount_cent
        checked["zero_amount" if not entry.fee_amount_cent else "nonzero_amount"] += 1
        if entry.fee_amount_cent <= 0:
            continue
        coupons.add(entry.coupon_id)
        bill = bills[entry.statement_id]
        if result is None:
            source_type = "fee_result_missing"
        elif ((result.coupon_id, result.order_id, result.fee_direction, result.original_business_month)
              != (entry.coupon_id, entry.order_id, entry.fee_direction, entry.original_business_month)
              or (result.sale_store_id if entry.fee_direction == 1 else result.verify_store_id) != bill.store_id):
            source_type = "fee_result_mismatch"
        else:
            version_id = result.account_qualification_version_id
            roster = identities.get(version_id, {})
            version = versions.get(version_id)
            source_type = billed_seller_type(session, result, version, roster)
            context = result.sale_account_match_json or {}
            replay_comparisons["+".join(seller_replay_comparison(session, context, version, orders.get(result.order_id)))] += 1
            seller_id = (context.get("account_id"), context.get("douyin_id"))
            if all(seller_id):
                seller_ids.add(seller_id)
            if any(row["account_type"] == "个人号" for row in roster.get(seller_id, ())):
                matched_personal_rows += 1
            if entry.fee_direction == 2 and result.sale_store_id and result.sale_store_id != bill.store_id:
                different_sale_store.add(bill.store_id)
        counts = positive[entry.fee_direction, entry.original_business_month, source_type]
        counts["entries"] += 1
        counts["fee_cent"] += entry.fee_amount_cent
    fee_directions = {1: "promotion", 2: "management"}
    coverage = Counter()
    net = Counter()
    for bill in bills.values():
        bill_totals = {1: bill.promotion_net_fee_cent, 2: bill.management_net_fee_cent}
        for direction, total in bill_totals.items():
            if amounts[bill.statement_id, direction] != total:
                raise ValueError("A November statement total does not match its entries")
            net[fee_directions[direction]] += total
        fee_types = "+".join(name for direction, name in fee_directions.items() if bill_totals[direction])
        coverage[fee_types or "neither"] += 1
    return {"stores": len(bills), "entries": len(entries), "entry_coverage": dict(checked),
        "distinct_billed_sellers": len(seller_ids), "entries_with_personal_row_for_seller_identity": matched_personal_rows,
        "original_order_comparison": dict(replay_comparisons),
        "positive_coupons": len(coupons), "stores_by_net_fee_type": dict(coverage),
        "net_fee_cent": dict(net), "management_stores_with_other_selling_store": len(different_sale_store),
        "positive_entries_by_seller_type": [
            {"direction": fee_directions[direction], "business_month": business_month,
             "seller_type": seller_type, **counts}
            for (direction, business_month, seller_type), counts in sorted(positive.items())
        ]}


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
    fee_trace = None
    if cohort_digest == PERSONAL_BINDING_COHORT and type_counts == {("个人号",): 46}:
        fee_trace = trace_personal_binding_cohort(session, unsupported_ids)
    return {"month": MONTH, "observed_at": datetime.now(UTC).isoformat(), "visible_bills": total,
        "pending_stores": len(pending), "missing_scoped_accounts": len(awaiting),
        "store_role_can_confirm_by_default": bool(pages & defaults),
        "by_batch": {key: dict(value) for key, value in counts.items()}, "by_reason": dict(reasons), "stores": rows,
        "personal_store_fee_trace": fee_trace,
        "unsupported_account_type_cohort": {"store_count": len(unsupported_ids), "sha256": cohort_digest,
            "groups": [{"type_labels": list(labels), "stores": count} for labels, count in sorted(type_counts.items())]}}


if __name__ == "__main__":
    signal.alarm(150)
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '12s'"))
        print(json.dumps({"november_store_onboarding": audit(session)}, sort_keys=True, ensure_ascii=True))
