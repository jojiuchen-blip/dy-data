"""Do not contact WeCom or use real merchant data in this suite."""
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import json
from unittest.mock import Mock
import pytest
from openpyxl import load_workbook
from apps.worker.laike_close.source import SH, Voucher
from apps.worker.laike_close.report import Adjustment, Line, Store, Table, write_report
from apps.worker.laike_close.finance_delivery import finance_book, TABS
import scripts.monthly_finance_push as delivery


def sample(tmp_path):
    sale, store = Store("A", "同名店", "", "00025"), Store("B", "同名店")
    voucher = Voucher(3, "00123456789012345678", "084033", "005", "2026-12-03 11:00:00",
                      "2026-11-02 10:00:00", "已核销", "", "直播", "商家", "=示例",
                      "008", "示例", "套餐", "核销店", 5000, 5000, 5000, 4900, "1", "CNY", "商户")
    line = Line(voucher, "coupon", "handle", "0007", sale, store,
                Decimal("0.1"), Decimal("0.05"), "record", "直播")
    adj = Adjustment(sale, "0001", "old-coupon", 1, -100, "2026-11", "ref")
    expected = {"A": [400, 0], "B": [0, 250]}
    rates = Table(("SKU ID", "商品ID", "商品名称", "生效日", "费率状态", "推广费率", "管理费率", "规则版本"),
                  [("0007", "008", "示例", "2026-10-02", 1, 0.1, 0.05, "r1"),
                   ("0009", "009", "停用", "2026-10-05", 2, 0.2, 0.1, "r2")])
    path = tmp_path / "internal.xlsx"
    write_report(path, "2026-12", [line], [adj], expected=expected,
                 extra={"商品费率历史": rates, "内部资料": Table(("内部",), [("不应对外",)])})
    return path, expected, {3: voucher}


def test_four_sheets_and_receipt(tmp_path):
    source, expected, vouchers = sample(tmp_path)
    raw = finance_book("2026-12", "v1", source, expected, vouchers, {"coupon": "000001"}, {})
    wb = load_workbook(BytesIO(raw))
    assert tuple(wb.sheetnames) == TABS and len(TABS) == 4
    summary, detail, corrections, rates = wb.worksheets
    assert summary.max_column == 6 and summary["C2"].value == "00025"
    assert summary["E2"].value == 4 and summary["F3"].value == 2.5
    assert detail.max_column == 30 and detail["A2"].value == "00123456789012345678"
    assert detail["P2"].data_type == "s" and detail["X2"].value == "000001"
    assert detail["Z2"].value == 5 and detail["AB2"].value == 2.5
    assert corrections.max_row == 3 and rates["C2"].value == "0007"
    assert rates["D2"].value == 0.1 and rates["E2"].value == 0.05
    assert all(c.data_type != "f" for ws in wb for row in ws for c in row)
    assert all("行号" not in str(c.value) for ws in wb for c in ws[1])
    wb.close()


def test_mismatches_are_blocked(tmp_path):
    source, expected, vouchers = sample(tmp_path)
    for incorrect in ({"A": [399, 0], "B": [0, 250]}, {}):
        with pytest.raises(ValueError):
            finance_book("2026-12", "v1", source, incorrect, vouchers, {}, {})
    with pytest.raises(ValueError):
        finance_book("2026-12", "v1", source, expected, {}, {}, {})
    with pytest.raises(ValueError):
        finance_book("2027-01", "v1", source, expected, vouchers, {}, {})


def test_calendar():
    assert delivery.period(datetime(2026, 12, 31, 23, 59, tzinfo=SH)) is None
    assert delivery.period(datetime(2027, 1, 1, 0, 5, tzinfo=SH)) == "2026-12"
    assert delivery.period(datetime(2027, 2, 1, 0, 5, tzinfo=SH)) == "2027-01"
    assert delivery.period(datetime(2028, 3, 1, tzinfo=SH)) == "2028-02"


def test_official_once(tmp_path):
    document = ("a" * 64, b"PK\x03\x04test")
    sender = Mock()
    sender.upload.return_value = "temp"
    sender.send.return_value = 0
    get = Mock(side_effect=[None, document, document])
    assert delivery.deliver(tmp_path, "2026-12", "dest", get, sender) == "waiting"
    sender.upload.assert_not_called()
    assert delivery.deliver(tmp_path, "2026-12", "dest", get, sender) == "sent"
    assert delivery.deliver(tmp_path, "2026-12", "dest", get, sender) == "sent"
    assert sender.send.call_count == 1
    assert sender.upload.call_count == 1
    assert delivery.deliver(tmp_path, "2026-12", "other", get, sender) == "recipient_changed"
    assert len(list(tmp_path.rglob("*.xlsx"))) == 1


@pytest.mark.parametrize("mode", ["timeout","rejected","upload"])
def test_unknown_is_never_blindly_replayed(tmp_path, mode):
    get = Mock(return_value=("a" * 64, b"PK\x03\x04test"))
    sender = Mock()
    sender.upload.return_value = "media"
    sender.send.return_value = 0
    if mode == "timeout":
        sender.send.side_effect = TimeoutError()
    elif mode == "upload":
        sender.upload.side_effect = OSError()
    else:
        sender.send.return_value = 45009
    state = delivery.deliver(tmp_path, "2026-12", "dest", get, sender)
    assert state == ("uncertain" if mode == "timeout" else "retry")
    sender.upload.side_effect = sender.send.side_effect = None
    sender.send.return_value = 0
    state = delivery.deliver(tmp_path, "2026-12", "dest", get, sender)
    assert state == ("uncertain" if mode == "timeout" else "sent")
    assert sender.send.call_count == (2 if mode=="rejected" else 1)


def test_webhook_protocol(monkeypatch):
    posts = []
    class Fake:
        def __init__(self, *a, **kw): assert a[0] == "qyapi.weixin.qq.com"
        def request(self,method,path,body,headers): posts.append((method,path,body,headers))
        def getresponse(self):
            return type("Response", (), {"status":200,"read":lambda *a: b'{"errcode":0,"media_id":"temporary"}'})()
        def close(self): pass
    monkeypatch.setattr(delivery.http.client, "HTTPSConnection", Fake)
    bot = delivery.Bot("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="+"12345678-"+"1234-"*3+"a"*12)
    assert bot.send(bot.upload("2026-12.xlsx", b"workbook")) == 0
    assert len(posts) == 2 and "upload_media?" in posts[0][1] and "type=file" in posts[0][1]
    assert b"workbook" in posts[0][2] and b'name="media"' in posts[0][2]
    assert json.loads(posts[1][2]) == {"msgtype":"file","file":{"media_id":"temporary"}}
    with pytest.raises(ValueError):
        delivery.Bot("https://invalid.example/send?key=unknown")



def test_guard_for_partial_visibility_and_delayed_retry(tmp_path):
    bot = Mock()
    bot.upload.side_effect = OSError("offline")
    get = Mock(return_value=("a" * 64, b"PK\x03\x04verified"))
    assert delivery.deliver(tmp_path, "2026-12", "approved", get, bot) == "retry"
    get.return_value = None
    assert delivery.deliver(tmp_path, "2026-12", "approved", get, bot) == "waiting"
    bot.send.assert_not_called()
    get.return_value = ("a" * 64, b"PK\x03\x04verified")
    next(tmp_path.rglob("*.xlsx")).write_bytes(b"modified")
    with pytest.raises(ValueError, match="archive changed"):
        delivery.deliver(tmp_path, "2026-12", "approved", get, bot)
    bot.send.assert_not_called()


def test_worker_transport(monkeypatch):
    from hashlib import sha256
    data = b"PK\x03\x04test"
    run = Mock()
    monkeypatch.setattr(delivery.subprocess, "run", run)
    run.return_value.stdout = b"DY152 WAIT\n"
    monkeypatch.setattr(delivery.Path, "read_bytes", lambda self: b"# mock")
    assert delivery.read_certified("2026-12") is None
    run.return_value.stdout = b"DY152 " + b"a" * 64 + b" " + sha256(data).hexdigest().encode() + b"\n" + data
    assert delivery.read_certified("2026-12") == ("a" * 64, data)
    run.return_value.stdout += b"truncated"
    with pytest.raises(ValueError, match="report stream"):
        delivery.read_certified("2026-12")
