"""Actual HTTP contracts for immutable analytical reads and live authorization."""
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
import sys
import re

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from dy_api.auth import AuthContext, get_current_user
from dy_api.main import create_app
from dy_api.routes._data import get_session_dependency
from apps.api.dy_api.dashboard_publications import clues, finance, ranking, sales
from apps.api.dy_api.dashboard_publications.lifecycle import publish_module
from apps.api.dy_api.dashboard_publications.schema import metadata, runs
from apps.api.dy_api.models import ClueCenterOrder, ClueMasterLead, SettlementOrderDetail, SettlementStatement
from apps.api.dy_api.ranking_schema_v1 import metadata as ranking_metadata
from apps.worker.ranking_preview_fixture import AT, CUTOFF, seed_preview


BUILDERS = {"sales": sales.build, "clue-overview": clues.build,
    "douyin-ranking": ranking.build, "settlement": finance.build_settlement,
    "finance": finance.build_finance}
RANK_PARAMS = {"periodStart": "2026-09-01", "periodEnd": "2026-09-30", "level": "store"}
FINANCE_PARAMS = {"month": "2026-09", "feeDirection": "PROMOTION", "metricScope": "MONTH"}
READS = [
    ("sales", "/dashboard/sales", {"year": 2026}),
    ("clue-overview", "/clues/overview", {}),
    ("douyin-ranking", "/dashboard/douyin-ranking", RANK_PARAMS),
    ("settlement", "/dashboard/store-ranking", {"periodType": "MONTHLY", "periodKey": "2026-09"}),
    ("settlement", "/stores/A/monthly-settlement", {"month": "2026-09"}),
    ("finance", "/admin/finance/summary", FINANCE_PARAMS),
    ("finance", "/admin/finance/invoices", FINANCE_PARAMS),
]


@pytest.fixture
def analytical_client(db_session, monkeypatch):
    from publication_fixture_helpers import ready_periods_fixture
    monkeypatch.setattr(finance.period_readiness, "capture", ready_periods_fixture)
    monkeypatch.setenv("DY_API_TEST_MODE", "true")
    ranking_metadata.create_all(db_session.bind)
    metadata.create_all(db_session.bind)
    seed_preview(db_session)
    for index, store_id in enumerate(("A", "B"), 1):
        db_session.add(SettlementOrderDetail(coupon_id=f"sale-{store_id}", order_id=f"sale-{store_id}",
            product_type="P", sale_store_id=store_id, sale_time=AT, verify_store_id=store_id,
            verify_time=AT + timedelta(days=1), is_verified=True, is_refund_excluded=False,
            paid_amount_cent=index * 100))
    for order_id, round_id in (("O1", "RA1"), ("O2", "RB1"), ("O3", "RB8")):
        db_session.add(ClueCenterOrder(order_id=order_id, lead_status="active",
            current_assignment_round_id=round_id, current_round_status="active_unfollowed",
            product_type="P", product_id="TEST-JC"))
    db_session.add(SettlementStatement(statement_id="statement-A", store_id="A",
        statement_month="2026-09", version_no=1, is_current=True, statement_status=2,
        promotion_original_fee_cent=200, promotion_net_fee_cent=200, store_name_snapshot="Frozen store A"))
    db_session.commit()
    identity = [AuthContext(user_id="reader", username="reader", display_name="Reader",
        role="highest_admin", store_ids=(), auth_type="test", page_keys=("FIN01", "FIN02"))]
    app = create_app()
    app.dependency_overrides[get_session_dependency] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: identity[0]
    factory = sessionmaker(db_session.get_bind(), expire_on_commit=False)
    with TestClient(app) as client:
        yield client, identity, factory


def freeze(factory, module):
    return publish_module(factory, module, BUILDERS[module], now=CUTOFF)


@pytest.mark.parametrize("module,path,params", READS)
def test_missing_and_expired_versions_never_build(analytical_client, db_session, module, path, params):
    client, _, _ = analytical_client
    before = db_session.scalar(select(func.count()).select_from(runs))
    missing = client.get("/api/v1" + path, params=params)
    assert missing.status_code == 503, missing.text
    assert missing.json()["detail"]["code"] == "PUBLICATION_NOT_READY"
    expired = client.get("/api/v1" + path, params={**params, "publication_id": "expired"})
    assert expired.status_code == 410, expired.text
    assert expired.json()["detail"]["code"] == "PUBLICATION_EXPIRED"
    assert db_session.scalar(select(func.count()).select_from(runs)) == before


def test_reads_filters_and_exports_pin_one_version_without_source_calculation(analytical_client, db_session, monkeypatch):
    client, _, factory = analytical_client
    publications = {module: freeze(factory, module) for module in BUILDERS}
    for implementation in (sales, clues, ranking):
        monkeypatch.setattr(implementation, "build", lambda *a, **kw: pytest.fail("GET invoked a builder"))
    for name in ("build_settlement", "build_finance"):
        monkeypatch.setattr(finance, name, lambda *a, **kw: pytest.fail("GET invoked a builder"))
    statements = []
    def observe(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(db_session.bind, "before_cursor_execute", observe)
    try:
        for module, path, params in READS:
            response = client.get("/api/v1" + path,
                params={**params, "publication_id": publications[module].id})
            assert response.status_code == 200, (path, response.text)
            meta = response.json()["meta"]["publication"]
            assert meta["id"] == publications[module].id
            assert meta["module"] == module
            assert meta["dataAsOf"] is None
            assert meta["publishedAt"] == publications[module].published_at.isoformat()
        for module, publication in publications.items():
            response = client.get(f"/api/v1/dashboard/publications/{module}/filters",
                params={"publication_id": publication.id})
            assert response.status_code == 200, (module, response.text)
            assert response.json()["meta"]["publication"]["id"] == publication.id
        exported = client.get("/api/v1/dashboard/douyin-ranking/export",
            params={**RANK_PARAMS, "publication_id": publications["douyin-ranking"].id})
        assert exported.status_code == 200, exported.text[:200]
        assert exported.headers["X-Publication-ID"] == publications["douyin-ranking"].id
        book = load_workbook(BytesIO(exported.content))
        assert len(book.worksheets) == 5
        assert {"线索自店核销率排行（考核）", "线索核销率排行（参考）", "订单核销率排行（非考核）"} <= set(book.sheetnames)
        assert all(publications["douyin-ranking"].id in str(sheet["A3"].value) for sheet in book)
        assert all("版本发布时间" in sheet["A3"].value and "上游尚未提供完整截止时间" in sheet["A3"].value for sheet in book)
        exported = client.get("/api/v1/admin/finance/invoices/export",
            params={**FINANCE_PARAMS, "publication_id": publications["finance"].id})
        assert exported.status_code == 200, exported.text[:200]
        assert exported.headers["X-Publication-ID"] == publications["finance"].id
    finally:
        event.remove(db_session.bind, "before_cursor_execute", observe)
    assert statements
    assert all(sql.lstrip().upper().startswith(("SELECT", "WITH", "PRAGMA")) for sql in statements)
    assert not any(re.search(r"\b(INSERT INTO|UPDATE |DELETE FROM|CREATE TABLE|ALTER TABLE)\b", sql.upper()) for sql in statements)
    for table in ("raw_douyin_orders", "raw_douyin_verify_records", "settlement_order_details", "clue_assignment_rounds"):
        assert all(table not in sql for sql in statements), table


def test_sales_pin_survives_new_publication_and_access_changes(analytical_client, db_session):
    client, identity, factory = analytical_client
    first = freeze(factory, "sales")
    url = "/api/v1/dashboard/sales"
    params = {"year": 2026, "publication_id": first.id}
    original = client.get(url, params=params).json()["data"]
    db_session.execute(update(SettlementOrderDetail).values(paid_amount_cent=9999))
    db_session.commit()
    second = freeze(factory, "sales")
    assert second.id != first.id
    assert client.get(url, params=params).json()["data"] == original
    latest = client.get(url, params={"year": 2026}).json()
    assert latest["meta"]["publication"]["id"] == second.id
    assert latest["data"] != original
    identity[0] = replace(identity[0], role="store", store_scope_mode="specified", store_ids=("A",), page_keys=("C01",))
    scoped = client.get(url, params={**params, "store_id": "A"})
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["data"]["metrics"]["total_sales_order_count"] == 1
    assert client.get(url, params={**params, "store_id": "B"}).status_code == 403
    choices = client.get("/api/v1/dashboard/publications/sales/filters",
        params={"publication_id": first.id}).json()["data"]["stores"]
    assert [item["storeId"] for item in choices] == ["A"]


def test_clue_access_revoked_immediately_inside_existing_publication(analytical_client, db_session):
    client, identity, factory = analytical_client
    publication = freeze(factory, "clue-overview")
    identity[0] = replace(identity[0], role="store", store_scope_mode="specified", store_ids=("A",), page_keys=("A01",))
    params = {"publication_id": publication.id}
    before = client.get("/api/v1/clues/overview", params=params)
    assert before.status_code == 200, before.text
    db_session.execute(update(ClueMasterLead).where(ClueMasterLead.order_id == "O1").values(
        lifecycle_status="active", pool_location="headquarters_pool"))
    db_session.commit()
    after = client.get("/api/v1/clues/overview", params=params)
    assert after.status_code == 200, after.text
    assert after.json()["data"]["total_clues"] == before.json()["data"]["total_clues"] - 1
    assert after.json()["meta"]["publication"]["id"] == publication.id


def test_invalid_filter_is_422_and_failed_refresh_keeps_last_good_result(analytical_client, db_session):
    client, _, factory = analytical_client
    first = freeze(factory, "sales")
    assert client.get("/api/v1/dashboard/sales", params={"month": "all", "trend_months": "all"}).status_code == 422
    assert client.get("/api/v1/dashboard/douyin-ranking", params={"periodStart": "2026-09-30", "periodEnd": "2026-09-01"}).status_code == 422
    db_session.execute(runs.insert().values(id="failed", module="sales", status="failed",
        cutoff=CUTOFF + timedelta(seconds=1), created_at=CUTOFF + timedelta(seconds=1), stats_json={}))
    db_session.commit()
    response = client.get("/api/v1/dashboard/sales", params={"year": 2026})
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["publication"]["id"] == first.id
    assert response.json()["meta"]["publication"]["status"] == "failed"


@pytest.mark.parametrize("module,path,params", [
    ("finance", "/admin/finance/summary", FINANCE_PARAMS),
    ("finance", "/admin/finance/invoices", FINANCE_PARAMS),
    ("finance", "/admin/finance/invoices/export", FINANCE_PARAMS),
    ("settlement", "/dashboard/store-ranking", {"periodType": "MONTHLY", "periodKey": "2026-09"}),
    ("settlement", "/stores/A/monthly-settlement", {"month": "2026-09"}),
])
def test_incomplete_frozen_period_is_503_but_same_version_filters_remain_available(
    analytical_client, monkeypatch, module, path, params,
):
    client, _, factory = analytical_client
    from publication_fixture_helpers import ready_periods_fixture
    def incomplete(session, cutoff):
        snapshot = ready_periods_fixture(session, cutoff)
        snapshot["months"]["2026-09"] = {"ready": False, "success_days": 29, "total_days": 30}
        return snapshot
    monkeypatch.setattr(finance.period_readiness, "capture", incomplete)
    publication = freeze(factory, module)
    response = client.get("/api/v1" + path, params={**params, "publication_id": publication.id})
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "PUBLICATION_PERIOD_NOT_READY"
    assert "2026-09账期数据尚未准备完成" in response.json()["detail"]["message"]
    assert "data" not in response.json()
    filters = client.get(f"/api/v1/dashboard/publications/{module}/filters",
        params={"publication_id": publication.id})
    assert filters.status_code == 200, filters.text
    assert filters.json()["meta"]["publication"]["id"] == publication.id
    assert "2026-09" in filters.json()["data"]["statementMonths"]
    assert filters.json()["data"]["periodReadiness"]["months"]["2026-09"]["ready"] is False


def test_real_type_routes_ignore_legacy_scope_and_keep_list_total_export_permissions(analytical_client, db_session):
    import csv
    import io
    from apps.api.dy_api.models import DimSkuProductRule

    client, identity, factory = analytical_client
    for store_id, scope in (("A", "first"), ("B", "second")):
        fact = db_session.get(SettlementOrderDetail, f"sale-{store_id}")
        fact.sku_id = f"type-{store_id}"
        fact.product_type = "精诚养车"
        db_session.add(DimSkuProductRule(sku_id=f"type-{store_id}", product_scope=scope, product_type="精诚养车"))
    db_session.add(SettlementOrderDetail(coupon_id="other-type", order_id="other-type", product_type="比亚迪本品",
        sale_store_id="A", sale_time=AT, verify_store_id="A", verify_time=AT + timedelta(days=1),
        is_verified=True, is_refund_excluded=False, paid_amount_cent=300))
    db_session.commit()
    publication = freeze(factory, "sales")
    choices = client.get("/api/v1/dashboard/publications/sales/filters", params={"publication_id": publication.id})
    assert choices.status_code == 200, choices.text
    assert set(choices.json()["data"]["productTypes"]) == {"all", "精诚养车", "比亚迪本品"}
    assert choices.json()["data"]["productScopes"] == ["all"]
    for product, count in (("all", 3), ("精诚养车", 2), ("比亚迪本品", 1)):
        base = {"product_type": product, "product_scope": "unknown-old-scope"}
        sale = client.get("/api/v1/dashboard/sales", params={**base, "year": 2026, "publication_id": publication.id})
        assert sale.status_code == 200, sale.text
        assert sale.json()["data"]["product_scope"] == "all"
        assert sale.json()["data"]["metrics"]["total_sales_order_count"] == count
        listed = client.get("/api/v1/order-details", params={**base, "page_size": 1})
        assert listed.status_code == 200, listed.text
        assert listed.json()["data"]["pagination"]["total"] == count
        exported = client.get("/api/v1/order-details/export", params=base)
        assert exported.status_code == 200, exported.text
        rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
        assert len(rows) == count
        if product != "all":
            assert {row["product_type"] for row in rows} == {product}
    identity[0] = replace(identity[0], role="store", store_scope_mode="specified", store_ids=("A",), page_keys=("C01", "C02"))
    for product, count in (("all", 2), ("精诚养车", 1), ("比亚迪本品", 1)):
        params = {"product_type": product, "product_scope": "first"}
        sale = client.get("/api/v1/dashboard/sales", params={**params, "store_id": "A", "year": 2026, "publication_id": publication.id})
        assert sale.status_code == 200, sale.text
        assert sale.json()["data"]["metrics"]["total_sales_order_count"] == count
        listed = client.get("/api/v1/order-details", params=params)
        assert listed.json()["data"]["pagination"]["total"] == count
        exported = client.get("/api/v1/order-details/export", params=params)
        assert len(list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))) == count


def test_published_clue_real_types_match_metadata_and_remain_frozen(analytical_client, db_session):
    client, identity, factory = analytical_client
    for order, product in (("O1", "精诚养车"), ("O2", "比亚迪本品"), ("O3", "精诚养车")):
        center = db_session.get(ClueCenterOrder, order)
        center.product_type = product
        center.product_id = None
    db_session.commit()
    publication = freeze(factory, "clue-overview")
    params = {"publication_id": publication.id}
    meta_url = "/api/v1/dashboard/publications/clue-overview/filters"
    options = client.get(meta_url, params=params)
    assert options.status_code == 200, options.text
    assert set(options.json()["data"]["product_types"]) == {"精诚养车", "比亚迪本品"}
    for product, count in (("all", 3), ("精诚养车", 2), ("比亚迪本品", 1), ("byd", 0)):
        response = client.get("/api/v1/clues/overview", params={**params, "product_type": product})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["total_clues"] == count
    db_session.execute(update(ClueCenterOrder).values(product_type="Changed"))
    db_session.commit()
    assert client.get(meta_url, params=params).json()["data"] == options.json()["data"]
    assert client.get("/api/v1/clues/overview", params={**params, "product_type": "精诚养车"}).json()["data"]["total_clues"] == 2
    identity[0] = replace(identity[0], role="store", store_scope_mode="specified", store_ids=("C",), page_keys=("A01",))
    response = client.get("/api/v1/clues/overview", params={**params, "product_type": "比亚迪本品"})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["total_clues"] == 0


def test_meta_types_only_include_authorized_store_facts_and_preserve_frozen_finance(analytical_client, db_session):
    from apps.api.dy_api.models import (ClueAssignmentRound, DimSkuProductRule,
        SettlementFeeResult, SettlementStatementEntry, SettlementStatementLine)

    client, identity, _ = analytical_client
    db_session.add(DimSkuProductRule(sku_id="catalog-only", product_type="Global catalog only"))
    for store_id in ("A", "B"):
        db_session.get(SettlementOrderDetail, f"sale-{store_id}").product_type = f"{store_id} order"
        db_session.add(DimSkuProductRule(sku_id=f"live-clue-{store_id}", product_type=f"{store_id} current clue"))
        db_session.add(ClueCenterOrder(order_id=f"meta-clue-{store_id}", product_id=f"live-clue-{store_id}",
            product_type=f"{store_id} stale clue", lead_status="active",
            current_round_status="active_unfollowed", current_assignment_round_id=f"meta-round-{store_id}"))
        db_session.add(ClueAssignmentRound(assignment_round_id=f"meta-round-{store_id}",
            order_id=f"meta-clue-{store_id}", round_no=1, assigned_at=AT, assigned_store_id=store_id,
            round_status="active_unfollowed", execution_mode="formal"))
        db_session.add(SettlementFeeResult(fee_result_id=f"meta-fee-{store_id}",
            coupon_id=f"meta-coupon-{store_id}", order_id=f"meta-order-{store_id}", fee_direction=1,
            original_business_month="2026-08", rule_match_date=AT.date(), sale_store_id=store_id,
            verify_store_id=store_id, sku_id=f"fee-sku-{store_id}", product_type=f"{store_id} frozen fee",
            sale_channel_normalized="STORE", rule_version="meta-rule", scope_rule_version="meta-scope",
            calculation_run_id="meta-run", calculated_at=AT))
        db_session.add(SettlementStatement(statement_id=f"meta-statement-{store_id}", store_id=store_id,
            statement_month="2026-08", version_no=1, is_current=True, statement_status=4))
        db_session.add(SettlementStatementLine(statement_line_id=f"meta-line-{store_id}",
            statement_id=f"meta-statement-{store_id}", fee_direction=1, product_type=f"{store_id} frozen bill"))
        db_session.add(SettlementStatementEntry(statement_entry_id=f"meta-entry-{store_id}",
            statement_id=f"meta-statement-{store_id}", statement_line_id=f"meta-line-{store_id}",
            source_type=1, source_record_id=f"meta-fee-{store_id}", original_fee_result_id=f"meta-fee-{store_id}",
            coupon_id=f"meta-coupon-{store_id}", order_id=f"meta-order-{store_id}", fee_direction=1,
            original_business_month="2026-08", statement_posting_month="2026-08",
            product_type=f"{store_id} frozen bill", rule_version="meta-rule"))
    db_session.commit()
    global_response = client.get("/api/v1/meta/filters")
    assert global_response.status_code == 200, global_response.text
    assert "Global catalog only" in global_response.json()["data"]["productTypes"]
    for store_id in ("A", "B"):
        identity[0] = replace(identity[0], role="store", store_scope_mode="specified", store_ids=(store_id,), page_keys=("C01", "A01"))
        response = client.get("/api/v1/meta/filters")
        assert response.status_code == 200, response.text
        assert set(response.json()["data"]["productTypes"]) == {
            "all", "P", f"{store_id} order", f"{store_id} frozen fee",
            f"{store_id} frozen bill", f"{store_id} current clue"}
        assert [row["storeId"] for row in response.json()["data"]["stores"]] == [store_id]
    identity[0] = replace(identity[0], store_ids=())
    response = client.get("/api/v1/meta/filters")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["productTypes"] == ["all"]
    assert response.json()["data"]["stores"] == []


def test_historical_line_only_type_is_selectable_without_current_catalog(analytical_client, db_session):
    from apps.api.dy_api.models import SettlementStatementLine

    client, _, _ = analytical_client
    db_session.add(SettlementStatement(statement_id="line-only-statement", store_id="A",
        statement_month="2026-08", version_no=1, is_current=True, statement_status=4))
    db_session.add(SettlementStatementLine(statement_line_id="line-only", statement_id="line-only-statement",
        fee_direction=1, product_type="Historical line only"))
    db_session.commit()
    response = client.get("/api/v1/meta/filters")
    assert response.status_code == 200, response.text
    assert "Historical line only" in response.json()["data"]["productTypes"]
    details = client.get("/api/v1/order-fee-details", params={
        "feeDirection": "PROMOTION", "productType": "Historical line only", "month": "2026-08",
        "productScope": "invalid-old-scope"})
    assert details.status_code == 200, details.text
    assert details.json()["data"]["list"] == []
