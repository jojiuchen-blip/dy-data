"""Build one yesterday report from a consistent, bounded read of collected order and coupon facts."""

import re
from collections import defaultdict
from datetime import datetime, time, timedelta

from sqlalchemy import func, select, text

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


def order_cohorts(session, cutoff, observed_at):
    """Use the dashboard's paid cohort and a valid event per order, independent of daily net receipts."""
    from ..clue_task_metrics_sources import load_effective_verifications, utc
    from ..dashboard_publications.ranking_build import sold_orders
    from ..models import DimSkuProductRule as Rule, RawDouyinOrder as Order

    at = func.coalesce(Order.sale_time, Order.pay_time)
    query = sold_orders(observed_at).where(
        Order.sku_id.in_(select(Rule.sku_id).where(Rule.product_scope == "精诚养车")),
        at >= utc(cutoff - timedelta(days=60)), at < utc(cutoff),
    )
    dates, verified = {}, set()
    for batch in session.scalars(query.execution_options(yield_per=500)).partitions(500):
        ids = []
        for order in batch:
            paid = utc(order.sale_time or order.pay_time).astimezone(TZ)
            dates[order.order_id] = str(paid.date())
            ids.append(order.order_id)
        events = load_effective_verifications(session, ids, observed_through=observed_at)
        verified.update(oid for oid, rows in events.items() if any(e.verified_at < cutoff for e in rows))
    return dates, verified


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
    paid_dates, verified = order_cohorts(session, cutoff, datetime.now(TZ))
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
            if not canceled and status not in ("401", "301"):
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
    data = sales.report(yesterday.date(), paid_dates, verified, amounts, missing, trend_orders=dates)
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


def _comparison(day, seconds):
    api = Api()

    def read(d):
        start = int(datetime.combine(d, time(), TZ).timestamp())
        end = start + seconds
        return sales.aggregate(api.orders(start, end), start, end)

    return read(day), read(day - timedelta(days=1))


def surge(day):
    msg = sales.render_alert(day, *_comparison(day, 15 * 3600))
    return [msg] if msg else []


def preview_surge(now):
    stop = min(now.hour * 60 + now.minute, 15 * 60)
    if not stop:
        raise DataError("今日刚开始，暂无完整分钟可对比。")
    day = now.date()
    current, prior = _comparison(day, stop * 60)
    cut = f"{stop // 60:02d}:{stop % 60:02d}"
    partial = stop < 15 * 60
    valid = prior["n"] > 0 and prior["amount"] > 0
    hit = valid and sales.qualifies(current, prior)
    note = ("尚未到 15:00，按当前完整分钟试算，最终以 15:00 为准。" if partial else "已按 15:00 截止时间计算。")
    if hit:
        message = sales.render_alert(day, current, prior).replace("00:00–15:00", f"00:00–{cut}", 1)
        return note + "两项增幅均达到 50%。", message
    reason = "未达到双增长条件" if valid else "昨日同期基数为零，无法判断增幅"
    lines = [
        "精诚养车｜抖音销量对比",
        f"{day:%m月%d日} 00:00–{cut}，较{day-timedelta(days=1):%m月%d日}同时段",
        "",
        f"销量  {current['n']:,} 单 · 昨日同期 {prior['n']:,} 单",
        f"销售额  {sales.money(current['amount'])} · 昨日同期 {sales.money(prior['amount'])}",
    ]
    if valid:
        lines.extend(["", f"销量{sales.change(current['n'], prior['n'])}，销售额{sales.change(current['amount'], prior['amount'])}"])
    lines.extend([
        "", "触发后消息模板（示意）", "🔴 精诚养车｜抖音爆单提醒",
        f"{day:%m月%d日} 00:00–15:00，较{day-timedelta(days=1):%m月%d日}同时段",
        "", "销量  [今日销量] 单，增长[增幅]", "昨日同期 [昨日销量] 单，增加 [增量] 单",
        "", "销售额  [今日金额]，增长[增幅]", "昨日同期 [昨日金额]，增加 [增量]",
        "", "成交增量主要来自（括号内为增加的单量）", "渠道  [前两项]", "商品  [前两项]",
        "", "请运营关注主要成交渠道，提醒门店安排直播承接和到店预约。",
    ])
    return note + reason + "，当前不会推送。", "\n".join(lines)
