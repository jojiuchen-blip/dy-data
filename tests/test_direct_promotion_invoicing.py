"""Published bills, real invoice submissions and historical exclusions for DYDATA-151."""
import csv
from datetime import datetime, timezone
from io import StringIO

import pytest
from sqlalchemy import select

from apps.api.dy_api.models import (
    PromotionInvoice, SettlementStatement, SettlementStatementBalance,
    SettlementStatementConfirmation,
)
from apps.worker.billing_auto_confirmation import set_confirmation_hold
from test_api_store_billing import _act_as_store, _login, _publish_bills, client, dashboard_routes as dashboard  # noqa: F401
from publication_fixture_helpers import publish_fixture


CUTOFF_CASES = [
    ("2027-01-10T15:59:59.999999+00:00", "2026-12", "2027-01"),
    ("2027-01-10T16:00:00+00:00", "2027-01", "2027-02"),
]


@pytest.mark.parametrize("instant,batch,processing", CUTOFF_CASES)
def test_direct_invoice_cutoff_preserves_period_and_amount_in_all_views(
    client, db_session, monkeypatch, instant, batch, processing,
):
    monkeypatch.setenv("BILLING_OFFLINE_SETTLED_THROUGH", "2026-10")
    monkeypatch.setattr(dashboard, "utcnow", lambda: datetime.fromisoformat(instant))
    _login(client)
    db_session.add(SettlementStatement(
        statement_id="dec-bill", store_id="store-1", statement_month="2026-12",
        version_no=1, is_current=True, statement_status=2,
        promotion_original_fee_cent=1100, promotion_net_fee_cent=1100,
        management_original_fee_cent=2500, management_net_fee_cent=2500,
    ))
    db_session.flush()
    db_session.add(SettlementStatementBalance(
        statement_id="dec-bill", fee_direction=1, opening_balance_cent=-100,
        period_net_fee_cent=1100, net_due_cent=1000, closing_balance_cent=0,
    ))
    _publish_bills(db_session, "dec-bill", visible_at=datetime(2027, 1, 1, tzinfo=timezone.utc))
    _act_as_store(client)
    statement = client.get("/api/v1/store-settlements/dec-bill").json()["data"]
    assert statement["promotionInvoiceableAmountCent"] == 1000
    assert statement["promotionConfirmation"] is None and statement["confirmationDueAt"] is None
    payload = {
        "storeId": "store-1", "fillerPhone": "13812345678",
        "invoiceNumber": "00345678901234567890", "invoiceDate": "2027-01-09",
        "allocations": [{
            "statementId": "dec-bill", "statementMonth": "2026-12", "readVersion": 1,
            "promotionInvoiceGroupId": statement["promotionInvoiceGroupId"],
        }],
    }
    def submit(key):
        return client.post("/api/v1/promotion-invoices", json=payload, headers={"Idempotency-Key": key})

    response = submit("december-direct-submit")
    assert response.status_code == 200, response.text
    invoice = response.json()["data"]
    assert invoice["invoiceAmountCent"] == 1000
    allocation = invoice["allocations"][0]
    assert allocation["statementMonth"] == "2026-12" and allocation["allocatedAmountCent"] == 1000
    assert allocation["settlementBatchMonth"] == batch
    assert allocation["settlementProcessingMonth"] == processing
    assert submit("december-direct-submit").json()["data"]["invoiceId"] == invoice["invoiceId"]
    assert submit("december-direct-duplicate").status_code == 409
    detail = client.get("/api/v1/promotion-invoices/" + invoice["invoiceId"]).json()["data"]
    assert detail["allocations"][0]["settlementProcessingMonth"] == processing
    status = client.get("/api/v1/store-invoice-status", params={"storeId": "store-1", "month": "2026-12"})
    assert status.json()["data"]["promotionInvoices"][0]["settlementProcessingMonth"] == processing
    assert not db_session.scalar(select(SettlementStatementConfirmation))
    assert len(list(db_session.scalars(select(PromotionInvoice)))) == 1


def test_registration_and_finance_respect_direction_hold_release_and_original_table(client, db_session, monkeypatch):
    _login(client)
    _publish_bills(db_session)
    publish_fixture(db_session, "finance")
    def pending(direction):
        params = {"metricScope": "MONTH", "month": "2026-08", "storeId": "store-1", "feeDirection": direction}
        result = client.get("/api/v1/admin/finance/summary", params=params)
        assert result.status_code == 200, result.text
        return result.json()["data"]["metrics"]["pendingInvoiceAmountCent"]

    def hold(active):
        set_confirmation_hold(db_session, store_id="store-1", month="2026-08", direction=1,
            active=active, reason="synthetic reconciliation", evidence_reference="unit-test",
            operator="finance", request_key=f"review-{active}")
        db_session.commit()

    assert pending("PROMOTION") == 1100 and pending("MANAGEMENT") == 2200
    hold(True)
    assert pending("PROMOTION") == 0 and pending("MANAGEMENT") == 2200
    hold(False)
    assert pending("PROMOTION") == 1100
    monkeypatch.setenv("BILLING_OFFLINE_SETTLED_THROUGH", "2026-10")
    assert pending("PROMOTION") == pending("MANAGEMENT") == 0
    assert client.get("/api/v1/store-settlements/statement-1-v2").json()["data"]["promotionInvoiceGroupId"] is None
    assert not db_session.scalar(select(SettlementStatementConfirmation))


def test_chinese_export_distinguishes_processing_from_business_month(client, db_session):
    from test_api_store_billing import _seed_finance_query_facts

    _login(client)
    _seed_finance_query_facts(db_session)
    publish_fixture(db_session, "finance")
    params = {"month": "2026-08", "feeDirection": "PROMOTION", "locale": "zh-CN"}
    report = client.get("/api/v1/admin/finance/invoices/export", params=params)
    assert report.status_code == 200
    row = next(row for row in csv.DictReader(StringIO(report.content.decode("utf-8-sig")))
               if row["门店ID"].lstrip("'") == "store-1")
    assert row["账期"] == "2026年08月"
    assert row["结算办理月"] == "2026年10月"
    assert "已确认金额（元）" not in row


@pytest.mark.parametrize("year", (2026, 2027, 2028))
@pytest.mark.parametrize("month", range(1, 13))
def test_each_calendar_month_includes_beijing_tenth_and_defers_eleventh(year, month):
    from src.dy_data.billing_dates import settlement_processing_month

    current = f"{year:04d}-{month:02d}"
    following = f"{year + int(month == 12):04d}-{month % 12 + 1:02d}"
    for instant, expected in (
        (datetime(year, month, 10, 15, 59, 59, 999999, tzinfo=timezone.utc), current),
        (datetime(year, month, 10, 16, tzinfo=timezone.utc), following),
    ):
        batch = dashboard._promotion_invoice_settlement_batch_month(instant)
        assert settlement_processing_month(batch) == expected
