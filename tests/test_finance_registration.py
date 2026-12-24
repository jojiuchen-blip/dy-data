"""Authenticated, immutable finance history independent of live invoice activity."""
import csv
from hashlib import sha256
from io import StringIO
import json

import pytest
from sqlalchemy import func, select

from apps.api.dy_api import finance_registration as register
from apps.api.dy_api.models import (
    FinanceRegisteredFee, InvoiceRecord, PromotionInvoice, SettlementStatement,
    SettlementStatementConfirmation,
)
from test_api_finance_imports import _login, client  # noqa: F401
from dy_api.auth import AuthContext, get_current_user

PATH = "/api/v1/admin/finance/registered-fees"
PROMO = {"month": "2026-08", "feeDirection": "PROMOTION"}


@pytest.fixture()
def approved(monkeypatch):
    sources = [
        {"month": f"2026-{number:02}", "sha256": str(number % 10) * 64,
         "rows": [[2, "0002", "服务店甲", 555, 0], [3, "0002", "服务店甲", 222, None],
                  [4, "B7", "服务店乙", None, 777]]}
        for number in (8, 9, 10)
    ]
    body = json.dumps({"format": 1, "sources": sources}).encode()
    monkeypatch.setattr(register, "APPROVED_SHA256", sha256(body).hexdigest())
    return body


def submit(client, raw):
    return client.post(PATH, files={"file": ("ledger.json", raw, "application/json")})


def test_register_replay_readback_and_directions(client, db_session, approved):
    _login(client)
    assert client.get(PATH, params=PROMO).json()["data"]["available"] is False
    assert submit(client, approved + b" ").status_code == 422
    for repeat in (False, True):
        response = submit(client, approved)
        assert response.status_code == 200, response.text
        assert response.json()["data"]["alreadyRegistered"] is repeat
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(FinanceRegisteredFee)) == 9
    for model in (SettlementStatement, SettlementStatementConfirmation, InvoiceRecord, PromotionInvoice):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
    for month in ("2026-08", "2026-09", "2026-10"):
        query = dict(PROMO, month=month, pageSize=1, page=2)
        result = client.get(PATH, params=query).json()["data"]
        assert result["amountCent"] == 777 and result["total"] == 2
        assert result["list"][0]["amountCent"] == 222
        assert result["list"][0]["sourceRow"] == 3
        assert result["list"][0]["sapCode"] == "0002"
        management = client.get(PATH, params={**PROMO, "month": month, "feeDirection": "MANAGEMENT"}).json()["data"]
        assert management["total"] == 1
        assert management["list"][0]["amountCent"] == 777
        assert management["list"][0]["subject"] == "服务店乙"
    assert client.get(PATH, params={**PROMO, "month": "2026-11"}).status_code == 422
    assert client.get(PATH, params={**PROMO, "q": "%"}).json()["data"]["total"] == 0
    args = {**PROMO, "month": "2026-10", "q": "甲", "metricScope": "CUMULATIVE"}
    data = client.get(PATH, params=args).json()["data"]
    assert data["amountCent"] == 2331 and data["total"] == 6
    csv_response = client.get(PATH + "/export", params={**args, "version": data["version"]})
    assert csv_response.status_code == 200
    rows = list(csv.DictReader(StringIO(csv_response.content.decode("utf-8-sig"))))
    assert len(rows) == 6 and sum(int(row["amount_cent"]) for row in rows) == data["amountCent"]
    assert "invoice" not in csv_response.text
    chinese = client.get(PATH + "/export", params={**args, "version": data["version"], "locale": "zh-CN"})
    translated = list(csv.DictReader(StringIO(chinese.content.decode("utf-8-sig"))))
    assert translated[0]["推广费（元）"] == "5.55"
    assert translated[1]["原表行号"] == "3"
    assert client.get(PATH + "/export", params={**args, "version": "0" * 64}).status_code == 409


@pytest.mark.parametrize("role,scope,keys,read", [
    ("store", "all", ("FIN01", "FIN02", "FIN06"), 403),
    ("admin", "assigned", ("FIN01", "FIN02", "FIN06"), 403),
    ("admin", "all", ("FIN02", "FIN06"), 403),
    ("admin", "all", ("FIN01",), 200),
])
def test_finance_privileges(client, approved, role, scope, keys, read):
    _login(client)
    assert submit(client, approved).status_code == 200
    user = AuthContext("id", "tester", "name", role, (), "session", scope, keys)
    client.app.dependency_overrides[get_current_user] = lambda: user
    assert submit(client, approved).status_code == 403
    assert client.get(PATH, params=PROMO).status_code == read
    assert client.get(PATH + "/export", params={**PROMO, "version": register.APPROVED_SHA256}).status_code == read


def test_incomplete_and_conflicting_files_do_not_replace_rows(client, db_session, approved, monkeypatch):
    _login(client)
    assert submit(client, approved).status_code == 200
    doc = json.loads(approved)
    doc["sources"][0]["rows"][0][3] += 1
    for malformed in (doc, {"format": 1, "sources": doc["sources"][:-1]}):
        body = json.dumps(malformed).encode()
        monkeypatch.setattr(register, "APPROVED_SHA256", sha256(body).hexdigest())
        assert submit(client, body).status_code == 422
    monkeypatch.setattr(register, "APPROVED_SHA256", sha256(approved).hexdigest())
    db_session.delete(db_session.scalar(select(FinanceRegisteredFee)))
    db_session.commit()
    assert submit(client, approved).status_code == 409
    assert client.get(PATH, params=PROMO).status_code == 409
