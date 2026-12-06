"""Certify only the finite store impact proven by the frozen sales-name source."""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dy_api.models import (
    DataQualityIssue, DimStorePoiMapping, JobImpact, JobRun, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose,
)
from apps.worker import account_qualification as qualification, month_close, settlement, settlement_rebuild
from apps.worker.missing_fee_repair import NewFeeQuoteError
from apps.worker.monthly_close_scope import (
    _exact_issue_stores, inspect_month_close_scope, monthly_fee_evidence_condition,
)
from apps.worker.repositories import upsert_aweme_account, upsert_store, upsert_store_poi_mapping, upsert_verify_record
from account_qualification_fixtures import binding
from test_certified_month_close import _bills, _close
from test_data_settlement import _add_fee_rule, _dual_time, _load_dual_fee_fixture
from test_month_close_auto_bootstrap import MONTH, NOW, _quiet_sqlite_progress, _seed
from test_month_close_auto_bootstrap import bootstrap_session  # noqa: F401
from test_protected_billing_authority_postgres import postgres_engine  # noqa: F401


def test_certified_names_produce_fees_without_an_id_bridge(bootstrap_session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        upsert_store(writer, "wrong-live-store", "Wrong live store")
        upsert_aweme_account(writer, "owner-dual", store_id="wrong-live-store", binding_status="active")
        for order in writer.scalars(select(RawDouyinOrder)):
            order.owner_account_id = "opaque-transfer-id"
            order.raw_payload = {**order.raw_payload, "sale_info": {"transfer_uid": "opaque-transfer-id"}}
    _close(factory)
    with factory() as reader:
        assert reader.get(SettlementMonthClose, MONTH).is_complete
        assert {store: values[2:] for store, values in _bills(reader).items()} == {
            "store-sale": (6000, 0), "store-verify": (0, 4000),
        }
        results = list(reader.scalars(select(SettlementFeeResult).join(
            SettlementFeeResultCurrent, SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
        )))
        assert len(results) == 4
        assert {result.sale_account_match_json["policy"] for result in results} == {
            qualification.SALE_ACCOUNT_MATCH_POLICY,
        }
        assert {result.sale_account_match_json["store_id"] for result in results} == {"store-sale"}


@pytest.mark.parametrize("sku_state", ("unconfigured", "unattributed", "suspended", "zero"))
def test_sku_eligibility_keeps_other_coupons_in_both_store_bills(bootstrap_session, monkeypatch, sku_state):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        if sku_state in {"unconfigured", "unattributed"}:
            order = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
            order.sku_id = "sku-not-configured"
            writer.get(RawDouyinVerifyRecord, "verify-middle").sku_id = order.sku_id
            if sku_state == "unattributed":
                order.owner_account_name = None
                order.raw_payload = {"receipt_amount": 10001}
        else:
            _add_fee_rule(
                writer, "new-sku-rule", date(2026, 10, 10), promotion="0", management="0",
                status=2 if sku_state == "suspended" else 1,
            )
    _close(factory)
    with factory() as reader:
        scope = reader.get(SettlementMonthClose, MONTH)
        assert scope is not None
        assert (scope.is_complete, scope.blocked_store_ids, scope.unscoped_issue_count) == (True, [], 0)
        assert {store: values[2:] for store, values in _bills(reader).items()} == {
            "store-sale": (3000, 0), "store-verify": (0, 2000),
        }
        fees = list(reader.scalars(select(SettlementFeeResult).where(SettlementFeeResult.coupon_id == "middle")))
        issues = list(reader.scalars(select(DataQualityIssue).where(DataQualityIssue.coupon_id == "middle")))
        if sku_state == "zero":
            assert {fee.fee_direction: fee.fee_amount_cent for fee in fees} == {1: 0, 2: 0}
            assert issues == []
        else:
            assert fees == []
            assert {issue.raw_context_json["fee_direction"] for issue in issues} == {1, 2}
            assert all(issue.severity == "info" and issue.issue_type == "dual_fee_missing_fee_rule" for issue in issues)
            assert {issue.raw_context_json["rule_match_date"] for issue in issues} == {"2026-10-20"}


def test_postgres_sku_exclusion_does_not_hold_the_store(postgres_engine, monkeypatch):
    with Session(postgres_engine, autoflush=False) as session:
        test_sku_eligibility_keeps_other_coupons_in_both_store_bills(session, monkeypatch, "suspended")


def test_postgres_renamed_sales_account_retains_verified_id_basis(postgres_engine):
    from test_monthly_sale_identity import test_verified_order_id_recovers_renamed_seller_through_formal_fee_path

    with Session(postgres_engine, autoflush=False) as session:
        test_verified_order_id_recovers_renamed_seller_through_formal_fee_path(session)


@pytest.mark.parametrize(("verify_status", "source_matches"), (("2", True), ("2", False), ("verified", True)))
def test_cancellation_of_unbooked_coupon_requires_exact_same_month_source(
    bootstrap_session, monkeypatch, verify_status, source_matches,
):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        verify = writer.get(RawDouyinVerifyRecord, "verify-middle")
        verify.verify_status = verify_status
        verify.verify_time = _dual_time(10, 20 if source_matches else 22)
        verify.cancel_time = verify.verify_time + timedelta(hours=1)
        verify.source_run_id = "official-verify-history"
        verify.raw_payload = {
            "coupon_id": verify.coupon_id, "verify_id": verify.verify_id,
            "verify_time": int(verify.verify_time.timestamp()), "poi_id": verify.poi_id,
            "cancel_time": int(verify.cancel_time.timestamp()) if source_matches else None,
        }
    if verify_status == "verified":
        with factory(autoflush=False) as reader:
            coupon = reader.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == "middle"))
            order = reader.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
            with pytest.raises(NewFeeQuoteError, match="unbooked same-month cancellation"):
                settlement._materialize_dual_fee_direction(
                    reader, order=order, coupon=coupon, direction=settlement.PROMOTION_FEE,
                    calculation_run_id="preview-void", current=None, quote_only=True, accounting_month=MONTH,
                )
    _close(factory)
    with factory() as reader:
        scope = reader.get(SettlementMonthClose, MONTH)
        issues = list(reader.scalars(select(DataQualityIssue).where(DataQualityIssue.coupon_id == "middle")))
        assert {issue.raw_context_json["fee_direction"] for issue in issues} == {1, 2}
        if source_matches:
            assert scope.is_complete
            assert {store: values[2:] for store, values in _bills(reader).items()} == {
                "store-sale": (3000, 0), "store-verify": (0, 2000),
            }
            assert {issue.issue_type for issue in issues} == {"dual_fee_unbooked_same_month_cancellation"}
            assert {issue.severity for issue in issues} == {"info"}
        else:
            assert not scope.is_complete
            assert {issue.issue_type for issue in issues} == {"dual_fee_cancelled_verify_basis_unproven"}


def _record_earlier_cancellation(db_session):
    verified_at = datetime(2026, 10, 1, 8, tzinfo=timezone.utc)
    cancelled_at = datetime(2026, 10, 2, 8, tzinfo=timezone.utc)
    upsert_verify_record(
        db_session, "earlier-cancellation", coupon_id="middle", verify_status="2",
        verify_time=verified_at, cancel_time=cancelled_at, sku_id="sku-dual", poi_id="poi-verify",
        source_run_id="official-verify-history",
        raw_payload={"verify_id": "earlier-cancellation", "coupon_id": "middle",
                     "verify_time": int(verified_at.timestamp()), "cancel_time": int(cancelled_at.timestamp())},
    )
    db_session.flush()


def test_unbooked_cancellation_before_a_new_valid_verification_does_not_hold_the_new_event(db_session):
    _seed(db_session)
    qualification.freeze_month(db_session, MONTH, now=NOW)
    order = db_session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
    order.owner_account_name = "Seller Still Unmatched"
    order.raw_payload = {"owner_account_name": order.owner_account_name, "receipt_amount": 10001}
    _record_earlier_cancellation(db_session)

    settlement.rebuild_dual_fee_results(db_session, calculation_run_id="after-reverification",
                                        coupon_ids=("middle",), accounting_month=MONTH)

    issues = list(db_session.scalars(select(DataQualityIssue).where(DataQualityIssue.coupon_id == "middle")))
    assert {issue.issue_type for issue in issues} == {
        "dual_fee_monthend_account_qualification", "dual_fee_unbooked_same_month_cancellation",
    }
    assert all(issue.severity == "info" for issue in issues
               if issue.issue_type == "dual_fee_unbooked_same_month_cancellation")
    assert {issue.raw_context_json["retained_verify_id"] for issue in issues
            if issue.issue_type == "dual_fee_unbooked_same_month_cancellation"} == {"verify-middle"}
    assert db_session.scalar(select(SettlementFeeResult.fee_result_id).where(SettlementFeeResult.coupon_id == "middle")) is None


def test_earlier_unbooked_cancellation_preserves_fees_anchored_to_reverification(db_session):
    _seed(db_session)
    qualification.freeze_month(db_session, MONTH, now=NOW)
    order = db_session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
    coupon = db_session.scalar(select(RawDouyinOrderCoupon).where(RawDouyinOrderCoupon.coupon_id == "middle"))
    retained = db_session.get(RawDouyinVerifyRecord, "verify-middle")
    _record_earlier_cancellation(db_session)
    assert settlement._materialize_dual_fee_direction(
        db_session, order=order, coupon=coupon, direction=settlement.MANAGEMENT_FEE,
        calculation_run_id="management-later-verify", current=None, accounting_month=MONTH, monthly_verify=retained,
    )

    assert settlement._materialize_direction_verify_cancellation(
        db_session, coupon=coupon, calculation_run_id="check-old-void", direction=settlement.PROMOTION_FEE,
        accounting_month=MONTH,
    ) == 0
    issue = db_session.scalar(select(DataQualityIssue).where(DataQualityIssue.source_run_id == "check-old-void"))
    assert issue.issue_type == settlement.SAME_MONTH_UNBOOKED_CANCELLATION_ISSUE
    assert issue.raw_context_json["retained_verify_id"] == retained.verify_id
    fee = db_session.scalar(select(SettlementFeeResult).where(SettlementFeeResult.coupon_id == "middle"))
    assert settlement._same_qualifying_verification(fee, retained)


@pytest.mark.parametrize("source_defect", (
    None, "missing_raw_cancellation", "unknown_verification_time", "verification_after_month",
    "reused_verification_id", "previous_coupon_missing", "single_cancellation_previous_coupon_missing",
))
def test_multicycle_cancellation_requires_exact_evidence_for_every_old_event(db_session, source_defect):
    _seed(db_session)
    qualification.freeze_month(db_session, MONTH, now=NOW)
    order = db_session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
    order.owner_account_name = "Seller Still Unmatched"
    order.raw_payload = {"owner_account_name": order.owner_account_name, "receipt_amount": 10001}

    last_void_day = 1 if source_defect == "single_cancellation_previous_coupon_missing" else 8
    for day in range(1, last_void_day + 1):
        verify_id = f"void-{day}"
        verify_month = 11 if day == 1 and source_defect == "verification_after_month" else 10
        verify_time = datetime(2026, verify_month, day, 8, tzinfo=timezone.utc)
        cancel_time = datetime(2026, 10, day, 9, tzinfo=timezone.utc)
        undated = day == 1 and source_defect == "unknown_verification_time"
        missing_raw_cancellation = day == 1 and source_defect == "missing_raw_cancellation"
        upsert_verify_record(
            db_session, verify_id, coupon_id="middle", verify_status="2",
            verify_time=None if undated else verify_time, cancel_time=cancel_time, sku_id="sku-dual", poi_id="poi-verify",
            source_run_id="official-verify-history",
            raw_payload={
                "verify_id": verify_id, "coupon_id": "middle",
                "verify_time": None if undated else int(verify_time.timestamp()),
                "cancel_time": None if missing_raw_cancellation else int(cancel_time.timestamp()),
            },
        )
    if source_defect == "reused_verification_id":
        db_session.add(JobImpact(
            impact_key="reused-verify-id", entity_type="verify", entity_key="void-1",
            old_values_json={"coupon_id": "middle", "verify_time": "2026-09-29T08:00:00+00:00",
                             "cancel_time": "2026-10-01T07:00:00+00:00"},
            new_values_json={"coupon_id": "middle", "verify_time": "2026-10-01T08:00:00+00:00",
                             "cancel_time": "2026-10-01T09:00:00+00:00"},
        ))
    if source_defect in {"previous_coupon_missing", "single_cancellation_previous_coupon_missing"}:
        db_session.flush()
        original_digest = month_close._calculation_inputs_digest(db_session, MONTH, ["complete-day"], monthly=True)
        upsert_verify_record(
            db_session, "missing-coupon", coupon_id="middle", verify_status="2",
            verify_time=datetime(2026, 9, 29, 8, tzinfo=timezone.utc),
            cancel_time=datetime(2026, 10, 1, 7, tzinfo=timezone.utc),
            source_observed_at=datetime(2026, 10, 1, 8, tzinfo=timezone.utc),
        )
        absent = upsert_verify_record(
            db_session, "missing-coupon", coupon_id=None, verify_status="2",
            source_observed_at=datetime(2026, 10, 1, 9, tzinfo=timezone.utc),
        )
        assert absent.coupon_id is None
        db_session.flush()
        assert month_close._calculation_inputs_digest(db_session, MONTH, ["complete-day"], monthly=True) != original_digest
    db_session.flush()

    assert settlement._unbooked_same_month_cancellation(
        db_session, db_session.get(RawDouyinVerifyRecord, f"void-{last_void_day}"), MONTH,
        retained_verify=db_session.get(RawDouyinVerifyRecord, "verify-middle"),
    ) is (source_defect is None)

    settlement.rebuild_dual_fee_results(db_session, calculation_run_id="multiple-voids",
                                        coupon_ids=("middle",), accounting_month=MONTH)

    cancellation_issues = db_session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == "multiple-voids",
        DataQualityIssue.issue_type.contains("cancellation") | DataQualityIssue.issue_type.contains("cancelled"),
    )).all()
    if source_defect is None:
        assert {issue.issue_type for issue in cancellation_issues} == {settlement.SAME_MONTH_UNBOOKED_CANCELLATION_ISSUE}
        assert {issue.raw_context_json["retained_verify_id"] for issue in cancellation_issues} == {"verify-middle"}
    else:
        assert {issue.issue_type for issue in cancellation_issues} == {"dual_fee_cancelled_verify_event_unproven"}
    assert db_session.scalar(select(SettlementFeeResult.fee_result_id).where(SettlementFeeResult.coupon_id == "middle")) is None


@pytest.mark.parametrize("source_defect", (None, "previous_coupon_missing"))
def test_postgres_repeated_cancellation_keeps_coupon_history(postgres_engine, source_defect):
    with Session(postgres_engine, autoflush=False) as session:
        test_multicycle_cancellation_requires_exact_evidence_for_every_old_event(session, source_defect)


@pytest.mark.parametrize(
    "exclusion, source_channel",
    (
        ("payment_before_start", None),
        ("noncommission_channel", "AFFILIATE"),
        ("noncommission_channel", "线下扫码"),
        ("noncommission_channel", "搜索"),
    ),
)
def test_confirmed_sale_exclusions_skip_identity_and_keep_other_store_fees(
    bootstrap_session, monkeypatch, exclusion, source_channel,
):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        order = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_account_name = None
        order.raw_payload = {"receipt_amount": 10001}
        if exclusion == "payment_before_start":
            order.pay_time = datetime(2026, 7, 31, 15, 59, 59, tzinfo=timezone.utc)
            order.sale_time = datetime(2026, 7, 31, 16, tzinfo=timezone.utc)
        else:
            order.raw_payload["order_sale_info"] = {"sale_channel": source_channel}
            order.sale_channel_normalized = "short_video"
    _close(factory)
    with factory() as reader:
        scope = reader.get(SettlementMonthClose, MONTH)
        assert (scope.is_complete, scope.blocked_store_ids, scope.unscoped_issue_count) == (True, [], 0)
        assert {store: values[2:] for store, values in _bills(reader).items()} == {
            "store-sale": (3000, 0), "store-verify": (0, 2000),
        }
        assert reader.scalar(select(SettlementFeeResult).where(SettlementFeeResult.coupon_id == "middle")) is None
        issues = list(reader.scalars(select(DataQualityIssue).where(DataQualityIssue.coupon_id == "middle")))
        assert {issue.raw_context_json["fee_direction"] for issue in issues} == {1, 2}
        assert {issue.severity for issue in issues} == {"info"}
        assert {issue.raw_context_json["reason_code"] for issue in issues} == {exclusion}


@pytest.mark.parametrize("unverified_channel", (None, "unknown"))
def test_unproven_sale_channel_still_holds_the_affected_store_fees(
    bootstrap_session, monkeypatch, unverified_channel,
):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        order = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.sale_channel = order.sale_channel_raw = unverified_channel
        order.sale_channel_normalized = "short_video"
    _close(factory)
    with factory() as reader:
        scope = reader.get(SettlementMonthClose, MONTH)
        assert (scope.is_complete, scope.blocked_store_ids, scope.unscoped_issue_count) == (
            False, ["store-sale", "store-verify"], 0,
        )
        issues = list(reader.scalars(select(DataQualityIssue).where(DataQualityIssue.coupon_id == "middle")))
        assert {issue.raw_context_json["fee_direction"] for issue in issues} == {1, 2}
        assert {issue.severity for issue in issues} == {"error"}
        assert {issue.issue_type for issue in issues} == {"dual_fee_unknown_or_out_of_scope_channel"}


def test_original_eligible_channel_wins_over_stale_projection(bootstrap_session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        order = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.raw_payload = {**order.raw_payload, "sale_info": {"channel": "short_video"}}
        order.sale_channel = order.sale_channel_raw = "affiliate"
        order.sale_channel_normalized = "other"
    _close(factory)
    with factory() as reader:
        fees = list(reader.scalars(select(SettlementFeeResult).where(SettlementFeeResult.coupon_id == "middle")))
        assert {fee.fee_direction for fee in fees} == {1, 2}
        assert {fee.sale_channel_normalized for fee in fees} == {"short_video"}


def test_ambiguous_accounts_with_proven_store_impact_do_not_block_other_stores(bootstrap_session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    records = [binding(), binding(account="other-account", douyin="other-dy", poi="other-poi", nickname="Other Sales"),
               binding(account="third-account", douyin="third-dy", poi="other-poi", nickname="Other Sales")]
    factory = _seed(bootstrap_session, records=records)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        upsert_store(writer, "other-store", "Other Store")
        upsert_store_poi_mapping(writer, "other-store", "other-poi", mapping_source="test")
        order = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_account_name = "Other Sales"
        order.raw_payload = {**order.raw_payload, "owner_account_name": "Other Sales"}
        writer.get(RawDouyinVerifyRecord, "verify-middle").poi_id = "other-poi"
    _close(factory)
    with factory() as reader:
        scope = reader.get(SettlementMonthClose, MONTH)
        assert (scope.is_complete, scope.blocked_store_ids, scope.unscoped_issue_count) == (False, ["other-store"], 0)
        assert {store: values[2:] for store, values in _bills(reader).items()} == {
            "store-sale": (3000, 0), "store-verify": (0, 2000),
        }


def test_unmapped_frozen_candidate_retains_unbounded_impact(bootstrap_session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        mapping = writer.scalar(select(DimStorePoiMapping).where(DimStorePoiMapping.poi_id == "poi-sale"))
        writer.delete(mapping)
    _close(factory)
    with factory() as reader:
        scope = reader.get(SettlementMonthClose, MONTH)
        assert not scope.is_complete and scope.unscoped_issue_count
        assert _bills(reader) == {}


def test_issue_impact_uses_the_closed_month_verification(bootstrap_session):
    _seed(bootstrap_session)
    qualification.freeze_month(bootstrap_session, MONTH, now=NOW)
    upsert_store(bootstrap_session, "future-store", "Future Store")
    upsert_store_poi_mapping(bootstrap_session, "future-store", "future-poi", mapping_source="test")
    upsert_verify_record(bootstrap_session, "november-verify", coupon_id="middle", verify_status="valid",
                         verify_time=datetime(2026, 11, 10, tzinfo=timezone.utc), poi_id="future-poi",
                         sku_id="sku-dual", source_run_id="future-observation")
    assert _exact_issue_stores(bootstrap_session, "middle", 2, month=MONTH, verify_id=None) == {"store-verify"}
    assert _exact_issue_stores(bootstrap_session, "middle", 1, month=MONTH, verify_id=None) == {"store-sale"}


@pytest.mark.parametrize("invalid", [None, {"policy": "prior-id-policy"}, {"qualification_version_id": "other-version"},
                                  {"content_sha256": "0" * 64}, {"store_id": "wrong-store"}, {"douyin_id": ""},
                                  {"source_field": "verifier_name"}])
def test_same_qualification_version_cannot_validate_unproven_fee_attribution(db_session, invalid):
    _seed(db_session)
    version = qualification.freeze_month(db_session, MONTH, now=NOW)
    settlement.rebuild_dual_fee_results(db_session, calculation_run_id="calculate-name-basis", accounting_month=MONTH)
    fee = db_session.scalar(select(SettlementFeeResult).join(
        SettlementFeeResultCurrent, SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
    ).where(SettlementFeeResult.fee_direction == 1))
    assert fee is not None
    fee.sale_account_match_json = None if invalid is None else {**fee.sale_account_match_json, **invalid}
    db_session.flush()
    assert db_session.scalar(select(SettlementFeeResult.fee_result_id).where(
        SettlementFeeResult.fee_result_id == fee.fee_result_id, monthly_fee_evidence_condition(version),
    )) is None
    with pytest.raises(qualification.AccountQualificationError, match="current_fee_sale_name_basis_mismatch"):
        month_close.require_current_month_qualification(db_session, MONTH)
    scope = inspect_month_close_scope(db_session, month=MONTH, calculation_run_id="calculate-name-basis",
                                     qualification_version_id=version.version_id, coupon_ids=("coupon-dual", "middle"))
    assert scope.unscoped_issue_count
    assert fee.sale_store_id in scope.blocked_store_ids


def test_relevant_raw_sale_name_change_invalidates_queued_input(db_session):
    _seed(db_session)
    qualification.freeze_month(db_session, MONTH, now=NOW)
    revisions = month_close.published_days_revisions(db_session, MONTH)
    first = month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True)
    order = db_session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
    order.raw_payload = {**order.raw_payload, "owner_account_name": "Changed original sales name"}
    db_session.flush()
    assert month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True) != first


def test_only_related_order_pairs_change_the_monthly_input(db_session):
    _seed(db_session)
    qualification.freeze_month(db_session, MONTH, now=NOW)
    revisions = month_close.published_days_revisions(db_session, MONTH)
    first = month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True)
    unrelated = RawDouyinOrder(
        order_id="standalone-pair-proof", owner_account_id="unrelated-uid",
        owner_douyin_uid="observed-handle", pay_time=datetime(2026, 10, 9, tzinfo=timezone.utc),
        source_run_id="paired-proof",
        raw_payload={"order_sale_info": {"transfer_uid": "unrelated-uid", "transfer_douyin_uid": "observed-handle"}},
    )
    db_session.add(unrelated)
    db_session.flush()
    assert month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True) == first

    owner = db_session.scalar(select(RawDouyinOrder.owner_account_id).where(RawDouyinOrder.order_id == "order-middle"))
    unrelated.owner_account_id = owner
    unrelated.raw_payload = {
        "order_sale_info": {"transfer_uid": owner, "transfer_douyin_uid": "observed-handle"},
    }
    db_session.flush()
    assert month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True) != first


def test_confirmed_channel_rules_change_the_open_month_calculation_input(db_session, monkeypatch):
    _seed(db_session)
    qualification.freeze_month(db_session, MONTH, now=NOW)
    revisions = month_close.published_days_revisions(db_session, MONTH)
    first = month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True)
    monkeypatch.setattr(
        month_close, "COMMISSION_SALE_CHANNELS", settlement.COMMISSION_SALE_CHANNELS - {"live"},
    )

    assert month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True) != first


def test_original_channel_is_part_of_the_open_month_calculation_input(db_session):
    _seed(db_session)
    qualification.freeze_month(db_session, MONTH, now=NOW)
    revisions = month_close.published_days_revisions(db_session, MONTH)
    first = month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True)

    order = db_session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
    order.raw_payload = {**order.raw_payload, "sale_info": {"channel": "affiliate"}}
    db_session.flush()

    assert month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True) != first


def test_frozen_roster_poi_mapping_is_part_of_the_calculation_input(db_session):
    _seed(db_session)
    version = qualification.freeze_month(db_session, MONTH, now=NOW)
    for order in db_session.scalars(select(RawDouyinOrder)):
        order.owner_account_id = "opaque-transfer-id"
    db_session.flush()
    revisions = month_close.published_days_revisions(db_session, MONTH)
    first = month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True)
    upsert_store(db_session, "different-store", "Different Store")
    mapping = db_session.scalar(select(DimStorePoiMapping).where(DimStorePoiMapping.poi_id == "poi-sale"))
    mapping.store_id = "different-store"
    db_session.flush()
    assert version.content_sha256 == qualification.frozen_version(db_session, MONTH).content_sha256
    assert month_close._calculation_inputs_digest(db_session, MONTH, revisions, monthly=True) != first


def test_disabled_monthly_path_cannot_publish_successful_subset_of_october(bootstrap_session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "false")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        order = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_account_name = None
        order.raw_payload = {"receipt_amount": 10001}
    job_id = month_close.ensure_month_close_job(factory, now=NOW)
    with pytest.raises(settlement_rebuild.SettlementSourceNotReady, match="certified store-scoped monthly close"):
        settlement_rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=job_id, business_month=MONTH)
    with factory() as reader:
        assert _bills(reader) == {}
        assert list(reader.scalars(select(SettlementFeeResultCurrent))) == []


@pytest.mark.parametrize("gate", ("disabled", "old-policy"))
def test_previously_queued_certified_jobs_obey_current_activation_and_policy(bootstrap_session, monkeypatch, gate):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    job_id = month_close.ensure_month_close_job(factory, now=NOW)
    if gate == "disabled":
        monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "false")
        message = "certified monthly close is not enabled"
    else:
        with factory.begin() as writer:
            job = writer.get(JobRun, job_id)
            job.metadata_json = {**job.metadata_json, "monthly_close_policy": "monthly-billing-v2"}
        message = "monthly close policy changed"
    with pytest.raises(settlement_rebuild.SettlementSourceNotReady, match=message):
        settlement_rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=job_id, business_month=MONTH)
    with factory() as reader:
        assert _bills(reader) == {}
        assert list(reader.scalars(select(SettlementFeeResultCurrent))) == []


@pytest.mark.parametrize("month", ("2026-08", "2026-09"))
def test_monthly_activation_retains_legacy_historical_month_runner(bootstrap_session, monkeypatch, month):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    _load_dual_fee_fixture(bootstrap_session)
    if month == "2026-08":
        bootstrap_session.get(RawDouyinVerifyRecord, "verify-coupon-dual").verify_time = _dual_time(8, 20)
    job_id = "approved-historical-month-" + month
    bootstrap_session.add(JobRun(job_id=job_id, job_name="settlement_rebuild", status="queued"))
    bootstrap_session.commit()
    factory = sessionmaker(bind=bootstrap_session.get_bind(), autoflush=False, expire_on_commit=False)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    assert settlement_rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=job_id, business_month=month)
    with factory() as reader:
        assert reader.get(JobRun, job_id).status == "success"
        assert {result.original_business_month for result in reader.scalars(select(SettlementFeeResult))} == {month}


def test_postgres_same_version_missing_name_proof_stays_unpublished(postgres_engine):
    with Session(postgres_engine, autoflush=False) as session:
        test_same_qualification_version_cannot_validate_unproven_fee_attribution(session, None)


def test_postgres_name_ambiguity_isolates_all_proven_candidate_stores(postgres_engine, monkeypatch):
    with Session(postgres_engine, autoflush=False) as session:
        test_ambiguous_accounts_with_proven_store_impact_do_not_block_other_stores(session, monkeypatch)
