from datetime import timedelta
from hashlib import sha256

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.dy_api.models import (
    AccountQualificationObservation, DataQualityIssue, FinanceOperationAudit, JobRun, RawAwemeBinding, RawDouyinOrder,
    RawDouyinVerifyRecord, SettlementFeeAdjustment, SettlementFeeResult, SettlementMonthClose, SettlementStatement,
)
from apps.worker import monthly_personal_exclusions as exclusions, settlement
from apps.worker.account_qualification import frozen_version
from apps.worker.monthly_store_evidence import freeze_store_evidence
from apps.worker.repositories import upsert_verify_record
from account_qualification_fixtures import binding, date_synthetic_store_sources, seed_month_qualification
from test_certified_month_close import _close, _seed_approved_current_roster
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


def _craftsman_binding(session, *, uid="craftsman-uid", short="craftsman-short", poi="poi-sale"):
    observation = session.scalar(select(AccountQualificationObservation))
    session.add(RawAwemeBinding(
        binding_key=f"{uid}:{short}:{poi or '-'}", account_id=uid,
        douyin_id=short, poi_id=poi, binding_status="2", updated_at=observation.ended_at,
        source_run_id="craftsman-source", raw_payload={
            "craftsman_uid": uid, "aweme_short_id": short, "poi_id": poi, "bind_status": 2,
            "cooperation_mode": 2,
        },
    ))


@pytest.mark.parametrize("approved,day_offset,conflicting,expected", [
    (True, 1, False, True),
    (True, 1, True, False),
    (True, -1, False, False),
    (False, 1, False, False),
])
def test_merchant_binding_after_roster_capture(bootstrap_session, approved, day_offset, conflicting, expected):
    session = bootstrap_session
    month = "2026-11" if approved else MONTH
    if approved:
        _seed_approved_current_roster(session, month)
    else:
        seed_month_qualification(session, month)
    version = frozen_version(session, month)
    session.add(JobRun(job_id="craftsman-source", job_name="douyin_collection", status="success"))
    _craftsman_binding(session)
    if conflicting:
        _craftsman_binding(session, uid="competing-uid", poi=None)
    session.flush()
    refreshed = session.get(RawAwemeBinding, "craftsman-uid:craftsman-short:poi-sale")
    refreshed.updated_at += timedelta(days=day_offset)
    session.flush()

    order = RawDouyinOrder(order_id="original-sale", owner_account_id="craftsman-uid")
    proof = exclusions._merchant_craftsman_binding_proof(session, version, order, "craftsman-short")
    if expected:
        assert len(proof) == 1
        assert proof[0]["source_run_id"] == "craftsman-source"
        assert proof[0]["observed_at"].split("T", 1)[0] == refreshed.updated_at.date().isoformat()
    else:
        assert not proof


def _review_merchant_craftsman(bootstrap_session, monkeypatch, *, conflict=None, another_unmatched=False,
                               historical=True):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    records = [binding()]
    if conflict == "certified":
        records.append(binding("another-merchant", douyin="craftsman-short", nickname="Updated Name"))
    factory = _seed(bootstrap_session, records=records)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as session:
        _unmatched_sale(session, "order-middle", "craftsman-uid")
        if another_unmatched:
            _unmatched_sale(session, "order-coupon-dual", "unknown-merchant")
        order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_douyin_uid = "craftsman-short"
        order.raw_payload = {**order.raw_payload, "order_sale_info": {
            "transfer_uid": "craftsman-uid", "transfer_douyin_uid": "craftsman-short", "sale_role": "职人",
        }}
        session.add(JobRun(job_id="craftsman-source", job_name="douyin_collection", status="success"))
        _craftsman_binding(session)
        if conflict == "uid":
            _craftsman_binding(session, short="competing-short")
        if conflict == "handle":
            _craftsman_binding(session, uid="competing-uid")
        if conflict == "handle-without-poi":
            _craftsman_binding(session, uid="competing-uid", poi=None)
    # Older runs sent craftsman sales for manual review. Reproduce just that
    # historical input, then exercise all real approval and drift checks.
    with monkeypatch.context() as seed:
        if historical:
            seed.setattr(settlement, "_excluded_craftsman_role", lambda order: False)
        initial = _close(factory)
    manifest = {
        "business_month": MONTH, "source_job_id": initial, "approval_reference": "reviewed account eligibility",
        "owner_account_sha256": sha256(b"craftsman-uid").hexdigest(),
        "non_subaccount_handle_sha256": sha256(b"craftsman-short").hexdigest(),
        "coupons": [{"coupon_id": "middle", "order_id": "order-middle"}],
    }
    return factory, initial, manifest


def test_craftsman_is_excluded_before_owner_qualification_without_blocking_month(bootstrap_session, monkeypatch):
    factory, initial, _ = _review_merchant_craftsman(
        bootstrap_session, monkeypatch, conflict="certified", historical=False,
    )
    with factory() as session:
        assert session.get(SettlementMonthClose, MONTH).unscoped_issue_count == 0
        issues = list(session.scalars(select(DataQualityIssue).where(
            DataQualityIssue.source_run_id == initial, DataQualityIssue.coupon_id == "middle",
            DataQualityIssue.issue_type == "dual_fee_non_commission_owner",
        )))
        assert {r.raw_context_json["fee_direction"] for r in issues} == {1, 2}
        assert all(r.raw_context_json["reason_code"] == "noncommission_craftsman_role" for r in issues)
        assert session.scalar(select(SettlementFeeResult.id).where(SettlementFeeResult.coupon_id == "middle")) is None


@pytest.mark.parametrize("conflict", [None, "certified", "uid", "handle", "handle-without-poi"])
def test_monthly_merchant_craftsman_outside_child_account_roster(bootstrap_session, monkeypatch, conflict):
    factory, initial, manifest = _review_merchant_craftsman(bootstrap_session, monkeypatch, conflict=conflict)
    if conflict:
        with pytest.raises(exclusions.PersonalCouponExclusionError, match="monthly_non_subaccount_not_proven"):
            _register(factory, manifest)
        return
    with factory() as session:
        stale = exclusions.preview_personal_coupon_exclusions(session, manifest, reviewed_by="reviewer")
    with factory.begin() as session:
        session.add(JobRun(job_id="craftsman-reobserved", job_name="douyin_collection", status="success"))
        binding_row = session.get(RawAwemeBinding, "craftsman-uid:craftsman-short:poi-sale")
        binding_row.source_run_id = "craftsman-reobserved"
        binding_row.updated_at -= timedelta(minutes=1)
    with pytest.raises(exclusions.PersonalCouponExclusionError, match="monthly_personal_exclusion_preview_changed"):
        with factory.begin() as session:
            exclusions.register_personal_coupon_exclusions(
                session, manifest, reviewed_by="reviewer", expected_preview_sha256=stale["preview_sha256"],
            )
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


def test_monthly_non_subaccount_can_be_reviewed_after_handle_correction(bootstrap_session, monkeypatch):
    factory, _, manifest = _review_merchant_craftsman(bootstrap_session, monkeypatch, another_unmatched=True)
    first = _register(factory, manifest)
    with factory.begin() as session:
        order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_douyin_uid = "corrected-short"
        order.raw_payload = {**order.raw_payload, "order_sale_info": {
            **order.raw_payload["order_sale_info"], "transfer_douyin_uid": "corrected-short",
        }}
        prior = session.get(RawAwemeBinding, "craftsman-uid:craftsman-short:poi-sale")
        prior.binding_status = "5"
        _craftsman_binding(session, short="corrected-short")
    drift_job = _close(factory)
    corrected_manifest = {
        **manifest, "source_job_id": drift_job, "non_subaccount_handle_sha256": sha256(b"corrected-short").hexdigest(),
    }
    new = _register(factory, corrected_manifest, first_approval=False)
    assert new["audit_id"] != first["audit_id"]
    with factory() as session:
        approved = exclusions.load_reviewed_coupon_exclusions(session, MONTH)["middle"]
        assert approved.audit_id == new["audit_id"]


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
