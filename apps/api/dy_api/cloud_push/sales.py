"""Half-open Beijing windows. Keep redemption events separate from order cohorts."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from .source import PRODUCTS, DataError


def cents(value):
    if not str(value).isdigit():
        raise DataError("实收金额缺失或格式有误")
    return int(value)


def receipt(order):
    # Douyin export includes platform-funded discounts, but not merchant discounts.
    parts = order.get("discounts") or []
    if not parts and order.get("discount_amount"):
        raise DataError("订单折扣缺失")
    return cents(order["receipt_amount"]) + sum(cents(d.get("platform_discount_amount", 0)) for d in parts)


def eligible(o):
    products = {str(p.get("product_id")) for p in (o.get("products") or [])}
    if products & PRODUCTS and products - PRODUCTS:
        raise DataError("混合商品订单需核实")
    if not products and str(o.get("sku_id")) in PRODUCTS and o.get("pay_time"):
        raise DataError("命中目标 SKU 但商品资料不全")
    return bool(products & PRODUCTS) and int(o.get("pay_time") or 0) > 0


def summarize(orders, records, links, stores, start, end, payment_end=None):
    deals = {
        key: row
        for key, row in orders.items()
        if start <= int(row["create_order_time"]) < end and int(row["pay_time"]) < (payment_end or end)
    }
    amounts = Counter()
    counts = Counter()
    sales = defaultdict(Counter)
    accounts = defaultdict(set)
    unresolved = Counter()
    for row in deals.values():
        sale = row.get("order_sale_info") or {}
        channel = sale.get("sale_channel") or "其他"
        money = receipt(row)
        counts[channel] += 1
        amounts[channel] += money
        code = stores.resolve(sale)
        if code == "?":
            unresolved[channel] += 1
        elif code:
            store = sales[code]
            store["orders"] += 1
            store["amount"] += money
            if channel == "直播":
                store["live"] += 1
                store["live_amount"] += money
                account = sale.get("transfer_uid") or sale.get("transfer_douyin_uid")
                if account:
                    accounts[code].add(str(account))
    active = {}
    revoked = set()
    for v in records:
        if not start <= int(v["verify_time"]) < end:
            continue
        cert = str(v["certificate_id"])
        sku = str(v["sku"]["sku_id"])
        if sku not in PRODUCTS and cert not in links:
            continue
        if str(v.get("status")) == "2" or int(v.get("cancel_time") or 0) > 0:
            revoked.add(str(v["verify_id"]))
            continue
        if str(v.get("status")) != "1":
            raise DataError("未知核销状态")
        active[str(v["verify_id"])] = v
    verified = set()
    redeemed_orders = set()
    valid = {}
    missing = 0
    for vid, v in active.items():
        if vid in revoked:
            continue
        cert = str(v["certificate_id"])
        if cert in valid:
            raise DataError("同一券出现多次有效核销")
        link = links.get(cert)
        if link:
            oid, status = link[:2]
            # A post-redemption refund affects net volume, never the cohort conversion.
            redeemed_orders.add(oid)
            if status == "301":
                if len(link) < 3 or link[2] < end:
                    continue
                status = "401"
            if status != "401":
                raise DataError("券状态和核销记录待核对")
            verified.add(oid)
        else:
            missing += 1
        amount = v["amount"]
        value = cents(amount["coupon_pay_amount"]) + cents(amount.get("platform_discount_amount", 0))
        if "platform_discount_amount" not in amount and value != cents(amount["original_amount"]) - cents(
            amount.get("merchant_ticket_amount", 0)
        ):
            raise DataError("核销补贴字段缺失且金额不一致")
        valid[cert] = value
    ranked = [
        dict(name=stores.labels[code], accounts=len(accounts[code]), **dict(r))
        for code, r in sorted(sales.items(), key=lambda pair: (-pair[1]["live"], -pair[1]["orders"], pair[0]))
    ]
    return dict(
        n=len(deals),
        amount=sum(amounts.values()),
        channels=dict(counts),
        live_amount=amounts["直播"],
        shops=len(sales),
        live_shops=sum(1 for r in ranked if r.get("live")),
        live_accounts=len(set().union(*accounts.values())),
        shop_live=sum(r.get("live", 0) for r in ranked),
        shop_live_amount=sum(r.get("live_amount", 0) for r in ranked),
        unknown=sum(unresolved.values()),
        unknown_live=unresolved["直播"],
        ranking=ranked,
        verified=len(verified) if not missing else None,
        coupons=len(valid),
        redeemed=sum(valid.values()),
        unmatched=missing,
        same=len(redeemed_orders & deals.keys()),
    )


GROUPS = {
    "168元保养": {"1834807415534650", "1836174232747016"},
    "268元保养": {"1836174558502924", "1834808062911500"},
    "喷漆": {"1859251879725066", "1842945450213424", "1859247916957723"},
    "空调养护": {"1865042571753472", "1865042831665155"},
}


def aggregate(rows, start, stop):
    counts = Counter()
    products = Counter()
    seen = set()
    amount = 0
    for o in rows:
        if not start <= int(o["create_order_time"]) < stop or not eligible(o) or int(o["pay_time"]) >= stop:
            continue
        oid = str(o["order_id"])
        if not oid or oid == "None":
            raise DataError("缺失订单编号")
        if oid in seen:
            continue
        seen.add(oid)
        amount += receipt(o)
        sale = o.get("order_sale_info") or {}
        ch = sale.get("sale_channel")
        counts[ch if ch in ("直播", "搜索", "短视频") else "其他"] += 1
        pids = {str(p.get("product_id")) for p in o["products"]}
        labels = [name for name, ids in GROUPS.items() if ids & pids]
        products[labels[0] if len(labels) == 1 else "组合商品"] += 1
    return dict(n=len(seen), amount=amount, channels=dict(counts), products=dict(products))


def report(day, orders, verified, amounts, unlinked=0, *, trend_orders=None):
    # The 7-day chart must still reconcile to each daily sales run.
    total = Counter(orders.values())
    trend_total = total if trend_orders is None else Counter(trend_orders.values())
    used = Counter(orders[k] for k in verified if k in orders)
    trend = []
    for i in reversed(range(7)):
        d = str(day - timedelta(days=i))
        if d not in amounts or not trend_total[d]:
            raise DataError(f"{d} 缺少趋势数据")
        trend.append(dict(date=d, n=trend_total[d], amount=amounts[d]))
    rates = []
    for lag in (0, 7, 30):
        end = day - timedelta(days=lag)
        start = end - timedelta(days=29)
        dates = [str(start + timedelta(days=i)) for i in range(30)]
        if any(d not in amounts for d in dates):
            raise DataError("成熟期数据不足30天")
        denom = sum(total[d] for d in dates)
        num = sum(used[d] for d in dates)
        rates.append(
            dict(
                lag=lag,
                start=str(start),
                end=str(end),
                n=denom,
                verified=num,
                rate=num / denom if denom else None,
            )
        )
    return dict(trend=trend, rates=rates, unlinked=unlinked)


def diff(last, avg):
    if not avg:
        return "暂无可比日均"
    if abs(last - avg) < 0.0001:
        return "与日均持平"
    return f"比日均{'高' if last > avg else '低'} {abs(last / avg - 1):.1%}"


def percent(row):
    return f"{row['rate']:.2%}" if row["rate"] is not None else "暂无"


def money(c):
    return f"{c / 100:,.2f}".removesuffix(".00") + "元"


def change(n, prior):
    if not prior:
        return "前日为零" if prior == 0 else "缺少对照"
    if n == prior:
        return "持平"
    return f"{'增长' if n > prior else '下降'}{abs(n - prior) / prior:.1%}"


def redemption(v):
    n = v["verified"]
    if n is None:
        return f"核销量  {v['coupons']:,} 张券（{v['unmatched']} 张待关联，订单数待核）"
    return f"核销量  {n:,} 单（{v['coupons']:,} 张券）"


def render(data):
    day = datetime.fromisoformat(data["day"])
    d = data["summary"]
    c = d["channels"]
    rate = f"{d['same'] / d['n']:.2%}（{d['same']:,}/{d['n']:,} 单）" if d["n"] else "暂无成交"
    other = d["n"] - sum(c.get(ch, 0) for ch in ("直播", "搜索", "短视频"))
    lines = [
        "精诚养车｜抖音经营日报",
        f"{day:%Y年%m月%d日}（周{'一二三四五六日'[day.weekday()]}）00:00–24:00",
        "",
        "一、成交与核销",
        f"销量  {d['n']:,} 单，较前日{change(d['n'], data['prior'])}",
        f"销售额  {money(d['amount'])}，较前日{change(d['amount'], data['prior_amount'])}",
    ]
    if data.get("analysis"):
        trend = data["analysis"]["trend"]
        avg_n = sum(r["n"] for r in trend) / 7
        avg_amount = sum(r["amount"] for r in trend) / 7
        lines.append(f"近7天日均 {avg_n:,.1f} 单、{avg_amount / 100:,.0f} 元")
        lines.append(f"销量{diff(d['n'], avg_n)}，销售额{diff(d['amount'], avg_amount)}")
    lines.extend(
        [
            redemption(d),
            f"核销额  {money(d['redeemed'])}",
            f"当日下单当日核销率  {rate}",
            "",
            "二、订单核销率",
        ]
    )
    if data.get("analysis"):
        for title, row in zip(("近30天", "满7天成熟期", "满30天成熟期"), data["analysis"]["rates"]):
            lines.append(f"{title}  {percent(row)}（{row['verified']:,}/{row['n']:,} 单）")
        lines.append("每组统计30天订单，具体日期见趋势图。")
        if data["analysis"].get("unlinked"):
            lines.append(f"另有 {data['analysis']['unlinked']} 张券待核对，以上核销率为暂估。")
    else:
        lines.append("历史数据待核")
    lines.extend(
        [
            "",
            "三、成交渠道",
            f"搜索 {c.get('搜索', 0):,} 单  ·  直播 {c.get('直播', 0):,} 单",
            f"短视频 {c.get('短视频', 0):,} 单  ·  其他 {other:,} 单",
            "",
            "四、门店账号表现",
            f"已匹配成交门店 {d['shops']} 家，其中直播成交 {d['live_shops']} 家",
            f"门店直播成交 {d['shop_live']:,} 单，实收 {money(d['shop_live_amount'])}",
        ]
    )
    if d["unknown"]:
        lines.append(f"另有 {d['unknown']} 单门店归属待核，其中直播 {d['unknown_live']} 单")
    positions = []
    if d["live_shops"]:
        lines.extend(["", "五、门店直播成交排名（最多列前五）"])
        for i, r in enumerate([r for r in d["ranking"] if r.get("live")][:5], 1):
            positions.append((len(lines), i, r))
            lines.append(f"{i}. {r['name']}  {r['live']} 单 · {money(r['live_amount'])}")
    lines.extend(
        [
            "",
            "按精诚养车9个商品统计，销售额含平台补贴。核销量含往日下单，扣除截至当日日末已完成核销后退款的券。三档订单核销率按支付批次统计。",
            f"按{data['roster']}账号表匹配。仅统计直播成交，实际开播数、时长和平台GMV待接入。",
        ]
    )
    text = "\n".join(lines)
    for limit in (32, 22, 14):
        if len(text.encode()) <= 2048:
            break
        for pos, i, r in positions:
            name = r["name"]
            if len(name) > limit:
                name = name[:5] + "…" + name[6 - limit :]
            lines[pos] = f"{i}. {name}  {r['live']} 单 · {money(r['live_amount'])}"
        text = "\n".join(lines)
    if len(text.encode()) > 2048:
        raise DataError("消息超过企微文本长度，未发送")
    return text


THRESHOLD = 50


def qualifies(current, prior):
    fields = ("n", "amount")
    if any(prior[k] <= 0 for k in fields):
        raise DataError("昨日同期基数为零或缺失，无法判断增幅，未发群")
    return all(current[k] * 100 >= prior[k] * (100 + THRESHOLD) for k in fields)


def drivers(current, prior, kind, limit):
    top = sorted(current[kind], key=lambda label: (prior[kind].get(label, 0) - current[kind][label], label))
    lines = []
    for label in top:
        n = current[kind][label]
        delta = n - prior[kind].get(label, 0)
        if delta > 0:
            lines.append(f"{label} {n:,} 单（+{delta:,}）")
    return "、".join(lines[:limit])


def render_alert(day, current, prior):
    if not qualifies(current, prior):
        return ""
    before = day - timedelta(days=1)
    n = current["n"]
    amount = current["amount"]
    return "\n".join(
        [
            "🔴 精诚养车｜抖音爆单提醒",
            f"{day:%m月%d日} 00:00–15:00，较{before:%m月%d日}同时段",
            "",
            f"销量  {n:,} 单，{change(n, prior['n'])}",
            f"昨日同期 {prior['n']:,} 单，增加 {n - prior['n']:,} 单",
            "",
            f"销售额  {money(amount)}，{change(amount, prior['amount'])}",
            f"昨日同期 {money(prior['amount'])}，增加 {money(amount - prior['amount'])}",
            "",
            "成交增量主要来自（括号内为增加的单量）",
            "渠道  " + drivers(current, prior, "channels", 2),
            "商品  " + drivers(current, prior, "products", 2),
            "",
            "请运营关注主要成交渠道，提醒门店安排直播承接和到店预约。",
        ]
    )
