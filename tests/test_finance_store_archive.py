"""Finance must read the same immutable rows as single-store settlement."""
import csv
import hashlib
import json
from io import StringIO

import pytest

from apps.api.dy_api.financial_history import publish
from test_api_finance_imports import _login, client  # noqa: F401
from test_financial_history import fixture
from dy_api.auth import AuthContext, get_current_user

URL = "/api/v1/admin/finance/registered-fees"
QUERY = {"month": "2026-10", "feeDirection": "PROMOTION", "includeStoreHistory": "true"}


@pytest.fixture()
def archive(tmp_path, monkeypatch):
    data, mapping, names = fixture()
    for m in ("2026-08", "2026-09", "2026-11"):
        more, ids, _ = fixture(m)
        data.update(more)
        mapping.update(ids)
    raw = publish(data, mapping, names)
    path = tmp_path / "original.json"
    path.write_bytes(raw)
    monkeypatch.setenv("STORE_FEE_HISTORY_FILE", str(path))
    monkeypatch.setenv("STORE_FEE_HISTORY_SHA256", hashlib.sha256(raw).hexdigest())


@pytest.fixture
def promo_proof(archive, tmp_path, monkeypatch):
    def configure(**changes):
        proof = {
            "fee_direction": "PROMOTION", "statement_month": "2026-08", "source_sha256": "a" * 64,
            "invoices": [{
                "source_row": 3, "subject_sha256": hashlib.sha256(b"sales").hexdigest(),
                "invoice_number": "00123456789012345678", "invoice_amount_cent": 35,
                "invoice_date": "2026-09-11",
            }],
            **changes,
        }
        path = tmp_path / "invoices.json"
        raw = json.dumps(proof).encode()
        path.write_bytes(raw)
        monkeypatch.setenv("STORE_PROMOTION_HISTORY_FILE", str(path))
        monkeypatch.setenv("STORE_PROMOTION_HISTORY_SHA256", hashlib.sha256(raw).hexdigest())
        return proof
    configure()
    return configure


def test_original_promo_invoice_bound_to_statement_and_visible_stores(client, promo_proof, monkeypatch):
    _login(client)
    query = dict(QUERY, month="2026-08")
    data = client.get(URL, params=query).json()["data"]
    assert data["invoiceCount"] == 1 and data["invoiceAmountCent"] == data["amountCent"] == 35
    assert data["list"][0]["invoiceDate"] == "2026-09-11"
    assert data["list"][1].get("invoiceNumber") is None
    number = "00123456789012345678"
    params = dict(query, q=number)
    found = client.get(URL, params=params).json()["data"]
    assert found["total"] == 1 and found["list"][0]["invoiceNumber"] == number
    for locale in ("zh-CN", "en-US"):
        response = client.get(URL + "/export", params=dict(params, locale=locale, version=found["version"]))
        rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
        assert len(rows) == 1 and "'" + number in rows[0].values()
        assert not {"原表行号", "source_rows", "source_row"}.intersection(rows[0])
        if locale == "zh-CN":
            assert rows[0]["推广费发票金额（元）"] == "0.35"
    for change in ({"month": "2026-09"}, {"feeDirection": "MANAGEMENT"}):
        other = client.get(URL, params=dict(query, **change)).json()["data"]
        assert "invoiceCount" not in other and number not in str(other)
    cumulative = client.get(URL, params=dict(QUERY, metricScope="CUMULATIVE")).json()["data"]
    assert cumulative["invoiceCount"] == 1 and cumulative["amountCent"] == 105
    user = AuthContext("id", "tester", "name", "admin", ("store-2",), "session", "assigned", ("FIN01",))
    client.app.dependency_overrides[get_current_user] = lambda: user
    scoped = client.get(URL, params=params).json()["data"]
    assert scoped["total"] == scoped["invoiceCount"] == scoped["invoiceAmountCent"] == 0
    assert client.get(URL + "/export", params=dict(query, version=data["version"])).status_code == 409


def test_promo_evidence_cannot_duplicate_or_change_amounts(client, promo_proof, monkeypatch):
    _login(client)
    query = dict(QUERY, month="2026-08")
    item = promo_proof()["invoices"][0]
    version = client.get(URL, params=query).json()["data"]["version"]
    for change in ({"invoices": [item, item]}, {"source_sha256": "b" * 64}, {"fee_direction": "MANAGEMENT"},
                   *({"invoices": [dict(item, **x)]} for x in (
                       {"invoice_amount_cent": 36}, {"subject_sha256": "a" * 64}, {"source_row": 5},
                       {"invoice_number": 1234}, {"invoice_date": "not-a-date"}))):
        promo_proof(**change)
        assert client.get(URL, params=query).status_code == 503
        assert client.get(URL, params=dict(query, feeDirection="MANAGEMENT")).status_code == 200
    promo_proof(invoices=[dict(item, invoice_date="2026-09-12")])
    assert client.get(URL + "/export", params=dict(query, version=version)).status_code == 409
    monkeypatch.setenv("STORE_PROMOTION_HISTORY_SHA256", "0" * 64)
    assert client.get(URL, params=query).status_code == 503


@pytest.mark.parametrize("month", ["2026-08", "2026-09", "2026-10", "2026-11"])
@pytest.mark.parametrize("direction", ["PROMOTION", "MANAGEMENT"])
def test_archive_matches_export_with_no_statements(client, archive, month, direction):
    _login(client)
    params = dict(QUERY, month=month, feeDirection=direction)
    result = client.get(URL, params=dict(params, pageSize=1))
    assert result.status_code == 200
    data = result.json()["data"]
    assert data["source"] == "STORE_HISTORY"
    assert data["total"] == 2 and len(data["list"]) == 1 and data["amountCent"] == 35
    sale = data["list"][0]
    assert sale["storeName"] == "销售店" and sale["sourceRows"] == "3、4"
    assert sale["amountCent"] == (35 if direction == "PROMOTION" else None)
    second = client.get(URL, params=dict(params, pageSize=1, page=2)).json()["data"]
    assert second["list"][0]["amountCent"] == (0 if direction == "PROMOTION" else 35)
    assert second["version"] == data["version"]
    params.update(version=data["version"], locale="zh-CN")
    response = client.get(URL + "/export", params=params)
    assert response.status_code == 200
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 2 and "原表行号" not in rows[0]
    assert "3、4" not in rows[0].values()
    key = "推广费（元）" if direction == "PROMOTION" else "管理费（元）"
    assert [r[key] for r in rows] == (["0.35", "0.00"] if direction == "PROMOTION" else ["", "0.35"])
    assert client.get(URL + "/export", params=dict(params, version="0"*64)).status_code == 409
    assert client.get(URL + "/export", params=dict(params, q="销售")).status_code == 409


def test_archive_filter_and_permissions(client, archive, monkeypatch):
    _login(client)
    assert client.get(URL, params=dict(QUERY, month="2026-12")).status_code == 422
    assert client.get(URL, params=dict(QUERY, q="未找到")).json()["data"]["total"] == 0
    full = client.get(URL, params=QUERY).json()["data"]

    cumulative = client.get(URL, params=dict(QUERY, metricScope="CUMULATIVE", q="销售")).json()["data"]
    assert cumulative["total"] == 3 and cumulative["amountCent"] == 105
    assert [row["statementMonth"] for row in cumulative["list"]] == ["2026-08", "2026-09", "2026-10"]

    def as_user(role, pages, stores):
        user = AuthContext("id", "tester", "name", role, stores, "session", "assigned", pages)
        client.app.dependency_overrides[get_current_user] = lambda: user

    as_user("admin", ("FIN01",), ("store-1",))
    one = client.get(URL, params=QUERY).json()["data"]
    assert one["total"] == 1 and "store-2" not in str(one)
    assert client.get(URL + "/export", params=dict(QUERY, version=full["version"])).status_code == 409
    assert client.get(URL, params=dict(QUERY, q="核销")).json()["data"]["total"] == 0
    assert client.get(URL, params=dict(QUERY, feeDirection="MANAGEMENT")).status_code == 403
    for role in ("store", "admin"):
        as_user(role, ("FIN02",) if role == "admin" else ("FIN01",), ("store-1",))
        assert client.get(URL, params=QUERY).status_code == 403
        assert client.get(URL + "/export", params=dict(QUERY, version=one["version"])).status_code == 403
    as_user("admin", ("FIN01",), ())
    assert client.get(URL, params=QUERY).json()["data"]["total"] == 0
    monkeypatch.setenv("STORE_FEE_HISTORY_SHA256", "1" * 64)
    assert client.get(URL, params=QUERY).status_code == 503
