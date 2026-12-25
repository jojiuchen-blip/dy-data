from pathlib import Path


WEB_SRC = Path(__file__).resolve().parents[1] / "apps" / "web" / "src"


def read_source(relative_path: str) -> str:
    return (WEB_SRC / relative_path).read_text(encoding="utf-8")


def test_store_invoice_registration_is_independent_of_confirmation() -> None:
    client = read_source("api/client.ts")
    invoice = read_source("pages/StoreInvoicePage.tsx")
    timeline = read_source("components/StoreFinanceTimeline.tsx")
    assert "confirmStoreBillingStatement" not in client
    assert "/confirmations" not in client
    assert "promotionConfirmation" not in invoice
    assert "statement.promotionInvoiceGroupId" in invoice
    assert "statement.promotionInvoiceableAmountCent > 0" in invoice
    assert "10 日（含当天）" in invoice and "11 日起" in invoice
    assert "账单确认" not in timeline and "自动确认" not in timeline


def test_store_settlement_exposes_current_bill_and_invoice_without_confirmation() -> None:
    page = read_source("pages/StoreSettlementPage.tsx")
    assert "fetchStoreBillingStatements" in page
    assert 'metricScope: "MONTH"' in page
    assert "const statementCandidate = billingResource.data?.data.list[0]" in page
    assert "statementCandidate.storeId === activeStoreId" in page
    assert "statementCandidate.month === activeMonth" in page
    assert "!billingResource.loading" in page
    assert "!billingResource.refreshing" in page
    assert "!billingError" in page
    assert "statementCandidateKey !== invalidatedStatementKey" in page
    assert "confirmStoreBillingStatement" not in page
    assert "promotionConfirmation" not in page
    assert "managementConfirmation" not in page
    assert "statement?.promotionAmountCent" in page
    assert "statement?.managementAmountCent" in page
    assert "进入推广费开票" in page
    assert "10 日（含当天）" in page and "11 日起" in page
    assert "当前账单确认" not in page and "自动确认" not in page


def test_store_settlement_page_exposes_collapsed_dispute_intake_without_fake_submission() -> None:
    client = read_source("api/client.ts")
    types = read_source("types/dashboard.ts")
    page = read_source("pages/StoreSettlementPage.tsx")

    assert "DYDATA-82" not in page
    assert "fetchStoreBillingDisputes" in page
    assert "submitStoreBillingDispute" in page
    assert "账单异议" in page
    assert "发起账单异议" in page
    assert "异议类型" in page
    assert "RATE_ERROR" in page
    assert "DATA_MISSING" in page
    assert "AMOUNT_ERROR" in page
    assert "OTHER" in page
    assert "StoreBillingDisputePayload" in types
    assert "/disputes" in client
    assert 'className="store-finance-dispute-entry"' in page
    assert 'open={disputeOpen}' in page
    assert 'form="store-dispute-form"' not in page
    assert "受控证明对象键" not in page
    assert 'type="file"' not in page
    assert "无需附件" in page
    assert "disabled" in page
    assert "window.confirm" not in page
    assert "window.alert" not in page
