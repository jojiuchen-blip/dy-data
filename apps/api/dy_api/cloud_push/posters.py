"""Branded offline posters. Only approved aggregate fields enter the HTML."""

from datetime import date, datetime, timedelta
from html import escape

from .. import clue_daily
from .. import clue_daily_delivery as delivery
from .. import clue_daily_directory as directory
from ..clue_daily_poster import _assets, render_poster_png
from .config import PATHS
from .source import TZ, DataError


def layout(section, title, note, body):
    assets = _assets()
    faces = assets["css"]
    # Use just the bundled font declarations, keeping these layouts independent of V33.
    import re

    faces = "".join(re.findall(r"@font-face\s*\{[^}]*\}", faces))
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
    <style>{faces}
    *{{box-sizing:border-box}}body{{margin:0;background:#f2f3f5;color:#20232a;font:18px "Source Han Sans CN",sans-serif;padding:30px}}
    header,footer,.line{{display:flex;align-items:center;justify-content:space-between;gap:12px}}
    header{{color:#555a65;font-weight:500;border-bottom:2px solid #e1e2e5;padding-bottom:18px}}
    h1{{font:48px "Smiley Sans",sans-serif;margin:23px 0 6px}}h2{{font-size:24px;margin:0 0 16px}}
    p,footer,small{{color:#656974;font-size:16px;line-height:1.65;margin:4px 0}}
    article{{background:white;border-radius:18px;padding:23px;margin:18px 0}}
    b{{color:#ed4a03}}strong{{display:block;font-size:32px}}.tilebox{{flex:1;border-left:4px solid #fe5205;padding-left:14px}}
    .bar{{background:#ffb68f;border-radius:6px 6px 0 0;width:48px;margin:auto}}.last{{background:#fe5205}}
    .axis{{height:149px;display:flex;align-items:flex-end;position:relative;margin:8px 0 32px}}
    .axis>div{{text-align:center;flex:1;font-size:15px}}.axis span{{position:absolute;bottom:-26px;transform:translateX(-50%)}}
    .axis em{{position:relative;z-index:1;display:inline-block;background:white;padding:2px 4px;font-style:normal;font-weight:500}}
    .mean{{border-top:2px dashed #ee5a0c;width:100%;position:absolute}}
    table{{border-collapse:collapse;width:100%;table-layout:fixed;font-size:16px}}
    th{{background:#f3f4f6;color:#5f636b;font-size:15px}}td,th{{padding:12px 2px;border-bottom:1px solid #eee;text-align:center;overflow-wrap:anywhere}}
    td:first-child,th[rowspan]{{text-align:left;padding-left:6px}}
    .area-board thead tr:first-child th{{background:#e9ecf0;color:#424854;font-size:14px;padding:8px 2px}}
    .area-board thead tr:first-child th+th{{border-left:2px solid white}}
    .area-board thead tr:last-child th{{padding:7px 0;line-height:1.35}}
    .area-board tbody tr:first-child td{{font-weight:700;background:#fff5ef}}
    .area-board th[rowspan]{{padding-left:8px!important}}
    .area-board th span{{font-size:14px;color:#b53f08}}
    .area-notes{{margin-top:18px;border-top:1px solid #e9ecf0;padding-top:12px}}
    .area-notes p{{margin:7px 0 0;line-height:1.6;color:#474f5c}}
    .area-notes p b{{display:inline-block;min-width:11em;color:#20232a;font-weight:700}}
    .area-notes .scope{{font-size:14px;color:#656974;margin-top:12px}}
    .line .tilebox:nth-last-child(-n+2){{flex:1.62}}.line .tilebox small{{font-size:14px}}
    td:nth-last-child(-n+4){{white-space:nowrap;font-size:15px}}
    .row{{padding:13px 0;border-top:1px solid #eee;display:flex;justify-content:space-between;align-items:center}}
    footer{{margin-top:22px;font-size:14px}}</style></head><body>
    <header><img width="158" src="{assets["logo"]}"><span>{escape(section)}</span></header>
    <h1>{escape(title)}</h1><p>{escape(note)}</p>{body}
    <footer><span>精诚养车　/　抖音经营引擎</span><span>内部资料　请勿外传</span></footer></body></html>"""


def trend_html(day, data):
    from .sales import diff, percent

    series = data["trend"]
    body = ""
    for key, label, scale, unit in [("n", "成交单量", 1, "单"), ("amount", "销售额", 100, "元")]:
        values = [r[key] / scale for r in series]
        avg = sum(values) / 7
        factor = 115 / max(1, max(values))
        bars = "".join(
            f'<div><em>{v:,.0f}</em><div class="bar {"last" if i == 6 else ""}" style="height:{v * factor:.1f}px"></div><span>{r["date"][5:]}</span></div>'
            for i, (r, v) in enumerate(zip(series, values))
        )
        body += f'<article><div class="line"><h2>{label} · 近7天</h2><b>{diff(values[-1], avg)}</b></div><p>日均 {avg:,.1f} {unit}　·　橙色虚线为日均值</p><div class="axis">{bars}<i class="mean" style="bottom:{avg * factor:.1f}px"></i></div></article>'
    body += "<article><h2>订单核销率</h2>"
    for title, r in zip(("近30天", "满7天成熟期", "满30天成熟期"), data["rates"]):
        body += f'<div class="row"><div>{title}<br><small>支付 {r["start"]} 至 {r["end"]}</small></div><span>{r["verified"]:,} / {r["n"]:,} 单</span><strong>{percent(r)}</strong></div>'
    body += "<p>每组取连续 30 天支付的订单，截至报告日按订单去重。</p>"
    if data["unlinked"]:
        body += f"<p>另有 {data['unlinked']} 张券待核对，核销率为暂估。</p>"
    return layout(
        "经营分析　/　" + str(day),
        "抖音经营日报",
        "精诚养车商品　·　按北京时间统计至当日日末",
        body + "</article>",
    )


def rate(a, b):
    return f"{a / b:.1%}" if b else "—"


def area_html(report, path, owner, ranked):
    total = next((row for row in report["regions"] if row["region"] == path), None)
    if total is None or not owner:
        raise DataError("区域归属或负责人待核对")
    rows = [r for r in report["stores"] if r["region"] == path and r["store_id"] in ranked and r["assigned"]]
    rows.sort(key=lambda r: (ranked[r["store_id"]] or 999999, r["name"]))

    def metrics(r):
        return (
            r["assigned"],
            r["asof_followed"],
            r["asof_pending"],
            r["todo"],
            r["due_soon"],
            rate(r["numerator"], r["denominator"]),
            rate(r["cumulative"], r["denominator"]),
            rate(r["verified"], r["received"]),
            rate(r["linked_verified"], r["received"]) if "linked_verified" in r else "—",
        )

    def tr(r, label):
        return "<tr><td>" + escape(label) + "</td>" + "".join(f"<td>{v}</td>" for v in metrics(r)) + "</tr>"

    tiles = [
        ("昨日下发", total["assigned"]),
        ("有效待办", total["todo"]),
        ("24小时内到期", total["due_soon"]),
        ("线索自店核销率（考核）", metrics(total)[-2]),
        ("线索核销率", metrics(total)[-1]),
    ]
    body = (
        '<article class="line">'
        + "".join(f'<div class="tilebox"><small>{k}</small><strong>{v}</strong></div>' for k, v in tiles)
        + "</article>"
    )
    activity = date.fromisoformat(report["activity_date"])
    cohort = date.fromisoformat(report["ranking_date"])
    report_day = activity + timedelta(days=1)
    body += (
        '<article><h2>线索下发与跟进</h2><table class="area-board">'
        '<colgroup><col style="width:24%"><col span="5" style="width:7%">'
        '<col style="width:10%"><col style="width:9%"><col style="width:12%"><col style="width:10%"></colgroup>'
        '<thead><tr><th rowspan="2">门店</th>'
        f'<th colspan="3">{activity.month}月{activity.day}日下发</th><th colspan="2">当前待办</th>'
        f'<th colspan="2">{cohort.month}月{cohort.day}日下发</th><th colspan="2">近 30 天接收</th></tr>'
        '<tr><th>下发</th><th>已跟</th><th>待跟</th><th>有效<br>待办</th><th>即将<br>到期</th>'
        '<th>24小时<br>跟进率<br><span>（考核）</span></th><th>累计<br>跟进率</th>'
        '<th>线索自店<br>核销率<br><span>（考核）</span></th><th>线索<br>核销率</th></tr></thead><tbody>'
    )
    body += tr(total, "全区合计") + "".join(tr(r, r["name"]) for r in rows) + "</tbody></table>"
    if not rows:
        body += "<p>昨日无符合邮件榜单条件的门店。</p>"
    body += (
        '<div class="area-notes">'
        '<p><b>线索自店核销率（考核）</b>门店只计本店核销，区域只计接收后在本区核销。</p>'
        '<p><b>线索核销率</b>关联订单已核销就计入，不限门店或区域。</p>'
        '<p class="scope">明细仅列昨日有新分配且邮箱核对通过的门店，全区合计含所有门店。<br>'
        '待办含往日分配，“即将到期”指未来 24 小时内到期。“—”表示无样本。</p></div></article>'
    )
    stamp = datetime.fromisoformat(report["snapshot_at"]).astimezone(TZ)
    return layout(
        f'{path.split(" / ")[1]}　/　{report_day.isoformat()} 日报',
        path.split(" / ")[-1] + " · 门店线索日报",
        f"区域负责人　{owner}　　　数据截至 {stamp:%m月%d日 %H:%M}",
        body,
    )


def regional(factory, day, target):
    rows, source_date = directory.read_directory(with_names=True)
    with factory() as session:
        edition = clue_daily.latest(session, day)
        if delivery.report_blocked(session, day, edition):
            raise DataError("等待最新日报")
        report = edition.content
        if (not report.get("snapshot_at") or "metric_store_counts" not in report
                or "linked_verified" not in report["total"]):
            raise DataError("等待新版指标")
        stores = report["stores"]
        owners = directory.organization_owners(stores, rows)
        result = directory.match_recipients(
            stores, rows, source_date, report["lead_store_counts"], report["metric_store_counts"]
        )
        ranking = {r["store_id"]: r["rank"] for r in result["mail"]["ranking"]}
        revision = edition.revision
    outputs = []
    for path in PATHS[target]:
        owner = owners.get(path)
        html = area_html(report, path, owner, ranking)
        outputs.extend(
            [f"【{' · '.join(path.split(' / ')[1:])}】区域负责人　{owner}", render_poster_png(html)]
        )
    return revision, outputs
