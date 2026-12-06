"""Verified sales identities resolve against the frozen redemption-month roster."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from apps.api.dy_api.models import (
    AccountQualificationObservation, AccountQualificationSnapshot, RawDouyinClue, RawDouyinOrder,
    RawDouyinVerifyRecord, SettlementFeeResult,
)
from apps.worker import account_qualification as qualification, sale_identity, settlement
from apps.worker.browser_exports import active_marker, backend_aweme
from apps.worker.monthly_close_scope import monthly_fee_evidence_condition
from account_qualification_fixtures import binding, seed_month_qualification
from test_data_settlement import _add_scope_rule, _load_dual_fee_fixture
from test_monthend_sales_name import sale_order, stores


def test_verified_order_id_recovers_renamed_seller_through_formal_fee_path(db_session):
    _load_dual_fee_fixture(db_session)
    _add_scope_rule(db_session, "2026-10")
    verify = db_session.get(RawDouyinVerifyRecord, "verify-coupon-dual")
    verify.verify_time = datetime(2026, 10, 10, tzinfo=UTC)
    order = db_session.scalar(select(RawDouyinOrder))
    order.owner_account_name = "Original Sales Name"
    order.owner_douyin_uid = "dy-owner"
    order.raw_payload = {
        **order.raw_payload, "owner_account_name": order.owner_account_name,
        "owner_douyin_uid": order.owner_douyin_uid,
        "order_sale_info": {"transfer_douyin_uid": order.owner_douyin_uid},
    }
    version = seed_month_qualification(db_session, records=[binding(nickname="New Sales Name", poi="poi-verify")])
    db_session.flush()

    settlement.rebuild_dual_fee_results(db_session, calculation_run_id="verified-order-id",
                                        coupon_ids=("coupon-dual",), accounting_month="2026-10")

    fees = list(db_session.scalars(select(SettlementFeeResult).where(monthly_fee_evidence_condition(version))))
    assert {fee.fee_direction for fee in fees} == {1, 2}
    assert {fee.sale_store_id for fee in fees} == {"store-verify"}
    assert {fee.sale_account_match_json["douyin_id"] for fee in fees} == {"dy-owner"}
    assert {fee.sale_account_match_json["source_field"] for fee in fees} == {"order_sale_info.transfer_douyin_uid"}


def test_conflicting_order_handles_cannot_fall_back_to_a_matching_nickname(db_session):
    stores(db_session)
    version = seed_month_qualification(db_session)
    order = sale_order()
    order.owner_douyin_uid = "dy-owner"
    order.raw_payload.update({
        "owner_douyin_uid": "dy-owner",
        "sale_info": {"transfer_douyin_uid": "dy-owner"},
        "order_sale_info": {**order.raw_payload["order_sale_info"], "transfer_douyin_uid": "different"},
    })

    with pytest.raises(qualification.AccountQualificationError, match="qualification_identity_source_conflict"):
        qualification.qualified_sale_match(db_session, version=version, order=order)


@pytest.mark.parametrize("nickname,reason", (
    ("Outside Roster", "account_id_absent_from_frozen_month"),
    ("Owner Dual", "qualification_identity_source_conflict"),
))
def test_known_id_outside_complete_roster_checks_for_conflicting_certified_name(db_session, nickname, reason):
    stores(db_session)
    version = seed_month_qualification(db_session)
    order = sale_order(nickname)
    order.order_id = "known-original-seller"
    order.owner_douyin_uid = "outside-roster"
    order.raw_payload["order_sale_info"]["transfer_douyin_uid"] = "outside-roster"

    with pytest.raises(qualification.AccountQualificationError, match=reason):
        qualification.qualified_sale_match(db_session, version=version, order=order)


def test_official_same_uid_pair_resolves_missing_handle_without_using_merchant_account_id(db_session):
    stores(db_session)
    version = seed_month_qualification(db_session, records=[binding(nickname="New Name")])
    paid_at = datetime(2026, 10, 12, tzinfo=UTC)
    order = sale_order("Old Name")
    order.order_id = "target-order"
    order.owner_account_id = "encrypted-seller"
    order.raw_payload["order_sale_info"]["transfer_uid"] = order.owner_account_id
    db_session.add(RawDouyinOrder(
        order_id="proof-order", owner_account_id="encrypted-seller", owner_douyin_uid="dy-owner",
        pay_time=paid_at, source_run_id="official-pair", raw_payload={
            "order_sale_info": {"transfer_uid": "encrypted-seller", "transfer_douyin_uid": "dy-owner"},
        },
    ))
    db_session.flush()

    match = qualification.qualified_sale_match(db_session, version=version, order=order)
    assert (match.douyin_id, match.store_id, match.source_field) == (
        "dy-owner", "store-sale", "order.transfer_uid.douyin_id",
    )
    order.raw_payload = {"owner_account_name": order.owner_account_name, "owner_account_id": order.owner_account_id}
    with pytest.raises(qualification.AccountQualificationError, match="qualification_sale_name_unmatched"):
        qualification.qualified_sale_match(db_session, version=version, order=order)


def test_same_order_clue_with_exact_author_name_disambiguates_frozen_nickname(db_session):
    stores(db_session)
    version = seed_month_qualification(db_session, records=[
        binding(), binding(account="other-account", douyin="other-handle", poi="poi-other"),
    ])
    order = sale_order()
    order.order_id = "exact-order"
    db_session.add_all([
        _clue("same-order-other-author", order_id="exact-order", handle="other-handle", name="Different Name"),
        _clue("different-order", order_id="different-order", handle="other-handle"),
        _clue("unique-author", order_id="exact-order", handle="dy-owner"),
    ])
    db_session.flush()

    match = qualification.qualified_sale_match(db_session, version=version, order=order)
    assert (match.douyin_id, match.store_id, match.source_field) == (
        "dy-owner", "store-sale", "clue.author_douyin_id",
    )

    db_session.add(_clue("conflicting-author", order_id="exact-order", handle="other-handle"))
    db_session.flush()
    with pytest.raises(qualification.AccountQualificationError, match="qualification_identity_ambiguous"):
        qualification.qualified_sale_match(db_session, version=version, order=order)
    assert qualification.frozen_sale_candidate_stores(db_session, version=version, order=order) == {
        "store-sale", "store-other",
    }

    order.owner_douyin_uid = "craftsman-outside-roster"
    order.raw_payload["sale_info"] = {"role": "职人", "transfer_douyin_uid": order.owner_douyin_uid}
    assert qualification.frozen_sale_candidate_stores(db_session, version=version, order=order) is None

    order.owner_douyin_uid = None
    order.raw_payload.pop("sale_info")
    db_session.add(_clue("unknown-author", order_id="exact-order", handle="not-in-roster"))
    db_session.flush()
    assert qualification.frozen_sale_candidate_stores(db_session, version=version, order=order) is None


@pytest.mark.parametrize(("source", "reason"), (
    ("frozen", "qualification_identity_source_conflict"),
    ("clue", "qualification_identity_source_conflict"),
    ("daily", "qualification_sale_name_unmatched"),
))
def test_craftsman_cannot_be_attributed_to_a_different_sales_handle(db_session, source, reason):
    stores(db_session)
    version = seed_month_qualification(db_session)
    order = sale_order("Owner Dual" if source == "frozen" else "Previous Name")
    order.order_id = "craftsman-order"
    order.owner_douyin_uid = "original-craftsman-handle"
    order.pay_time = datetime(2026, 10, 10, tzinfo=UTC)
    order.raw_payload["order_sale_info"].update({
        "sale_role": "职人", "transfer_douyin_uid": order.owner_douyin_uid,
    })
    if source == "clue":
        db_session.add(_clue("same-order", order_id=order.order_id, handle="dy-owner", name="Previous Name"))
    if source == "daily":
        workbook = _certified_workbook(order.pay_time, [binding(nickname="Previous Name")])
        sale_identity.capture_daily_roster(
            db_session, records=workbook, source_run_id="daily", captured_at=order.pay_time,
        )
    db_session.flush()

    with pytest.raises(qualification.AccountQualificationError, match=reason):
        qualification.qualified_sale_match(db_session, version=version, order=order)


def test_daily_roster_retains_sale_name_and_uses_later_month_end_store(db_session, monkeypatch, tmp_path):
    monkeypatch.setattr(active_marker, "FIXED_BROWSER_EXPORT_ACTIVE_FILE", tmp_path / "browser-export.active")
    monkeypatch.delenv("BROWSER_EXPORT_ACTIVE_FILE", raising=False)
    stores(db_session)
    month = "2026-11"
    # Capture on the last day, outside the final two hours.
    now = qualification.month_bounds(month)[1] - timedelta(hours=3)
    export = _certified_workbook(now, [binding(nickname="Before Rename.0")])
    monkeypatch.setattr(backend_aweme, "export_backend_aweme_records_via_browser", lambda **_: export)

    class Clock:
        @staticmethod
        def now(zone):
            return now.astimezone(zone)

    monkeypatch.setattr(backend_aweme, "datetime", Clock)
    backend_aweme.run_backend_aweme_export(db_session, source_run_id="daily-first")
    backend_aweme.run_backend_aweme_export(db_session, source_run_id="daily-replay")
    observations = list(db_session.scalars(select(AccountQualificationObservation)))
    assert len(observations) == 1
    assert observations[0].source_run_id == "daily-first"
    with pytest.raises(qualification.AccountQualificationError, match="monthend_observation_missing"):
        qualification.freeze_month(db_session, month, now=qualification.month_bounds(month)[1])

    version = seed_month_qualification(
        db_session, month=month, records=[binding(nickname="After Rename", poi="poi-other")],
    )
    order = sale_order("Before Rename.0")
    order.pay_time = now
    match = qualification.qualified_sale_match(db_session, version=version, order=order)
    assert (match.douyin_id, match.store_id, match.source_field) == (
        "dy-owner", "store-other", "daily_roster.douyin_id",
    )


def test_daily_roster_preserves_complete_source_and_compares_successful_days(db_session):
    first_at = datetime(2026, 11, 12, 12, tzinfo=UTC)
    original = binding(nickname="Before Rename")
    changed = binding(nickname="After Rename", poi="poi-new", status="绑定已拒绝")
    before_id_change = binding(account="regional", douyin="before-id", nickname="Regional")
    after_id_change = binding(account="regional", douyin="after-id", nickname="Regional")
    for record in (before_id_change, after_id_change):
        record["raw_payload"]["douyin_uid"] = "stable-source-uid"
    without_handle = binding(account="personal", douyin=None, kind="个人号", nickname="Personal")
    first = _certified_workbook(first_at, [original, before_id_change, without_handle])
    first_id = sale_identity.capture_daily_roster(
        db_session, records=first, source_run_id="first", captured_at=first_at,
    )
    assert first_id == "sale-identity-roster-2026-11-12"
    first_observation = db_session.get(AccountQualificationObservation, first_id)
    assert first_observation.proof_json["changes"] == []

    missed_at = first_at + timedelta(days=1)
    incomplete = _certified_workbook(missed_at, [changed])
    incomplete.proof["complete"] = False
    assert sale_identity.capture_daily_roster(
        db_session, records=incomplete, source_run_id="incomplete", captured_at=missed_at,
    ) is None

    current_at = first_at + timedelta(days=2)
    current = _certified_workbook(current_at, [changed, after_id_change, without_handle])
    current_id = sale_identity.capture_daily_roster(
        db_session, records=current, source_run_id="after-gap", captured_at=current_at,
    )
    db_session.expire_all()
    observation = db_session.get(AccountQualificationObservation, current_id)
    name_index = db_session.get(AccountQualificationSnapshot, observation.content_sha256)
    assert name_index.policy_version == "settlement-daily-sale-identity-v1"
    assert name_index.records_json == [
        {"nickname": "After Rename", "douyin_id": "dy-owner"},
        {"nickname": "Personal", "douyin_id": None},
        {"nickname": "Regional", "douyin_id": "after-id"},
    ]
    snapshot = db_session.get(AccountQualificationSnapshot, observation.proof_json["full_content_sha256"])
    rows = {row["douyin_nickname"]: row for row in snapshot.records_json}
    assert snapshot.record_count == observation.proof_json["record_count"] == 3
    assert rows["Personal"]["douyin_id"] is None
    assert rows["Regional"]["douyin_uid"] == "stable-source-uid"
    assert rows["After Rename"]["raw_payload"] == changed["raw_payload"]
    assert (rows["After Rename"]["poi_id"], rows["After Rename"]["qualification_status"]) == (
        "poi-new", "ineligible",
    )
    assert observation.proof_json["previous_observation_id"] == first_id
    changes = {entry["identity"]: entry for entry in observation.proof_json["changes"]}
    assert set(changes) == {"dy-owner", "stable-source-uid"}
    rebind = changes["dy-owner"]
    assert (rebind["identity_field"], rebind["first_observed_on"]) == ("douyin_id", "2026-11-14")
    assert rebind["before"][0]["douyin_nickname"] == "Before Rename"
    assert rebind["after"][0]["poi_id"] == "poi-new"
    assert rebind["after"][0]["qualification_status"] == "ineligible"
    handle_change = changes["stable-source-uid"]
    assert handle_change["identity_field"] == "douyin_uid"
    assert handle_change["before"][0]["douyin_id"] == "before-id"
    assert handle_change["after"][0]["douyin_id"] == "after-id"


def test_daily_roster_keeps_rows_without_verified_qualification(db_session):
    observed_at = datetime(2026, 11, 10, 12, tzinfo=UTC)
    record = binding(nickname="Source Name")
    record["account_name"] = "Merchant Account"
    record["certified_subject_name"] = "Merchant Subject"
    del record["raw_payload"]["抖音号绑定状态"]
    export = _certified_workbook(observed_at, [record])

    with pytest.raises(qualification.AccountQualificationError, match="unknown_type_or_certification_contract"):
        qualification.canonical_records(export)
    observation_id = sale_identity.capture_daily_roster(
        db_session, records=export, source_run_id="complete-unknown-qualification", captured_at=observed_at,
    )

    assert observation_id == "sale-identity-roster-2026-11-10"
    observation = db_session.get(AccountQualificationObservation, observation_id)
    snapshot = db_session.get(AccountQualificationSnapshot, observation.proof_json["full_content_sha256"])
    row, = snapshot.records_json
    assert row["account_name"] == "Merchant Account"
    assert row["certified_subject_name"] == "Merchant Subject"
    assert row["qualification_status"] == "unknown"
    assert "unknown_type_or_certification_contract" in row["reason_codes"]
    assert sale_identity.daily_roster_names(db_session, observation.content_sha256) == {"Source Name": {"dy-owner"}}


def test_daily_roster_groups_same_handle_when_source_uid_is_temporarily_missing(db_session):
    first_at = datetime(2026, 11, 12, 12, tzinfo=UTC)
    first = binding(nickname="Before Rename")
    first["raw_payload"]["douyin_uid"] = "stable-source-uid"
    sale_identity.capture_daily_roster(
        db_session, records=_certified_workbook(first_at, [first]), source_run_id="first", captured_at=first_at,
    )
    current_at = first_at + timedelta(days=1)
    current_id = sale_identity.capture_daily_roster(
        db_session, records=_certified_workbook(current_at, [binding(nickname="After Rename")]),
        source_run_id="second", captured_at=current_at,
    )
    observation = db_session.get(AccountQualificationObservation, current_id)
    change, = observation.proof_json["changes"]
    assert (change["identity_field"], change["identity"]) == ("douyin_id", "dy-owner")
    assert change["before"][0]["douyin_uid"] == "stable-source-uid"
    assert change["after"][0]["douyin_uid"] is None


def test_daily_roster_reads_legacy_name_and_compares_only_known_fields(db_session):
    legacy_at = datetime(2026, 11, 10, 12, tzinfo=UTC)
    legacy_id = sale_identity.daily_roster_id(legacy_at.date())
    legacy_records = [{"nickname": "Legacy Name", "douyin_id": "dy-owner"}]
    legacy_policy = "settlement-daily-sale-identity-v1"
    legacy_hash = qualification.digest({"policy": legacy_policy, "records": legacy_records})
    db_session.add(AccountQualificationSnapshot(
        content_sha256=legacy_hash, records_json=legacy_records, record_count=1, policy_version=legacy_policy,
    ))
    db_session.flush()
    db_session.add(AccountQualificationObservation(
        observation_id=legacy_id, source_run_id="legacy-daily", source_type="daily_sale_identity",
        started_at=legacy_at, ended_at=legacy_at, state="success", complete=True,
        content_sha256=legacy_hash, proof_json={},
    ))
    db_session.flush()

    current_at = legacy_at + timedelta(days=1)
    order = sale_order("Legacy Name")
    order.pay_time = legacy_at
    seller = sale_identity.daily_roster_seller(db_session, order, sale_name="Legacy Name", cutoff_at=current_at)
    assert seller.douyin_id == "dy-owner"

    export = _certified_workbook(current_at, [binding(nickname="New Daily Name", poi="other-poi")])
    current_id = sale_identity.capture_daily_roster(
        db_session, records=export, source_run_id="full-daily", captured_at=current_at,
    )
    current_observation = db_session.get(AccountQualificationObservation, current_id)
    assert current_observation.proof_json["previous_observation_id"] == legacy_id
    assert current_observation.proof_json["changes"] == [{
        "identity_field": "douyin_id", "identity": "dy-owner", "first_observed_on": "2026-11-11",
        "before": [{"douyin_id": "dy-owner", "douyin_nickname": "Legacy Name"}],
        "after": [{"douyin_id": "dy-owner", "douyin_nickname": "New Daily Name"}],
    }]


def _certified_workbook(at, records):
    task = {
        "contract": "backend-download-bc-empty-request-v1", "method": "POST",
        "start_path": "/life/gate/v3/collaborator/download_bc/start/", "request_json": {},
        "context_query_keys": [], "start_status": 1, "response_status_code": 0, "download_id": "task",
        "completed_task": {"generate_start_time": int(at.timestamp()), "generate_complete_time": int(at.timestamp()),
                           "download_id": "task", "download_type": 120, "status": 2},
    }
    return qualification.BindingRecords(records, source_type="backend_workbook", proof={
        "complete": True, "record_count": len(records), "workbook_sha256": "1" * 64, "export_task": task,
    })


def _clue(key, *, order_id, handle, name="Owner Dual"):
    return RawDouyinClue(
        clue_row_key=key, order_id=order_id, author_nickname=name, source_run_id="synthetic-openapi",
        create_time_detail=datetime(2026, 10, 10, tzinfo=UTC),
        raw_payload={"order_id": order_id, "author_nickname": name, "author_douyin_id": handle},
    )
