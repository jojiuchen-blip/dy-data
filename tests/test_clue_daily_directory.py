"""Synthetic service-store page and daily directory checks. No network or real recipients."""
from datetime import date
from email.message import Message
import json
from types import SimpleNamespace

import pytest

from apps.api.dy_api import clue_daily as report
from apps.api.dy_api import clue_daily_directory as directory
from apps.api.dy_api.models import ClueDailyEdition, User
from test_api_access_control import _login, client  # noqa: F401

DAY = date(2026, 12, 23)
PATH = "/api/v1/admin/clue-daily"
PARAMS = {"report_date": DAY.isoformat(), "revision": 1, "publication_id": "edition-one"}


def _row(code="BYD001", **changes):
    return dict(code=code, company="模拟甲", region="大区", area="一区", email=code.lower() + "@bydauto.com.cn",
                personEmail="synthetic-operator@byd.com", superEmail="synthetic-supervisor@byd.com",
                status="完整服务新建店", directorPhone="SENSITIVE", fullName="完全不同的平台名") | changes


def _page(*rows):
    return ('<title>服务店信息总表 · 2026-12-18</title><script>never_execute()</script>'
            '<script id="store-data" type="application/json">'
            + json.dumps(rows, ensure_ascii=False) + '</script>').encode()


def _store(code="BYD001", key="S", name="模拟甲", region="中心 / 大区 / 一区"):
    return dict(report._empty(), store_id=key, name=name, service_store_code=code, region=region, assigned=1)


def _match(stores, *rows, monkeypatch):
    monkeypatch.setattr(directory, "_download", lambda: _page(*rows))
    return directory.match_recipients(stores, *directory.read_directory(), [([s["store_id"]], 1) for s in stores])


def test_exact_code_and_company_with_shared_managers(monkeypatch):
    stores = [_store(), _store("BYD002", "T", "模拟乙", "中心 / 大区 / 二区")]
    rows = [_row(), _row("BYD002", company="模拟乙", area="二区", status="过渡服务新建店")]
    result = _match(stores, *rows, _row("OTHER", company="未参报"), monkeypatch=monkeypatch)
    assert result["source_date"] == "2026-12-18" and result["matched"] == 2
    assert not result["issues"] and result["missing"] == 0
    assert result["branches"] == [r["email"] for r in rows]
    assert result["managers"] == [rows[0]["personEmail"], rows[0]["superEmail"]]
    assert "SENSITIVE" not in str(result) and "other@" not in str(result)


@pytest.mark.parametrize(("store", "row", "reason"), [
    (_store(""), _row(), "引擎缺少"),
    (_store("NEW"), _row(), "总表中没有"),
    (_store(), _row(company="同名但非本公司"), "公司全称"),
    (_store(), _row(region="另一个大区"), "大区或区域"),
    (_store(), _row(area="另一区"), "大区或区域"),
    (_store(region=""), _row(), "大区或区域"),
    (_store(), _row(status="售前撤销店"), "售前撤销"),
    (_store(), _row(status="筹备服务新建店"), "状态待核实"),
    (_store(), _row(personEmail=""), "邮箱缺失"),
    (_store(), _row(superEmail="a@external.invalid"), "邮箱缺失"),
    (_store(), _row(email="wrong@bydauto.com.cn"), "编码不符"),
    (_store(), _row(personEmail="other@bydauto.com.cn"), "域名异常"),
    (_store(name="a@b.c"), _row(company="a@b.c"), "门店名称异常"),
    (_store(), _row(email="byd001@bydauto.com.cn\r\nCc: other@byd.com"), "邮箱缺失"),
])
def test_unsafe_rows_never_supply_addresses(monkeypatch, store, row, reason):
    result = _match([store], row, monkeypatch=monkeypatch)
    assert reason in result["issues"][0]["reason"]
    assert result["missing"] == int(store["service_store_code"] in ("", "NEW"))
    assert not result["matched"] and not result["branches"] and not result["managers"]


@pytest.mark.parametrize("second", [
    _row(), _row("BYD002", email="BYD001@bydauto.com.cn"),
    _row("BYD002", personEmail="synthetic-conflict@byd.com"),
    _row("BYD002", superEmail="synthetic-conflict@byd.com"),
])
def test_duplicate_sources_are_not_first_wins(monkeypatch, second):
    result = _match([_store()], _row(), second, monkeypatch=monkeypatch)
    assert result["issues"] and not result["branches"] and not result["managers"]


def test_shared_service_code_cannot_identify_two_report_stores(monkeypatch):
    result = _match([_store(), _store(key="another")], _row(), monkeypatch=monkeypatch)
    assert len(result["issues"]) == 2 and not result["matched"]


def test_unassigned_duplicate_still_blocks_ambiguous_code(monkeypatch):
    excluded = dict(_store(key="other"), assigned=0, backlog=1)
    result = _match([_store(), excluded], _row(), monkeypatch=monkeypatch)
    assert not result["branches"] and not result["managers"]
    assert result["issues"] == [dict(store_id="S", reason="服务店编码重复", lead_count=1)]
    assert result["total_leads"] == result["affected_leads"] == 1
    assert result["mail"]["ranking"] == [] and result["mail"]["total"]["stores"] == 0


def test_mail_scopes_both_addresses_and_data_without_mutating_the_edition(client, db_session, monkeypatch):
    _login(client, "db-admin")
    monkeypatch.setattr(report, "source_revision", lambda session, day: "ready")
    daily = report.DailyRollup(DAY, "ready")
    daily.today["old"].update(denominator=2, numerator=2, actions=1, tasks=1, overdue=1, backlog=2)
    daily.today["unknown"].update(assigned=2, denominator=3, numerator=3, overdue=2, backlog=7)
    daily.today["A"].update(assigned=3, denominator=4, numerator=2, actions=2, tasks=1, appointment=1)
    daily.today["B"].update(assigned=1, denominator=2, numerator=1, backlog=1)
    daily.today["C"].update(assigned=1, denominator=1, overdue=1)
    daily.today["D"].update(assigned=1)
    orgs = [SimpleNamespace(store_id=key, store_name="模拟" + key, service_store_code=key.upper(),
                            service_center_name="中心", district_name="大区", area_name=key)
            for key in daily.today]
    for key in daily.today:
        daily.lead_stores[key].add(key)
    daily.lead_stores["transfer"].update(("unknown", "A", "old"))
    daily.publish(db_session, "edition-one", orgs)
    db_session.commit()
    monkeypatch.setattr(directory, "_download", lambda: _page(*[
        _row(key.upper(), company="模拟" + key, area=key, personEmail=key.lower() + "-lead@byd.com")
        for key in daily.today if key != "unknown"
    ]))
    before = client.get(PATH, params={"report_date": DAY.isoformat()}).json()["data"]
    result = client.get(PATH + "/recipients", params=PARAMS).json()["data"]
    assert result["matched"] == 4 and result["missing"] == 1
    assert result["branches"] == [key + "@bydauto.com.cn" for key in "abcd"]
    assert result["managers"] == [key + "-lead@byd.com" for key in "abcd"] + [_row()["superEmail"]]
    assert result["total_leads"] == 6 and result["affected_leads"] == 2
    assert result["issues"] == [dict(store_id="unknown", reason="总表中没有此编码", lead_count=2)]
    assert result["mail"]["ranking"] == [dict(store_id=key, rank=rank)
                                         for key, rank in zip("ABCD", (1, 1, 3, None))]
    total = result["mail"]["total"]
    assert (total["stores"], total["assigned"], total["numerator"], total["denominator"]) == (4, 6, 3, 7)
    assert (total["actions"], total["appointment"], total["overdue"], total["affected"]) == (2, 1, 1, 1)
    after = client.get(PATH, params={"report_date": DAY.isoformat()}).json()["data"]
    assert before["report"] == after["report"] and before["preview"] == after["preview"]
    assert after["report"]["total"]["stores"] == 6 and after["report"]["stores"][2]["rank"] == 3


def test_no_new_assignments_only_blocks_mail(client, db_session, monkeypatch):
    _login(client, "db-admin")
    monkeypatch.setattr(report, "source_revision", lambda session, day: "ready")
    daily = report.DailyRollup(DAY, "ready")
    daily.today["old"].update(backlog=2, denominator=1)
    daily.lead_stores["only-old"].add("old")
    org = SimpleNamespace(store_id="old", store_name="模拟甲", service_store_code="BYD001",
                          service_center_name="中心", district_name="大区", area_name="一区")
    daily.publish(db_session, "edition-one", [org])
    db_session.commit()
    monkeypatch.setattr(directory, "_download", lambda: _page(_row()))
    view = client.get(PATH, params={"report_date": DAY.isoformat()}).json()["data"]
    assert "昨日没有新分配" in view["mail_blocked"] and not view["blocked"]
    assert view["report"]["total"]["backlog"] == 2 and view["preview"]["parts"]
    assert client.get(PATH + "/recipients", params=PARAMS).status_code == 409


def test_nonparticipating_contacts_do_not_override_valid_areas_or_leak(monkeypatch):
    inactive = _row("OTHER", status="售前撤销店", personEmail="", superEmail="")
    result = _match([_store()], _row(), inactive, monkeypatch=monkeypatch)
    assert result["matched"] == 1
    inactive["email"] = _row()["personEmail"]
    result = _match([_store()], _row(), inactive, monkeypatch=monkeypatch)
    assert not result["branches"] and not result["managers"] and "冲突" in result["issues"][0]["reason"]


@pytest.mark.parametrize("body", [
    b"<html>login</html>", b"\xff", _page(), _page({"code": "X"}), _page(_row()) * 2,
    _page(_row()).replace(b"application/json", b"text/javascript"),
    _page(_row()).replace(b"</script>", b""),
    _page(_row()).replace(b"BYD001", b'"invalid'),
    _page(_row()).replace(b'"code":', b'"code": "ambiguous", "code":'),
])
def test_no_html_or_partial_fallback(monkeypatch, body):
    monkeypatch.setattr(directory, "_download", lambda: body)
    with pytest.raises(directory.DirectoryError, match="无法识别"):
        directory.read_directory()


def test_fixed_source_no_redirects_and_bounded_response(monkeypatch):
    class Connection:
        status = 200
        headers = Message()
        headers["Content-Type"] = "text/html; charset=utf-8"
        body = _page(_row())

        def __init__(self, host, timeout):
            assert host == directory.HOST and timeout <= 10

        def request(self, method, path, headers):
            assert (method, path) == ("GET", "/r/workspace-fake/html-report/")
            assert set(headers) == {"Accept", "Cache-Control"}

        def getresponse(self):
            return self

        def read(self, size):
            assert size == directory.MAX_BYTES + 1
            return self.body[:size]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def close(self):
            pass

    monkeypatch.setattr(directory.http.client, "HTTPSConnection", Connection)
    url = "https://" + directory.HOST + "/r/workspace-fake/html-report/"
    for invalid in ("", url.replace("https:", "http:"), url + "?x=1", url.replace(directory.HOST, "example.invalid")):
        monkeypatch.setenv("DY_CLUE_DAILY_DIRECTORY_URL", invalid)
        with pytest.raises(directory.DirectoryError, match="后台地址"):
            directory.read_directory()
    monkeypatch.setenv("DY_CLUE_DAILY_DIRECTORY_URL", url)
    assert directory.read_directory()[0][0]["code"] == "BYD001"
    Connection.status = 302
    with pytest.raises(directory.DirectoryError, match="不可用"):
        directory.read_directory()
    Connection.status = 200
    Connection.body = b"x" * (directory.MAX_BYTES + 1)
    with pytest.raises(directory.DirectoryError, match="大小限制"):
        directory.read_directory()


@pytest.mark.parametrize("user", ["store-user", "db-admin"])
def test_recipients_for_national_admin_only(client, db_session, monkeypatch, user):
    if user == "db-admin":
        db_session.get(User, user).store_scope_mode = "specified"
        db_session.commit()
    _login(client, user)
    monkeypatch.setattr(directory, "_download", lambda: pytest.fail("must authenticate before network"))
    assert client.get(PATH + "/recipients", params=PARAMS).status_code == 403


def test_mail_is_transient_snapshot_bound_and_independent_of_robot(client, db_session, monkeypatch):
    _login(client, "db-admin")
    monkeypatch.setattr(report, "source_revision", lambda session, day: "ready")
    daily = report.DailyRollup(DAY, "ready")
    daily.today["id-A"]["assigned"] = daily.today["no-org"]["assigned"] = 1
    daily.lead_stores["private-order"].update(("id-A", "no-org"))
    org = SimpleNamespace(store_id="id-A", store_name="模拟甲", service_store_code="BYD001",
                          service_center_name="中心", district_name="大区", area_name="一区")
    daily.publish(db_session, "edition-one", [org])
    db_session.commit()
    org.service_store_code = "NEW"
    monkeypatch.setattr(directory, "_download", lambda: pytest.fail("report GET must not request contacts"))
    view = client.get(PATH, params={"report_date": DAY.isoformat()}).json()["data"]
    assert "组织路径" in view["blocked"] and not view["mail_blocked"]
    assert "@" not in str(view) and "lead_store_counts" not in str(view)
    monkeypatch.setattr(directory, "_download", lambda: _page(_row(), _row("OTHER")))
    response = client.get(PATH + "/recipients", params=PARAMS)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    first = response.json()["data"]
    assert first["branches"] == [_row()["email"]] and first["missing"] == 1
    assert first["issues"] == [dict(store_id="no-org", reason="引擎缺少服务店编码", lead_count=1)]
    assert first["affected_leads"] == first["total_leads"] == 1
    assert "private-order" not in response.text and "private-order" not in str(db_session.query(ClueDailyEdition).one().content)
    assert "SENSITIVE" not in response.text and "other@" not in response.text
    monkeypatch.setattr(directory, "_download", lambda: _page(_row(personEmail="synthetic-new@byd.com")))
    updated = client.get(PATH + "/recipients", params=PARAMS).json()["data"]
    assert updated["version"] != first["version"] and updated["managers"] != first["managers"]
    assert "@" not in str(db_session.query(ClueDailyEdition).one().content)
    for stale in (dict(revision=2), dict(publication_id="other")):
        response = client.get(PATH + "/recipients", params=PARAMS | stale)
        assert response.status_code == 409 and "@" not in response.text
    monkeypatch.setattr(report, "source_revision", lambda session, day: "replaced")
    assert client.get(PATH + "/recipients", params=PARAMS).status_code == 409
    monkeypatch.setattr(directory, "_download", lambda: b"login page sensitive")
    failed = client.get(PATH + "/recipients", params=PARAMS)
    assert failed.status_code == 503 and "sensitive" not in failed.text
    assert client.get(PATH, params={"report_date": DAY.isoformat()}).status_code == 200
