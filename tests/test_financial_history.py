"""Synthetic finance register and the actual store authorization path."""
from __future__ import annotations

import hashlib
import json

import pytest

from apps.api.dy_api.financial_history import publish
from publication_fixture_helpers import publish_fixture
from test_api_account_permissions import _login_store, client  # noqa: F401


def fixture(month="2026-10"):
    line = [2, "100020", "920000", month + "-08 09:11:01", "示例商品", "直播", "已核销"]
    source = {month: {"rows": {
        "sales": {"source": [[3, 15, None], [4, 20, None]], "lines": [line + [35, None]]},
        "redeem": {"source": [[5, 0, 35]], "lines": [line + [None, 35]]},
    }, "sha": "a" * 64, "coupons": 1}}
    mapping = {(month, "sales"): "store-1", (month, "redeem"): "store-2"}
    return source, mapping, {"store-1": "销售店", "store-2": "核销店"}


def test_registers_each_leg_once_and_keeps_blanks():
    first = publish(*fixture())
    assert first == publish(*fixture())
    stores = json.loads(first)["2026-10"]["stores"]
    assert stores["store-1"]["promotion_cent"] == 35
    assert stores["store-1"]["management_cent"] is None
    assert stores["store-1"]["summary_rows"] == [3, 4]
    assert stores["store-2"]["promotion_cent"] == 0
    assert stores["store-2"]["management_cent"] == 35


@pytest.mark.parametrize("bad", ["scope", "amount", "row", "period", "duplicate", "lost", "unmasked"])
def test_bad_original_is_never_published(bad):
    src, mapping, names = fixture()
    record = src["2026-10"]["rows"]["sales"]
    if bad == "scope":
        mapping["2026-10", "sales"] = "store-2"
    if bad == "amount":
        record["source"][0][1] = 150
    if bad == "row":
        record["source"][0][0] = 5
    if bad == "period":
        record["lines"][0][3] = "2026-09-30"
    if bad == "duplicate":
        record["lines"].append(record["lines"][0][:7] + [0, None])
    if bad == "lost":
        src["2026-10"]["coupons"] = 2
    if bad == "unmasked":
        record["lines"][0][2] = "0001234567"
    with pytest.raises(ValueError):
        publish(src, mapping, names)


def test_historical_page_scoped_and_independent(client, db_session, tmp_path, monkeypatch):
    src, mapping, names = fixture()
    for m in ("2026-08", "2026-09", "2026-11"):
        more, ids, _ = fixture(m)
        src.update(more)
        mapping.update(ids)
    # The store has no November row. It still gets the month's valid empty view.
    src["2026-11"]["rows"].pop("sales")
    redemption = src["2026-11"]["rows"]["redeem"]
    redemption["source"][0][1] = 35
    redemption["lines"][0][7] = 35
    payload = publish(src, mapping, names)
    version = hashlib.sha256(payload).hexdigest()
    path = tmp_path / "snapshot.json"
    path.write_bytes(payload)
    monkeypatch.setenv("STORE_FEE_HISTORY_FILE", str(path))
    monkeypatch.setenv("STORE_FEE_HISTORY_SHA256", version)
    _login_store(client)
    publish_fixture(db_session, "settlement")
    url = "/api/v1/dashboard/publications/settlement/filters"
    assert "storeHistory" not in client.get(url).json()["data"]
    filters = client.get(url + "?includeStoreHistory=true").json()
    history = filters["data"]["storeHistory"]
    assert history["version"] == version
    assert [x["month"] for x in history["periods"]] == [f"2026-{m:02d}" for m in (11, 10, 9, 8)]
    assert "store-2" not in str(history)
    path = "/api/v1/stores/store-1/monthly-settlement"
    params = {"month": "2026-10", "historyVersion": version,
              "publication_id": filters["meta"]["publication"]["id"]}
    response = client.get(path, params=params)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["registration"]["summaryRows"] == [3, 4]
    assert data["registration"]["promotionCent"] == 35
    assert data["registration"]["lines"][0]["managementCent"] is None
    assert "statement" not in data
    assert client.get(path.replace("store-1", "store-2"), params=params).status_code == 403
    assert client.get(path, params=dict(params, month="2026-11")).json()["data"]["registration"] is None
    assert client.get(path, params=dict(params, historyVersion="0" * 64)).status_code == 409
    assert client.get(path, params=dict(params, month="2026-12")).status_code == 409
    assert client.get(path, params=dict(params, productType="other")).status_code == 422
    assert "registration" not in client.get(path, params={"month": "2026-05"}).json()["data"]
    monkeypatch.setenv("STORE_FEE_HISTORY_SHA256", "1" * 64)
    assert client.get(path, params=params).status_code == 503
