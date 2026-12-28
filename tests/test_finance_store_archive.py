"""Finance must read the same immutable rows as single-store settlement."""
import csv
import hashlib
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
    assert len(rows) == 2 and rows[0]["原表行号"] == "3、4"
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
