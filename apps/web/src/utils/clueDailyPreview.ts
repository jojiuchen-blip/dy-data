import tokens from "../design-tokens.css?inline";
import { reportDocument } from "./clueDailyBrand";
import type { DailyRecipients, DailyReport } from "../types/clueDaily";
import { escapeMailText as escape, type mailBody, mailStoreNames, mailSubject, rate } from "./clueDailyMail";
import { formatInteger as count, formatPercent } from "./format";

type Coverage = Pick<DailyRecipients, "matched" | "issues" | "affected_leads"> & {
  addresses: number;
  managers: number;
};

function coverageNote(report: DailyReport, coverage: Coverage | null) {
  if (!coverage) return "<aside>暂时无法核对收件范围。请回到后台刷新总表，确认名单后再发送。</aside>";
  if (!coverage.issues.length) return "";
  const names = mailStoreNames(report.stores);
  const gaps = coverage.issues.map(issue =>
    `<li><span>${escape(names.get(issue.store_id) ?? "门店待核对")}</span><b>${count(issue.lead_count)} 条</b></li>`);
  return `<details><summary>${count(gaps.length)} 家门店未覆盖，涉及 ${count(coverage.affected_leads)} 条线索</summary>
    <p>${coverage.matched ? "未覆盖门店不进入跟进榜和密送名单。区域激活统计覆盖全部有效门店。" : "暂无可用收件人，请先核对总表。"}跨店转派的线索在合计中只算一次。</p>
    <ul>${gaps.join("")}</ul></details>`;
}

function metric(label: string, value: string, detail: string) {
  return `<div><dt>${escape(label)}</dt><dd>${escape(value)}</dd><dd>${escape(detail)}</dd></div>`;
}

// Portable, script-free document. The operator's checks never enter the MIME body.
export function mailPreviewDocument(day: string, report: DailyReport, coverage: Coverage | null,
  mail: ReturnType<typeof mailBody> | null, dark: boolean) {
  const total = mail?.total;
  const stores = report.stores.filter(store => store.assigned > 0).length;
  const subject = escape(mailSubject(report));
  if (report.snapshot_at && mail && coverage) {
    const review = `<details><summary><strong>发送前核对</strong>　门店邮箱覆盖率 ${formatPercent(coverage.matched / stores)}　·　` +
      `已覆盖 ${count(coverage.matched)} / ${count(stores)} 家　·　密送 ${count(coverage.addresses)} 个地址</summary>` +
      `<p>仅供内部核对，请勿转发。门店 ${count(coverage.matched)} 个地址，管理人员 ${count(coverage.managers)} 个地址。` +
      `<a href="#end">核对末尾</a></p></details>` + coverageNote(report, coverage);
    return reportDocument("发送前核对 · " + subject, report.revision, escape(day), mail.html, review);
  }
  return `<!doctype html>
<html lang="zh-CN" data-theme="${dark ? "dark" : "light"}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>发送前核对 · ${subject}</title>
<style>${tokens}</style>
<style>
* { box-sizing: border-box }
body { margin: 0; font-size: var(--font-size-body); line-height: 1.6; font-variant-numeric: tabular-nums; overflow-wrap: anywhere }
main { max-width: ${report.snapshot_at ? "74rem" : "60rem"}; margin: auto; padding: var(--space-16) var(--space-12) }
header, nav, footer, li { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--space-4) }
header, nav, footer, dt, dd + dd, details p { color: var(--muted); font-size: var(--font-size-table) }
header b { color: var(--brand-orange-ink); background: var(--brand-orange-soft); border-radius: var(--radius-sm); padding: var(--space-2) var(--space-4) }
h1, h2, dl, dd, ul, p { margin: 0 }
h1 { color: var(--ink); font-size: var(--font-size-mobile-page-title); line-height: 1.35 }
dl { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: var(--space-8); margin-block: var(--space-10) }
dd:first-of-type { font-size: var(--font-size-mobile-page-title); font-weight: var(--font-weight-title) }
main > details, aside { background: var(--amber-soft); color: var(--amber); padding: var(--space-6) var(--space-8); border-radius: var(--radius-lg); margin-bottom: var(--space-8) }
summary { cursor: pointer; font-weight: var(--font-weight-label) }
details p { margin-top: var(--space-4); color: inherit }
ul { padding: 0; max-height: 15rem; overflow: auto }
li { flex-wrap: nowrap; padding-top: var(--space-3) }
li b { flex-shrink: 0 }
a { color: var(--blue); text-underline-offset: .2em }
article { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-card); padding: var(--space-12); margin-block: var(--space-5) }
h2 { font-size: var(--font-size-subtitle); line-height: 1.5; padding-bottom: var(--space-8); border-bottom: 1px solid var(--line); text-wrap: balance }
article p { margin-top: var(--space-8); break-inside: avoid; text-wrap: pretty }
article p + div { margin-top: var(--space-8) }
article table { font-variant-numeric: tabular-nums }
article tbody tr { background: var(--surface); color: var(--ink); break-inside: avoid }
article tbody tr:nth-child(even) { background: var(--surface-muted) }
article td small { color: var(--muted); font-size: var(--font-size-caption) }
article td:last-child strong { color: var(--danger) !important }
article td:not(:nth-child(2)):not([colspan]) { white-space: nowrap }
article th:first-child, article td:first-child { position: sticky; left: 0; background: inherit }
article thead th { background: var(--surface-muted) !important; color: var(--ink); z-index: 1; border-bottom: 1px solid var(--line) }
article thead th:first-child { z-index: 2 }
@media (min-width: ${report.snapshot_at ? "71rem" : "54rem"}) {
  article p + div, article .dy149-grid > div { overflow: visible !important }
}
@media (max-width: 42rem) {
  main, article { padding: var(--space-8) }
  dl { grid-template-columns: repeat(2,minmax(0,1fr)) }
  h2 { font-size: var(--font-size-control) }
}
</style>
</head>
<body>
<main id="top">
<header><h1>发送前核对</h1><span>发报日 ${escape(day)} · V${count(report.revision)}</span><b>仅供内部核对，请勿转发</b></header>
<dl>
${metric("门店邮箱覆盖率", coverage && stores ? formatPercent(coverage.matched / stores) : "待核对",
    coverage ? "已覆盖 " + count(coverage.matched) + " / " + count(stores) + " 家" : "昨日有新分配 " + count(stores) + " 家")}
${metric("密送地址", coverage ? count(coverage.addresses) + " 个" : "待核对",
    coverage ? "门店 " + count(coverage.matched) + " · 管理人员 " + count(coverage.managers) : "总表暂不可用")}
${metric("24 小时跟进率", total ? rate(total, false) : "—", report.ranking_date.slice(5) + " 分配批次")}
${report.snapshot_at ? metric("参报门店有效待办", total ? count(total.todo) + " 轮" : "—",
    total ? "24 小时内到期 " + count(total.due_soon) + " 轮" : "暂无入选门店") :
    metric("首跟超时", total ? count(total.overdue) + " 轮" : "—", total ? report.activity_date.slice(5) + " 涉及 " + count(total.affected) + " 家" : "暂无入选门店")}
</dl>
${coverageNote(report, coverage)}
${mail ? `<nav><span>昨日有新分配 ${count(stores)} 家 · 门店跟进榜仅列邮箱已核对的 ${count(mail.rows.length)} 家 · 窄屏可横向查看</span><a href="#end">核对末尾</a></nav>
<article>${report.snapshot_at ? "" : `<h2>${subject}</h2>`}${mail.html}</article>
<footer id="end"><span>正文结束 · 可用浏览器查找门店名称</span><a href="#top">回到顶部</a></footer>` :
    "<p>尚无已确认邮箱的门店，未生成邮件正文。</p>"}
</main>
</body>
</html>`;
}
