"""Read the live November receipt and replay the SKU exclusion without writing bills."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import re
import signal
import sys
from time import monotonic
from types import ModuleType
from unittest.mock import patch

from sqlalchemy import event, func, or_, select, text
from sqlalchemy.orm import load_only

from apps.api.dy_api.access_control import effective_page_keys, required_page_keys_for_api_path
from apps.api.dy_api.auth import user_store_ids
from apps.api.dy_api.dashboard_publications.finance import _period_snapshot, monthly
from apps.api.dy_api.dashboard_publications.period_readiness import availability
from apps.api.dy_api.dashboard_publications.schema import heads, runs
from apps.api.dy_api.dashboard_publications.sources import source_fingerprint
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    AccountQualificationObservation, ComponentHeartbeat, DataQualityIssue, DimStore, DimStorePoiMapping, JobRun, RawDouyinClue,
    RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementFeeAdjustment, SettlementFeeResult,
    SettlementFeeResultCurrent, SettlementMonthClose, SettlementStatement,
    SettlementStatementConfirmation, SettlementStatementEntry, SettlementStatementVisibility, User, UserStoreScope,
)
from apps.api.dy_api.routes.dashboard import _statement_confirmable_amounts, _visible_billing_statement_condition
from apps.worker import monthly_close_scope as scope_module, settlement
from apps.worker.account_qualification import frozen_version
from apps.worker.collectors.normalizers import source_datetime
from apps.worker.month_close import _calculation_inputs_digest, published_days_revisions
from apps.worker.monthly_personal_exclusions import _merchant_craftsman_binding_proof, _outside_subaccount_roster
from apps.worker.standalone_month_close import APPROVAL_KEY, standalone_close_month
from src.dy_data.settlement_schedule import monthly_settlement_enabled


# Errors emitted after the new SKU check in the primary fee calculation.
PRIMARY_FEE_ERRORS = {
    settlement.MISSING_SKU_FEE_RULE_ISSUE,
    "dual_fee_inactive_or_unknown_sku",
    "dual_fee_unstable_owner_account",
    "dual_fee_monthend_account_qualification",
    "dual_fee_missing_sale_store",
    "dual_fee_unknown_or_out_of_scope_channel",
    "dual_fee_missing_business_time",
    "dual_fee_missing_verify_store",
    "dual_fee_missing_scope_rule",
    "dual_fee_missing_coupon_amount",
    "dual_fee_refund_event_evidence_missing",
}


def load_candidate():
    """Load exact candidate identity readers in this isolated, read-only process."""
    modules = {}
    for path, contents in globals().get("candidate_sources", {}).items():
        name = path.replace("/", ".")
        module = ModuleType(name)
        module.__file__ = path + ".py"
        module.__package__ = name.rsplit(".", 1)[0]
        sys.modules[name] = module
        exec(compile(contents, module.__file__, "exec"), module.__dict__)
        modules[name] = module
    return modules


def confirmation_state(session, month: str, *, store_ids=None) -> dict:
    _, report = _statement_confirmation_state(session, month, store_ids=store_ids)
    return report


def _statement_confirmation_state(session, month: str, *, store_ids=None):
    bill_query = select(SettlementStatement).where(
        SettlementStatement.statement_month == month,
        SettlementStatement.is_current.is_(True),
        SettlementStatement.statement_status.in_((2, 3, 4)),
    )
    if store_ids is not None:
        bill_query = bill_query.where(SettlementStatement.store_id.in_(sorted(store_ids)))
    bills = list(session.scalars(bill_query))
    issued = {bill.store_id for bill in bills}
    bill_ids = {bill.statement_id for bill in bills}
    statuses = Counter(bill.statement_status for bill in bills)
    confirmations = Counter()
    confirmed_directions = set()
    for record in session.scalars(select(SettlementStatementConfirmation).where(
        SettlementStatementConfirmation.statement_id.in_(bill_ids),
    )):
        confirmed_directions.add((record.statement_id, record.fee_direction))
        if record.confirmation_status == 1:
            confirmations[record.fee_direction] += 1

    settlement_head = session.scalar(select(heads.c.publication_id).where(heads.c.module == "settlement"))
    visible = set(session.scalars(select(monthly.c.statement["statement_id"].as_string()).where(
        monthly.c.publication_id == settlement_head,
        monthly.c.month == month,
        monthly.c.product_scope == "all",
        monthly.c.product_type == "all",
    ))) & bill_ids
    visibility_receipts = set(session.scalars(select(SettlementStatementVisibility.statement_id).where(
        SettlementStatementVisibility.statement_id.in_(visible),
    )))
    pending_directions = {
        direction: sum((statement_id, direction) not in confirmed_directions for statement_id in visible)
        for direction in (1, 2)
    }
    pending_store_ids = {
        bill.store_id for bill in bills if bill.statement_id in visible
        and any((bill.statement_id, d) not in confirmed_directions for d in (1, 2))
    }
    linked = select(UserStoreScope.user_id).where(UserStoreScope.store_id.in_(pending_store_ids))
    has_configured_password = User.password_hash.is_not(None) & (User.password_hash != "")
    users = session.execute(select(User, has_configured_password).options(load_only(
        User.user_id, User.role, User.store_scope_mode, User.org_scope, User.status, User.is_initialized,
    )).where(
        User.role == "store",
        or_(User.user_id.in_(linked), User.store_scope_mode == "all", User.org_scope.is_not(None)),
    ))
    pages = required_page_keys_for_api_path("/api/v1/store-settlements/receipt/confirmations", "POST")
    assert pages, "Store confirmation page permission route did not resolve"
    stores_with_account = set()
    stores_with_active_account = set()
    stores_with_eligible_accounts = set()
    for user, can_log_in in users:
        scope = pending_store_ids if user.store_scope_mode == "all" else set(user_store_ids(session, user.user_id))
        covered = pending_store_ids & scope
        stores_with_account.update(covered)
        if user.status != "active" or not user.is_initialized or not can_log_in or not covered:
            continue
        stores_with_active_account.update(covered)
        if set(pages).intersection(effective_page_keys(session, user)):
            stores_with_eligible_accounts.update(covered)
    readable_statement_ids = set(session.scalars(select(SettlementStatement.statement_id).where(
        SettlementStatement.statement_id.in_(visible), _visible_billing_statement_condition(),
    )))
    ready_by_direction = {"PROMOTION": set(), "MANAGEMENT": set()}
    period = _period_snapshot(session, settlement_head)
    for bill in bills:
        if (bill.store_id in stores_with_eligible_accounts and bill.statement_id in readable_statement_ids
                and availability(period, month, store_id=bill.store_id)["monthly_ready"]):
            amounts = _statement_confirmable_amounts(session, bill)
            for direction_name, direction_code in (("PROMOTION", 1), ("MANAGEMENT", 2)):
                if amounts.get(direction_name) is not None and (bill.statement_id, direction_code) not in confirmed_directions:
                    ready_by_direction[direction_name].add(bill.store_id)
    promotion_ready, management_ready = ready_by_direction["PROMOTION"], ready_by_direction["MANAGEMENT"]
    return issued, {
        "issued_stores": len(issued),
        "pending_statement_status": statuses[2],
        "confirmed_statement_status": statuses[3],
        "locked_statement_status": statuses[4],
        "visible_statements": len(visible),
        "visible_statements_with_visibility_receipt": len(visibility_receipts),
        "visible_stores_with_unconfirmed_direction": len(pending_store_ids),
        "visible_pending_stores_with_an_active_permitted_store_account": len(stores_with_eligible_accounts),
        "visible_pending_stores_ready_to_confirm_on_the_page": len(promotion_ready | management_ready),
        "visible_pending_stores_ready_to_confirm_both_directions": len(promotion_ready & management_ready),
        "visible_pending_stores_ready_to_confirm_promotion": len(promotion_ready),
        "visible_pending_stores_ready_to_confirm_management": len(management_ready),
        "visible_pending_stores_without_a_scoped_store_account": len(pending_store_ids - stores_with_account),
        "visible_pending_stores_without_a_login_ready_store_account": len(stores_with_account - stores_with_active_account),
        "visible_pending_stores_without_confirmation_page_permission": len(stores_with_active_account - stores_with_eligible_accounts),
        "visible_pending_promotion": pending_directions[1],
        "visible_pending_management": pending_directions[2],
        "confirmed_promotion": confirmations[1],
        "confirmed_management": confirmations[2],
    }


def audit(session, month: str, *, compare_digest: bool = True) -> dict:
    source_close = session.get(SettlementMonthClose, month)
    if source_close is None:
        raise ValueError("Month has no settlement receipt")
    version = frozen_version(session, month)
    standalone = standalone_close_month(session, version.version_id) == month
    if standalone:
        session.info[APPROVAL_KEY] = month

    cohort = settlement.select_coupon_ids_by_verify_business_month(session, month, monthly=True)
    coupon_set = set(cohort)
    issues = list(session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == source_close.source_job_id,
        DataQualityIssue.severity == "error",
        DataQualityIssue.issue_type.in_(PRIMARY_FEE_ERRORS),
    )))
    relevant_coupons = {issue.coupon_id for issue in issues if issue.coupon_id in coupon_set}
    coupons = {
        coupon.coupon_id: coupon
        for coupon in session.scalars(select(RawDouyinOrderCoupon).where(
            RawDouyinOrderCoupon.coupon_id.in_(relevant_coupons),
        ))
    }

    @lru_cache(maxsize=None)
    def has_rule(sku_id, business_date):
        return settlement._match_fee_rule(session, sku_id, business_date) is not None

    @lru_cache(maxsize=None)
    def excluded_coupon(coupon_id: str) -> bool:
        coupon = coupons.get(coupon_id)
        if coupon is None:
            return False
        order = settlement._raw_order_for_coupon(session, coupon)
        verify, unproven = settlement._monthly_verify_for_close(session, coupon_id, month)
        if order is None or not order.sku_id or not order.sku_id.strip() or not verify or unproven is not None:
            return False
        day = settlement._business_date(verify.verify_time)
        if day is None or day < settlement.FORMAL_SETTLEMENT_START or day.strftime("%Y-%m") != month:
            return False
        return not has_rule(order.sku_id, day) and (
            not verify.sku_id or verify.sku_id == order.sku_id or not has_rule(verify.sku_id, day)
        )

    originally_excluded = scope_module._is_confirmed_exclusion
    new_exclusions = {
        issue.issue_id: issue
        for issue in issues
        if issue.coupon_id in coupon_set
        and (issue.raw_context_json or {}).get("fee_direction") in (1, 2)
        and not originally_excluded(issue) and excluded_coupon(issue.coupon_id)
    }
    excluded_keys = {
        (issue.coupon_id, issue.raw_context_json["fee_direction"])
        for issue in new_exclusions.values()
    }
    excluded_coupons = {coupon_id for coupon_id, _ in excluded_keys}
    overlap = set(session.execute(select(
        SettlementFeeResult.coupon_id, SettlementFeeResult.fee_direction,
    ).join(SettlementFeeResultCurrent, SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id)
      .where(SettlementFeeResult.original_business_month == month, SettlementFeeResult.coupon_id.in_(excluded_coupons))))
    financial_overlap = len(excluded_keys.intersection(overlap))
    args = dict(month=month, calculation_run_id=source_close.source_job_id,
                qualification_version_id=version.version_id, coupon_ids=cohort)
    locate = lru_cache(maxsize=None)(scope_module._exact_issue_stores)
    with patch.object(scope_module, "_exact_issue_stores", locate):
        before = scope_module.inspect_month_close_scope(session, **args)
        with patch.object(scope_module, "_is_confirmed_exclusion",
                          lambda issue: issue.issue_id in new_exclusions or originally_excluded(issue)):
            after = scope_module.inspect_month_close_scope(session, **args)
    remaining = {}
    remaining_evidence = {}
    located_references_by_reason = {}
    for issue in session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == source_close.source_job_id,
        DataQualityIssue.severity == "error",
    )):
        if issue.issue_id in new_exclusions or originally_excluded(issue):
            continue
        context = issue.raw_context_json or {}
        direction = context.get("fee_direction")
        drift = (issue.issue_type == scope_module.DRIFT_ISSUE_TYPE
                 and context.get("reason_code") == "monthly_personal_exclusion_fee_history_changed")
        stores = (locate(session, issue.coupon_id, direction, month=month, verify_id=context.get("verify_id"))
                  if issue.coupon_id and direction in (1, 2) and not drift else None)
        if stores:
            reason = context.get("reason_code") or issue.issue_type
            references = located_references_by_reason.setdefault((issue.issue_type, reason), {})
            for store_id in stores:
                references.setdefault(store_id, set()).add((issue.coupon_id, direction))
        else:
            key = (issue.coupon_id, direction)
            remaining.setdefault(key, set()).add(issue.issue_type)
            remaining_evidence[key] = context
    unlocated_reasons = Counter(
        next(iter(reasons)) if len(reasons) == 1 else "multiple_reasons" for reasons in remaining.values()
    )
    account_findings = Counter()
    cancellation_findings = Counter()
    cancellation_workbook_keys = set()
    for (coupon_id, direction), reason in remaining.items():
        context = remaining_evidence[coupon_id, direction]
        if "dual_fee_monthend_account_qualification" in reason:
            account_findings[context.get("reason_code") or "no_reason_code"] += 1
        if not any(item.startswith("dual_fee_cancelled_verify_") for item in reason):
            continue
        verify_id = context.get("verify_id")
        verify = session.get(RawDouyinVerifyRecord, verify_id) if verify_id else None
        if verify is None:
            cancellation_findings["missing_verify_record"] += 1
            continue
        history = session.scalar(select(SettlementFeeResult.fee_result_id).where(
            SettlementFeeResult.coupon_id == coupon_id, SettlementFeeResult.fee_direction == direction,
        ).limit(1))
        has_basis = settlement._cancelled_record_has_verified_basis(session, verify)
        cancellation_findings["directions_with_current_record"] += 1
        cancellation_findings["directions_with_original_fee_history"] += bool(history)
        cancellation_findings["directions_with_proven_prior_verification"] += bool(has_basis)
        cancellation_findings["directions_missing_verified_time"] += verify.verify_time is None
        cancellation_findings["directions_missing_cancellation_time"] += verify.cancel_time is None
        cancellation_findings["directions_missing_poi"] += not verify.poi_id
        cancellation_findings["directions_without_order_coupon"] += coupon_id is None
        same_month = (verify.cancel_time is not None and verify.verify_time is not None
                      and settlement._business_month(verify.cancel_time) == month
                      and settlement._business_month(verify.verify_time) == month
                      and settlement._as_utc(verify.cancel_time) >= settlement._as_utc(verify.verify_time))
        raw = verify.raw_payload or {}
        raw_cancel_time = source_datetime(raw.get("cancel_time"))
        cancellation_findings["no_fee_history_and_timely_same_month_cancellation"] += bool(
            same_month and not history and raw_cancel_time
            and settlement._as_utc(raw_cancel_time) == settlement._as_utc(verify.cancel_time))
        if reason & {"dual_fee_cancelled_verify_event_unproven", "dual_fee_cancelled_verify_basis_unproven"}:
            verify_month_start, verify_month_end = settlement._accounting_month_bounds(month)
            other_events = list(session.scalars(select(RawDouyinVerifyRecord).where(
                RawDouyinVerifyRecord.coupon_id == coupon_id,
                RawDouyinVerifyRecord.verify_id != verify.verify_id,
                RawDouyinVerifyRecord.verify_time >= verify_month_start,
                RawDouyinVerifyRecord.verify_time < verify_month_end,
            )))
            cancellation_findings["has_other_events_in_month"] += bool(other_events)
            cancellation_findings["has_multiple_other_events_in_month"] += len(other_events) > 1
            cancellation_findings["has_another_cancelled_event_in_month"] += any(event.cancel_time for event in other_events)
        if same_month and not history and verify.poi_id:
            coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == coupon_id))
            order = settlement._raw_order_for_coupon(session, coupon) if coupon is not None else None
            if order is not None:
                at = settlement._as_utc(verify.verify_time).astimezone(settlement.SHANGHAI)
                cancelled_at = settlement._as_utc(verify.cancel_time).astimezone(settlement.SHANGHAI)
                key = (order.order_id, verify.poi_id, at.strftime("%Y-%m-%d %H:%M:%S"),
                       cancelled_at.strftime("%Y-%m-%d %H:%M:%S"))
                cancellation_workbook_keys.add(sha256("\x1f".join(key).encode()).hexdigest())

    issued, confirmation = _statement_confirmation_state(session, month)
    source = settlement._sparse_authority_source((month,))
    priced = {
        store_id
        for store_id, _direction in session.execute(
            select(source.c.store_id, source.c.fee_direction)
            .where(source.c.store_id.is_not(None))
            .group_by(source.c.store_id, source.c.fee_direction)
            .having(func.sum(source.c.fee_amount_cent) != 0)
        )
    }
    priced_unissued = priced - issued
    priced_located_holds = priced_unissued & after.blocked_store_ids
    store_labels = {
        row.store_id: {"store_name": row.store_name, "store_code": row.service_store_code}
        for row in session.execute(select(
            DimStore.store_id, DimStore.store_name, DimStore.service_store_code,
        ).where(DimStore.store_id.in_(priced_located_holds)))
    }
    explained = set()
    located_hold_counts = []
    for (issue_type, reason), references in sorted(located_references_by_reason.items()):
        affected = references.keys() & priced_located_holds
        if affected:
            explained.update(affected)
            items = set().union(*(references[store_id] for store_id in affected))
            located_hold_counts.append({
                "issue_type": issue_type,
                "reason": reason,
                "stores": len(affected),
                "coupons": len({coupon_id for coupon_id, _ in items}),
                "fee_directions": dict(Counter(direction for _, direction in items)),
                "store_details": sorted(
                    ({**store_labels[store_id], "fee_items": len(references[store_id])} for store_id in affected),
                    key=lambda row: (row["store_code"] or "", row["store_name"]),
                ),
            })

    digest_matches = None
    digest_error = None
    if compare_digest:
        try:
            with session.begin_nested():
                revisions = published_days_revisions(session, month)
                if revisions:
                    digest_matches = (
                        _calculation_inputs_digest(session, month, revisions, monthly=True)
                        == source_close.source_input_sha256
                    )
        except Exception as error:
            # Preserve the bounded replay if the separate input comparison cannot finish.
            digest_matches = None
            digest_error = type(error).__name__

    candidate_reasons = Counter()
    candidate_voids = Counter()
    prior_void_receipts = Counter()
    candidate_channel_history = {}
    remaining_cancellation = Counter()
    mapping_evidence = Counter()
    unmapped_identities = Counter()
    unmatched_identity = Counter()
    candidates = load_candidate()
    reader = candidates.get("apps.worker.account_qualification")
    candidate_digest = {}
    if reader is not None:
        # The deployed reader filled its own roster index first. A fresh
        # candidate process has an empty Session cache.
        session.info.pop("account_qualification_name_indexes", None)
        cancellation_reader = candidates.get("apps.worker.settlement")
        if cancellation_reader is not None and globals().get("check_prior_voids"):
            tested = {}
            prior_voids = session.scalars(select(DataQualityIssue).where(
                DataQualityIssue.source_run_id == source_close.source_job_id,
                DataQualityIssue.issue_type == settlement.SAME_MONTH_UNBOOKED_CANCELLATION_ISSUE,
            ))
            for issue in prior_voids:
                info = issue.raw_context_json or {}
                key = (info.get("verify_id"), info.get("retained_verify_id"))
                if key not in tested:
                    record = session.get(RawDouyinVerifyRecord, key[0]) if key[0] else None
                    retained = session.get(RawDouyinVerifyRecord, key[1]) if key[1] else None
                    tested[key] = bool(record and cancellation_reader._unbooked_same_month_cancellation(
                        session, record, month, retained_verify=retained,
                    ))
                prior_void_receipts["verified" if tested[key] else "requires_review"] += 1
        authorized_channels = {"live", "short_video"}
        channel_rules = cancellation_reader or settlement
        explicit_exclusions = channel_rules.KNOWN_NONCOMMISSION_CHANNELS
        new_channels = explicit_exclusions - settlement.KNOWN_NONCOMMISSION_CHANNELS
        if new_channels:
            exact_channel_coupons = [
                coupon_id for coupon_id, order in session.execute(
                    select(RawDouyinOrderCoupon.coupon_id, RawDouyinOrder)
                    .join(RawDouyinOrder, RawDouyinOrderCoupon.raw_order_id == RawDouyinOrder.id)
                    .where(
                        RawDouyinOrderCoupon.coupon_id.in_(cohort),
                        RawDouyinOrderCoupon.order_id == RawDouyinOrder.order_id,
                        func.trim(RawDouyinOrder.sale_channel).in_(new_channels),
                    ),
                )
                if channel_rules._dual_sale_channel(order) not in authorized_channels
            ]
            candidate_channel_history["coupon_count"] = len(exact_channel_coupons)
            for model in (SettlementFeeResult, SettlementFeeAdjustment, SettlementStatementEntry):
                candidate_channel_history[model.__tablename__] = session.scalar(
                    select(func.count()).select_from(model).where(model.coupon_id.in_(exact_channel_coupons)),
                )
        for (coupon_id, _direction), reasons in remaining.items():
            if cancellation_reader is not None and any(item.startswith("dual_fee_cancelled_verify_") for item in reasons):
                context = remaining_evidence[coupon_id, _direction]
                verify_id = context.get("verify_id")
                current_verify = session.get(RawDouyinVerifyRecord, verify_id) if verify_id else None
                method = getattr(cancellation_reader, "_unbooked_same_month_cancellation", None)
                selected_verify, unproven = (None, None)
                if "dual_fee_cancelled_verify_event_unproven" in reasons:
                    selected_verify, unproven = settlement._monthly_verify_for_close(session, coupon_id, month)
                proven = current_verify is not None and method is not None and method(
                    session, current_verify, month, retained_verify=selected_verify,
                )
                candidate_voids["confirmed_unbooked_void" if proven else "still_unproven"] += 1
                if not proven and current_verify is not None:
                    alternate = session.scalar(select(RawDouyinVerifyRecord.verify_id).where(
                        RawDouyinVerifyRecord.coupon_id == coupon_id,
                        RawDouyinVerifyRecord.verify_id != current_verify.verify_id,
                        RawDouyinVerifyRecord.verify_time < version.cutoff_at,
                    ).limit(1))
                    history = session.scalar(select(SettlementFeeResult.fee_result_id).where(
                        SettlementFeeResult.coupon_id == coupon_id,
                    ).limit(1))
                    adjustment = session.scalar(select(SettlementFeeAdjustment.adjustment_id).where(
                        SettlementFeeAdjustment.coupon_id == coupon_id,
                    ).limit(1))
                    remaining_cancellation["alternate_verification_exists"] += bool(alternate)
                    remaining_cancellation["any_fee_history_exists"] += bool(history)
                    remaining_cancellation["any_adjustment_exists"] += bool(adjustment)
                    if selected_verify is not None and selected_verify.verify_id != current_verify.verify_id:
                        timing = ("later" if settlement._as_utc(selected_verify.verify_time)
                                  > settlement._as_utc(current_verify.cancel_time) else "earlier")
                        remaining_cancellation["other_selected_verification:" + timing] += 1
                    elif unproven is not None:
                        remaining_cancellation["latest_verification_still_unproven"] += 1
            if "dual_fee_monthend_account_qualification" not in reasons:
                continue
            coupon = session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == coupon_id))
            order = settlement._raw_order_for_coupon(session, coupon) if coupon is not None else None
            if order is None:
                candidate_reasons["order_missing"] += 1
                continue
            paid_date = settlement._business_date(order.pay_time or order.sale_time)
            if paid_date is not None and paid_date < settlement.FORMAL_SETTLEMENT_START:
                candidate_reasons["payment_before_start"] += 1
                continue
            channel = settlement._dual_sale_channel(order)
            raw_channel = settlement._normalized(order.sale_channel).replace("-", "_")
            if channel not in authorized_channels and raw_channel in explicit_exclusions:
                candidate_reasons["noncommission_channel"] += 1
                continue
            try:
                match = reader.qualified_sale_match(session, version=version, order=order)
            except reader.AccountQualificationError as error:
                candidate_reasons[str(error)] += 1
                if str(error) == "qualification_sale_name_unmatched":
                    if order.owner_douyin_uid:
                        unmatched_identity["source_has_handle"] += 1
                    if order.owner_account_id:
                        unmatched_identity["source_has_owner_uid"] += 1
                    clue_row = session.scalar(select(RawDouyinClue.clue_row_key).where(
                        RawDouyinClue.order_id == order.order_id,
                    ).limit(1))
                    if clue_row:
                        unmatched_identity["same_order_clue_exists"] += 1
                    if order.owner_douyin_uid:
                        handle_digest = sha256(order.owner_douyin_uid.encode()).hexdigest()
                        handle = _outside_subaccount_roster(session, version, order, handle_digest)
                        if handle:
                            unmatched_identity["existing_role_specific_bindings_complete"] += bool(
                                _merchant_craftsman_binding_proof(session, version, order, handle))
                if str(error) == "qualification_name_store_unmapped":
                    rows, _, _, _ = reader._qualified_sale_source(session, version=version, order=order)
                    traits = set()
                    for row in rows:
                        traits.add("account_type:" + row["account_type"])
                        unmapped_identities[(row["account_id"], row["douyin_id"], row.get("poi_id"))] += 1
                        poi = row.get("poi_id")
                        if poi:
                            traits.add("has_frozen_poi")
                            for mapping in session.scalars(select(DimStorePoiMapping).where(DimStorePoiMapping.poi_id == poi)):
                                traits.add("current_poi_map_present")
                                if mapping.source_observed_at and reader.utc(mapping.source_observed_at) < reader.utc(version.cutoff_at):
                                    traits.add("poi_map_observed_before_cutoff")
                        store = session.get(DimStore, row["account_id"])
                        if store is not None and reader.utc(store.created_at) < reader.utc(version.cutoff_at):
                            traits.add("exact_account_store_existed_at_cutoff")
                    mapping_evidence.update(traits)
            else:
                candidate_reasons["candidate_store_resolved:" + match.source_field] += 1
        if (candidate_month := candidates.get("apps.worker.month_close")) is not None:
            started = monotonic()
            connection = session.connection()
            statements = []

            def before_query(conn, cursor, statement, parameters, context, executemany):
                if statement.lstrip().lower().startswith(("select", "with")):
                    tables = list(dict.fromkeys(re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", statement, re.I)))
                    statements.append([statement, parameters, tables, monotonic(), None])

            def after_query(conn, cursor, statement, parameters, context, executemany):
                if statements and statements[-1][0] == statement:
                    statements[-1][4] = round(monotonic() - statements[-1][3], 3)

            event.listen(connection, "before_cursor_execute", before_query)
            event.listen(connection, "after_cursor_execute", after_query)
            try:
                with session.begin_nested():
                    session.execute(text("SET LOCAL statement_timeout = '65s'"))
                    revisions = candidate_month.published_days_revisions(session, month)
                    result = (candidate_month._calculation_inputs_digest(session, month, revisions, monthly=True)
                              if revisions else None)
                    candidate_digest["ready"] = result is not None and len(result) == 64
                    candidate_digest["differs_from_committed"] = result is not None and result != source_close.source_input_sha256
                    candidate_digest["published_days"] = len(revisions or ())
            except Exception as error:
                candidate_digest["ready"] = False
                candidate_digest["error_type"] = type(error).__name__
                candidate_digest["sqlstate"] = getattr(getattr(error, "orig", None), "sqlstate", None)
                candidate_digest["query_diagnostics"] = [{"tables": item[2], "seconds": item[4],
                    "select_number": i} for i, item in enumerate(statements, 1)]
            finally:
                event.remove(connection, "before_cursor_execute", before_query)
                event.remove(connection, "after_cursor_execute", after_query)
            if statements and candidate_digest.get("sqlstate") == "57014":
                sql, params, tables, _, _ = statements[-1]
                candidate_digest["last_statement_tables"] = tables
                candidate_digest["last_statement_fingerprint"] = sha256(sql.encode()).hexdigest()
                try:
                    with session.begin_nested():
                        plan = connection.exec_driver_sql("EXPLAIN (FORMAT JSON) " + sql, params).scalar_one()[0]["Plan"]
                        def compact(node):
                            return {key: node[key] for key in ("Node Type", "Relation Name", "Index Name", "Plan Rows", "Total Cost")
                                    if key in node} | {"children": [compact(child) for child in node.get("Plans", ())]}
                        candidate_digest["plan"] = compact(plan)
                except Exception as error:
                    candidate_digest["plan_error"] = type(error).__name__
            candidate_digest["seconds"] = round(monotonic() - started, 2)

    exclusions = Counter()
    confirmed_channel_directions = Counter()
    for issue in session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == source_close.source_job_id,
        DataQualityIssue.severity == "info",
    )):
        if scope_module._is_confirmed_exclusion(issue):
            detail = issue.raw_context_json or {}
            reason = detail.get("reason_code") or issue.issue_type
            exclusions[reason] += 1
            if reason == "noncommission_channel" and detail.get("sale_channel"):
                confirmed_channel_directions[detail["sale_channel"]] += 1
    return {
        "observed_utc": datetime.now(timezone.utc).isoformat(),
        "month": month,
        "receipt_updated_at": source_close.updated_at.isoformat(),
        "receipt_job_id": source_close.source_job_id,
        "receipt_complete": source_close.is_complete,
        "standalone_month": standalone,
        "source_digest_matches_receipt": digest_matches,
        "source_digest_error": digest_error,
        "primary_coupon_count": len(cohort),
        **confirmation,
        "calculated_nonzero_stores": len(priced),
        "calculated_nonzero_without_statement": len(priced_unissued),
        "stored_blocked_store_count": len(source_close.blocked_store_ids),
        "stored_unscoped_issue_count": source_close.unscoped_issue_count,
        "scope_before": len(before.blocked_store_ids),
        "scope_after_sku": len(after.blocked_store_ids),
        "unscoped_before": before.unscoped_issue_count,
        "unscoped_after_sku": after.unscoped_issue_count,
        "located_stores_released_by_sku": len(before.blocked_store_ids - after.blocked_store_ids),
        "priced_unissued_stores_held_after_sku": len(priced_located_holds),
        "priced_unissued_located_hold_reasons": located_hold_counts,
        "priced_unissued_located_without_direct_reason": len(priced_located_holds - explained),
        "priced_unissued_located_stores_released_by_sku": len(
            priced_unissued & (before.blocked_store_ids - after.blocked_store_ids)
        ),
        "priced_unissued_without_located_hold": len(priced_unissued - after.blocked_store_ids),
        "exclusion_distinct_coupons": len(excluded_coupons),
        "exclusion_fee_direction_rows": len(new_exclusions),
        "exclusion_existing_financial_result_pairs": financial_overlap,
        "can_publish_automatically_after_sku": after.can_publish and standalone,
        "confirmed_exclusion_issue_rows": dict(exclusions),
        "confirmed_excluded_channel_directions": dict(confirmed_channel_directions),
        "unlocated_reasons": dict(unlocated_reasons),
        "unlocated_account_reasons": dict(account_findings),
        "unlocated_cancellation_evidence": dict(cancellation_findings),
        "cancellation_workbook_keys": sorted(cancellation_workbook_keys),
        "candidate_sale_qualification": dict(candidate_reasons),
        "candidate_same_month_cancellation": dict(candidate_voids),
        "candidate_confirmed_channel_financial_history": candidate_channel_history,
        "candidate_prior_void_receipts": dict(prior_void_receipts),
        "candidate_cancellation_remaining_evidence": dict(remaining_cancellation),
        "candidate_unmapped_store_evidence": dict(mapping_evidence),
        "candidate_unmatched_identity_evidence": dict(unmatched_identity),
        "candidate_regions_for_local_authority_comparison": [
            {"account_id": account, "douyin_id": handle, "poi_id": poi, "direction_count": count}
            for (account, handle, poi), count in unmapped_identities.items()
        ],
        "candidate_input_digest": candidate_digest,
        "additional_unlocated_without_error_match": after.unscoped_issue_count - len(remaining),
        "database_revision": (session.scalar(text("SELECT version_num FROM alembic_version"))
                              if session.get_bind().dialect.name == "postgresql" else None),
    }


def settlement_publication_state(session) -> dict:
    active = session.execute(select(
        runs.c.id, runs.c.cutoff, runs.c.published_at, runs.c.source_fingerprint,
    ).join(heads, heads.c.publication_id == runs.c.id).where(heads.c.module == "settlement")).one_or_none()
    attempts = session.execute(select(
        runs.c.status, runs.c.error_code, runs.c.created_at, runs.c.published_at,
    ).where(runs.c.module == "settlement").order_by(runs.c.created_at.desc()).limit(3))
    return {
        "active": ({
            "id": active.id,
            "cutoff": active.cutoff.isoformat(),
            "published_at": active.published_at.isoformat(),
            "source_matches": source_fingerprint(session, "settlement", now=active.cutoff) == active.source_fingerprint,
        } if active else None),
        "attempts": [{
            "status": row.status, "error_code": row.error_code,
            "created_at": row.created_at.isoformat(),
            "published_at": row.published_at.isoformat() if row.published_at else None,
        } for row in attempts],
    }


def runtime_state(session, month: str) -> dict:
    from apps.api.dy_api.models import ClueMaterializationWorkItem, JobAttempt, JobImpactWatermark, JobStageRun
    from apps.worker.priority_scheduler import (
        _day_state, _live_heavy_job, _priority_rows_for_day, _resolve_daily_target_date,
        is_priority_cutoff_open, local_shanghai_now, priority_business_date,
    )
    from apps.worker.repositories import DOUYIN_RATE_LIMIT_ERROR_CODE, HEAVY_SYNC_CLAIM_LOCK_KEY, heavy_sync_rate_limit_cooldown_active
    from apps.worker.settlement_rebuild import SETTLEMENT_REBUILD_CLAIM_LOCK_KEY


    roster = AccountQualificationObservation
    last_daily = session.scalar(select(roster).where(
        roster.source_type == "daily_sale_identity", roster.state == "success", roster.complete.is_(True),
    ).order_by(roster.ended_at.desc()).limit(1))
    jobs = list(session.scalars(select(JobRun).where(
        JobRun.job_id.startswith("settlement-month-close-" + month + "-"),
    ).order_by(JobRun.started_at.desc(), JobRun.job_id.desc()).limit(5)))
    export_jobs = list(session.scalars(select(JobRun).where(
        JobRun.started_at > datetime.now(timezone.utc) - timedelta(days=3),
        or_(JobRun.job_name == "backend_aweme_export",
            JobRun.metadata_json["target"].as_string() == "backend_aweme_export"),
    ).order_by(JobRun.started_at.desc()).limit(3)))
    def job_state(job):
        return {"job_id": job.job_id, "status": job.status, "current_stage": job.current_stage,
                "started_at": job.started_at.isoformat(),
                "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                "error_code": job.error_code,
                "heartbeat_at": job.heartbeat_at.isoformat() if job.heartbeat_at else None,
                "progress": [job.progress_current, job.progress_total],
                "outcome": (job.metadata_json or {}).get("monthly_close_outcome")}
    current = session.get(SettlementMonthClose, month)
    local_now = local_shanghai_now()
    required_day = priority_business_date(local_now)
    target_day = _resolve_daily_target_date(session, required_day, local_now) or required_day
    daily_rows = _priority_rows_for_day(session, target_day)
    day_state = _day_state(target_day, daily_rows)
    parent = day_state.parent
    daily_children = [row for row in daily_rows if parent is not None and row.parent_job_id == parent.job_id]
    failed_children = []
    for row in daily_children:
        if row.status != "failed":
            continue
        attempts = session.scalars(select(JobAttempt).where(
            JobAttempt.job_id == row.job_id,
        ).order_by(JobAttempt.attempt_number)).all()
        stages = session.execute(select(JobStageRun.stage_name, JobStageRun.status).where(
            JobStageRun.job_id == row.job_id,
        )).all()
        failed_children.append(job_state(row) | {
            "kind": row.job_kind,
            "error_detail": (row.error_summary or row.error_message or "")[-7600:],
            "attempt_budget": [row.attempt_count, row.max_attempts],
            "attempts": [{"number": attempt.attempt_number, "type": attempt.exit_type,
                          "error_code": attempt.error_code, "error_summary": (attempt.error_summary or "")[-7600:]}
                         for attempt in attempts],
            "stage_statuses": dict(stages),
        })
    heavy = _live_heavy_job(session, local_now)
    heavy_scope = or_(JobRun.execution_slot == "heavy_sync", JobRun.job_name == "settlement_rebuild")
    cooldowns = list(session.scalars(select(JobRun).where(
        heavy_scope, JobRun.status == "retry_wait", JobRun.error_code == DOUYIN_RATE_LIMIT_ERROR_CODE,
        JobRun.next_retry_at > datetime.now(timezone.utc),
    ).order_by(JobRun.next_retry_at.desc()).limit(3)))
    other_active_claims = list(session.scalars(select(JobRun).where(
        heavy_scope, JobRun.status == "running",
    ).limit(5)))
    active_materialization = []
    for active in other_active_claims:
        if active.current_stage != "materialize":
            continue
        config = active.metadata_json or {}
        incremental = (
            config.get("clue_materialization_mode") == "incremental"
            or config.get("incremental_materialization") is True
        )
        scopes = {}
        latest_completed_at = None
        frozen_bound = None
        if incremental:
            work = ClueMaterializationWorkItem
            scope = config.get("clue_materialization_scope") or "clue_materialization"
            watermark = session.get(JobImpactWatermark, scope)
            query = select(
                work.state, func.count(), func.max(work.completed_at),
            ).where(work.scope == scope).group_by(work.state)
            if watermark is not None:
                frozen_bound = watermark.frozen_upper_bound_id
                query = query.where(work.impact_id <= frozen_bound)
            for state, count, latest in session.execute(query):
                scopes[state] = count
                if latest is not None:
                    latest_completed_at = latest.isoformat()
        active_materialization.append({
            "job_id": active.job_id, "incremental": incremental, "work_item_states": scopes,
            "latest_completed_at": latest_completed_at, "frozen_upper_bound": frozen_bound,
        })
    lock_counts = {}
    lock_holders = {}
    for name, key in (("heavy", HEAVY_SYNC_CLAIM_LOCK_KEY), ("settlement", SETTLEMENT_REBUILD_CLAIM_LOCK_KEY)):
        holder_rows = session.execute(text("""
            SELECT l.pid, l.mode AS lock_mode, a.state, a.wait_event_type, a.wait_event,
                   extract(epoch from clock_timestamp() - a.xact_start)::int AS transaction_seconds,
                   extract(epoch from clock_timestamp() - a.state_change)::int AS state_seconds,
                   cardinality(pg_blocking_pids(l.pid)) AS blockers,
                   CASE
                     WHEN a.query ILIKE '%pg_try_advisory_xact_lock%' THEN 'claim_lock'
                     WHEN a.query ILIKE '%dashboard_publication%' THEN 'dashboard_publication'
                     WHEN a.query ILIKE '%settlement_rebuild%' THEN 'settlement_rebuild'
                     WHEN a.query ILIKE '%job_runs%' THEN 'job_runs'
                     WHEN a.query ILIKE '%settlement%' THEN 'settlement'
                     WHEN a.query ILIKE '%commit%' THEN 'commit'
                     WHEN a.query IS NOT NULL THEN 'other'
                   END AS query_kind
            FROM pg_locks l
            LEFT JOIN pg_stat_activity a ON a.pid = l.pid
            WHERE l.locktype = 'advisory' AND l.granted
              AND l.classid::bigint = :upper AND l.objid::bigint = :lower AND l.objsubid = 1
        """), {"upper": (key >> 32) & 0xFFFFFFFF, "lower": key & 0xFFFFFFFF}).mappings().all()
        lock_counts[name] = len(holder_rows)
        lock_holders[name] = [dict(holder) for holder in holder_rows]
    samples = session.scalars(select(ComponentHeartbeat).where(
        ComponentHeartbeat.component_type == "worker",
        ComponentHeartbeat.last_heartbeat_at > datetime.now(timezone.utc) - timedelta(seconds=30),
        ComponentHeartbeat.activity_json["resource_guard"]["state"].as_string().is_not(None),
    ).order_by(ComponentHeartbeat.last_heartbeat_at.desc()).limit(3))
    guard_fields = ("state", "reasons", "allow_daily", "allow_history", "duration_seconds", "recovery_condition")
    return {
        "monthly_enabled": monthly_settlement_enabled(),
        "settlement_publication": settlement_publication_state(session),
        "active_materialization": active_materialization,
        "heavy_claim_gate": {"global_rate_limit_cooldown": heavy_sync_rate_limit_cooldown_active(session),
                             "cooldown_rows": [job_state(job) | {"retry_at": job.next_retry_at.isoformat()}
                                               for job in cooldowns],
                             "running_rows": [job_state(job) for job in other_active_claims],
                             "observed_claim_locks": lock_counts,
                             "claim_lock_holders": lock_holders,
                             "month_attempts": [jobs[0].attempt_count, jobs[0].max_attempts] if jobs else None},
        "resource_guard_samples": [{key: row.activity_json["resource_guard"].get(key) for key in guard_fields}
                                   for row in samples],
        "priority_daily": {"target_day": target_day.isoformat(), "state": day_state.state,
                           "cutoff_open": is_priority_cutoff_open(local_now),
                           "day_job_statuses": dict(Counter(row.status for row in day_state.rows)),
                           "parent": job_state(parent) if parent is not None else None,
                           "original_child_statuses": dict(Counter((row.job_kind or "") + ":" + row.status for row in daily_children)),
                           "recovery_generations": len((parent.metadata_json or {}).get("recovery_generations", [])) if parent else None,
                           "failed_children": failed_children,
                           "running_heavy_job": job_state(heavy) if heavy is not None else None},
        "month_receipt": ({"job_id": current.source_job_id, "is_complete": current.is_complete,
                           "updated_at": current.updated_at.isoformat(),
                           "unscoped_issue_count": current.unscoped_issue_count,
                           "blocked_store_count": len(current.blocked_store_ids)} if current is not None else None),
        "last_daily_roster": ({"ended_at": last_daily.ended_at.isoformat(), "record_count": last_daily.proof_json.get("record_count"),
                               "full_snapshot_saved": bool(last_daily.proof_json.get("full_content_sha256")),
                               "observed_change_count": len(last_daily.proof_json.get("changes", []))}
                              if last_daily is not None else None),
        "monthly_jobs": [job_state(job) for job in jobs],
        "recent_account_exports": [job_state(job) for job in export_jobs],
    }


if __name__ == "__main__":
    signal.alarm(260)
    worker_hashes = globals().get("expected_worker_hashes", {})
    for module, expected in worker_hashes.items():
        path = Path(import_module(module).__file__)
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Unexpected deployed source for {module}")
    factory = get_session_factory()
    if factory is None:
        raise SystemExit("production database unavailable")
    with factory() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '22s'"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        report = {} if globals().get("runtime_only") else audit(session, "2026-11", compare_digest=False)
        if "roster_channel_source" in globals():
            report["channel_check"] = audit_roster_channels(session, roster_channel_source)
        if globals().get("read_commission_monthly"):
            report["monthly_commission"] = audit_active_commission_ranking(session)
        report["verified_worker_source_modules"] = sorted(worker_hashes)
        try:
            with session.begin_nested():
                report["runtime"] = runtime_state(session, "2026-11")
        except Exception as error:
            report["runtime"] = {"error_type": type(error).__name__}
        session.rollback()
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
