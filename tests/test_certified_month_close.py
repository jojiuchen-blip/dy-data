"""Exercise the writer, immutable publication, and store-scoped readers together."""
import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO

from openpyxl import Workbook
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from apps.api.dy_api.dashboard_publications.finance import (
    build_settlement, monthly_detail_statement_ids, read_monthly_settlement, read_store_ranking,
)
from apps.api.dy_api.dashboard_publications.lifecycle import PublicationError, publish_module
from apps.api.dy_api.dashboard_publications.schema import metadata
from apps.api.dy_api.models import (
    DataQualityIssue, DouyinRefundEvent, FinanceOperationAudit, JobRun, RawDouyinOrder, RawDouyinVerifyRecord,
    SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose,
    SettlementProjectionActive, SettlementStatement, SettlementStatementBalance, SettlementStatementVisibility,
)
from apps.worker import account_qualification, month_close, settlement_rebuild
from apps.worker.billing_auto_confirmation import preview_auto_confirmation
from apps.worker.repositories import upsert_aweme_account, upsert_store, upsert_store_poi_mapping
from account_qualification_fixtures import binding, date_synthetic_store_sources
from test_month_close_auto_bootstrap import MONTH, NOW, _quiet_sqlite_progress, _seed
from test_month_close_auto_bootstrap import bootstrap_session  # noqa: F401
from test_protected_billing_authority_postgres import postgres_engine  # noqa: F401


def _bills(session):
    return {row.store_id: (row.statement_id, row.version_no, row.promotion_net_fee_cent, row.management_net_fee_cent)
        for row in session.scalars(select(SettlementStatement).where(
            SettlementStatement.statement_month == MONTH, SettlementStatement.is_current.is_(True),
        ))}


def _close(factory):
    with factory.begin() as session:
        date_synthetic_store_sources(session, MONTH)
    job_id = month_close.ensure_month_close_job(factory, now=NOW)
    assert job_id
    assert settlement_rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=job_id, business_month=MONTH)
    return job_id


def _partial_then_repaired(session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(session, records=[binding(), binding(
        account="owner-other", poi="poi-other", douyin="dy-other", nickname="Other Sales Account",
    )])
    _quiet_sqlite_progress(monkeypatch, session)
    metadata.create_all(session.get_bind())
    session.rollback()
    with factory.begin() as writer:
        upsert_store(writer, "other", "Other Store")
        upsert_store_poi_mapping(writer, "other", "poi-other", mapping_source="test")
        upsert_aweme_account(writer, "owner-other", store_id="other", binding_status="active")
        order = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_account_id = "owner-other"
        order.owner_account_name = "Other Sales Account"
        order.raw_payload = {"owner_account_name": "Other Sales Account"}
        writer.get(RawDouyinVerifyRecord, "verify-middle").poi_id = "poi-other"

    first_job = _close(factory)
    first_publication = publish_module(factory, "settlement", build_settlement, now=NOW)
    with factory() as reader:
        scope = reader.get(SettlementMonthClose, MONTH)
        assert (scope.is_complete, scope.blocked_store_ids, scope.unscoped_issue_count) == (False, ["other"], 0)
        first_bills = _bills(reader)
        assert set(first_bills) == {"store-sale", "store-verify"}
        assert first_bills["store-sale"][1:] == (1, 3000, 0)
        assert reader.get(SettlementStatementBalance, (first_bills["store-sale"][0], 1)).net_due_cent == 3000
        visibility = reader.get(SettlementStatementVisibility, first_bills["store-sale"][0])
        assert visibility is not None
        first_visible_at = visibility.first_visible_at
        data = read_monthly_settlement(reader, first_publication.id, {"store_id": "store-sale", "month": MONTH})
        assert data["metrics"]["promotion_net_fee_cent"] == 3000
        assert data["period_availability"]["monthly_close"]["status"] == "partial"
        assert monthly_detail_statement_ids(
            reader, first_publication.id, MONTH, store_id="store-sale", scope_store_ids=("store-sale",),
        ) == (first_bills["store-sale"][0],)
        with pytest.raises(PublicationError, match="尚未准备完成"):
            read_monthly_settlement(reader, first_publication.id, {"store_id": "other", "month": MONTH})
        rank = read_store_ranking(reader, first_publication.id, {"period_key": MONTH})
        assert {row["store_id"] for row in rank["list"]} == set(first_bills)

    with factory.begin() as writer:
        # Source drift on a peer's unresolved slot does not invalidate an
        # already frozen store's review/confirmation proof.
        for order in writer.scalars(select(RawDouyinOrder)):
            order.raw_payload = {**order.raw_payload, "receipt_amount": 20001}
    first_visible_utc = first_visible_at if first_visible_at.tzinfo is not None else first_visible_at.replace(tzinfo=UTC)
    preview = preview_auto_confirmation(factory, months=(MONTH,), store_ids=("store-sale",),
                                        now=first_visible_utc + timedelta(days=8))
    assert [(row["direction"], row["state"]) for row in preview["rows"] if row["amount_cent"]] == [(1, "candidate")]
    second_job = _close(factory)
    assert second_job != first_job
    second_publication = publish_module(factory, "settlement", build_settlement, now=NOW + timedelta(days=3))
    with factory() as reader:
        second_bills = _bills(reader)
        assert reader.get(SettlementMonthClose, MONTH).is_complete
        assert {key: second_bills[key] for key in first_bills} == first_bills
        assert second_bills["other"][1:] == (1, 6000, 4000)
        assert reader.get(SettlementStatementVisibility, first_bills["store-sale"][0]).first_visible_at == first_visible_at
        assert reader.get(SettlementStatementVisibility, second_bills["other"][0]).publication_id == second_publication.id
        assert read_monthly_settlement(reader, second_publication.id, {"store_id": "other", "month": MONTH})[
            "metrics"]["promotion_net_fee_cent"] == 6000
    with factory.begin() as writer:
        order = writer.scalar(select(RawDouyinOrder))
        order.raw_payload = {**order.raw_payload, "receipt_amount": 30001}
    assert month_close.ensure_month_close_job(factory, now=NOW) == second_job


def test_certified_month_isolates_missing_receipt_and_returns_only_repaired_shop(bootstrap_session, monkeypatch):
    _partial_then_repaired(bootstrap_session, monkeypatch)


@pytest.mark.parametrize("postgres_engine", ["migration"], indirect=True)
def test_certified_month_isolates_store_and_freezes_actual_postgres_migration(postgres_engine, monkeypatch):
    with Session(postgres_engine, autoflush=False) as session:
        _partial_then_repaired(session, monkeypatch)


def test_unknown_identity_does_not_certify_any_new_store(bootstrap_session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as session:
        order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_account_name = None
        order.owner_account_id = "unknown-opaque"
        order.raw_payload = {"sale_info": {"transfer_uid": "unknown-opaque"}, "receipt_amount": 10001}
    job_id = _close(factory)
    with factory() as session:
        state = session.get(SettlementMonthClose, MONTH)
        assert not state.is_complete and state.unscoped_issue_count
        assert _bills(session) == {}
        assert session.get(SettlementProjectionActive, "settlement").generation_id == "bootstrap-base"
        assert session.get(JobRun, job_id).metadata_json["monthly_close_outcome"]["complete"] is False


def test_complete_inputs_with_no_redemptions_can_certify_zero(bootstrap_session, monkeypatch):
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as session:
        session.execute(delete(RawDouyinVerifyRecord))
    _close(factory)
    with factory() as session:
        assert session.get(SettlementMonthClose, MONTH).is_complete
        assert _bills(session) == {}


def test_empty_following_period_cannot_certify_zero_before_prior_carry_is_known(bootstrap_session):
    from apps.worker.monthly_close_scope import MonthlyCloseScope

    scope, carry = settlement_rebuild._certify_monthly_balance_inputs(
        bootstrap_session, MonthlyCloseScope("2026-11", "frozen-version", frozenset(), 0),
    )
    assert scope.preceding_scope_unresolved
    assert not scope.complete and not carry


def _current_export(month, *, account="owner-dual"):
    _, cutoff = account_qualification.month_bounds(month)
    started_at = cutoff + timedelta(hours=10)
    completed_at = started_at + timedelta(seconds=15)
    workbook = Workbook()
    workbook.active.append(["账号类型", "抖音号绑定状态", "所属账户id", "抖音id", "抖音昵称", "关联poi_id"])
    workbook.active.append(["子机构门店号", "认证成功", account, "dy-owner", "Owner Dual", "poi-sale"])
    output = BytesIO()
    workbook.save(output)
    body = output.getvalue()
    workbook_sha256 = sha256(body).hexdigest()
    proof = {
        "complete": True, "file_complete": True, "record_count": 1, "export_row_count": 1,
        "workbook_sha256": workbook_sha256, "scope": "unfiltered_download_bc_empty_request",
        "export_task": {
            "contract": "backend-download-bc-empty-request-v1", "method": "POST",
            "start_path": "/life/gate/v3/collaborator/download_bc/start/", "request_json": {},
            "context_query_keys": ["root_life_account_id"], "download_id": "test-download",
            "start_status": 1, "response_status_code": 0, "file_bytes": len(body),
            "workbook_sha256": workbook_sha256,
            "completed_task": {
                "download_id": "test-download", "download_type": 120, "status": 2,
                "generate_start_time": int(started_at.timestamp()),
                "generate_complete_time": int(completed_at.timestamp()),
            },
        },
    }
    return {
        "complete": True, "proof": proof, "workbook_base64": base64.b64encode(body).decode("ascii"),
        "observed_from": started_at.isoformat(), "ready": completed_at.isoformat(),
        "proof_digest": account_qualification.digest(proof), "artifact_sha256": workbook_sha256,
    }


def _seed_approved_current_roster(session, month, *, apply=True):
    from apps.worker.standalone_month_close import register_standalone_month_close

    capture = _current_export(month)
    options = {"month": month, "approval_ref": "DYDATA-104/test",
               "now": datetime.fromisoformat(capture["ready"]) + timedelta(seconds=5)}
    preview = register_standalone_month_close(session, capture, **options)
    assert session.scalar(select(func.count()).select_from(account_qualification.Version)) == 0
    if apply:
        result = register_standalone_month_close(
            session, capture, expected_preview_sha256=preview["preview_sha256"], **options,
        )
        replay = register_standalone_month_close(
            session, capture, expected_preview_sha256=preview["preview_sha256"], **options,
        )
        assert replay["qualification_version_id"] == result["qualification_version_id"]
        assert replay["already_applied"]
        session.flush()
        audits = list(session.scalars(select(FinanceOperationAudit).where(
            FinanceOperationAudit.operation_type == "APPROVE_STANDALONE_MONTH_CLOSE",
        )))
        assert len(audits) == 1 and audits[0].after_snapshot["approval_ref"] == options["approval_ref"]
    return capture, options, preview


@pytest.mark.parametrize("month_own_unscoped_issue", [False, True])
def test_authorized_single_month_closes_independently_and_preserves_current_issues(
    bootstrap_session, monkeypatch, month_own_unscoped_issue,
):
    _approved_month_after_unresolved_prior(bootstrap_session, monkeypatch, month_own_unscoped_issue)


@pytest.mark.parametrize("postgres_engine", ["migration"], indirect=True)
def test_authorized_single_month_with_postgres_migrations(postgres_engine, monkeypatch):
    with Session(postgres_engine, autoflush=False) as session:
        _approved_month_after_unresolved_prior(session, monkeypatch, False)


def test_reviewed_november_amounts_publish_once_with_unassigned_fees(bootstrap_session, monkeypatch):
    _reviewed_november_amounts(bootstrap_session, monkeypatch)


@pytest.mark.parametrize("postgres_engine", ["migration"], indirect=True)
def test_reviewed_november_amounts_publish_on_postgres(postgres_engine, monkeypatch):
    with Session(postgres_engine, autoflush=False) as session:
        _reviewed_november_amounts(session, monkeypatch)


def _reviewed_november_amounts(bootstrap_session, monkeypatch):
    from apps.worker.monthly_close_scope import MonthlyCloseScope, inspect_month_close_scope
    from apps.worker.settlement import _sparse_authority_relation
    from test_month_close_auto_bootstrap import _publish_day

    month = "2026-11"
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session, days=False)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    metadata.create_all(bootstrap_session.get_bind())
    bootstrap_session.rollback()
    with factory.begin() as session:
        for day in month_close.month_business_dates(month):
            _publish_day(session, day)
        for row in session.scalars(select(RawDouyinVerifyRecord)):
            row.verify_time = row.verify_time.replace(month=11)
        date_synthetic_store_sources(session, month)
        _, options, _ = _seed_approved_current_roster(session, month)
        order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        order.owner_account_name = None
        order.owner_account_id = "unmapped"
        order.raw_payload = {"sale_info": {"transfer_uid": "unmapped"}, "receipt_amount": 10001}

    prior_job = month_close.ensure_month_close_job(factory, now=options["now"])
    assert prior_job
    assert settlement_rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=prior_job, business_month=month)
    with factory.begin() as session:
        prior = session.get(SettlementMonthClose, month)
        assert prior.unscoped_issue_count > 0 and not prior.is_complete
        assert session.scalar(select(SettlementStatement.id).where(SettlementStatement.statement_month == month)) is None
        prior_metadata = session.get(JobRun, prior_job).metadata_json
        held_scope = MonthlyCloseScope(
            month, prior.qualification_version_id, frozenset(), 1,
            store_evidence_version_id=prior_metadata["store_evidence_version_id"],
            held_fee_keys=frozenset({("coupon-dual", 1)}), verified_amounts_approval_id="test-approval",
        )
        relation = _sparse_authority_relation((month,), monthly_scope=held_scope)
        assert "store-sale" not in set(session.scalars(select(relation.c.store_id)))
        order_issue = DataQualityIssue(
            issue_id="ambiguous-refund", issue_type="dual_fee_ambiguous_order_level_refund", severity="error",
            order_id="order-coupon-dual", message="Unallocated order refund", source_run_id=prior_job,
        )
        session.add(order_issue)
        session.flush()
        report = inspect_month_close_scope(
            session, month=month, calculation_run_id=prior_job, coupon_ids=("coupon-dual", "middle"),
            qualification_version_id=prior.qualification_version_id,
        )
        assert report.held_order_ids == frozenset({"order-coupon-dual"})
        assert ("middle", 2) in report.held_fee_keys
        order_scope = replace(report, verified_amounts_approval_id="test-approval")
        relation = _sparse_authority_relation((month,), monthly_scope=order_scope)
        assert "store-sale" not in set(session.scalars(select(relation.c.store_id)))
        anonymous_issue = DataQualityIssue(issue_id="unlinked-fee", issue_type="unlinked", severity="error",
            message="Unlinked fee", source_run_id=prior_job)
        session.add(anonymous_issue)
        session.flush()
        report = inspect_month_close_scope(
            session, month=month, calculation_run_id=prior_job, coupon_ids=("coupon-dual", "middle"),
            qualification_version_id=prior.qualification_version_id,
        )
        assert not replace(report, verified_amounts_approval_id="test-approval").can_publish
        session.delete(anonymous_issue)
        session.delete(order_issue)
        session.flush()
        request = {"month": month, "source_job_id": prior_job, "approval_reference": "DYDATA-104/verified-amounts-test",
                   "now": options["now"]}
        job_id, created = month_close.queue_verified_amounts_month_close(session, **request)
        assert created and job_id != prior_job
        assert month_close.queue_verified_amounts_month_close(session, **request) == (job_id, False)
        with pytest.raises(account_qualification.AccountQualificationError, match="verified_amounts_month_close_request_conflict"):
            month_close.queue_verified_amounts_month_close(session, **{**request, "approval_reference": "different-request"})

    assert settlement_rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=job_id, business_month=month)
    publication = publish_module(factory, "settlement", build_settlement, now=options["now"])
    with factory.begin() as session:
        scope = session.get(SettlementMonthClose, month)
        assert (scope.source_job_id, scope.is_complete) == (job_id, False)
        assert scope.unscoped_issue_count > 0 and "store-verify" in scope.blocked_store_ids
        bills = list(session.scalars(select(SettlementStatement).where(SettlementStatement.statement_month == month)))
        assert [(bill.store_id, bill.promotion_net_fee_cent, bill.management_net_fee_cent) for bill in bills] == [
            ("store-sale", 3000, 0),
        ]
        statement_id = bills[0].statement_id
        assert session.get(SettlementStatementVisibility, statement_id) is not None
        assert session.get(SettlementStatementBalance, (statement_id, 1)).opening_balance_cent == 0
        assert session.get(JobRun, job_id).metadata_json["monthly_close_outcome"]["verified_amounts_published"] is True
        assert read_monthly_settlement(session, publication.id, {"store_id": "store-sale", "month": month})[
            "metrics"]["promotion_net_fee_cent"] == 3000
        assert {row["store_id"] for row in read_store_ranking(session, publication.id, {"period_key": month})["list"]} == {
            "store-sale",
        }
        with pytest.raises(PublicationError, match="尚未准备完成"):
            read_monthly_settlement(session, publication.id, {"store_id": "store-verify", "month": month})
        assert month_close.queue_verified_amounts_month_close(session, **request) == (job_id, False)

    assert month_close.ensure_month_close_job(factory, now=options["now"]) == job_id
    with factory() as session:
        assert len(list(session.scalars(select(JobRun).where(JobRun.job_id.like(f"settlement-month-close-{month}-%"))))) == 2


def _approved_month_after_unresolved_prior(
    bootstrap_session, monkeypatch, month_own_unscoped_issue,
):
    from test_month_close_auto_bootstrap import _publish_day

    month = "2026-11"
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session, days=False)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as session:
        for day in month_close.month_business_dates(month):
            _publish_day(session, day)
        for row in session.scalars(select(RawDouyinVerifyRecord)):
            row.verify_time = row.verify_time.replace(month=11)
        date_synthetic_store_sources(session, month)
        capture, options, _ = _seed_approved_current_roster(session, month)
        previous_month = SettlementMonthClose(
            business_month=MONTH, source_job_id="unresolved-prior", source_input_sha256="b" * 64,
            qualification_version_id="pending-prior", is_complete=False,
            blocked_store_ids=["store-verify"], unscoped_issue_count=27,
        )
        session.add(previous_month)
        if month_own_unscoped_issue:
            order = session.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
            order.owner_account_name = None
            order.raw_payload = {"sale_info": {"transfer_uid": "unmapped"}, "receipt_amount": 10001}
    job_id = month_close.ensure_month_close_job(factory, now=options["now"])
    assert job_id
    with factory.begin() as session:
        previous = session.get(SettlementMonthClose, MONTH)
        previous.unscoped_issue_count += 1
        previous.source_input_sha256 = "c" * 64
    assert settlement_rebuild.run_settlement_month_rebuild_job(factory=factory, job_id=job_id, business_month=month)
    with factory() as session:
        close = session.get(SettlementMonthClose, month)
        bills = list(session.scalars(select(SettlementStatement).where(SettlementStatement.statement_month == month)))
        if month_own_unscoped_issue:
            assert close.unscoped_issue_count and not bills
        else:
            assert close.is_complete and len(bills) == 2
            for bill in bills:
                for direction, amount in ((1, bill.promotion_net_fee_cent), (2, bill.management_net_fee_cent)):
                    balance = session.get(SettlementStatementBalance, (bill.statement_id, direction))
                    assert (balance.previous_statement_id, balance.opening_balance_cent, balance.net_due_cent) == (None, 0, amount)
        qualification = account_qualification.frozen_version(session, month)
        observation = session.get(account_qualification.Observation, qualification.observation_id)
        assert account_qualification.utc(observation.ended_at).isoformat() == capture["ready"]
        assert session.get(SettlementMonthClose, MONTH).unscoped_issue_count == 28


def test_current_roster_registration_rejects_drift_and_never_replaces_an_existing_cutoff_version(bootstrap_session):
    from apps.worker.standalone_month_close import register_standalone_month_close
    from account_qualification_fixtures import seed_month_qualification

    month = "2026-11"
    capture, options, preview = _seed_approved_current_roster(bootstrap_session, month, apply=False)
    changed = _current_export(month, account="changed-since-preview")
    substituted = {**capture, "workbook_base64": changed["workbook_base64"]}
    with pytest.raises(account_qualification.AccountQualificationError, match="workbook_digest_mismatch"):
        register_standalone_month_close(bootstrap_session, substituted, **options)
    with pytest.raises(account_qualification.AccountQualificationError, match="preview_mismatch"):
        register_standalone_month_close(
            bootstrap_session, changed, expected_preview_sha256=preview["preview_sha256"], **options,
        )
    original = seed_month_qualification(bootstrap_session, month)
    with pytest.raises(account_qualification.AccountQualificationError, match="already_frozen"):
        register_standalone_month_close(bootstrap_session, capture, **options)
    assert account_qualification.frozen_version(bootstrap_session, month).version_id == original.version_id


def test_current_roster_registration_is_limited_to_the_approved_november_close(bootstrap_session):
    from apps.worker.standalone_month_close import register_standalone_month_close

    month = "2026-12"
    capture = _current_export(month)
    with pytest.raises(account_qualification.AccountQualificationError, match="standalone_month_not_approved"):
        register_standalone_month_close(
            bootstrap_session, capture, month=month, approval_ref="DYDATA-104/test",
            now=datetime.fromisoformat(capture["ready"]) + timedelta(seconds=5),
        )


def test_standalone_input_changes_when_prior_fee_basis_for_november_refund_arrives(bootstrap_session):
    month = "2026-11"
    factory = _seed(bootstrap_session, legacy=True, days=False)
    with factory.begin() as session:
        _seed_approved_current_roster(session, month)
        fee = session.scalar(select(SettlementFeeResult).where(
            SettlementFeeResult.coupon_id == "coupon-dual", SettlementFeeResult.fee_direction == 1,
        ))
        session.execute(delete(SettlementFeeResultCurrent).where(
            SettlementFeeResultCurrent.fee_result_id == fee.fee_result_id,
        ))
        event_at = datetime(2026, 11, 7, tzinfo=UTC)
        session.add(DouyinRefundEvent(
            refund_event_id="november-refund", order_id=fee.order_id, coupon_id=fee.coupon_id,
            refund_status=2, refund_type=1, refund_amount_cent=2000, occurred_at=event_at,
            successful_observed_at=event_at, source_run_id="test-refund",
        ))
        session.flush()
        first = month_close._calculation_inputs_digest(session, month, [], monthly=True)
        session.add(SettlementFeeResultCurrent(
            coupon_id=fee.coupon_id, fee_direction=fee.fee_direction, fee_result_id=fee.fee_result_id,
        ))
        session.flush()
        assert month_close._calculation_inputs_digest(session, month, [], monthly=True) != first
