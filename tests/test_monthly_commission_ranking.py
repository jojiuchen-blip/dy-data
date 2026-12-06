"""Monthly commission ranking from the ordinary close and publication entry points."""
from datetime import UTC, datetime, timedelta
from dataclasses import replace
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from sqlalchemy import insert, select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from apps.api.dy_api.dashboard_publications import commission_monthly, finance
from apps.api.dy_api.dashboard_publications.lifecycle import publish_module
from apps.api.dy_api.dashboard_publications.schema import metadata, runs
from apps.api.dy_api.dashboard_publications.sources import MODULE_CONTRACT_VERSIONS
from apps.api.dy_api.models import RawDouyinOrder, SettlementFeeAdjustment, SettlementFeeResult, SettlementStatement
from dy_api.auth import AuthContext, get_current_user
from dy_api.main import create_app
from dy_api.routes._data import get_session_dependency
from test_certified_month_close import _close
from test_monthly_fee_trial import trial_client  # noqa: F401
from test_month_close_auto_bootstrap import MONTH, NOW, _quiet_sqlite_progress, _seed
from test_month_close_auto_bootstrap import bootstrap_session  # noqa: F401


ENDPOINT = "/api/v1/dashboard/store-ranking/commission"


def test_monthly_commission_ranking_separates_paid_month_and_redemption_month(bootstrap_session, monkeypatch):
    monkeypatch.setenv("DY_API_TEST_MODE", "true")
    monkeypatch.setenv("SETTLEMENT_MONTHLY_MODE", "true")
    factory = _seed(bootstrap_session)
    _quiet_sqlite_progress(monkeypatch, bootstrap_session)
    with factory.begin() as writer:
        paid = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-coupon-dual"))
        paid.pay_time = paid.sale_time = datetime(2026, 9, 30, 15, 59, tzinfo=UTC)
        paid.raw_payload = {**paid.raw_payload, "sale_info": {"channel": "short_video"}}
        paid.sale_channel_normalized = "other"
        excluded = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-middle"))
        excluded.raw_payload = {**excluded.raw_payload, "sale_channel": "search"}
    _close(factory)
    with factory() as reader:
        assert {row.coupon_id for row in reader.scalars(select(SettlementFeeResult))} == {"coupon-dual"}
    metadata.create_all(bootstrap_session.bind)
    publication = publish_module(factory, "settlement", finance.build_settlement, now=NOW + timedelta(days=1))
    session = factory()
    try:
        account = AuthContext(user_id="reader", username="reader", display_name="Reader",
            role="highest_admin", store_ids=(), auth_type="test", page_keys=("B01", "FIN01"))
        users = [account]
        app = create_app()
        app.dependency_overrides[get_current_user] = lambda: users[0]
        app.dependency_overrides[get_session_dependency] = lambda: session
        with TestClient(app) as client:
            params = {"publication_id": publication.id, "periodKey": MONTH}
            response = client.get(ENDPOINT, params=params | {"rankingBasis": "VERIFIED_BASE_MONTH", "pageSize": 1})
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["meta"]["publication"]["id"] == publication.id
            first = payload["data"]
            assert first["list"][0]["storeId"] == "store-verify"
            assert first["total"] == 2
            assert first["totals"] == {"salesCommissionBaseCent": 0, "verifiedCommissionBaseCent": 10001,
                                      "promotionMonthFeeCent": 3000}
            second = client.get(ENDPOINT, params=params | {"rankingBasis": "VERIFIED_BASE_MONTH", "pageSize": 1, "page": 2})
            assert second.json()["data"]["list"][0]["storeId"] == "store-sale"
            assert second.json()["data"]["totals"] == first["totals"]

            paid_month = client.get(ENDPOINT, params=params | {"periodKey": "2026-09"}).json()["data"]
            assert paid_month["totals"] == {"salesCommissionBaseCent": 10001, "verifiedCommissionBaseCent": 0,
                                           "promotionMonthFeeCent": 0}
            assert paid_month["list"][0]["storeId"] == "store-sale"
            missing = client.get(ENDPOINT, params=params | {"periodKey": "2026-12"})
            assert missing.status_code == 503

            users[0] = replace(account, role="store", store_scope_mode="selected", store_ids=("store-verify",),
                               page_keys=("B01",))
            scoped = client.get(ENDPOINT, params=params).json()["data"]
            assert scoped["totals"] == {"salesCommissionBaseCent": 0, "verifiedCommissionBaseCent": 10001,
                                        "promotionMonthFeeCent": 0}
            assert {row["storeId"] for row in scoped["list"]} == {"store-verify"}
            users[0] = account

            with factory.begin() as writer:
                for statement in writer.scalars(select(SettlementStatement)):
                    statement.statement_status = 4
                    statement.locked_at = NOW
                paid = writer.scalar(select(RawDouyinOrder).where(RawDouyinOrder.order_id == "order-coupon-dual"))
                paid.pay_time = paid.sale_time = datetime(2026, 10, 1, 1, tzinfo=UTC)
                paid.raw_payload = {**paid.raw_payload, "sale_channel": "search"}
                for result in writer.scalars(select(SettlementFeeResult)):
                    writer.add(SettlementFeeAdjustment(
                        adjustment_id=f"rank-refund-{result.fee_direction}", original_fee_result_id=result.fee_result_id,
                        coupon_id=result.coupon_id, order_id=result.order_id, fee_direction=result.fee_direction,
                        original_business_month=MONTH, adjustment_posting_month="2026-11",
                        adjustment_type=1, adjustment_base_cent=-1000,
                        adjustment_fee_cent=-300 if result.fee_direction == 1 else -200,
                        rule_version=result.rule_version, adjustment_reason="synthetic refund",
                        occurred_at=NOW + timedelta(days=2), created_by="test",
                    ))
            refreshed = publish_module(factory, "settlement", finance.build_settlement,
                                       now=NOW + timedelta(days=3), force=True)
            updated = {"publication_id": refreshed.id}
            september = client.get(ENDPOINT, params=updated | {"periodKey": "2026-09"}).json()["data"]
            october = client.get(ENDPOINT, params=updated | {"periodKey": "2026-10"}).json()["data"]
            november = client.get(ENDPOINT, params=updated | {"periodKey": "2026-11"}).json()["data"]
            assert september["totals"]["salesCommissionBaseCent"] == 9001
            assert october["totals"]["verifiedCommissionBaseCent"] == 9001
            assert october["totals"]["promotionMonthFeeCent"] == 3000
            assert november["totals"] == {"salesCommissionBaseCent": 0, "verifiedCommissionBaseCent": 0,
                                         "promotionMonthFeeCent": -300}
            assert client.get(ENDPOINT, params=params).json()["data"]["totals"] == first["totals"]
    finally:
        session.close()


def test_legacy_pin_and_withheld_amounts_cannot_show_a_complete_zero(trial_client, db_session):
    client, users = trial_client
    original = users[0]
    params = {"publication_id": "trial-a", "periodKey": "2026-09"}
    db_session.execute(insert(finance.dimensions).values(
        publication_id="trial-a", kind="period_readiness", key="v1",
        value={"schema_version": 1, "months": {"2026-09": {"ready": True}}},
    ))
    db_session.commit()
    expired = client.get(ENDPOINT, params=params | {"productType": "service"})
    assert expired.status_code == 410
    assert expired.json()["detail"]["code"] == "PUBLICATION_EXPIRED"

    db_session.execute(update(runs).where(runs.c.id == "trial-a").values(
        stats_json={"contract_version": MODULE_CONTRACT_VERSIONS["settlement"], "monthly_commission_rows": 1},
    ))
    db_session.execute(insert(commission_monthly.rows).values(
        publication_id="trial-a", month="2026-09", store_id="A", product_type="service", is_formal=False,
        store_name="Test Store", sales_commission_base_cent=1000, verified_commission_base_cent=0,
        promotion_month_fee_cent=0,
    ))
    db_session.commit()
    users[0] = replace(original, role="store", store_scope_mode="selected", store_ids=("A",), page_keys=("B01",))
    assert client.get(ENDPOINT, params=params).status_code == 503
    users[0] = replace(original, role="store", store_scope_mode="selected", store_ids=("B",), page_keys=("B01",))
    other = client.get(ENDPOINT, params=params).json()["data"]
    assert other["dataStatus"] == "READY" and other["totals"]["salesCommissionBaseCent"] == 0
    users[0] = replace(original, page_keys=("B01", "FIN01"))
    available = client.get(ENDPOINT, params=params).json()["data"]
    assert available["dataStatus"] == "PARTIAL" and available["totals"]["salesCommissionBaseCent"] == 1000
