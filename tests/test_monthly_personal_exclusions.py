from hashlib import sha256

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.dy_api.models import (
    AccountQualificationObservation, DataQualityIssue, FinanceOperationAudit, JobRun, RawAwemeBinding, RawDouyinOrder,
    RawDouyinVerifyRecord, SettlementFeeAdjustment, SettlementFeeResult, SettlementMonthClose, SettlementStatement,
)
from apps.worker import monthly_personal_exclusions as exclusions, settlement
from apps.worker.monthly_store_evidence import freeze_store_evidence
from apps.worker.repositories import upsert_verify_record
from account_qualification_fixtures import binding, date_synthetic_store_sources, seed_month_qualification
from test_certified_month_close import _close
from test_data_settlement import _dual_time
from test_month_close_auto_bootstrap import MONTH, _quiet_sqlite_progress, _seed
from test_month_close_auto_bootstrap import bootstrap_session  # noqa: F401
from test_protected_billing_authority_postgres import postgres_engine  # noqa: F401


def _unmatched_sale(session, order_id, owner):
    order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == order_id))
    order.owner_account_id = owner
    order.owner_account_name = "Unmatched Account"
    order.raw_payload = {**order.raw_payload, "owner_account_name": "Unmatched Account", "owner_account_id": owner}


def _review_case(session, monkeypatch, *, another_unmatched=False):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(session)
    _quiet_sqlite_progress(monkeypatch, session)
    with factory.begin() as writer:
        _unmatched_sale(writer, "order-middle", "confirmed-person")
        if another_unmatched:
            _unmatched_sale(writer, "order-coupon-dual", "unknown-person")
    current_job = _close(factory)
    manifest = {
        "business_month": MONTH,
        "source_job_id": current_job,
        "approval_reference": "synthetic month-specific business approval",
        "owner_account_sha256": sha256(b"confirmed-person").hexdigest(),
        "coupons": [{"coupon_id": "middle", "order_id": "order-middle"}],
    }
    return factory, current_job, manifest


def _register(factory, manifest, *, first_approval=True):
    with factory() as session:
        preview = exclusions.preview_personal_coupon_exclusions(session, manifest, reviewed_by="reviewer")
        if first_approval:
            assert session.scalar(select(FinanceOperationAudit.id)) is None
    with factory.begin() as session:
        return exclusions.register_personal_coupon_exclusions(
            session, manifest, reviewed_by="reviewer", expected_preview_sha256=preview["preview_sha256"],
        )


@pytest.mark.parametrize("certified_short", [False, True])
def test_monthly_merchant_craftsman_outside_child_account_roster(bootstrap_session, monkeypatch, certified_short):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    records = [binding()]
    if certified_short:
        records.append(binding("another-merchant", douyin="craftsman-short", nickname="Updated Name"))
    factory = _seed(bootstrap_session, records=records)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as session:
        _unmatched_sale(session, "order-middle", "craftsman-uid")
        order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_douyin_uid = "craftsman-short"
        order.raw_payload = {**order.raw_payload, "order_sale_info": {
            "transfer_uid": "craftsman-uid", "transfer_douyin_uid": "craftsman-short", "sale_role": "职人",
        }}
        observation = session.scalar(select(AccountQualificationObservation))
        session.add(JobRun(job_id="craftsman-source", job_name="douyin_collection", status="success"))
        session.add(RawAwemeBinding(
            binding_key="craftsman-uid:craftsman-short:poi-sale", account_id="craftsman-uid",
            douyin_id="craftsman-short", poi_id="poi-sale", binding_status="2", updated_at=observation.ended_at,
            source_run_id="craftsman-source", raw_payload={
                "craftsman_uid": "craftsman-uid", "aweme_short_id": "craftsman-short", "poi_id": "poi-sale",
                "bind_status": 2, "cooperation_mode": 2,
            },
        ))
    initial = _close(factory)
    manifest = {
        "business_month": MONTH, "source_job_id": initial, "approval_reference": "reviewed account eligibility",
        "owner_account_sha256": sha256(b"craftsman-uid").hexdigest(),
        "non_subaccount_handle_sha256": sha256(b"craftsman-short").hexdigest(),
        "coupons": [{"coupon_id": "middle", "order_id": "order-middle"}],
    }
    if certified_short:
        with pytest.raises(exclusions.PersonalCouponExclusionError, match="monthly_non_subaccount_not_proven"):
            _register(factory, manifest)
        return
    _register(factory, manifest)
    rerun = _close(factory)
    assert rerun != initial
    with factory() as session:
        assert session.get(SettlementMonthClose, MONTH).unscoped_issue_count == 0
        assert not exclusions.load_personal_coupon_exclusions(session, MONTH)
        rows = list(session.scalars(select(DataQualityIssue).where(
            DataQualityIssue.source_run_id == rerun, DataQualityIssue.issue_type == exclusions.NON_SUBACCOUNT_ISSUE_TYPE,
        )))
        assert {(row.coupon_id, row.raw_context_json["fee_direction"]) for row in rows} == {("middle", 1), ("middle", 2)}
        assert session.scalar(select(SettlementFeeResult.id).where(SettlementFeeResult.coupon_id == "middle")) is None


def _assert_exact_exclusion(bootstrap_session, monkeypatch, another_unmatched):
    factory, previous_job, manifest = _review_case(
        bootstrap_session, monkeypatch, another_unmatched=another_unmatched,
    )
    with factory() as session:
        assert session.scalar(select(SettlementStatement.statement_id)) is None
        assert session.get(SettlementMonthClose, MONTH).unscoped_issue_count == 1 + another_unmatched
    applied = _register(factory, manifest)
    rerun = _close(factory)
    assert rerun != previous_job
    with factory.begin() as session:
        receipt = exclusions.register_personal_coupon_exclusions(
            session, manifest, reviewed_by="reviewer", expected_preview_sha256=applied["preview_sha256"],
        )
        assert receipt["already_applied"]
        assert session.get(SettlementMonthClose, MONTH).unscoped_issue_count == int(another_unmatched)
        recorded = list(session.scalars(select(DataQualityIssue).where(
            DataQualityIssue.source_run_id == rerun,
            DataQualityIssue.issue_type == exclusions.ISSUE_TYPE,
        )))
        assert {(row.coupon_id, row.raw_context_json["fee_direction"]) for row in recorded} == {
            ("middle", 1), ("middle", 2),
        }
        assert session.scalar(select(SettlementFeeResult.id).where(SettlementFeeResult.coupon_id == "middle")) is None
        assert set(session.scalars(select(SettlementStatement.store_id))) == (
            set() if another_unmatched else {"store-sale", "store-verify"}
        )
        assert not exclusions.load_personal_coupon_exclusions(session, "2026-11")
        if not another_unmatched:
            next_month = "2026-11"
            version = seed_month_qualification(session, next_month, records=[binding(
                account="confirmed-person", douyin="future-qualified-merchant", nickname="Unmatched Account",
            )])
            date_synthetic_store_sources(session, next_month)
            freeze_store_evidence(session, qualification_version=version)
            upsert_verify_record(session, "verify-middle-november", coupon_id="middle", verify_status="valid",
                                 verify_time=_dual_time(11, 20), poi_id="poi-verify", sku_id="sku-dual",
                                 source_run_id="synthetic-november-source")
            session.flush()
            result = settlement.rebuild_dual_fee_results(
                session, calculation_run_id="synthetic-november-close", accounting_month=next_month, coupon_ids=("middle",),
            )
            assert result.result_count == 2
            assert set(session.scalars(select(SettlementFeeResult.original_business_month).where(
                SettlementFeeResult.coupon_id == "middle",
            ))) == {next_month}


@pytest.mark.parametrize("another_unmatched", [False, True])
def test_exact_approved_personal_coupon_is_removed_from_both_close_directions(
    bootstrap_session, monkeypatch, another_unmatched,
):
    _assert_exact_exclusion(bootstrap_session, monkeypatch, another_unmatched)


def test_exact_personal_exclusion_publishes_only_the_proven_cohort_on_postgres(postgres_engine, monkeypatch):
    with Session(postgres_engine, autoflush=False) as session:
        _assert_exact_exclusion(session, monkeypatch, another_unmatched=False)


def test_approval_checks_live_order_identity_again_before_commit(bootstrap_session, monkeypatch):
    factory, _, manifest = _review_case(bootstrap_session, monkeypatch)
    with factory() as session:
        expected = exclusions.preview_personal_coupon_exclusions(
            session, manifest, reviewed_by="reviewer",
        )["preview_sha256"]
    with factory.begin() as session:
        _unmatched_sale(session, "order-middle", "a-different-owner")
    with factory() as session, pytest.raises(exclusions.PersonalCouponExclusionError, match="source"):
        exclusions.register_personal_coupon_exclusions(
            session, manifest, reviewed_by="reviewer", expected_preview_sha256=expected,
        )
    with factory() as session:
        assert session.scalar(select(FinanceOperationAudit.id)) is None


@pytest.mark.parametrize("source_change", ("verify_poi", "owner_namespace"))
def test_changed_exclusion_source_is_pending_until_new_approval(bootstrap_session, monkeypatch, source_change):
    factory, _, manifest = _review_case(bootstrap_session, monkeypatch)
    original = _register(factory, manifest)
    with factory.begin() as session:
        if source_change == "verify_poi":
            session.get(RawDouyinVerifyRecord, "verify-middle").poi_id = "a-different-captured-place"
        else:
            order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
            order.raw_payload = {**order.raw_payload, "owner_account_id": None,
                                 "sale_info": {"account_id": "confirmed-person"}}
    rerun = _close(factory)
    with factory() as session:
        close = session.get(SettlementMonthClose, MONTH)
        assert close.source_job_id == rerun and close.unscoped_issue_count >= 1
        assert session.scalar(select(SettlementStatement.statement_id)) is None
        issues = list(session.scalars(select(DataQualityIssue).where(
            DataQualityIssue.source_run_id == rerun, DataQualityIssue.coupon_id == "middle",
        )))
        assert {issue.issue_type for issue in issues} == {exclusions.DRIFT_ISSUE_TYPE}
    current = _register(factory, {**manifest, "source_job_id": rerun, "approval_reference": "re-reviewed source"},
                        first_approval=False)
    assert current["audit_id"] != original["audit_id"]
    final_job = _close(factory)
    with factory() as session:
        assert session.get(SettlementMonthClose, MONTH).is_complete
        assert session.get(SettlementMonthClose, MONTH).source_job_id == final_job
        assert set(session.scalars(select(FinanceOperationAudit.audit_id).where(
            FinanceOperationAudit.operation_type == exclusions.OPERATION,
        ))) == {original["audit_id"], current["audit_id"]}
        assert exclusions.load_personal_coupon_exclusions(session, MONTH)["middle"].audit_id == current["audit_id"]


def test_corrected_order_with_a_different_proven_seller_resumes_normal_settlement(bootstrap_session, monkeypatch):
    factory, _, manifest = _review_case(bootstrap_session, monkeypatch)
    _register(factory, manifest)
    with factory.begin() as session:
        order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_account_id = "owner-dual"
        order.owner_account_name = "Owner Dual"
        order.raw_payload = {**order.raw_payload, "owner_account_id": "owner-dual", "owner_account_name": "Owner Dual"}
    _close(factory)
    with factory.begin() as session:
        assert session.get(SettlementMonthClose, MONTH).is_complete
        assert set(session.scalars(select(SettlementFeeResult.fee_direction).where(
            SettlementFeeResult.coupon_id == "middle",
        ))) == {1, 2}
        result = settlement.rebuild_dual_fee_results(
            session, calculation_run_id="synthetic-repeated-run", accounting_month=MONTH, coupon_ids=("middle",),
        )
        assert result.blocked_count == 0


def test_orphan_adjustment_prevents_new_personal_coupon_exclusion(bootstrap_session, monkeypatch):
    factory, _, manifest = _review_case(bootstrap_session, monkeypatch)
    with factory.begin() as session:
        session.add(SettlementFeeAdjustment(
            adjustment_id="synthetic-orphan-debit", original_fee_result_id="unknown-basis",
            coupon_id="middle", order_id="order-middle", fee_direction=1, original_business_month="2026-09",
            adjustment_posting_month=MONTH, adjustment_type=1, adjustment_fee_cent=-100,
            rule_version="example", adjustment_reason="synthetic debit", occurred_at=_dual_time(10, 20),
            created_by="test",
        ))
    with factory() as session, pytest.raises(exclusions.PersonalCouponExclusionError, match="no_fee_history"):
        exclusions.preview_personal_coupon_exclusions(session, manifest, reviewed_by="reviewer")
