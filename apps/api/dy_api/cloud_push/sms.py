"""Prepare the intranet relay workbook in memory. No phone numbers in logs or files."""

import re
import time as clock
from collections import defaultdict
from datetime import datetime, time, timedelta
from io import BytesIO

from openpyxl import Workbook, load_workbook

from src.dy_data.douyin_client import CIPHER_DECRYPT_URL, ORDER_QUERY_URL

from .source import PRODUCTS, TZ, DataError


def order_window(scheduled_day, tz, campaign):
    midnight = datetime.combine(scheduled_day, time(), tzinfo=tz)
    if campaign == "order_notice":
        end = midnight + timedelta(hours=17)
        return end - timedelta(days=1), end
    start = midnight - timedelta(days=6)
    return start, start + timedelta(days=1)


def split_windows(start, end):
    result = []
    while start < end:
        stop = min(start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1), end)
        result.append((start, stop))
        start = stop
    return result


def clue_windows(now, scheduled_day=None, days_before=6):
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if scheduled_day is not None:
        today = today.replace(year=scheduled_day.year, month=scheduled_day.month, day=scheduled_day.day)
    start = today - timedelta(days=days_before)
    return [
        (start + timedelta(days=i), min(start + timedelta(days=i + 1), now - timedelta(minutes=10)))
        for i in range(days_before + 1)
        if start + timedelta(days=i) < now - timedelta(minutes=10)
    ]


def validate_page(meta, page, count, cumulative):
    if not isinstance(meta, dict):
        raise ValueError("Missing pagination metadata")
    total = int(meta["total"])
    pages = int(meta["page_total"])
    if int(meta["page_number"]) != page or int(meta["page_size"]) != 100:
        raise ValueError("Pagination mismatch")
    if total < 0 or count > 100 or cumulative > total:
        raise ValueError("Invalid pagination totals")
    last = page >= max(pages, 1)
    if count < 100 and not last:
        raise ValueError("Truncated page")
    if last and cumulative != total:
        raise ValueError("Incomplete result")
    return last


def exclusion(o):
    status = str(o.get("order_status"))
    if status not in {"201", "1", "200"}:
        return "unpaid_or_closed"
    if not o.get("pay_time"):
        return "payment_unconfirmed"
    cs = o.get("certificate", [])
    if not cs:
        return "missing_order_coupons"
    st = {str(c.get("item_status")) for c in cs}
    if "300" in st:
        return "refund_pending"
    if "301" in st:
        return "refunded_including_partial"
    if not st <= {"100", "200", "201", "400", "401"}:
        return "unknown_coupon_status"
    if not st & {"100", "200", "201"}:
        return "no_confirmed_unused_coupon"
    return None


def usable(client, oid, final=False):
    data = client._get_json(
        ORDER_QUERY_URL, {"account_id": client.credentials.account_id, "order_id": oid, "page_size": 10}
    )["data"]
    order = next((o for o in data["orders"] if str(o["order_id"]) == oid), None)
    if not order:
        if final:
            raise DataError("末次查询订单缺失")
        return False
    if exclusion(order):
        return False
    data = client.query_certificates(order_id=oid)["data"]
    certs = {
        str(c["certificate_id"]): c for c in data.get("certificates_v2") or data.get("certificates") or []
    }
    valid = False
    for item in order["certificate"]:
        if str(item["item_status"]) not in {"100", "200", "201"}:
            continue
        cert = certs.get(str(item["certificate_id"]))
        if not cert or str(cert.get("status")) != "1":
            if final:
                raise DataError("末次核验权益状态不明")
            return False
        valid |= int(cert["start_time"]) <= datetime.now(TZ).timestamp() < int(cert["expire_time"])
    return valid


def linked_phones(client, windows, eligible):
    links = defaultdict(set)
    for start, end in windows:
        unique = set()
        expected = None
        for page in range(1, 101):
            data = client.query_clues(start, end, page=page)["data"]
            meta = data["page"]
            count = int(meta["total"])
            if expected is not None and count != expected:
                raise DataError("线索总数变化")
            expected = count
            rows = data.get("clue_data", [])
            for row in rows:
                cid = str(row.get("clue_id") or "")
                if not cid or cid in unique:
                    raise DataError("线索重复或缺少编号")
                unique.add(cid)
                oid = str(row.get("order_id", ""))
                if oid in eligible and str(row.get("product_id")) in PRODUCTS and row.get("enc_telephone"):
                    links[oid].add(row["enc_telephone"])
            if validate_page(meta, page, len(rows), len(unique)):
                break
        else:
            raise DataError("线索分页超限")
    return resolve(client, links)


def resolve(client, links):
    ciphers = sorted({code for values in links.values() for code in values})
    plain = {}
    for offset in range(0, len(ciphers), 50):
        pending = ciphers[offset : offset + 50]
        for _ in range(3):
            if not pending:
                break
            result = client._post_json(
                CIPHER_DECRYPT_URL,
                {"account_id": client.credentials.account_id, "cipher_texts": pending},
                headers=client._token_headers(),
            )["data"]
            for row in result["results"]:
                key = row.get("cipher_text")
                phone = str(row.get("plain_text", ""))
                if (
                    key in pending
                    and row.get("is_success") is True
                    and re.fullmatch(r"1[3-9][0-9]{9}", phone)
                ):
                    if key in plain and plain[key] != phone:
                        raise DataError("号码匹配冲突")
                    plain[key] = phone
            pending = [key for key in pending if key not in plain]
    if ciphers and not plain:
        raise DataError("号码全部解密失败")
    phones = defaultdict(list)
    skipped = 0
    for oid, values in links.items():
        decoded = {plain.get(key) for key in values}
        if None in decoded or len(decoded) != 1:
            skipped += 1
        else:
            phones[decoded.pop()].append(oid)
    return phones, {"skipped": skipped, "unresolved": len(ciphers) - len(plain)}


def workbook(phones):
    if not phones or any(not re.fullmatch(r"1[3-9][0-9]{9}", p) for p in phones):
        raise DataError("号码列无效")
    book = Workbook()
    sheet = book.active
    sheet.title = "名单"
    sheet.column_dimensions["A"].width = 20
    for value in ["电话号码", *phones]:
        sheet.append([value])
    buffer = BytesIO()
    book.save(buffer)
    check = load_workbook(BytesIO(buffer.getvalue()), read_only=True)
    try:
        if len(check.sheetnames) != 1 or list(check.active.values) != [(v,) for v in ["电话号码", *phones]]:
            raise DataError("短信名单校验失败")
    finally:
        check.close()
    return buffer.getvalue()


def prepare(api, scheduled, campaign, seen, token):
    start, end = order_window(scheduled, TZ, campaign)
    now = datetime.now(TZ)
    if now < end:
        raise DataError("订单时间窗口尚未结束")
    eligible = set()
    for row in api.orders(int(start.timestamp()), int(end.timestamp())):
        if not start.timestamp() <= int(row["create_order_time"]) < end.timestamp():
            continue
        if not any(str(p.get("product_id")) in PRODUCTS for p in row.get("products", [])):
            continue
        if not exclusion(row) and usable(api.client, str(row["order_id"])):
            eligible.add(str(row["order_id"]))
    if campaign == "order_notice":
        until = end + timedelta(minutes=10)
        while (remaining := (until - datetime.now(TZ)).total_seconds()) > 0:
            clock.sleep(min(remaining, 20))
        windows = split_windows(start, until)
        label = "下单提醒"
    else:
        windows = clue_windows(now, scheduled)
        label = "第7天促核销"
    phones, stats = linked_phones(api.client, windows, eligible)
    checked = datetime.now(TZ)
    accepted = {}
    for phone, ids in phones.items():
        if token(phone) in seen:
            continue
        valid = [oid for oid in ids if usable(api.client, oid, final=True)]
        if valid:
            accepted[phone] = valid
    if datetime.now(TZ).date() != now.date() or (datetime.now(TZ) - checked).total_seconds() > 900:
        raise DataError("名单跨日或核验过期")
    stats.update(count=len(accepted))
    return (
        f"精诚养车_{label}_{scheduled:%Y%m%d}.xlsx",
        workbook(sorted(accepted)) if accepted else None,
        [token(phone) for phone in accepted],
        stats,
        checked,
    )


def upload(key, name, data):
    import requests

    response = requests.post(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/upload_media",
        params={"key": key, "type": "file"},
        files={"media": (name, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        timeout=45,
        allow_redirects=False,
    )
    body = response.json()
    if response.status_code != 200 or body.get("errcode") != 0 or not body.get("media_id"):
        raise DataError("企微文件上传未确认")
    return {"msgtype": "file", "file": {"media_id": body["media_id"]}}
