from __future__ import annotations

import json
import csv
import io
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from publication_fixture_helpers import publish_fixture
from dy_api.main import create_app  # noqa: E402
from dy_api.routes import _data as data_module  # noqa: E402
from dy_api.routes._data import get_session_dependency  # noqa: E402
from apps.api.dy_api.models import (  # noqa: E402
    ClueAssignmentRound,
    ClueCenterOrder,
    ClueFollowUpRecord,
    ClueMasterLead,
    DimStore,
    DimStoreOrgAssignment,
    RawDouyinClue,
    RawDouyinOrder,
    User,
    UserStoreScope,
)
from dy_api.auth import hash_password_pbkdf2  # noqa: E402


def _dt(day: int, hour: int = 10) -> datetime:
    return datetime(2026, 9, day, hour, 0, tzinfo=timezone.utc)


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> TestClient:
    monkeypatch.setenv("DY_API_TEST_MODE", "true")
    monkeypatch.setenv("DY_SUPER_ADMIN_USERNAME", "system-admin")
    monkeypatch.setenv("DY_TEST_ADMIN_PASSWORD", "test-password")
    monkeypatch.setenv("DY_SESSION_COOKIE_SECURE", "false")

    app = create_app()

    def override_session():
        yield db_session

    app.dependency_overrides[get_session_dependency] = override_session
    return TestClient(app)


def _login(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": "system-admin", "password": "test-password"},
    )
    assert response.status_code == 200


def _login_user(client: TestClient, username: str, password: str) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200


def test_clue_product_type_matches_real_names_without_scope_complements(client, db_session):
    _seed_clue_center(db_session)
    db_session.get(ClueCenterOrder, "order-1").product_type = "精诚养车"
    db_session.get(ClueCenterOrder, "order-2").product_type = "比亚迪本品"
    db_session.commit()
    _login(client)
    url = "/api/v1/clues/assignment-rounds"
    for product_type, order_id in (("精诚养车", "order-1"), ("比亚迪本品", "order-2")):
        response = client.get(url, params={"product_type": product_type})
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["pagination"]["total"] == 1
        assert {row["order_id"] for row in data["rows"]} == {order_id}
        exported = client.get(url + "/export", params={"product_type": product_type})
        rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
        assert [row["order_id"] for row in rows] == [order_id]
    for legacy_scope in ("jingcheng", "byd"):
        assert client.get(url, params={"product_type": legacy_scope}).json()["data"]["pagination"]["total"] == 0


def test_clue_organization_options_and_filter_use_full_path(client, db_session):
    from apps.api.dy_api.models import DimStoreOrgAssignment
    _seed_clue_center(db_session)
    for i, center in [(1, "中心甲"), (2, "中心乙")]:
        db_session.get(DimStore, f"store-{i}").service_store_code = f"CODE-{i}"
        db_session.add(DimStoreOrgAssignment(service_store_code=f"CODE-{i}",
            group_name="同集团", service_center_name=center, district_name="同名大区", area_name="同名区域"))
    db_session.commit()
    _login(client)
    response = client.get("/api/v1/clues/filter-options/organizations", params={"level": "area", "q": "中心甲"})
    assert response.status_code == 200
    options = response.json()["data"]["options"]
    assert len(options) == 1
    filtered = client.get("/api/v1/clues/assignment-rounds", params={"org_level": "area", "org_key": options[0]["value"]})
    assert filtered.status_code == 200
    assert filtered.json()["data"]["pagination"]["total"] > 0
    assert all(row["assigned_store_id"] == "store-1" for row in filtered.json()["data"]["rows"])


def _seed_clue_center(session: Session) -> None:
    session.add_all(
        [
            DimStore(
                store_id="store-1",
                store_name="Store One",
                certified_subject_name="Subject One",
                is_active=True,
            ),
            DimStore(
                store_id="store-2",
                store_name="Store Two",
                certified_subject_name="Subject Two",
                is_active=True,
            ),
            ClueMasterLead(
                lead_key="lead-order-1",
                source_clue_row_key="raw-order-1",
                source_identity_key="identity-order-1",
                canonical_clue_id="clue-1",
                order_id="order-1",
                normalized_order_status="verified",
                status_source="test",
                lifecycle_status="closed_verified",
                allocation_state="completed",
                current_assignment_round_id="order-1-1",
                first_seen_at=_dt(1),
                last_seen_at=_dt(2),
                created_at=_dt(1),
                updated_at=_dt(2),
            ),
            ClueMasterLead(
                lead_key="lead-order-2",
                source_clue_row_key="raw-order-2",
                source_identity_key="identity-order-2",
                canonical_clue_id="clue-2",
                order_id="order-2",
                raw_order_status="履约中",
                normalized_order_status="active",
                status_source="test",
                lifecycle_status="active",
                pool_location="store_follow_up_pool",
                allocation_state="assigned",
                current_assignment_round_id="order-2-1",
                first_seen_at=_dt(1),
                last_seen_at=_dt(1),
                created_at=_dt(1),
                updated_at=_dt(1),
            ),
            ClueCenterOrder(
                order_id="order-1",
                source_clue_ids=["clue-1"],
                source_clue_count=1,
                canonical_clue_id="clue-1",
                lead_status="converted",
                current_assignment_round_id="order-1-1",
                current_round_no=1,
                current_round_status="active_followed",
                assigned_at=_dt(1),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                assigned_city="Shanghai",
                assigned_province="Shanghai",
                phone_plain="13812345678",
                phone_masked="138****5678",
                phone_source="telephone",
                product_id="sku-1",
                product_name="Service Product",
                product_type="Car Service",
                author_nickname="Author",
                follow_result="success",
                is_followed=True,
                is_follow_success=True,
                verified_store_id="store-1",
                verified_store_name="Store One",
                verified_at=_dt(2),
                is_self_store_verified=True,
                created_at=_dt(1),
                updated_at=_dt(2),
            ),
            ClueAssignmentRound(
                assignment_round_id="order-1-1",
                order_id="order-1",
                lead_key="lead-order-1",
                round_no=1,
                assigned_at=_dt(1),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                followed_at=_dt(1, 12),
                follow_result="success",
                is_followed=True,
                is_follow_success=True,
                round_status="active_followed",
                execution_mode="formal",
                verified_store_id="store-1",
                verified_store_name="Store One",
                verified_at=_dt(2),
                is_self_store_verified=True,
                created_at=_dt(1),
                updated_at=_dt(2),
            ),
            ClueCenterOrder(
                order_id="order-2",
                source_clue_ids=["clue-2"],
                source_clue_count=1,
                canonical_clue_id="clue-2",
                lead_status="active",
                current_assignment_round_id="order-2-1",
                current_round_no=1,
                current_round_status="active_unfollowed",
                assigned_at=_dt(1),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                assigned_city="Shanghai",
                assigned_province="Shanghai",
                phone_plain="13912345678",
                phone_masked="139****5678",
                phone_source="telephone",
                product_id="sku-2",
                product_name="Other Product",
                product_type="Car Service",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                is_self_store_verified=False,
                created_at=_dt(1),
                updated_at=_dt(1),
            ),
            ClueAssignmentRound(
                assignment_round_id="order-2-1",
                order_id="order-2",
                lead_key="lead-order-2",
                round_no=1,
                assigned_at=_dt(1),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                round_status="active_unfollowed",
                execution_mode="formal",
                is_self_store_verified=False,
                created_at=_dt(1),
                updated_at=_dt(1),
            ),
        ]
    )
    session.commit()


def _seed_store_two_clue(session: Session) -> None:
    session.add_all(
        [
            ClueCenterOrder(
                order_id="order-store-2",
                source_clue_ids=["clue-store-2"],
                source_clue_count=1,
                canonical_clue_id="clue-store-2",
                lead_status="active",
                current_assignment_round_id="order-store-2-1",
                current_round_no=1,
                current_round_status="active_unfollowed",
                assigned_at=_dt(2),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-2",
                assigned_store_name="Store Two",
                assigned_city="Beijing",
                assigned_province="Beijing",
                phone_masked="137****5678",
                phone_source="telephone",
                product_id="sku-store-2",
                product_name="Store Two Product",
                product_type="Car Service",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                is_self_store_verified=False,
                created_at=_dt(2),
                updated_at=_dt(2),
            ),
            ClueAssignmentRound(
                assignment_round_id="order-store-2-1",
                order_id="order-store-2",
                round_no=1,
                assigned_at=_dt(2),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-2",
                assigned_store_name="Store Two",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                round_status="active_unfollowed",
                is_self_store_verified=False,
                created_at=_dt(2),
                updated_at=_dt(2),
            ),
        ]
    )
    session.commit()


def _promote_order_two_to_self_owned_round(session: Session) -> None:
    """Make the mutable fixture use the M2 authoritative lead/round path."""

    order = session.get(ClueCenterOrder, "order-2")
    round_row = session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    lead = session.get(ClueMasterLead, "lead-order-2")
    assert lead is not None
    lead.normalized_order_status = "active"
    lead.lifecycle_status = "active"
    lead.pool_location = "store_follow_up_pool"
    lead.allocation_state = "assigned"
    lead.current_assignment_round_id = "order-2-1"
    round_row.lead_key = lead.lead_key
    round_row.execution_mode = "formal"
    round_row.strategy_type = "city_fallback"
    round_row.auto_expiry_enabled = True
    round_row.first_follow_up_sla_hours = 24
    round_row.protection_days = 7
    session.commit()


def _activate_order_one(session: Session) -> None:
    order = session.get(ClueCenterOrder, "order-1")
    lead = session.get(ClueMasterLead, "lead-order-1")
    assert order is not None
    assert lead is not None
    order.lead_status = "active"
    lead.normalized_order_status = "active"
    lead.lifecycle_status = "active"
    lead.pool_location = "store_follow_up_pool"
    lead.allocation_state = "assigned"
    lead.current_assignment_round_id = "order-1-1"


def test_clue_surfaces_share_formal_assignment_visibility_boundary(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    # SQLite stores timezone-aware DateTime values as naive UTC strings in
    # this fixture database. Use the UTC instants equivalent to the Shanghai
    # boundary so this test exercises the real cross-dialect comparison.
    hidden_at = datetime(2026, 8, 31, 15, 59, 59, tzinfo=timezone.utc)
    boundary_at = datetime(2026, 8, 31, 16, 0, 0, tzinfo=timezone.utc)

    # This historical round shares an order with a visible round. It must not
    # affect list rows, detail history, or the per-store summary.
    db_session.add(
        ClueAssignmentRound(
            assignment_round_id="order-2-hidden-history",
            order_id="order-2",
            round_no=0,
            assigned_at=hidden_at,
            assigned_at_source="historical_import",
            assigned_store_id="store-old",
            assigned_store_name="Historical Store",
            follow_result="lost",
            is_followed=True,
            is_follow_success=False,
            round_status="failed_pending_reassign",
            execution_mode="formal",
            created_at=hidden_at,
            updated_at=hidden_at,
        )
    )
    db_session.add(
        ClueFollowUpRecord(
            follow_up_record_id="order-2-hidden-follow-up",
            order_id="order-2",
            assignment_round_id="order-2-hidden-history",
            round_no=0,
            assigned_store_id="store-old",
            follow_result="lost",
            note="Historical record remains in storage.",
            created_at=hidden_at,
        )
    )

    # Source metadata can be in August while the formal assignment is at the
    # September boundary; the assignment date controls user-facing visibility.
    db_session.add_all(
        [
            ClueCenterOrder(
                order_id="order-cross-month",
                source_clue_ids=["clue-cross-month"],
                source_clue_count=1,
                canonical_clue_id="clue-cross-month",
                lead_status="active",
                current_assignment_round_id="order-cross-month-1",
                current_round_no=1,
                current_round_status="active_unfollowed",
                assigned_at=boundary_at,
                assigned_at_source="formal_assignment",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                assigned_city="Shanghai",
                assigned_province="Shanghai",
                product_id="sku-cross-month",
                product_name="Cross Month Product",
                product_type="Car Service",
                created_at=hidden_at,
                updated_at=boundary_at,
            ),
            ClueAssignmentRound(
                assignment_round_id="order-cross-month-1",
                order_id="order-cross-month",
                round_no=1,
                assigned_at=boundary_at,
                assigned_at_source="formal_assignment",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                round_status="active_unfollowed",
                execution_mode="formal",
                created_at=boundary_at,
                updated_at=boundary_at,
            ),
            ClueCenterOrder(
                order_id="order-hidden-only",
                source_clue_ids=["clue-hidden-only"],
                source_clue_count=1,
                canonical_clue_id="clue-hidden-only",
                lead_status="active",
                current_assignment_round_id="order-hidden-only-1",
                current_round_no=1,
                current_round_status="active_unfollowed",
                assigned_at=hidden_at,
                assigned_at_source="historical_import",
                assigned_store_id="store-old",
                assigned_store_name="Historical Store",
                assigned_city="Old City",
                assigned_province="Old Province",
                product_id="sku-hidden-only",
                product_name="Hidden Product",
                product_type="Car Service",
                created_at=hidden_at,
                updated_at=hidden_at,
            ),
            ClueAssignmentRound(
                assignment_round_id="order-hidden-only-1",
                order_id="order-hidden-only",
                round_no=1,
                assigned_at=hidden_at,
                assigned_at_source="historical_import",
                assigned_store_id="store-old",
                assigned_store_name="Historical Store",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                round_status="active_unfollowed",
                execution_mode="formal",
                created_at=hidden_at,
                updated_at=hidden_at,
            ),
        ]
    )
    db_session.commit()
    _login(client)

    filters = client.get("/api/v1/clues/filters")
    assert filters.status_code == 200
    assert all(
        option["store_id"] != "store-old"
        for option in filters.json()["data"]["assigned_stores"]
    )
    store_options = client.get(
        "/api/v1/clues/filter-options/stores",
        params={"q": "Historical"},
    )
    assert store_options.status_code == 200
    assert store_options.json()["data"]["stores"] == []

    all_rounds = client.get(
        "/api/v1/clues/assignment-rounds", params={"page_size": 100}
    )
    assert all_rounds.status_code == 200
    all_ids = {
        row["assignment_round_id"] for row in all_rounds.json()["data"]["rows"]
    }
    assert "order-2-hidden-history" not in all_ids
    assert "order-cross-month-1" in all_ids
    assert "order-2-1" in all_ids
    assert all_rounds.json()["data"]["pagination"]["total"] == len(
        all_rounds.json()["data"]["rows"]
    )

    exported = client.get("/api/v1/clues/assignment-rounds/export")
    assert exported.status_code == 200
    exported_ids = {
        row["assignment_round_id"]
        for row in csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig")))
    }
    assert "order-2-hidden-history" not in exported_ids
    assert "order-cross-month-1" in exported_ids

    earlier = client.get(
        "/api/v1/clues/assignment-rounds",
        params={"assigned_date_end": "2026-08-31", "page_size": 100},
    )
    assert earlier.status_code == 200
    assert earlier.json()["data"]["rows"] == []
    assert earlier.json()["data"]["pagination"]["total"] == 0

    boundary = client.get(
        "/api/v1/clues/assignment-rounds",
        params={
            "assigned_date_start": "2026-09-01",
            "assigned_date_end": "2026-09-01",
            "q": "order-cross-month",
        },
    )
    assert boundary.status_code == 200
    assert [row["assignment_round_id"] for row in boundary.json()["data"]["rows"]] == [
        "order-cross-month-1"
    ]

    publish_fixture(db_session, "clue-overview")
    overview_earlier = client.get(
        "/api/v1/clues/overview",
        params={"assigned_date_end": "2026-08-31"},
    )
    assert overview_earlier.status_code == 200
    assert overview_earlier.json()["data"]["total_clues"] == 0

    detail = client.get("/api/v1/clues/orders/order-2")
    assert detail.status_code == 200
    assert [row["assignment_round_id"] for row in detail.json()["data"]["rounds"]] == [
        "order-2-1"
    ]
    assert detail.json()["data"]["follow_up_records"] == []
    assert client.get("/api/v1/clues/orders/order-hidden-only").status_code == 404
    assert client.get("/api/v1/clues/orders/order-hidden-only/phone").status_code == 404
    assert db_session.get(ClueAssignmentRound, "order-2-hidden-history") is not None
    assert db_session.get(ClueAssignmentRound, "order-hidden-only-1") is not None

    summary = data_module.DashboardDataStore(db_session).clue_store_follow_up_summary(
        store_ids=("store-1",),
        assigned_date_start="2026-08-31",
        assigned_date_end="2026-09-01",
    )
    assert summary[0]["total_count"] == 3


def test_clue_dashboard_contract(client: TestClient, db_session: Session) -> None:
    _seed_clue_center(db_session)
    db_session.add_all([
        RawDouyinClue(clue_row_key="dashboard-source-1", order_id="order-1", order_status="201", telephone="13812345678", raw_payload={}),
        RawDouyinClue(clue_row_key="dashboard-source-2", order_id="order-2", order_status="201", telephone="13912345678", raw_payload={}),
    ])
    db_session.flush()
    _login(client)

    filters = client.get("/api/v1/clues/filters")
    assert filters.status_code == 200
    assert filters.json()["data"]["assigned_stores"] == [
        {"store_id": "store-1", "store_name": "Store One"}
    ]

    publish_fixture(db_session, "clue-overview")
    overview = client.get("/api/v1/clues/overview?assigned_store_id=store-1")
    assert overview.status_code == 200
    metrics = overview.json()["data"]
    assert metrics["total_clues"] == 2
    assert metrics["active_clues"] == 2
    assert metrics["follow_rate"] == 0  # Projection flags are not valid submissions.
    assert metrics["follow_success_rate"] == 0.5
    assert metrics["verified_count"] == 0  # No coupon/verification bridge was seeded.
    assert metrics["self_store_verify_rate"] == 0
    assert metrics["follow_denominator"] == metrics["verification_denominator"] == 2

    details = client.get("/api/v1/clues/assignment-rounds?assigned_store_id=store-1")
    assert details.status_code == 200
    payload = details.json()["data"]
    assert payload["pagination"]["total"] == 2
    row = payload["rows"][0]
    assert row["phone_masked"] in {"138****5678", "139****5678"}
    assert row["product_name"] in {"Service Product", "Other Product"}
    assert row["store_display_status"] in {"待跟进", "已核销"}
    assert "telephone" not in row
    assert row["remaining_reassign_seconds"] is None


@pytest.mark.parametrize("order_source", ["present", "missing_time", "missing_order"])
def test_clue_detail_uses_order_creation_time(
    client: TestClient, db_session: Session, order_source: str
) -> None:
    _seed_clue_center(db_session)
    if order_source != "missing_order":
        db_session.add(RawDouyinOrder(
            order_id="order-2",
            create_order_time=_dt(1, 7) if order_source == "present" else None,
            pay_time=_dt(1, 8),
            sale_time=_dt(1, 8),
        ))
    db_session.commit()
    _login(client)

    response = client.get("/api/v1/clues/orders/order-2")
    assert response.status_code == 200
    detail = response.json()["data"]
    if order_source == "present":
        actual = datetime.fromisoformat(detail["order_created_at"])
        assert actual.replace(tzinfo=timezone.utc) == _dt(1, 7)
        assert detail["order_created_at"] != detail["rounds"][0]["assigned_at"]
    else:
        assert detail["order_created_at"] is None
    assert detail["rounds"]


def test_trial_round_is_excluded_from_business_surfaces(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    trial_round = db_session.get(ClueAssignmentRound, "order-2-1")
    assert trial_round is not None
    trial_round.execution_mode = "trial"
    db_session.add(
        ClueFollowUpRecord(
            follow_up_record_id="trial-follow-up-record",
            order_id="order-2",
            assignment_round_id="order-2-1",
            round_no=1,
            assigned_store_id="store-1",
            follow_result="appointment",
            note="trial evidence",
            operator_user_id="trial-user",
            operator_username="trial-user",
            created_at=_dt(1, 11),
        )
    )
    db_session.commit()
    _login(client)

    publish_fixture(db_session, "clue-overview")
    overview = client.get("/api/v1/clues/overview?assigned_store_id=store-1")
    filters = client.get("/api/v1/clues/filters")
    rounds = client.get("/api/v1/clues/assignment-rounds?assigned_store_id=store-1")
    exported = client.get(
        "/api/v1/clues/assignment-rounds/export",
        params={"assigned_store_id": "store-1"},
    )
    detail = client.get("/api/v1/clues/orders/order-2")
    phone = client.get("/api/v1/clues/orders/order-2/phone")
    follow_up = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "appointment",
            "note": "must remain trial evidence only",
        },
    )

    assert overview.status_code == 200
    assert overview.json()["data"]["total_clues"] == 1
    assert filters.status_code == 200
    assert filters.json()["data"]["lead_statuses"] == ["converted"]
    assert rounds.status_code == 200
    assert [row["order_id"] for row in rounds.json()["data"]["rows"]] == ["order-1"]
    assert exported.status_code == 200
    export_rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert [row["order_id"] for row in export_rows] == ["order-1"]
    assert detail.status_code == 200
    assert detail.json()["data"]["rounds"] == []
    assert detail.json()["data"]["follow_up_records"] == []
    assert phone.status_code == 404
    assert follow_up.status_code == 409


def test_clue_filters_can_exclude_large_assigned_store_payload(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _login(client)

    response = client.get(
        "/api/v1/clues/filters",
        params={"include_assigned_stores": "false"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["assigned_stores"] == []
    assert data["default_product_type"] == "all"
    assert data["product_types"] == ["Car Service"]


def test_clue_store_filter_options_are_limited_searchable_and_scope_safe(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _seed_store_two_clue(db_session)
    _login(client)

    searched = client.get(
        "/api/v1/clues/filter-options/stores",
        params={"q": "Two", "province": "Beijing", "city": "Beijing"},
    )
    assert searched.status_code == 200
    assert searched.json()["data"]["stores"] == [
        {"store_id": "store-2", "store_name": "Store Two"}
    ]

    selected = client.get(
        "/api/v1/clues/filter-options/stores",
        params={"q": "No Match", "selected_store_id": "store-2", "limit": 1},
    )
    assert selected.status_code == 200
    assert selected.json()["data"]["stores"] == [
        {"store_id": "store-2", "store_name": "Store Two"}
    ]

    limited = client.get(
        "/api/v1/clues/filter-options/stores",
        params={"limit": 1},
    )
    assert limited.status_code == 200
    assert len(limited.json()["data"]["stores"]) == 1

    db_session.add_all(
        [
            User(
                user_id="filter-store-user",
                username="filter-store-user",
                external_account_id="store-1",
                display_name="Filter Store User",
                role="store",
                status="active",
                is_initialized=True,
                password_hash=hash_password_pbkdf2("secret"),
            ),
            UserStoreScope(user_id="filter-store-user", store_id="store-1"),
        ]
    )
    db_session.commit()
    _login_user(client, "filter-store-user", "secret")

    scoped = client.get("/api/v1/clues/filter-options/stores")
    assert scoped.status_code == 200
    assert scoped.json()["data"]["stores"] == [
        {"store_id": "store-1", "store_name": "Store One"}
    ]

    forbidden_selected = client.get(
        "/api/v1/clues/filter-options/stores",
        params={"selected_store_id": "store-2"},
    )
    assert forbidden_selected.status_code == 200
    assert forbidden_selected.json()["data"]["stores"] == [
        {"store_id": "store-1", "store_name": "Store One"}
    ]


def test_clue_names_follow_store_identity_after_renames(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _seed_store_two_clue(db_session)
    first = db_session.get(DimStore, "store-1")
    second = db_session.get(DimStore, "store-2")
    first.store_name = second.store_name = "Shared Place"
    first.service_store_code = "service-store-1"
    db_session.add(
        DimStoreOrgAssignment(
            service_store_code="service-store-1", service_store_name="Ocean Outlet"
        )
    )
    original = db_session.get(ClueAssignmentRound, "order-2-1")
    original.assigned_store_name = "Old Ocean Outlet"
    db_session.commit()
    _login(client)

    expected = {
        "store-1": "Ocean Outlet (store-1)",
        "store-2": "Shared Place (store-2)",
    }
    for path, key in (
        ("/api/v1/clues/filters", "assigned_stores"),
        ("/api/v1/clues/filter-options/stores", "stores"),
    ):
        response = client.get(path)
        assert response.status_code == 200
        options = response.json()["data"][key]
        assert len(options) == 2
        assert {row["store_id"]: row["store_name"] for row in options} == expected

    for keyword in ("Old Ocean Outlet", "Ocean Outlet", "store-1"):
        response = client.get("/api/v1/clues/filter-options/stores", params={"q": keyword})
        assert response.status_code == 200
        assert response.json()["data"]["stores"] == [
            {"store_id": "store-1", "store_name": expected["store-1"]}
        ]

    response = client.get("/api/v1/clues/assignment-rounds/export")
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert {row["assignment_round_id"] for row in rows} == {
        "order-1-1", "order-2-1", "order-store-2-1"
    }
    assert all(row["assigned_store_name"] == expected[row["assigned_store_id"]] for row in rows)
    db_session.refresh(original)
    assert original.assigned_store_name == "Old Ocean Outlet"


def test_clue_names_use_only_the_effective_roster_for_shared_store_names(
    client: TestClient, db_session: Session
) -> None:
    from apps.api.dy_api.models import DimStorePoiMapping
    from apps.api.dy_api.ranking_schema_v1 import org_history

    _seed_clue_center(db_session)
    _seed_store_two_clue(db_session)
    org_history.create(db_session.connection(), checkfirst=True)
    for number, label in ((1, "Ocean"), (2, "Dynasty")):
        store_id = f"store-{number}"
        db_session.get(DimStore, store_id).store_name = "Shared Shop"
        db_session.add(DimStorePoiMapping(store_id=store_id, poi_id=f"poi-{number}"))
        for year, name in ((2000, "Former"), (2001, label), (2099, "Future")):
            db_session.execute(org_history.insert().values(
                mapping_version=f"org-{year}", store_id=store_id, store_name=name,
                service_store_code=f"code-{number}", source_hash="test",
                effective_from=datetime(year, 1, 1, tzinfo=timezone.utc),
            ))
    db_session.commit()
    _login(client)
    expected = {"store-1": "Ocean (store-1)", "store-2": "Dynasty (store-2)"}
    path = "/api/v1/clues/filter-options/stores"
    for keyword, ids in (("Shared Shop", set(expected)), ("Ocean", {"store-1"}),
                         ("Store Two", {"store-2"}), ("Future", set())):
        options = client.get(path, params={"q": keyword}).json()["data"]["stores"]
        assert {s["store_id"]: s["store_name"] for s in options} == {
            key: expected[key] for key in ids
        }
    resolved = client.post(path + "/resolve", json={"raw_input": "poi-1 poi-2"})
    assert {s["store_id"]: s["store_name"] for s in resolved.json()["data"]["stores"]} == expected
    for keyword in ("Ocean", "store-1"):
        path = "/api/v1/clues/assignment-rounds"
        data = client.get(path, params={"q": keyword}).json()["data"]
        assert len(data["rows"]) == 2
        assert data["pagination"]["total"] == 2
        assert all(row["assigned_store_name"] == expected["store-1"] for row in data["rows"])
        export = client.get(path + "/export", params={"q": keyword})
        rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
        assert {row["assignment_round_id"] for row in rows} == {"order-1-1", "order-2-1"}


def test_clue_overview_separates_action_and_effective_follow_rates(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    order.follow_result = "lost"
    order.is_followed = True
    order.is_follow_success = False
    round_row.follow_result = "lost"
    round_row.is_followed = True
    round_row.is_follow_success = False
    round_row.round_status = "failed_pending_reassign"
    db_session.commit()
    _login(client)

    publish_fixture(db_session, "clue-overview")
    response = client.get("/api/v1/clues/overview?assigned_store_id=store-1")

    assert response.status_code == 200
    metrics = response.json()["data"]
    assert metrics["follow_rate"] == 0
    assert metrics["follow_success_rate"] == 0.5


def test_clue_overview_counts_unique_orders_within_selected_scope(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add(ClueAssignmentRound(
        assignment_round_id="order-2-historical", order_id="order-2", round_no=2,
        assigned_at=_dt(1), assigned_at_source="test", assigned_store_id="store-1",
        execution_mode="formal", round_status="closed_reassigned",
        follow_result="appointment", is_followed=True, is_follow_success=True,
        is_self_store_verified=False, created_at=_dt(1), updated_at=_dt(1),
    ))
    db_session.add(ClueAssignmentRound(
        assignment_round_id="order-2-outside-scope", order_id="order-2", round_no=3,
        assigned_at=_dt(1), assigned_at_source="test", assigned_store_id="store-2",
        execution_mode="formal", round_status="closed_reassigned",
        follow_result="appointment", is_followed=True, is_follow_success=True,
        is_self_store_verified=True, created_at=_dt(1), updated_at=_dt(1),
    ))
    db_session.commit()
    _login(client)
    publish_fixture(db_session, "clue-overview")
    response = client.get("/api/v1/clues/overview?assigned_store_id=store-1")
    assert response.status_code == 200
    metrics = response.json()["data"]
    assert metrics["total_clues"] == 2
    assert metrics["active_clues"] == 2
    assert metrics["follow_rate"] == 0
    assert metrics["follow_success_rate"] == 1
    assert metrics["verified_count"] == 0
    assert metrics["self_store_verify_rate"] == 0
    assert metrics["received_task_count"] == metrics["verification_denominator"] == 3


def test_clue_assignment_rounds_export_csv_includes_plain_phone_and_scope(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add(RawDouyinClue(clue_row_key="verified-source-order-2", order_id="order-2", order_status="201", telephone="13912345678", raw_payload={}))
    db_session.flush()
    db_session.add(
        ClueAssignmentRound(
            assignment_round_id="order-2-2",
            order_id="order-2",
            round_no=2,
            assigned_at=_dt(2, 9),
            assigned_at_source="manual_reassign",
            assigned_store_id="store-2",
            assigned_store_name="Store Two",
            follow_result="pending",
            is_followed=False,
            is_follow_success=False,
            round_status="active_unfollowed",
            is_self_store_verified=False,
            created_at=_dt(2, 9),
            updated_at=_dt(2, 9),
        )
    )
    db_session.add_all(
        [
            User(
                user_id="user-store-1",
                username="store-user",
                external_account_id="store-1",
                display_name="Store User",
                role="store",
                status="active",
                is_initialized=True,
                password_hash=hash_password_pbkdf2("secret"),
            ),
            UserStoreScope(user_id="user-store-1", store_id="store-1"),
        ]
    )
    db_session.commit()
    _login_user(client, "store-user", "secret")

    response = client.get(
        "/api/v1/clues/assignment-rounds/export",
        params={"assigned_store_id": "store-1", "store_display_status": "待跟进"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment;" in response.headers["content-disposition"]
    assert response.content.startswith(b"\xef\xbb\xbf")
    assert json.loads(response.headers["x-export-filters"]) == {
        "assigned_store_id": "store-1",
        "store_display_status": "待跟进",
    }
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert [row["assignment_round_id"] for row in rows] == ["order-2-1"]
    assert rows[0]["phone_plain"] == "13912345678"
    assert rows[0]["phone_masked"] == "139****5678"
    assert "order-2-2" not in response.text


def test_headquarters_lead_blocks_legacy_phone_reveal_and_plain_export(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add(
        ClueMasterLead(
            lead_key="lead-order-2-headquarters",
            source_clue_row_key="raw-order-2-headquarters",
            source_identity_key="identity-order-2-headquarters",
            canonical_clue_id="clue-2",
            order_id="order-2",
            raw_order_status="履约中",
            normalized_order_status="active",
            status_source="test",
            lifecycle_status="active",
            pool_location="headquarters_pool",
            allocation_state="headquarters_pool",
            first_seen_at=_dt(1),
            last_seen_at=_dt(1),
            created_at=_dt(1),
            updated_at=_dt(1),
        )
    )
    db_session.commit()
    _login(client)

    phone = client.get("/api/v1/clues/orders/order-2/phone")
    exported = client.get(
        "/api/v1/clues/assignment-rounds/export",
        params={"assigned_store_id": "store-1", "store_display_status": "待跟进"},
    )

    assert phone.status_code == 404
    assert exported.status_code == 200
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert rows[0]["phone_plain"] == ""

    org_exported = client.get("/api/v1/clues/assignment-rounds/export", params={
        "org_level": "store", "org_key": '["store-1"]', "store_display_status": "待跟进"})
    assert org_exported.status_code == 200
    org_rows = list(csv.DictReader(io.StringIO(org_exported.content.decode("utf-8-sig"))))
    assert [row["assignment_round_id"] for row in org_rows] == [row["assignment_round_id"] for row in rows]
    assert org_rows[0]["phone_plain"] == ""


def test_store_cannot_list_view_or_export_a_lead_after_it_enters_headquarters_pool(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add_all(
        [
            ClueMasterLead(
                lead_key="lead-order-2-headquarters-store-scope",
                source_clue_row_key="raw-order-2-headquarters-store-scope",
                source_identity_key="identity-order-2-headquarters-store-scope",
                canonical_clue_id="clue-2",
                order_id="order-2",
                raw_order_status="履约中",
                normalized_order_status="active",
                status_source="test",
                lifecycle_status="active",
                pool_location="headquarters_pool",
                allocation_state="headquarters",
                first_seen_at=_dt(1),
                last_seen_at=_dt(1),
                created_at=_dt(1),
                updated_at=_dt(1),
            ),
            User(
                user_id="headquarters-scope-store-user",
                username="headquarters-scope-store",
                external_account_id="store-1",
                display_name="Store One User",
                role="store",
                status="active",
                is_initialized=True,
                password_hash=hash_password_pbkdf2("headquarters-scope-password"),
            ),
            UserStoreScope(user_id="headquarters-scope-store-user", store_id="store-1"),
        ]
    )
    db_session.commit()
    _login_user(client, "headquarters-scope-store", "headquarters-scope-password")

    rounds = client.get("/api/v1/clues/assignment-rounds")
    detail = client.get("/api/v1/clues/orders/order-2")
    exported = client.get("/api/v1/clues/assignment-rounds/export")

    assert rounds.status_code == 200
    assert {row["order_id"] for row in rounds.json()["data"]["rows"]} == {"order-1"}
    assert detail.status_code == 404
    assert exported.status_code == 200
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert {row["order_id"] for row in rows} == {"order-1"}


def test_clue_filters_include_store_location_and_verification_status(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _login(client)

    filters = client.get("/api/v1/clues/filters")
    assert filters.status_code == 200
    data = filters.json()["data"]
    assert data["assigned_provinces"] == ["Shanghai"]
    assert data["assigned_cities"] == ["Shanghai"]
    assert data["verification_statuses"] == [
        "unverified",
        "self_store_verified",
        "other_store_verified",
    ]


def test_clue_date_end_filter_includes_selected_calendar_day(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add_all(
        [
            ClueCenterOrder(
                order_id="order-3",
                source_clue_ids=["clue-3"],
                source_clue_count=1,
                canonical_clue_id="clue-3",
                lead_status="active",
                current_assignment_round_id="order-3-1",
                current_round_no=1,
                current_round_status="active_unfollowed",
                assigned_at=_dt(2, 9),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                assigned_city="Shanghai",
                assigned_province="Shanghai",
                phone_plain="13712345678",
                phone_masked="137****5678",
                phone_source="telephone",
                product_id="sku-3",
                product_name="Calendar Day Product",
                product_type="Car Service",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                is_self_store_verified=False,
                created_at=_dt(2, 9),
                updated_at=_dt(2, 9),
            ),
            ClueAssignmentRound(
                assignment_round_id="order-3-1",
                order_id="order-3",
                round_no=1,
                assigned_at=_dt(2, 9),
                assigned_at_source="clue_create_time_detail",
                assigned_store_id="store-1",
                assigned_store_name="Store One",
                follow_result="pending",
                is_followed=False,
                is_follow_success=False,
                round_status="active_unfollowed",
                is_self_store_verified=False,
                created_at=_dt(2, 9),
                updated_at=_dt(2, 9),
            ),
        ]
    )
    db_session.commit()
    _login(client)

    response = client.get(
        "/api/v1/clues/assignment-rounds",
        params={
            "assigned_date_start": "2026-09-01",
            "assigned_date_end": "2026-09-02",
        },
    )

    assert response.status_code == 200
    order_ids = {row["order_id"] for row in response.json()["data"]["rows"]}
    assert order_ids == {"order-1", "order-2", "order-3"}


def test_self_filter_uses_store_fact_without_follow_success(client: TestClient, db_session: Session) -> None:
    from test_clue_verification_facts import add_verification
    _seed_clue_center(db_session)
    add_verification(db_session)
    row = db_session.get(ClueAssignmentRound, "order-1-1")
    row.is_self_store_verified = False
    row.is_follow_success = False
    db_session.commit()
    _login(client)
    url = "/api/v1/clues/assignment-rounds"
    filters = {"verification_status": "self_store_verified"}
    rows = client.get(url, params=filters).json()["data"]["rows"]
    assert [item["order_id"] for item in rows] == ["order-1"]
    exported = client.get(url + "/export", params=filters)
    assert [item["order_id"] for item in csv.DictReader(io.StringIO(exported.text.lstrip("\ufeff")))] == ["order-1"]
    row.verified_store_id = None
    db_session.commit()
    # Missing projection fields must not suppress the authoritative coupon fact.
    assert len(client.get(url, params=filters).json()["data"]["rows"]) == 1
    assert client.get(url, params={"verification_status": "other_store_verified"}).json()["data"]["rows"] == []


def test_self_verified_filter_excludes_other_store_and_export_matches(client: TestClient, db_session: Session) -> None:
    from test_clue_verification_facts import add_verification
    _seed_clue_center(db_session)
    add_verification(db_session)
    add_verification(db_session, order_id="order-2", suffix="2", store="store-2")
    other = db_session.get(ClueAssignmentRound, "order-2-1")
    other.verified_at = _dt(2)
    other.verified_store_id = "store-2"
    other.verified_store_name = "Store Two"
    other.is_self_store_verified = False
    db_session.commit()
    _login(client)
    url = "/api/v1/clues/assignment-rounds"
    all_rows = client.get(url).json()["data"]["rows"]
    assert {row["verified_store_name"] for row in all_rows} == {"Store One", "Store Two"}
    filters = {"verification_status": "self_store_verified"}
    response = client.get(url, params=filters)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["pagination"]["total"] == 1
    assert [row["order_id"] for row in data["rows"]] == ["order-1"]
    assert data["rows"][0]["verified_store_name"] == "Store One"
    exported = client.get(url + "/export", params=filters)
    assert exported.status_code == 200
    exported_rows = list(csv.DictReader(io.StringIO(exported.text.lstrip("\ufeff"))))
    assert [row["order_id"] for row in exported_rows] == ["order-1"]
    assert exported_rows[0]["verified_store_name"] == "Store One"


def test_clue_rounds_can_filter_by_location_store_and_verification_status(
    client: TestClient, db_session: Session
) -> None:
    from test_clue_verification_facts import add_verification
    _seed_clue_center(db_session)
    add_verification(db_session)
    _login(client)

    unverified = client.get(
        "/api/v1/clues/assignment-rounds",
        params={"province": "Shanghai", "verification_status": "unverified"},
    )
    assert unverified.status_code == 200
    assert [row["order_id"] for row in unverified.json()["data"]["rows"]] == [
        "order-2"
    ]

    verified = client.get(
        "/api/v1/clues/assignment-rounds",
        params={
            "assigned_store_id": "store-1",
            "city": "Shanghai",
            "verification_status": "self_store_verified",
        },
    )
    assert verified.status_code == 200
    assert [row["order_id"] for row in verified.json()["data"]["rows"]] == [
        "order-1"
    ]

    pending_follow = client.get(
        "/api/v1/clues/assignment-rounds",
        params={"store_display_status": "待跟进"},
    )
    assert pending_follow.status_code == 200
    assert [row["order_id"] for row in pending_follow.json()["data"]["rows"]] == [
        "order-2"
    ]

    publish_fixture(db_session, "clue-overview")
    converted = client.get(
        "/api/v1/clues/overview",
        params={"store_display_status": "已核销"},
    )
    assert converted.status_code == 200
    assert converted.json()["data"]["total_clues"] == 1

    other_province = client.get(
        "/api/v1/clues/overview",
        params={"province": "Beijing", "verification_status": "unverified"},
    )
    assert other_province.status_code == 200
    assert other_province.json()["data"]["total_clues"] == 0


def test_clue_order_detail_returns_all_assignment_rounds(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add(RawDouyinClue(clue_row_key="verified-source-order-1", order_id="order-1", order_status="201", telephone="13812345678", raw_payload={}))
    db_session.flush()
    db_session.add(
        ClueAssignmentRound(
            assignment_round_id="order-1-2",
            order_id="order-1",
            round_no=2,
            assigned_at=_dt(2, 9),
            assigned_at_source="manual_reassign",
            assigned_store_id="store-2",
            assigned_store_name="Store Two",
            followed_at=None,
            follow_result="pending",
            is_followed=False,
            is_follow_success=False,
            round_status="active_unfollowed",
            reassign_reason="timeout",
            is_self_store_verified=False,
            created_at=_dt(2, 9),
            updated_at=_dt(2, 9),
        )
    )
    db_session.commit()
    _login(client)

    response = client.get("/api/v1/clues/orders/order-1")

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["order_id"] == "order-1"
    assert payload["phone_masked"] == "138****5678"
    assert "telephone" not in payload
    assert payload["product_id"] == "sku-1"
    assert payload["product_name"] == "Service Product"
    assert payload["product_type"] == "Car Service"
    assert [row["assignment_round_id"] for row in payload["rounds"]] == [
        "order-1-1",
        "order-1-2",
    ]
    assert payload["rounds"][0]["follow_result"] == "success"
    assert payload["rounds"][1]["reassign_reason"] == "timeout"
    assert payload["follow_up_records"] == []


def test_clue_order_detail_serializes_legacy_continue_following_history(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add(
        ClueFollowUpRecord(
            follow_up_record_id="legacy-continue-following",
            order_id="order-2",
            assignment_round_id="order-2-1",
            round_no=1,
            assigned_store_id="store-1",
            follow_result="continue_following",
            note="Legacy history value",
            created_at=_dt(1, 16),
        )
    )
    db_session.commit()
    _login(client)

    response = client.get("/api/v1/clues/orders/order-2")

    assert response.status_code == 200
    records = response.json()["data"]["follow_up_records"]
    assert records[0]["follow_result"] == "continue_following"


def test_admin_can_record_current_follow_up_and_detail_returns_history(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_clue_center(db_session)
    _promote_order_two_to_self_owned_round(db_session)
    _login(client)
    original_publication = publish_fixture(db_session, "clue-overview")
    overview_url = "/api/v1/clues/overview?assigned_store_id=store-1"
    original_overview = client.get(overview_url)
    assert original_overview.status_code == 200
    assert original_overview.json()["data"]["follow_rate"] == 0
    # Keep this real submission inside the fixture publication's observation
    # cutoff; the fixed 2026-10-19 builder cannot observe a later wall clock.
    monkeypatch.setattr(data_module, "generated_at", lambda: _dt(1, 16))

    response = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "unreachable",
            "note": "No answer after two calls.",
        },
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["order_id"] == "order-2"
    assert payload["assignment_round_id"] == "order-2-1"
    assert payload["round_no"] == 1
    assert payload["assigned_store_id"] == "store-1"
    assert payload["follow_result"] == "unreachable"
    assert payload["note"] == "No answer after two calls."
    assert payload["round_status"] == "active_followed"
    assert "round_expires_at" in payload
    assert payload["operator_username"] == "system-admin"
    assert "phone" not in payload
    assert "phone_plain" not in payload
    assert "telephone" not in payload

    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    assert order.follow_result == "unreachable"
    assert order.is_followed is True
    assert order.is_follow_success is True
    assert order.current_round_status == "active_followed"
    assert order.lead_status == "active"
    assert round_row.follow_result == "unreachable"
    assert round_row.is_followed is True
    assert round_row.is_follow_success is True
    assert round_row.round_status == "active_followed"
    assert round_row.followed_at is not None

    records = db_session.execute(
        text(
            """
            SELECT order_id, assignment_round_id, round_no, assigned_store_id,
                   follow_result, note, operator_username
            FROM clue_follow_up_records
            WHERE order_id = :order_id
            """
        ),
        {"order_id": "order-2"},
    ).mappings().all()
    assert [dict(row) for row in records] == [
        {
            "order_id": "order-2",
            "assignment_round_id": "order-2-1",
            "round_no": 1,
            "assigned_store_id": "store-1",
            "follow_result": "unreachable",
            "note": "No answer after two calls.",
            "operator_username": "system-admin",
        }
    ]

    detail = client.get("/api/v1/clues/orders/order-2")
    assert detail.status_code == 200
    detail_payload = detail.json()["data"]
    saved_round = next(row for row in detail_payload["rounds"] if row["assignment_round_id"] == payload["assignment_round_id"])
    assert payload["round_status"] == saved_round["round_status"]
    assert payload["round_expires_at"] == saved_round["expires_at"]
    assert detail_payload["follow_up_records"][0]["follow_result"] == "unreachable"
    assert detail_payload["follow_up_records"][0]["note"] == "No answer after two calls."
    serialized_detail = json.dumps(detail_payload, ensure_ascii=False)
    assert "phone_plain" not in serialized_detail
    assert "telephone" not in serialized_detail

    # The operation and detail are live; analysis changes only at background publish.
    frozen_overview = client.get(overview_url)
    assert frozen_overview.json()["data"] == original_overview.json()["data"]
    assert frozen_overview.json()["meta"]["publication"]["id"] == original_publication.id
    replacement = publish_fixture(db_session, "clue-overview")
    refreshed_overview = client.get(overview_url)
    assert refreshed_overview.json()["meta"]["publication"]["id"] == replacement.id
    assert replacement.id != original_publication.id
    assert refreshed_overview.json()["data"]["follow_rate"] == 0.5
    assert refreshed_overview.json()["data"]["follow_any_numerator"] == 1


def test_admin_can_delete_follow_up_record_and_summary_rolls_back(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _promote_order_two_to_self_owned_round(db_session)
    _login(client)
    created = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "unreachable",
            "note": "No answer after two calls.",
        },
    )
    assert created.status_code == 200
    record_id = created.json()["data"]["follow_up_record_id"]

    deleted = client.delete(f"/api/v1/clues/follow-up-records/{record_id}")

    assert deleted.status_code == 200
    payload = deleted.json()["data"]
    assert payload["follow_up_record_id"] == record_id
    assert payload["follow_result"] == "unreachable"
    stored_record = db_session.get(ClueFollowUpRecord, record_id)
    assert stored_record is not None
    assert stored_record.deleted_at is not None
    assert stored_record.deleted_by_username == "system-admin"
    db_session.expire_all()
    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    assert order.follow_result == "pending"
    assert order.is_followed is False
    assert order.is_follow_success is False
    assert order.current_round_status == "active_unfollowed"
    assert order.lead_status == "active"
    assert round_row.follow_result == "pending"
    assert round_row.is_followed is False
    assert round_row.is_follow_success is False
    assert round_row.round_status == "active_unfollowed"
    assert round_row.followed_at is None

    detail = client.get("/api/v1/clues/orders/order-2")
    assert detail.status_code == 200
    history = detail.json()["data"]["follow_up_records"]
    assert len(history) == 1
    assert history[0]["is_deleted"] is True
    assert history[0]["deleted_by_username"] == "system-admin"
    assert history[0]["deletion_reason"] == "reversed_by_admin"

    second_delete = client.delete(f"/api/v1/clues/follow-up-records/{record_id}")
    assert second_delete.status_code == 409


def test_store_cannot_delete_follow_up_record(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add_all(
        [
            User(
                user_id="user-store-1",
                username="store-current",
                external_account_id="store-current",
                display_name="Store Current",
                role="store",
                status="active",
                is_initialized=True,
                password_hash=hash_password_pbkdf2("secret-current"),
            ),
            UserStoreScope(user_id="user-store-1", store_id="store-1"),
            ClueFollowUpRecord(
                follow_up_record_id="record-store-delete-forbidden",
                order_id="order-2",
                assignment_round_id="order-2-1",
                round_no=1,
                assigned_store_id="store-1",
                follow_result="unreachable",
                note="Existing note",
                operator_user_id="admin",
                operator_username="system-admin",
                created_at=_dt(1, 14),
            ),
        ]
    )
    db_session.commit()
    _login_user(client, "store-current", "secret-current")

    response = client.delete(
        "/api/v1/clues/follow-up-records/record-store-delete-forbidden"
    )

    assert response.status_code == 403
    assert db_session.get(ClueFollowUpRecord, "record-store-delete-forbidden") is not None


def test_database_admin_can_write_and_soft_delete_follow_up(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _promote_order_two_to_self_owned_round(db_session)
    db_session.add_all(
        [
            User(
                user_id="ordinary-admin",
                username="ordinary-admin",
                external_account_id="ordinary-admin",
                display_name="Ordinary Admin",
                role="admin",
                store_scope_mode="all",
                status="active",
                is_initialized=True,
                password_hash=hash_password_pbkdf2("ordinary-admin-secret"),
            ),
            ClueFollowUpRecord(
                follow_up_record_id="ordinary-admin-record",
                order_id="order-2",
                assignment_round_id="order-2-1",
                round_no=1,
                assigned_store_id="store-1",
                follow_result="unreachable",
                created_at=_dt(1, 14),
            ),
        ]
    )
    db_session.commit()
    _login_user(client, "ordinary-admin", "ordinary-admin-secret")

    follow_up = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={"assignment_round_id": "order-2-1", "follow_result": "appointment"},
    )
    deleted = client.delete("/api/v1/clues/follow-up-records/ordinary-admin-record")

    assert follow_up.status_code == 200
    assert deleted.status_code == 200
    assert db_session.get(ClueFollowUpRecord, "ordinary-admin-record").deleted_at is not None


def test_lost_follow_up_moves_order_to_pending_reassign_and_blocks_phone_reveal(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _promote_order_two_to_self_owned_round(db_session)
    _login(client)

    response = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "lost",
            "note": "Customer declined.",
        },
    )

    assert response.status_code == 200
    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    assert order.follow_result == "lost"
    assert order.is_followed is True
    assert order.is_follow_success is False
    assert order.current_round_status == "closed_reassigned"
    assert order.lead_status == "pending_reassign"
    assert order.reassign_reason == "follow_lost"
    assert round_row.round_status == "closed_reassigned"
    assert round_row.reassign_reason == "follow_lost"

    phone = client.get("/api/v1/clues/orders/order-2/phone")
    assert phone.status_code == 404


def test_legacy_round_rejects_follow_up_without_mutating_state(
    db_session: Session,
) -> None:
    _seed_clue_center(db_session)
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert round_row is not None
    round_row.execution_mode = "legacy"
    db_session.commit()
    store = data_module.DashboardDataStore(db_session)

    result_status, record = store.save_clue_follow_up(
        "order-2",
        {
                "assignment_round_id": "order-2-1",
                "follow_result": "appointment",
            "note": "stale follow-up",
        },
        {"role": "admin", "username": "system-admin", "user_id": "admin", "is_highest_admin": True},
    )

    assert result_status == "conflict"
    assert record is None
    assert db_session.execute(
        text(
            """
            SELECT COUNT(*) FROM clue_follow_up_records
            WHERE order_id = :order_id
            """
        ),
        {"order_id": "order-2"},
    ).scalar_one() == 0
    db_session.expire_all()
    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    assert order.lead_status == "active"
    assert order.current_round_status == "active_unfollowed"
    assert order.follow_result == "pending"
    assert round_row.round_status == "active_unfollowed"
    assert round_row.follow_result == "pending"


def test_legacy_round_cannot_reveal_phone(client: TestClient, db_session: Session) -> None:
    _seed_clue_center(db_session)
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert round_row is not None
    round_row.execution_mode = "legacy"
    db_session.commit()
    _login(client)

    response = client.get("/api/v1/clues/orders/order-2/phone")

    assert response.status_code == 404


def test_store_can_record_current_scoped_follow_up(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _promote_order_two_to_self_owned_round(db_session)
    db_session.add_all(
        [
            User(
                user_id="user-store-1",
                username="store-current",
                external_account_id="store-current",
                display_name="Store Current",
                role="store",
                status="active",
                is_initialized=True,
                password_hash=hash_password_pbkdf2("secret-current"),
            ),
            UserStoreScope(user_id="user-store-1", store_id="store-1"),
        ]
    )
    db_session.commit()
    _login_user(client, "store-current", "secret-current")

    response = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "appointment",
            "note": "Reached customer.",
        },
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["operator_user_id"] == "user-store-1"
    assert payload["operator_username"] == "store-current"
    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    assert order.follow_result == "appointment"
    assert order.is_follow_success is True
    assert order.lead_status == "active"
    assert round_row.round_status == "active_followed"


def test_further_follow_up_is_counted_as_successful_follow_up(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _promote_order_two_to_self_owned_round(db_session)
    _login(client)

    response = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "further_follow_up",
            "note": "Customer asked for a later call.",
        },
    )

    assert response.status_code == 200
    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    assert order.is_followed is True
    assert order.is_follow_success is True
    assert round_row.is_followed is True
    assert round_row.is_follow_success is True


def test_store_change_request_closes_self_owned_round_for_reassignment(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _promote_order_two_to_self_owned_round(db_session)
    _login(client)

    response = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "request_store_change",
            "note": "Customer requested another store.",
        },
    )

    assert response.status_code == 200
    order = db_session.get(ClueCenterOrder, "order-2")
    round_row = db_session.get(ClueAssignmentRound, "order-2-1")
    assert order is not None
    assert round_row is not None
    assert order.is_follow_success is False
    assert order.lead_status == "pending_reassign"
    assert order.reassign_reason == "request_store_change"
    assert round_row.round_status == "closed_reassigned"
    assert round_row.reassign_reason == "request_store_change"


@pytest.mark.parametrize("store_ids,expected_status", [([], 403), (["store-2"], 403), (["store-1"], 200)])
def test_legacy_viewer_is_mapped_to_admin_without_expanding_follow_up_store_scope(
    client: TestClient, db_session: Session, store_ids: list[str], expected_status: int
) -> None:
    _seed_clue_center(db_session)
    db_session.add(
        User(
            user_id="viewer-1",
            username="viewer",
            external_account_id="viewer",
            display_name="Viewer",
            role="viewer",
            store_scope_mode="specified",
            status="active",
            is_initialized=True,
            password_hash=hash_password_pbkdf2("viewer-secret"),
        )
    )
    db_session.flush()
    db_session.add_all([UserStoreScope(user_id="viewer-1", store_id=store_id) for store_id in store_ids])
    db_session.commit()
    _login_user(client, "viewer", "viewer-secret")
    identity = client.get("/api/v1/auth/me").json()["data"]
    assert identity["role"] == "admin"
    assert identity["store_scope_mode"] == "specified"
    assert identity["store_ids"] == store_ids

    response = client.post(
        "/api/v1/clues/orders/order-2/follow-up",
        json={
            "assignment_round_id": "order-2-1",
            "follow_result": "appointment",
            "note": "Legacy viewer follows the current admin policy.",
        },
    )

    assert response.status_code == expected_status, response.text
    records = list(db_session.scalars(select(ClueFollowUpRecord).where(ClueFollowUpRecord.order_id == "order-2")))
    assert len(records) == (1 if expected_status == 200 else 0)


def test_clue_assignment_rounds_fall_back_to_raw_masked_phone(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    order = db_session.get(ClueCenterOrder, "order-1")
    assert order is not None
    order.phone_masked = None
    order.phone_source = None
    db_session.add(
        RawDouyinClue(
            clue_row_key="raw-phone-fallback-1",
            clue_id="clue-1",
            create_time_detail=_dt(1),
            telephone="13812345678",
            product_id="sku-1",
            product_name="Service Product",
            order_id="order-1",
            order_status="履约中",
            follow_life_account_id="store-1",
            follow_life_account_name="Store One",
            raw_payload={"clue_id": "clue-1"},
            imported_at=_dt(1),
            updated_at=_dt(1),
        )
    )
    db_session.commit()
    _login(client)

    response = client.get("/api/v1/clues/assignment-rounds?assigned_store_id=store-1")

    assert response.status_code == 200
    rows = response.json()["data"]["rows"]
    target = next(row for row in rows if row["order_id"] == "order-1")
    assert target["phone_masked"] == "138****5678"
    assert "telephone" not in target


def test_clue_order_detail_falls_back_to_raw_masked_phone(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    order = db_session.get(ClueCenterOrder, "order-1")
    assert order is not None
    order.phone_masked = None
    order.phone_source = None
    db_session.add(
        RawDouyinClue(
            clue_row_key="raw-phone-fallback-detail-1",
            clue_id="clue-1",
            create_time_detail=_dt(1),
            raw_payload={"telephone": "13812345678"},
            product_id="sku-1",
            product_name="Service Product",
            order_id="order-1",
            order_status="履约中",
            follow_life_account_id="store-1",
            follow_life_account_name="Store One",
            imported_at=_dt(1),
            updated_at=_dt(1),
        )
    )
    db_session.commit()
    _login(client)

    response = client.get("/api/v1/clues/orders/order-1")

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["phone_masked"] == "138****5678"
    assert payload["rounds"][0]["phone_masked"] == "138****5678"
    assert "telephone" not in payload


def test_clue_order_detail_falls_back_to_encrypted_masked_phone(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_clue_center(db_session)
    order = db_session.get(ClueCenterOrder, "order-1")
    assert order is not None
    order.phone_masked = None
    order.phone_source = None
    db_session.add(
        RawDouyinClue(
            clue_row_key="raw-enc-phone-mask-detail-1",
            clue_id="clue-1",
            create_time_detail=_dt(1),
            telephone="",
            enc_telephone="Enc.phone-1",
            raw_payload={"clue_id": "clue-1"},
            product_id="sku-1",
            product_name="Service Product",
            order_id="order-1",
            order_status="履约中",
            follow_life_account_id="store-1",
            follow_life_account_name="Store One",
            imported_at=_dt(1),
            updated_at=_dt(1),
        )
    )
    db_session.commit()

    class FakeDouyinClient:
        def decrypt_cipher_texts(self, cipher_texts: list[str]) -> dict[str, str]:
            assert cipher_texts == ["Enc.phone-1"]
            return {"Enc.phone-1": "13812345678"}

    monkeypatch.setattr(
        data_module,
        "build_douyin_client_from_env",
        lambda: FakeDouyinClient(),
        raising=False,
    )
    _login(client)

    response = client.get("/api/v1/clues/orders/order-1")

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["phone_masked"] == "138****5678"
    assert payload["rounds"][0]["phone_masked"] == "138****5678"
    assert "telephone" not in payload


def test_clue_phone_reveal_returns_full_phone_on_demand(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _activate_order_one(db_session)
    db_session.add(
        RawDouyinClue(
            clue_row_key="raw-phone-1",
            clue_id="clue-1",
            create_time_detail=_dt(1),
            telephone="13812345678",
            product_id="sku-1",
            product_name="Service Product",
            order_id="order-1",
            order_status="履约中",
            follow_life_account_id="store-1",
            follow_life_account_name="Store One",
            raw_payload={"clue_id": "clue-1"},
            imported_at=_dt(1),
            updated_at=_dt(1),
        )
    )
    db_session.commit()
    _login(client)

    detail = client.get("/api/v1/clues/orders/order-1")
    assert detail.status_code == 200
    assert "telephone" not in detail.json()["data"]

    response = client.get("/api/v1/clues/orders/order-1/phone")

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload == {
        "order_id": "order-1",
        "phone": "13812345678",
        "phone_masked": "138****5678",
    }


def test_clue_phone_reveal_uses_cached_plain_phone_without_decrypting(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_clue_center(db_session)
    db_session.add(RawDouyinClue(clue_row_key="verified-source-order-1", order_id="order-1", order_status="201", enc_telephone="Enc.verified-source", raw_payload={}))
    db_session.flush()
    order = db_session.get(ClueCenterOrder, "order-1")
    assert order is not None
    _activate_order_one(db_session)
    from src.dy_data.phones import phone_source_fingerprint
    order.phone_source_fingerprint = phone_source_fingerprint(cipher_text="Enc.verified-source")
    order.phone_plain = "13812345678"
    order.phone_masked = "138****5678"
    db_session.commit()

    class FakeDouyinClient:
        def decrypt_cipher_texts(self, cipher_texts: list[str]) -> dict[str, str]:
            raise AssertionError(f"should not decrypt when cached phone exists: {cipher_texts!r}")

    monkeypatch.setattr(
        data_module,
        "build_douyin_client_from_env",
        lambda: FakeDouyinClient(),
        raising=False,
    )
    _login(client)

    response = client.get("/api/v1/clues/orders/order-1/phone")

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload == {
        "order_id": "order-1",
        "phone": "13812345678",
        "phone_masked": "138****5678",
    }


def test_clue_phone_reveal_returns_404_for_converted_order(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    _login(client)

    response = client.get("/api/v1/clues/orders/order-1/phone")

    assert response.status_code == 404


def test_clue_phone_reveal_returns_404_when_no_phone(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    order = db_session.get(ClueCenterOrder, "order-1")
    assert order is not None
    order.phone_plain = None
    order.phone_masked = None
    db_session.commit()
    _login(client)

    response = client.get("/api/v1/clues/orders/order-1/phone")

    assert response.status_code == 404


def test_unknown_clue_order_detail_returns_404(client: TestClient) -> None:
    _login(client)
    response = client.get("/api/v1/clues/orders/missing-order")

    assert response.status_code == 404


def test_store_account_sees_only_own_round_but_can_open_full_order_detail(
    client: TestClient, db_session: Session
) -> None:
    _seed_clue_center(db_session)
    db_session.add(RawDouyinClue(clue_row_key="verified-source-order-1", order_id="order-1", order_status="201", telephone="13812345678", raw_payload={}))
    db_session.flush()
    order = db_session.get(ClueCenterOrder, "order-1")
    assert order is not None
    order.lead_status = "active"
    order.current_assignment_round_id = "order-1-2"
    order.current_round_no = 2
    order.current_round_status = "active_unfollowed"
    order.assigned_store_id = "store-2"
    order.assigned_store_name = "Store Two"
    db_session.add(
        ClueAssignmentRound(
            assignment_round_id="order-1-2",
            order_id="order-1",
            round_no=2,
            assigned_at=_dt(2, 9),
            assigned_at_source="manual_reassign",
            assigned_store_id="store-2",
            assigned_store_name="Store Two",
            follow_result="pending",
            is_followed=False,
            is_follow_success=False,
            round_status="active_unfollowed",
            reassign_reason="timeout",
            is_self_store_verified=False,
            created_at=_dt(2, 9),
            updated_at=_dt(2, 9),
        )
    )
    db_session.add_all(
        [
            User(
                user_id="user-a",
                username="store-a",
                external_account_id="store-1",
                display_name="Store A",
                role="store",
                status="active",
                is_initialized=True,
                password_hash=hash_password_pbkdf2("secret-a"),
            ),
            UserStoreScope(user_id="user-a", store_id="store-1"),
        ]
    )
    db_session.commit()

    login = client.post(
        "/api/v1/auth/login",
        json={"username": "store-a", "password": "secret-a"},
    )
    assert login.status_code == 200

    rounds = client.get("/api/v1/clues/assignment-rounds")
    assert rounds.status_code == 200
    payload = rounds.json()["data"]
    assert {row["assignment_round_id"] for row in payload["rows"]} == {
        "order-1-1",
        "order-2-1",
    }
    order_one = next(row for row in payload["rows"] if row["order_id"] == "order-1")
    assert order_one["is_current_round"] is False
    assert order_one["round_effective_status"] == "inactive"
    assert order_one["current_assigned_store_id"] == "store-2"

    detail = client.get("/api/v1/clues/orders/order-1")
    assert detail.status_code == 200
    assert [row["assignment_round_id"] for row in detail.json()["data"]["rounds"]] == [
        "order-1-1",
        "order-1-2",
    ]
    assert detail.json()["data"]["phone_masked"] == "138****5678"

    phone = client.get("/api/v1/clues/orders/order-1/phone")
    assert phone.status_code == 404

    follow_up = client.post(
        "/api/v1/clues/orders/order-1/follow-up",
        json={
            "assignment_round_id": "order-1-2",
            "follow_result": "appointment",
            "note": "Historical store should not save current round.",
        },
    )
    assert follow_up.status_code == 409

    forbidden = client.get("/api/v1/clues/assignment-rounds?assigned_store_id=store-2")
    assert forbidden.status_code == 200
    assert forbidden.json()["data"]["rows"] == []


def test_legacy_clue_rule_and_rebuild_routes_are_absent(client: TestClient) -> None:
    assert client.get("/api/v1/admin/clue-reassign-rule").status_code == 404
    assert client.put("/api/v1/admin/clue-reassign-rule", json={"reassign_sla_hours": None}).status_code == 404
    assert client.post("/api/v1/admin/clues/rebuild").status_code == 404
    _login(client)
    assert client.post("/api/v1/admin/sync/clue-center/rebuild").status_code in {404, 405}


def test_worker_phone_recovery_is_visible_without_api_douyin_credentials(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.orm import sessionmaker
    from apps.worker.clue_phone_recovery import run_clue_phone_recovery_batch

    _seed_clue_center(db_session)
    _activate_order_one(db_session)
    source = RawDouyinClue(
        clue_row_key="phone-recovery-source", order_id="order-1",
        order_status="201", enc_telephone="Enc.phone-recovery-source",
        create_time_detail=_dt(1), raw_payload={},
    )
    db_session.add(source)
    order = db_session.get(ClueCenterOrder, "order-1")
    assert order is not None
    order.phone_plain = None
    order.phone_masked = None
    order.phone_source_fingerprint = None
    db_session.commit()
    before_round = order.current_assignment_round_id

    api_client_attempts = []
    def unavailable_api_client():
        api_client_attempts.append(True)
        raise RuntimeError("API deliberately has no collection credentials")
    monkeypatch.setattr(data_module, "build_douyin_client_from_env", unavailable_api_client)
    _login(client)
    assert client.get("/api/v1/clues/orders/order-1/phone").status_code == 404
    attempts_before = len(api_client_attempts)
    # Close the API reader before the independent worker transaction.
    db_session.rollback()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    requested = []
    def resolver(cipher_texts):
        requested.extend(cipher_texts)
        return {"Enc.phone-recovery-source": "13812345678"}
    run_clue_phone_recovery_batch(factory, phone_plain_resolver=resolver, max_items=100, now=_dt(10))
    db_session.expire_all()
    assert requested == ["Enc.phone-recovery-source"]
    assert db_session.get(ClueCenterOrder, "order-1").current_assignment_round_id == before_round
    phone = client.get("/api/v1/clues/orders/order-1/phone")
    assert phone.status_code == 200
    assert phone.json()["data"]["phone"] == "13812345678"
    assert phone.json()["data"]["phone_masked"] == "138****5678"
    listing = client.get("/api/v1/clues/assignment-rounds")
    assert listing.status_code == 200
    assert "138****5678" in listing.text
    assert len(api_client_attempts) == attempts_before


def test_live_clue_catalog_type_is_shared_by_filters_rows_details_totals_and_export(client, db_session):
    from apps.api.dy_api.models import DimSkuProductRule
    from sqlalchemy import event

    _seed_clue_center(db_session)
    for number, product in ((1, "精诚养车"), (2, "比亚迪本品")):
        db_session.get(ClueCenterOrder, f"order-{number}").product_id = f"catalog-sku-{number}"
        db_session.add(DimSkuProductRule(sku_id=f"catalog-sku-{number}", product_scope=f"scope-{number}", product_type=product))
    db_session.commit()
    _login(client)
    statements = []
    def capture(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(db_session.get_bind(), "before_cursor_execute", capture)
    try:
        for number, product in ((1, "精诚养车"), (2, "比亚迪本品")):
            params = {"product_type": product, "page_size": 1}
            listed = client.get("/api/v1/clues/assignment-rounds", params=params)
            assert listed.status_code == 200, listed.text
            data = listed.json()["data"]
            assert data["pagination"]["total"] == 1
            assert [(row["order_id"], row["product_type"]) for row in data["rows"]] == [(f"order-{number}", product)]
            exported = client.get("/api/v1/clues/assignment-rounds/export", params=params)
            assert exported.status_code == 200, exported.text
            rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
            assert [(row["order_id"], row["product_type"]) for row in rows] == [(f"order-{number}", product)]
            detail = client.get(f"/api/v1/clues/orders/order-{number}")
            assert detail.status_code == 200, detail.text
            assert detail.json()["data"]["product_type"] == product
        filters = client.get("/api/v1/clues/filters")
        assert filters.status_code == 200, filters.text
        assert set(filters.json()["data"]["product_types"]) == {"精诚养车", "比亚迪本品"}
    finally:
        event.remove(db_session.get_bind(), "before_cursor_execute", capture)
    # Catalog resolution is embedded in the existing batch queries; no row-by-row
    # catalog fetches or writes are introduced by ordinary GETs.
    catalog_queries = [sql for sql in statements if "dim_sku_product_rules" in sql]
    assert catalog_queries
    assert all("clue_center_orders" in sql for sql in catalog_queries)
    assert all(sql.lstrip().upper().startswith(("SELECT", "WITH")) for sql in catalog_queries)
    assert db_session.get(ClueCenterOrder, "order-1").product_type == "Car Service"

    rule = db_session.scalar(select(DimSkuProductRule).where(DimSkuProductRule.sku_id == "catalog-sku-1"))
    rule.product_type = "Reclassified"
    db_session.commit()
    listed = client.get("/api/v1/clues/assignment-rounds", params={"product_type": "Reclassified"})
    assert listed.json()["data"]["pagination"]["total"] == 1
    assert listed.json()["data"]["rows"][0]["product_type"] == "Reclassified"
    assert client.get("/api/v1/clues/assignment-rounds", params={"product_type": "精诚养车"}).json()["data"]["pagination"]["total"] == 0
    assert set(client.get("/api/v1/clues/filters").json()["data"]["product_types"]) == {"Reclassified", "比亚迪本品"}
    exported = client.get("/api/v1/clues/assignment-rounds/export", params={"product_type": "Reclassified"})
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert [(row["order_id"], row["product_type"]) for row in rows] == [("order-1", "Reclassified")]
