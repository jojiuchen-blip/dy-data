"""Build one yesterday report from a consistent, bounded read of collected order and coupon facts."""

import re
from collections import defaultdict
from datetime import datetime, time, timedelta

from sqlalchemy import select, text

from ..models import DimStore
from ..models import DimStorePoiMapping as Poi
from ..models import RawAwemeBinding as Binding
from . import sales
from .posters import render_poster_png, trend_html
from .source import PRODUCTS, TZ, Api, DataError


class Stores:
    def __init__(self, session):
        self.names = defaultdict(set)
        self.ids = defaultdict(set)
        self.labels = {}
        # Previously confirmed headquarters and regional aliases. Never rank them as stores.
        self.regional = {
            "比亚迪汽车销售有限公司",
            "比亚迪汽车直营用品服务中心",
            "精诚养车——比亚迪服务于全品牌",
            "比亚迪汽车售后官方旗舰店",
            "比亚迪临沂|汽车售后服务中心",
            "比亚迪新港成都售后服务中心",
            "比亚迪北方华鹏售后中心",
        }
        stores = dict(session.execute(select(Poi.poi_id, Poi.store_id)).all())
        names = dict(session.execute(select(DimStore.store_id, DimStore.store_name)).all())
        for row in session.execute(
            select(
                Binding.douyin_id,
                Binding.douyin_nickname,
                Binding.poi_id,
                Binding.raw_payload["账号类型"].as_string(),
                Binding.raw_payload["账户类型"].as_string(),
                Binding.raw_payload["account_type"].as_string(),
            ).where(Binding.binding_status == "认证成功")
        ):
            handle, name, poi, *kinds = row
            if "子机构区域号" in kinds:
                self.regional.add(name)
                continue
            store = stores.get(poi)
            if not store or store not in names or not set(kinds) & {"个人号", "子机构门店号"}:
                continue
            self.labels[store] = re.sub(r"[\s@<>]+", "", names[store])[:48]
            if handle:
                self.ids[handle].add(store)
            if name:
                self.names[name].add(store)
        if not self.labels:
            raise DataError("门店账号表为空")

    def resolve(self, sale):
        name = str(sale.get("transfer_nickName") or sale.get("transfer_nickname") or "").strip()
        handle = str(sale.get("transfer_douyin_uid") or "").strip()
        if name in self.regional or sale.get("sale_role") in ("达人", "职人"):
            return None
        if sale.get("sale_role") != "商家":
            return "?"
        codes = self.ids.get(handle) or self.names.get(name, set())
        return next(iter(codes)) if len(codes) == 1 else "?"


ORDER_SQL = """
select order_id, create_order_time, pay_time, raw_payload->'products' products,
raw_payload->>'receipt_amount' receipt_amount, raw_payload->'discounts' discounts,
raw_payload->'discount_amount' discount_amount,
case when create_order_time>=:yesterday then raw_payload->'order_sale_info' end order_sale_info
from raw_douyin_orders
where create_order_time>=:start and create_order_time<:cut and pay_time<:cut
and (raw_payload->'products'->0->>'product_id'=any(:products) or sku_id=any(:products))
"""
VERIFY_SQL = """
select v.verify_id,v.coupon_id,v.verify_time,v.raw_payload->>'status' status,
v.raw_payload->'amount' amount,v.raw_payload->'sku'->>'sku_id' sku_id,
v.cancel_time,c.order_id,c.raw_payload->>'item_status' item_status,c.coupon_refund_time
from raw_douyin_verify_records v
left join raw_douyin_order_coupons c using(coupon_id)
where v.verify_time>=:start and v.verify_time<:cut
and (v.raw_payload->'sku'->>'sku_id'=any(:products) or v.sku_id=any(:products))
"""


REFUNDS_SQL = """
select r.order_id,d->>'certificate_id' as coupon_id,r.refund_completed_at,
       d->>'complete_time' as completed
from raw_douyin_refund_records r
cross join lateral jsonb_array_elements(
    case when jsonb_typeof(r.raw_payload::jsonb->'refund_info_list')='array'
         then r.raw_payload::jsonb->'refund_info_list' else '[]'::jsonb end
) d
where r.normalized_refund_status=2 and r.refund_completed_at>=:start and r.refund_completed_at<:cut
and d->>'refund_status'='500' and d->>'certificate_id' is not null
"""


def successful_refunds(rows, cutoff):
    # A coupon can still appear redeemed after a completed after-sale.
    # Require the same order AND certificate. Other vouchers may be unused or refunded.
    result = defaultdict(list)
    for row in rows:
        completed = row["refund_completed_at"]
        if row["completed"] not in (None, "", "0"):
            stamp = int(row["completed"])
            completed = datetime.fromtimestamp(stamp / (1000 if stamp >= 10**12 else 1), TZ)
        if completed and completed < cutoff:
            result[(row["order_id"], row["coupon_id"])].append(completed)
    return result


def after_redemption(refunds, row):
    times = refunds.get((row["order_id"], row["coupon_id"]), ())
    return min((stamp for stamp in times if stamp >= row["verify_time"]), default=None)


def snapshot(session, day, api=None):
    cutoff = datetime.combine(day, time(), TZ)
    yesterday = cutoff - timedelta(days=1)
    t, b = int(yesterday.timestamp()), int(cutoff.timestamp())
    params = dict(
        start=cutoff - timedelta(days=60), cut=cutoff, yesterday=yesterday, products=sorted(PRODUCTS)
    )
    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    session.execute(text("SET LOCAL statement_timeout = '60s'"))
    stores = Stores(session)
    dates, latest, amounts = {}, {}, defaultdict(int)
    prior = 0
    for row in session.execute(text(ORDER_SQL), params, execution_options={"yield_per": 1000}).mappings():
        created = row["create_order_time"].astimezone(TZ)
        if row["pay_time"].astimezone(TZ).date() != created.date():
            continue
        item = dict(
            row, create_order_time=int(created.timestamp()), pay_time=int(row["pay_time"].timestamp())
        )
        if not sales.eligible(item):
            raise DataError("销售商品明细缺失")
        key = str(created.date())
        dates[row["order_id"]] = key
        amounts[key] += sales.receipt(item)
        if created >= yesterday:
            latest[row["order_id"]] = item
        elif created >= yesterday - timedelta(days=1):
            prior += 1
    verified, excluded = set(), set()
    links, events = {}, []
    missing = 0
    records = session.execute(text(VERIFY_SQL), params).mappings().all()
    refunds = successful_refunds(session.execute(text(REFUNDS_SQL), params).mappings(), cutoff)
    session.rollback()
    stale = {
        v["order_id"]
        for v in records
        if v["order_id"] and v["status"] == "1" and v["item_status"] not in ("301", "401")
    }
    if len(stale) > 60:
        raise DataError("券状态等待同步")
    refreshed = {}
    if stale:
        from src.dy_data.douyin_client import ORDER_QUERY_URL

        client = (api or Api()).client
        for oid in stale:
            details = client._get_json(
                ORDER_QUERY_URL,
                {"account_id": client.credentials.account_id, "order_id": oid, "page_size": 10},
            )["data"]
            for order in details["orders"]:
                if str(order["order_id"]) == oid:
                    for coupon in order.get("certificate") or []:
                        refunded = int(coupon.get("refund_time") or 0)
                        refreshed[str(coupon["certificate_id"])] = (
                            str(coupon["item_status"]),
                            datetime.fromtimestamp(refunded, TZ) if refunded else None,
                        )
    for v in records:
        oid = v["order_id"]
        cid = v["coupon_id"]
        status, refund = refreshed.get(cid, (v["item_status"], v["coupon_refund_time"]))
        if (completed := after_redemption(refunds, v)) is not None:
            status, refund = "301", completed
        if v["status"] not in ("1", "2"):
            raise DataError("核销状态未知")
        canceled = v["status"] == "2" or v["cancel_time"] is not None
        if not oid:
            missing += 1
        else:
            links[cid] = (oid, status, int(refund.timestamp()) if refund else 0)
            if canceled or (status == "301" and (not refund or refund < cutoff)):
                excluded.add(oid)
            elif status in ("401", "301"):
                verified.add(oid)
            else:
                missing += 1
        if v["verify_time"] >= yesterday:
            events.append(
                dict(
                    verify_id=v["verify_id"],
                    certificate_id=cid,
                    status=v["status"],
                    sku={"sku_id": v["sku_id"]},
                    amount=v["amount"],
                    verify_time=int(v["verify_time"].timestamp()),
                    cancel_time=int(canceled),
                )
            )
    if not latest or not events or not prior:
        raise DataError("缺少订单或核销")
    summary = sales.summarize(latest, events, links, stores, t, b)
    data = sales.report(yesterday.date(), dates, verified - excluded, amounts, missing)
    if (summary["n"], summary["amount"]) != (data["trend"][-1]["n"], data["trend"][-1]["amount"]):
        raise DataError("图文数据不一致")
    return dict(
        _event_count=len({v["certificate_id"] for v in events if not v["cancel_time"]}),
        day=str(yesterday.date()),
        roster="经营引擎认证",
        summary=summary,
        prior=prior,
        prior_amount=data["trend"][-2]["amount"],
        analysis=data,
    )


def daily(factory, day):
    api = Api()
    with factory() as session:
        snap = snapshot(session, day, api)
    # Guard against the morning batch still being incomplete.
    a = datetime.combine(day - timedelta(days=1), time(), TZ)
    start = int(a.timestamp())
    check = sales.aggregate(api.orders(start, start + 86400), start, start + 86400)
    if any(check[k] != snap["summary"][k] for k in ("n", "amount")):
        raise DataError("日批订单待同步")
    # Do not report fewer coupons because the nightly verification sync was partial.
    ids = {
        str(v["certificate_id"])
        for v in api.verifications(start, start + 86400)
        if start <= int(v["verify_time"]) < start + 86400
        and str(v["sku"]["sku_id"]) in PRODUCTS
        and str(v["status"]) == "1"
        and not int(v.get("cancel_time") or 0)
    }
    if len(ids) != snap.pop("_event_count"):
        raise DataError("核销日批待同步")
    return [sales.render(snap), render_poster_png(trend_html(snap["day"], snap["analysis"]))]


def surge(day):
    api = Api()

    def read(d):
        start = int(datetime.combine(d, time(), TZ).timestamp())
        end = start + 15 * 3600
        return sales.aggregate(api.orders(start, end), start, end)

    msg = sales.render_alert(day, read(day), read(day - timedelta(days=1)))
    return [msg] if msg else []
