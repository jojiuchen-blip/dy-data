"""Render the two V33 WeCom images exclusively from a frozen clue daily edition."""
from __future__ import annotations

import base64
import html
import os
from contextlib import closing
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from playwright.sync_api import Browser

WECOM_IMAGE_MAX_BYTES = 2 * 1024 * 1024
_ASSETS = Path(__file__).resolve().parent / "assets" / "jcyc"
_STATES = (("verified", "ver", "已核销"), ("open", "open", "待核销"), ("refunded", "ref", "已退款"))
_EMPTY_ORDERS = {"total": 0, "verified": 0, "open": 0, "refunded": 0}
_EMPTY_CLUES = {"leads": 0, "followed": 0}


class BrowserBusyError(RuntimeError):
    """The local renderer timed out during startup before attempting delivery."""


@lru_cache(maxsize=1)
def _assets() -> dict[str, str]:
    def encoded(filename: str) -> str:
        return base64.b64encode((_ASSETS / filename).read_bytes()).decode("ascii")

    fonts = (
        ("Smiley Sans", 400, "SmileySans-Display.woff2"),
        ("Source Han Sans CN", 400, "SourceHanSansCN-Regular.woff2"),
        ("Source Han Sans CN", 500, "SourceHanSansCN-Medium.woff2"),
        ("Source Han Sans CN", 700, "SourceHanSansCN-Bold.woff2"),
    )
    faces = "".join(
        f'@font-face {{font-family:"{family}";src:url("data:font/woff2;base64,{encoded(filename)}") '
        f'format("woff2");font-weight:{weight};font-style:normal;font-display:swap;}}\n'
        for family, weight, filename in fonts
    )
    return {
        "logo": "data:image/svg+xml;base64," + encoded("official-logo.svg"),
        "space": "data:image/svg+xml;base64," + encoded("space-ai-native-light.svg"),
        "icons": (_ASSETS / "clue-daily-icons.svg").read_text(encoding="utf-8"),
        "css": faces + (_ASSETS / "clue-daily-v33.css").read_text(encoding="utf-8"),
    }


@lru_cache(maxsize=1)
def _asset_fingerprints() -> dict[str, str]:
    """Substitute cached digests so confirmation covers all assets without copying font data."""
    return {name: sha256(value.encode("utf-8")).hexdigest() for name, value in _assets().items()}


def _number(value: int) -> str:
    return f"{int(value):,}"


def _percent(count: int, total: int) -> str:
    if not total:
        return "—"
    value = (Decimal(count) * 100 / Decimal(total)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{value}%"


def _width(count: int, total: int) -> str:
    return f"{100 * count / total:.2f}%" if total else "0%"


def _rank_change(current: int, previous: int | None) -> str:
    """Keep the same minus glyph for ties and absent comparisons, with distinct accessible labels."""
    if previous is not None and (type(previous) is not int or previous < 1):
        raise ValueError("昨日名次必须是正整数")
    delta = previous - current if previous is not None else 0
    if delta:
        direction = "up" if delta > 0 else "down"
        icon = f"arrow-{direction}"
        label = f"较昨日{'上升' if delta > 0 else '下降'}{abs(delta)}名"
    else:
        direction, icon = "flat", "minus"
        label = "较昨日持平" if previous is not None else "暂无昨日对比"
    count = str(abs(delta)) if delta else ""
    return (
        f'<span class="rank-change" data-slot="rank-change" data-direction="{direction}" '
        f'role="img" aria-label="{label}" title="{label}">'
        f'<svg class="jcyc-icon" viewBox="0 0 24 24" data-icon="{icon}" aria-hidden="true">'
        f'<use href="#icon-{icon}"></use></svg>{count}</span>'
    )


def _org_name(region: str, district: bool) -> str:
    center, separator, name = region.partition(" / ")
    center_label = html.escape(center.removesuffix("服务中心") or center)
    if district and separator:
        label = html.escape(name.removesuffix("大区") or name)
        return f'<span class="cname">{label}</span><span class="ctag-sm">{center_label}</span>'
    return f'<span class="cname">{center_label}</span>'


def _legend(style: str) -> str:
    return "".join(
        f'<span class="leg-item"><i class="sw sw-{style}-{suffix}"></i>{name}</span>'
        for _, suffix, name in _STATES
    )


def _distribution(orders: dict, style: str) -> str:
    """Display each order bucket inside center tiles or below a district bar."""
    total = orders["total"]
    segments, labels = [], []
    for key, suffix, _ in _STATES:
        count = orders[key]
        values = f'<span>{_percent(count, total)}</span><span>{_number(count)}单</span>'
        width = _width(count, total)
        if style == "bar":
            segments.append(f'<span class="seg-{suffix}" style="width:{width}"></span>')
            labels.append(f'<span class="seg-stat sn-{suffix}"><i class="seg-dot"></i>{values}</span>')
        else:
            segments.append(f'<div class="{style} is-{suffix}" style="width:{width}">{values}</div>')
    if style == "bar":
        return (
            f'<div class="seg-wrap"><div class="seg-bar" aria-hidden="true">{"".join(segments)}</div>'
            f'<div class="seg-grid">{"".join(labels)}</div></div>'
        )
    wrapper = "hero-tile-bar" if style == "htile" else "tile-bar"
    return f'<div class="{wrapper}">{"".join(segments)}</div>'


def _metrics(
    activation: dict, clues: dict, orders: dict, national: dict, *, district: bool, linked: bool, total: bool = False,
) -> str:
    activated, eligible = activation.get("activated", 0), activation.get("eligible", 0)
    activation_class = "stack-bold" if total else "stack-main"
    if not total and eligible and activated * 100 < 20 * eligible:
        activation_class += " num-low"

    followed, leads = clues["followed"], clues["leads"]
    comparison = "above"
    if total:
        comparison = "total"
    elif not leads or not national["leads"]:
        comparison = "empty"
    elif followed * national["leads"] < national["followed"] * leads:
        comparison = "below"
    marker = ""
    if national["leads"]:
        marker = f'<i class="ref-line" style="left:{_width(national["followed"], national["leads"])}"></i>'
    rates = ""
    if linked and "linked_verified" in activation:
        # The primary rate and the first segment use the same order population.
        rates = (
            '<div class="lead-rates">'
            f'<span class="lead-rate">线索核销率 <b>{_percent(orders["verified"], orders["total"])}</b></span>'
            f'<span class="local-rate">线索自店核销率 <b>{_percent(activation["verified"], activation["received"])}</b></span>'
            '</div>'
        )
    return f"""
        <td class="col-act"><div class="cell-stack">
          <span class="{activation_class}">{_percent(activated, eligible)}</span>
          <span class="stack-sub">{_number(activated)}/{_number(eligible)} 家</span>
        </div></td>
        <td class="col-follow"><div class="bar-cell">
          <div class="track" aria-hidden="true">
            <span class="bar-fill {comparison}" style="width:{_width(followed, leads)}"></span>{marker}
          </div>
          <span class="rate-val {comparison}">{_percent(followed, leads)}</span>
        </div></td>
        <td class="col-seg">{rates}{_distribution(orders, "bar" if district else "tile")}</td>"""


def _table(content: dict, *, district: bool) -> str:
    report = content["wecom_v33"]
    level = "districts" if district else "centers"
    # Archived sales-based editions keep their data, caption and comparison baseline.
    linked = report["linked_orders_30d"] if report.get("metric_scope") == 3 else None
    outcomes = linked[level] if linked is not None else report[f"orders_30d_{level}"]
    heading = "全部线索关联订单的去向分布" if linked is not None else "全部订单去向分布"
    ranks = report["ranks"][level]
    previous = report.get("previous_ranks", {}).get(level, {})
    by_region = {row["region"]: row for row in content[level] if row.get("region")}
    rows = []
    # Ranks and comparison keys belong to the edition. Never sort on rounded percentages or short names.
    for region, rank in sorted(ranks.items(), key=lambda item: item[1]):
        if type(rank) is not int or rank < 1:
            raise ValueError("当前名次必须是正整数")
        orders = outcomes.get(region, _EMPTY_ORDERS)
        clues = report[level].get(region, _EMPTY_CLUES)
        cells = _metrics(by_region.get(region, {}), clues, orders, report["total"],
                         district=district, linked=linked is not None)
        rows.append(f"""<tr>
          <th scope="row" class="col-c1"><div class="rank-row">
            <span class="rank">{rank:02d}</span>
            <div class="c1-id">{_org_name(region, district)}</div>
            {_rank_change(rank, previous.get(region))}
            <div class="c1-sub">共 {_number(orders["total"])} 单</div>
          </div></th>{cells}
        </tr>""")

    footer = ""
    if not district:
        orders = linked["total"] if linked is not None else report["orders_30d"]
        clues = report["total"]
        cells = _metrics(content["total"], clues, orders, clues, district=False, linked=linked is not None, total=True)
        footer = f"""<tfoot><tr>
          <th scope="row" class="col-c1">
            <div class="c1-id"><span class="total-label">全国合计</span></div>
            <div class="c1-sub">共 {_number(orders["total"])} 单</div>
          </th>{cells}
        </tr></tfoot>"""
    table_class = "data-table t-uni t-uni-dist" if district else "data-table t-uni"
    if len(ranks) > 99 or any(value > 99 for value in previous.values()):
        table_class += " wide-ranks"
    cols = "".join(f'<col class="w-u{index}{"-d" if district else ""}">' for index in range(1, 5))
    number, color, label = ("02", "sky", "大区") if district else ("01", "peach", "中心")
    return f"""<section class="section-card" data-component="comparison-table">
    <div class="sec-head">
      <div class="sec-title-wrap"><span class="badge badge--{color}">{number}</span>
        <h2 data-slot="table-title">各{label}近 30 天经营表现</h2></div>
      <div class="sec-legend" aria-label="线索跟进率低于全国">
        <span class="leg-item"><i class="sw sw-alert" aria-hidden="true"></i>低于全国</span>
      </div>
    </div>
    <div class="table-wrap"><table class="{table_class}">
      <colgroup>{cols}</colgroup>
      <thead data-slot="columns"><tr>
        <th scope="col" class="ta-left">{"大区 · 中心" if district else "服务中心"}</th>
        <th scope="col" class="th-act-col">账号激活率</th>
        <th scope="col" class="th-follow">近30天线索跟进率</th>
        <th scope="col" class="th-seg"><div class="th-seg-flex"><span>{heading}</span>
          <span class="th-seg-legend">{_legend("bar" if district else "tile")}</span></div></th>
      </tr></thead>
      <tbody data-slot="rows">{"".join(rows)}</tbody>{footer}
    </table></div>
  </section>"""


def _summary(content: dict, cut: str, *, district: bool) -> str:
    report = content["wecom_v33"]
    orders, clues, daily = report["orders_30d"], report["total"], content["total"]
    if district:
        return f"""<section class="bench-card">
    <div class="bench-item"><span class="bench-label">全国订单核销率</span><strong class="bench-val">{_percent(orders["verified"], orders["total"])}</strong></div>
    <span class="bench-sep"></span>
    <div class="bench-item"><span class="bench-label">待核销订单</span><strong class="bench-val is-flame">{_number(orders["open"])}</strong></div>
    <span class="bench-sep"></span>
    <div class="bench-item"><span class="bench-label">近 30 天线索跟进率</span><strong class="bench-val">{_percent(clues["followed"], clues["leads"])}</strong></div>
    <span class="bench-sep"></span>
    <div class="bench-item"><span class="bench-label">账号激活率</span><strong class="bench-val">{_percent(daily["activated"], daily["eligible"])}</strong></div>
  </section>"""
    return f"""<section class="kpi-grid" data-component="metric-grid">
    <div class="kpi-bubble">
      <div class="icon-dot icon-dot--mint"><svg class="jcyc-icon" data-icon="cup-star" viewBox="0 0 24 24" aria-hidden="true"><use href="#icon-cup-star"></use></svg></div>
      <div class="kpi-meta">
        <b data-slot="metric-value" class="kpi-val">{_percent(orders["verified"], orders["total"])}</b>
        <strong class="kpi-label" data-slot="metric-label">近 30 天订单核销率</strong>
        <span class="kpi-sub" data-slot="metric-context">已核 {_number(orders["verified"])} / {_number(orders["total"])} 单</span>
      </div>
    </div>
    <div class="kpi-bubble">
      <div class="icon-dot icon-dot--peach"><svg class="jcyc-icon" data-icon="target" viewBox="0 0 24 24" aria-hidden="true"><use href="#icon-target"></use></svg></div>
      <div class="kpi-meta">
        <b data-slot="metric-value" class="kpi-val is-flame">{_number(orders["open"])}<span class="kpi-unit">单</span></b>
        <strong class="kpi-label" data-slot="metric-label">待核销订单量</strong>
        <span class="kpi-sub" data-slot="metric-context">占 {_percent(orders["open"], orders["total"])} · 有效期内</span>
      </div>
    </div>
    <div class="kpi-bubble">
      <div class="icon-dot icon-dot--sky"><svg class="jcyc-icon" data-icon="graph-up" viewBox="0 0 24 24" aria-hidden="true"><use href="#icon-graph-up"></use></svg></div>
      <div class="kpi-meta">
        <b data-slot="metric-value" class="kpi-val">{_percent(clues["followed"], clues["leads"])}</b>
        <strong class="kpi-label" data-slot="metric-label">近 30 天线索跟进率</strong>
        <span class="kpi-sub" data-slot="metric-context">已跟 {_number(clues["followed"])} / {_number(clues["leads"])} 条</span>
      </div>
    </div>
  </section>

  <section class="pool-card">
    <div class="pool-well">
      <div class="pool-head">
        <span class="pool-title">近 30 天全部已支付订单去向（共 {_number(orders["total"])} 单，含当日核销）</span>
        <span class="pool-legend-top">
          {_legend("tile")}
        </span>
      </div>
      {_distribution(orders, "htile")}
    </div>
    <div class="sub-pills">
      <div class="sub-pill"><span class="sub-pill-l">门店账号激活率</span><span class="sub-pill-r"><b class="sub-pill-val">{_percent(daily["activated"], daily["eligible"])}</b><span class="sub-pill-note">{_number(daily["activated"])} / {_number(daily["eligible"])} 家</span></span></div>
      <div class="sub-pill"><span class="sub-pill-l">昨日下发承接</span><span class="sub-pill-r"><b class="sub-pill-val">{_number(daily["assigned"])}</b><span class="sub-pill-note">截至 {cut} 已跟 {_number(daily["asof_followed"])} 条</span></span></div>
    </div>
  </section>"""


def _notes(content: dict, snapshot: datetime, window: str, *, district: bool) -> str:
    report = content["wecom_v33"]
    if report.get("metric_scope") == 3:
        scope = "大区" if district else "中心"
        end = date.fromisoformat(report["window_end"])
        return (
            f'<div><b>口径说明</b>　按近 30 天正式分到各{scope}的线索关联订单统计去向，'
            f'同一{scope}内按订单去重。绿色已核销部分的占比即线索核销率，不限核销地点，按该比例降序排名。线索自店核销率只计接收后在本{scope}内的有效核销。</div>'
            f'<div><b>数据范围</b>　分配截至 {end.month}月{end.day}日，订单状态、跟进与激活截至 '
            f'{snapshot.month}月{snapshot.day}日 {snapshot:%H:%M}。跟进率低于全国时标红，激活率低于 20% 时标红。</div>'
        )
    if district:
        count = len(report["ranks"]["districts"])
        clues = report["total"]
        rate = _percent(clues["followed"], clues["leads"])
        return (
            f'<div><b>口径说明</b>　与图 1（中心总览）统计口径一致，按订单核销率降序展示全部 {count} 个大区。'
            f'跟进率低于全国（{rate}）时标红。账号激活率低于 20% 时以红色底纹提示。</div>'
        )

    unmatched = []
    orders = report.get("orders_30d_unmapped", {}).get("total", 0)
    stores = sum(row["eligible"] for row in content["centers"] if not row.get("region"))
    if orders:
        unmatched.append(f"{_number(orders)} 单近 30 天订单")
    if stores:
        unmatched.append(f"{_number(stores)} 家门店")
    note = f"。{'、'.join(unmatched)}归属待核" if unmatched else ""
    end = date.fromisoformat(report["window_end"])
    return (
        f'<div><b>口径说明</b>　按订单核销率降序。近 30 天（{window}）按下单日和销售归属统计精诚养车订单'
        '，跨店、跨期核销均计入销售方。'
        '线索跟进率按辖区内订单去重，统计累计有效跟进覆盖率。</div>'
        f'<div><b>数据范围</b>　订单截至 {end.month}月{end.day}日，跟进与激活截至 '
        f'{snapshot.month}月{snapshot.day}日 {snapshot:%H:%M}{note}。各大区明细见附图。</div>'
    )


def render_wecom_html(
    content: dict,
    *,
    revision: int,
    report_date: date,
    target: str,
    correction: bool,
    part: int,
    fingerprint: bool = False,
) -> str:
    """Return the self-contained center overview (1) or district breakdown (2) for one edition."""
    if part not in (1, 2) or target not in ("test", "live"):
        raise ValueError("企微日报图片序号或发送目标无效")
    if not content.get("snapshot_at"):
        raise ValueError("企微日报缺少数据快照时间")
    snapshot = datetime.fromisoformat(content["snapshot_at"])
    if snapshot.tzinfo is None:
        raise ValueError("企微日报数据快照时间缺少时区")
    snapshot = snapshot.astimezone(ZoneInfo("Asia/Shanghai"))
    cut, date_dot = snapshot.strftime("%H:%M"), snapshot.strftime("%Y.%m.%d")
    week = "星期" + "一二三四五六日"[snapshot.weekday()]
    report = content["wecom_v33"]
    start, end = date.fromisoformat(report["window_start"]), date.fromisoformat(report["window_end"])
    window = f"{start:%m.%d}–{end:%m.%d}"
    district = part == 2
    if district:
        name, color = "大区明细", "sky"
        tag = f'全部 {len(report["ranks"]["districts"])} 个大区'
        scope = "按线索核销率降序" if report.get("metric_scope") == 3 else "按订单核销率降序"
    else:
        name, color = "中心总览", "peach"
        tag, scope = "近 30 天滚动", f'全国 {len(report["ranks"]["centers"])} 个服务中心'
    mode = ("【试发】" if target == "test" else "") + ("【更正】" if correction else "")
    assets = _asset_fingerprints() if fingerprint else _assets()
    return f"""<!doctype html>
<html lang="zh-CN" data-template="report" data-theme-style="breezy"
      data-report-date="{report_date.isoformat()}" data-revision="{int(revision)}">
<head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{mode}精诚养车 · 抖音线索经营日报（{name}）｜ {date_dot}</title><style>{assets["css"]}</style></head>
<body>{assets["icons"]}<div class="canvas"><div class="sheet">
  <header class="topbar-pill report-fixed-chrome" data-component="report-fixed-chrome" data-report-fixed-top>
    <div class="topbar-left"><span class="topbar-dot"></span>
      <span class="topbar-title" data-slot="fixed-title">抖音经营引擎 · 抖音线索经营日报</span></div>
    <div class="topbar-right">
      <span class="topbar-date">{date_dot} {week}</span>
      <span class="topbar-logo" data-brand-logo><img src="{assets["logo"]}" alt="精诚养车"></span>
    </div>
  </header>

  <section class="masthead-card report-masthead" data-component="report-masthead">
    <div class="masthead-left" data-report-subject>
      <span class="badge badge--{color}">{mode}{name} · {tag}</span>
      <h1 data-slot="title">抖音线索经营日报</h1>
      <div class="masthead-sub"><span>统计周期 {window}</span><span class="sep">·</span>
        <span>{scope}</span><span class="sep">·</span><span>数据截至 {cut}</span></div>
    </div>
    <div class="hero-pill-cta"><span class="hero-pill-dot"></span>
      <span>{"全国" if district else "当前"}待核销 <b>{_number(report["orders_30d"]["open"])} 单</b></span></div>
  </section>

  {_summary(content, cut, district=district)}
  {_table(content, district=district)}

  <aside class="note-card">
    <div><b>排名变化</b>　箭头表示较昨日升降的名次，短横线表示持平或暂无昨日对比。</div>
    {_notes(content, snapshot, window, district=district)}
  </aside>

  <footer class="breezy-footer" data-report-fixed-bottom>
    <div class="bf-left"><span class="bf-conf" data-confidentiality="internal" data-slot="confidentiality">内部</span>
      <span data-slot="footer-version">图 {part} / 2 · {name}</span></div>
    <div class="bf-space" data-component="space-attribution" data-surface="light">
      <img src="{assets["space"]}" alt="Powered by SPACE AI Native"></div>
    <div class="bf-right" data-slot="footer-time">数据快照 {date_dot} {cut}</div>
  </footer>
</div></div></body></html>"""


# Evaluated by Playwright only. The static report itself has no script execution or network access.
_LAYOUT_CHECK = """async () => {
    await document.fonts.ready;
    if ([...document.fonts].some(font => font.status === 'error') ||
        [...document.images].some(image => !image.complete || !image.naturalWidth) ||
        [...document.querySelectorAll('.jcyc-icon use')].some(use =>
            use.ownerSVGElement.getBoundingClientRect().width && !use.getBBox().width)) {
        return '企微日报字体或图标加载失败';
    }
    const selectors = 'th,td,.sheet,.topbar-pill,.masthead-card,.kpi-meta,.kpi-bubble,.kpi-val,.sub-pill,' +
        '.pool-head,.bench-card,.sec-head,.table-wrap,.rank-row,.rank-change,.c1-id,.c1-sub,.cell-stack,' +
        '.bar-cell,.th-seg-flex,.lead-rates,.tile,.htile,.seg-grid,.breezy-footer';
    const clipped = [...document.querySelectorAll(selectors)].some(el =>
        el.clientWidth && (el.scrollWidth > el.clientWidth + 1 ||
            (getComputedStyle(el).overflowY === 'hidden' && el.scrollHeight > el.clientHeight + 1)));
    if (clipped || document.documentElement.scrollWidth > innerWidth) return '企微日报排版溢出';
    for (const row of document.querySelectorAll('tbody tr')) {
        const stats = [...row.querySelectorAll('.seg-stat')].map(el => el.getBoundingClientRect());
        if (stats.some((rect, i) => i && stats[i-1].right + 1 > rect.left)) return '企微日报订单数重叠';
    }
    return '';
}"""


def _screenshot(browser: Browser, html_doc: str) -> bytes:
    for scale in (2, 1.75, 1.5, 1.25, 1):
        with closing(browser.new_context(
            viewport={"width": 820, "height": 1200}, device_scale_factor=scale,
            offline=True, java_script_enabled=False, service_workers="block", locale="zh-CN",
        )) as context:
            page = context.new_page()
            page.set_content(html_doc, wait_until="load", timeout=15000)
            error = page.evaluate(_LAYOUT_CHECK)
            if error:
                raise RuntimeError(error)
            png = page.screenshot(type="png", full_page=True, timeout=15000)
            if 0 < len(png) <= WECOM_IMAGE_MAX_BYTES:
                return png
    raise RuntimeError("企微日报图片无法满足 2 MiB 大小限制")


def render_poster_png(html_doc: str) -> bytes:
    """Launch an ephemeral, offline browser without sharing the collector's profile or lock."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

    # Never pass database or robot credentials to the browser process.
    allowed = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TEMP", "TMP", "TMPDIR",
               "SYSTEMROOT", "WINDIR", "USERPROFILE", "LOCALAPPDATA")
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(
                headless=True, timeout=20000,
                executable_path=os.getenv("DY_CLUE_DAILY_CHROMIUM_PATH") or None,
                env={name: os.environ[name] for name in allowed if name in os.environ},
            )
        except PlaywrightTimeoutError as error:
            raise BrowserBusyError("日报浏览器启动超时，稍后自动重试") from error
        with closing(browser):
            return _screenshot(browser, html_doc)
