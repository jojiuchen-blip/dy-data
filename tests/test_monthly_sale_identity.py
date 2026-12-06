"""Verified sales identities resolve against the frozen redemption-month roster."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from apps.api.dy_api.models import (
    AccountQualificationObservation, RawDouyinClue, RawDouyinOrder, RawDouyinVerifyRecord, SettlementFeeResult,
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
    export = _certified_workbook(now, [binding(nickname="Before Rename")])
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
    order = sale_order("Before Rename")
    order.pay_time = now
    match = qualification.qualified_sale_match(db_session, version=version, order=order)
    assert (match.douyin_id, match.store_id, match.source_field) == (
        "dy-owner", "store-other", "daily_roster.douyin_id",
    )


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
