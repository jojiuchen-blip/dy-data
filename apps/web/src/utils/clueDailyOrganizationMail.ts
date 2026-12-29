import type { DailyCounts, DailyOrganization, DailyRecipients, DailyReport, DailyStore } from "../types/clueDaily";
import { accent, bodyFont, graphite, ink, line, paper, reportStyles, warm, wash } from "./clueDailyBrand";
import type { MailRow } from "./clueDailyMail";
import { formatDateTime, formatInteger as count } from "./format";

export const ratio = (n: number | undefined, d: number) => d && n != null ? (100 * n / d).toFixed(1) + "%" : "—";
export const escapeMailText = (value: string) => value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
export const safeLabel = (value: string) => !!value && !/[@＠\r\n]|:\/\//.test(value);
const esc = escapeMailText;
type MailScope = DailyRecipients["mail"];

type Group = {
  data: DailyOrganization;
  path: string;
  name: string;
  label: string;
  level: number;
  owner: string;
  supervisor: string;
  inactive: { name: string; assigned: number; todo: number }[];
};

function organizationRows(report: DailyReport, scope: MailScope) {
  const missing = new Map<string, DailyStore[]>();
  for (const store of report.stores) {
    if (!store.eligible || store.activated) continue;
    const list = missing.get(store.region) ?? [];
    list.push(store);
    missing.set(store.region, list);
  }
  const owner = (path: string) => {
    const name = scope.owners?.[path] || "";
    return safeLabel(name) ? name : "待核对";
  };
  const groups: Group[] = [];
  [report.centers, report.districts, report.regions].forEach((tier, index) => {
    for (const data of tier) {
      if (!data.stores || (!data.region && index !== 2)) continue;
      const path = safeLabel(data.region) ? data.region : "归属待核对";
      const absent = index === 2 ? missing.get(data.region) ?? [] : [];
      absent.sort((a, b) => b.assigned - a.assigned || b.todo - a.todo || a.name.localeCompare(b.name, "zh-CN"));
      groups.push({ data, level: index + 1, path, name: path.split(" / ").pop()!,
        label: ["中心", "大区", "区域"][index],
        owner: index ? owner(path) : "",
        supervisor: index === 2 ? owner(path.split(" / ").slice(0, 2).join(" / ")) : "",
        inactive: absent.map(store => {
          const code = store.service_store_code || "";
          const name = safeLabel(store.name) ? store.name : "名称待核对";
          return { name: name + (safeLabel(code) ? "（" + code + "）" : ""), assigned: store.assigned, todo: store.todo };
        }) });
    }
  });
  const collator = new Intl.Collator("zh-CN", { numeric: true });
  return groups.sort((a, b) => a.level - b.level || collator.compare(a.path, b.path));
}

function progress(row: DailyCounts) {
  return `昨日下发 ${count(row.assigned)}，已跟进 ${count(row.asof_followed)}，待首跟 ${count(row.asof_pending)}，已结束未跟 ${count(row.asof_ended)}`;
}

function workload(row: DailyCounts) {
  return `有效待办 ${count(row.todo)}（待首跟 ${count(row.waiting_first)}，续跟 ${count(row.waiting_more)}，未联系上 ${count(row.waiting_contact)}），24 小时内到期 ${count(row.due_soon)}，另有预约 ${count(row.open_appointments)}`;
}

function verificationRates(row: DailyCounts) {
  return `近 30 天线索自店核销率（考核） ${ratio(row.verified, row.received)}，线索核销率（参考） ${ratio(row.linked_verified, row.received)}`;
}

function rates(row: DailyCounts) {
  return `24 小时跟进率 ${ratio(row.numerator, row.denominator)}，累计跟进率 ${ratio(row.cumulative, row.denominator)}，${verificationRates(row)}`;
}

function activation(group: Group) {
  const r = group.data;
  return `${group.path}${group.owner ? " · " + group.owner : ""}　激活 ${count(r.activated)} / ${count(r.eligible)}（${ratio(r.activated, r.eligible)}），未激活 ${r.eligible - r.activated} 家，其中昨日下发 ${count(r.inactive_assigned)} 轮，当前有效待办 ${count(r.inactive_todo)} 轮`;
}

// DYDATA-153 · compact.css at e4e691f2. Keep these rules inside the follow-up section.
const followBoardStyles = `/* 仅作用于 02 跟进榜。筛选隐藏行后让容器和原生表格按内容重新计算高度。 */
.dy149-grid,.dy149-grid .table-wrap,.dy149-grid table,.dy149-grid thead,.dy149-grid tbody,
.dy149-grid tr,.dy149-grid th,.dy149-grid td{
  height:auto!important;min-height:0!important;max-height:none!important
}
.dy149-grid,.dy149-grid .table-wrap{
  display:block!important;padding-top:0!important;margin-top:0!important
}
.dy149-grid .comparison-table{
  margin:0!important;border-spacing:0!important;table-layout:fixed
}
.dy149-grid .comparison-table th,.dy149-grid .comparison-table td{
  line-height:18px!important;vertical-align:top!important
}
.dy149-grid .comparison-table th{padding:6px!important}
.dy149-grid .comparison-table td{padding:3px 6px!important}
.dy149-grid .comparison-table td small{
  font-size:12px;line-height:16px!important;display:inline!important;vertical-align:baseline
}
.dy149-grid td p,.dy149-grid th p{
  padding:0!important;margin:0!important;line-height:inherit!important
}
.dy149-grid #store-board{scroll-margin-top:54px}
`;
const autoHeight = "height:auto!important;min-height:0!important;";

function tableStart(columns: [number, string][], left: number[], width: number, activation = false) {
  // Some mail editors only keep inline styles. Preserve the activation table's original spacing.
  const height = activation ? "" : `;${autoHeight}`;
  const padding = activation ? "12px 8px" : "6px";
  const headers = columns.map(([size, text], index) =>
    `<th scope="col" width="${size}%" align="${left.includes(index) ? "left" : "right"}" style="background:${warm};font-size:13px;padding:${padding};border-bottom:1px solid ${line}">${text}</th>`).join("");
  return `<div class="table-wrap${activation ? " dy149-regions" : ""}" style="overflow-x:auto${height}">` +
    `<table class="comparison-table" width="100%" cellpadding="${activation ? 8 : 3}" cellspacing="0" ` +
    `style="border-collapse:separate;border-spacing:0;table-layout:fixed;min-width:${width}px;font:14px/${activation ? "1.55" : "18px"} ${bodyFont};color:${ink}${height}">` +
    `<thead><tr bgcolor="${warm}">${headers}</tr></thead>`;
}

function activationTable(areas: Group[]) {
  const columns: [number, string][] = [[19, "区域 / 负责人"], [23, "所属中心 / 大区督导"], [14, "激活率"],
    [12, "已激活 / 总数"], [9, "未激活"], [12, "未激活店<br>昨日下发"], [11, "未激活店<br>有效待办"]];
  const head = tableStart(columns, [0, 1], 840, true);
  const cell = (i: number, text: string) =>
    `<span style="display:table-cell;vertical-align:middle;padding:8px;width:${columns[i][0]}%;text-align:${i < 2 ? "left" : "right"}">${text}</span>`;
  const lines = areas.map(({ data: r, path, name, owner, supervisor, inactive }) => {
    const gap = r.eligible - r.activated;
    const pct = ratio(r.activated, r.eligible);
    const track = `<span style="display:block;margin-top:4px;height:4px;background:${line}"><span class="dy149-bar" style="display:block;height:4px;width:${pct};background:${accent}"></span></span>`;
    const more = gap ? `<small class="dy149-disclosure">${count(gap)} 家未激活门店</small>` : "<small>已全部激活</small>";
    const label = `<span class="dy149-region" style="display:table;table-layout:fixed;width:100%">` +
      cell(0, `<strong>${esc(name)}</strong> · ${esc(owner)}<br>${more}`) +
      cell(1, esc(path.split(" / ").slice(0, -1).join(" / ") || "归属待核对") + `<br><small>督导 · ${esc(supervisor)}</small>`) +
      cell(2, `<strong>${pct}</strong>` + track) + cell(3, count(r.activated) + " / " + count(r.eligible)) +
      cell(4, count(gap)) + cell(5, r.inactive_assigned ? `<strong style="color:${accent}">${count(r.inactive_assigned)}</strong>` : "0") +
      cell(6, count(r.inactive_todo)) + "</span>";
    // The disclosure owns the full row so long names never squeeze into a narrow first column.
    const stores = inactive.map(s => `<div class="dy149-detail" style="display:flex;align-items:baseline;gap:16px;padding:8px 12px;border-top:1px solid ${line}">` +
      `<span style="flex:1">${esc(s.name)}</span><span style="width:138px;text-align:right">昨日下发　<b>${count(s.assigned)}</b></span>` +
      `<span style="width:138px;text-align:right">有效待办　<b>${count(s.todo)}</b></span></div>`).join("");
    const row = !gap ? label : `<details><summary style="cursor:pointer">${label}</summary>` +
      `<div style="padding:0 12px 12px 24px;background:${wash};color:${graphite};font-size:13px">${stores}</div></details>`;
    return `<tr bgcolor="${paper}"><td colspan="7" style="padding:0">${row}</td></tr>`;
  });
  return head + '<tbody class="dy149-activation">' + lines.join("") + "</tbody></table></div>";
}

export const activationLabel = (total: number) => `区域激活明细　${count(total)} 个区域`;

function activationDetails(areas: Group[], parents: Group[]) {
  const overview = parents.length ? `<details style="margin:12px 0;font-size:13px;color:${graphite}"><summary style="cursor:pointer">查看各中心及大区激活情况</summary>` +
    parents.map(g => `<div style="padding:8px 0;border-bottom:1px solid ${line}">${esc(activation(g))}</div>`).join("") + "</details>" : "";
  if (!areas.length) return overview;
  // Keep the content in the document even when the mail client strips disclosure tags or styles.
  return `<details class="dy149-area-fold" style="margin-top:12px">` +
    `<summary style="cursor:pointer;padding:10px 12px;border:1px solid ${line};border-radius:8px;font-size:14px">` +
    `<strong>${activationLabel(areas.length)}</strong></summary>` +
    `<div class="dy149-area-scroll">${overview}${activationTable(areas)}</div></details>`;
}

function metrics(row: DailyCounts) {
  const due = row.due_soon ? `<strong style="color:${accent}">${count(row.due_soon)}</strong>` : "0";
  const sample = row.denominator ? count(row.numerator) + " / " + count(row.denominator) : "无样本";
  return `<td>${count(row.assigned)}</td><td>${count(row.asof_followed)}<br><small>${count(row.asof_pending)} / ${count(row.asof_ended)}</small></td>` +
    `<td><strong>${count(row.todo)}</strong><br><small>${[row.waiting_first, row.waiting_more, row.waiting_contact].map(count).join(" / ")}</small></td>` +
    `<td>${due}<br><small>${count(row.open_appointments)}</small></td>` +
    `<td><strong>${ratio(row.numerator, row.denominator)}</strong><br><small>${sample}</small></td>` +
    `<td>${ratio(row.cumulative, row.denominator)}</td><td>${ratio(row.verified, row.received)}</td><td>${ratio(row.linked_verified, row.received)}</td>`;
}

// All rows are readable if a mail client drops the stylesheet or the controls.
// Only an explicitly selected, non-default option can hide a row.
function followTable(groups: Group[], rows: MailRow[]) {
  const centers = [...new Set([...groups.map(g => g.path), ...rows.map(r => r.region)].map(p => p.split(" / ")[0]))];
  const css: string[] = [];
  function options(label: string, group: string, items: string[]) {
    return `<span class="dy149-filter-title">${label}</span>` + items.map((text, i) => {
      const id = "dy149-" + group + i;
      if (i) css.push(`#${id}:checked ~ .dy149-grid tbody tr:not(.${id}){display:none!important}`);
      return `<input type="radio" id="${id}" name="dy149-${group}"${i ? "" : " checked"}><label for="${id}">${esc(text)}</label>`;
    }).join("") + "<br>";
  }
  const controls = options("查看层级", "l", ["全部层级", "中心", "大区", "区域", "门店"]) +
    options("服务中心", "c", ["全部中心", ...centers]) +
    options("昨日下发", "a", ["全部状态", "有下发", "仍待首跟", "已全部跟进"]) +
    options("跟进情况", "s", ["全部表现", "100%", "部分跟进", "0%", "无样本", "有待办", "即将到期"]);
  function tags(r: DailyCounts, path: string, level: number) {
    const state = !r.denominator ? 4 : !r.numerator ? 3 : r.numerator === r.denominator ? 1 : 2;
    return `dy149-l${level} dy149-c${centers.indexOf(path.split(" / ")[0]) + 1} dy149-s${state}` +
      (r.assigned ? " dy149-a1" : "") + (r.asof_pending ? " dy149-a2" : "") +
      (r.assigned && r.assigned === r.asof_followed ? " dy149-a3" : "") +
      (r.todo ? " dy149-s5" : "") + (r.due_soon ? " dy149-s6" : "");
  }
  const header = tableStart([[7, "层级<br>名次"], [18, "组织及责任人 / 门店"], [7, "昨日<br>下发"],
    [10, "其中已跟<br>待首跟 / 结束"], [12, "有效待办<br>首跟 / 续跟 / 未联"], [9, "24h 内到期<br>另有预约"],
    [10, "24h 跟进率<br>已跟 / 样本"], [8, "累计<br>跟进率"],
    [10, "线索自店核销率<br>近30天 · 考核"], [9, "线索核销率<br>近30天 · 参考"]], [1], 1060);
  const groupRows = groups.map(({ data, path, name, owner, label, level }) => {
    const tint = [paper, wash, warm, paper][level];
    const parent = path.split(" / ").slice(0, -1).join(" / ");
    return `<tr data-level="${level}" class="${tags(data, path, level)}" bgcolor="${tint}" align="right"><td>${label}</td>` +
      `<td align="left"><strong>${esc(name)}</strong>${owner ? " · " + esc(owner) : ""}` +
      (parent ? `<br><small>${esc(parent)}</small>` : "") + "</td>" + metrics(data) + "</tr>";
  });
  const storeRows = rows.map(({ store, rank, name, region }) =>
    `<tr class="${tags(store, region, 4)}" bgcolor="${paper}" align="right"><td>${esc(rank)}</td>` +
    `<td align="left">${esc(name)}<br><small>${esc(region)}</small></td>` + metrics(store) + "</tr>");
  css.push(followBoardStyles);
  const bodyAttrs = `valign="top" style="${autoHeight}"`;
  return `<div class="dy149-filters" style="margin:12px 0 0"><style>${css.join("\n")}</style>${controls}` +
    `<div class="dy149-meta dy149-filter-help" style="margin:12px 0">筛选保留原名次。若结果为空，请切回各项「全部」。客户端不支持时可直接查找店名。　<a style="color:${graphite}" href="#store-board">跳至门店排名</a></div>` +
    `<div class="dy149-grid" style="${autoHeight}">${header}<tbody ${bodyAttrs}>${groupRows.join("")}</tbody>` +
    `<tbody id="store-board" ${bodyAttrs}>${storeRows.join("")}</tbody></table></div></div></div>`;
}

function heading(num: string, text: string, note: string) {
  return `<div style="padding:24px 0 12px"><h2 class="dy149-heading" data-slot="table-title" style="margin:0;font-size:24px;line-height:1.5">` +
    `<span style="color:${accent}">${num}</span>　${text}</h2>` +
    `<div class="dy149-meta" data-slot="table-description" style="margin-top:4px;font-size:13px">${note}</div></div>`;
}

function masthead(report: DailyReport, snapshot: string) {
  const t = report.total;
  const items = [
    [ratio(t.activated, t.eligible), "全国门店激活率", `已激活 ${count(t.activated)} / ${count(t.eligible)} 家`],
    [count(t.assigned), "昨日下发", `已跟进 ${count(t.asof_followed)} 轮`],
    [count(t.todo), "当前有效待办", `24 小时内到期 ${count(t.due_soon)} 轮`],
    [ratio(t.numerator, t.denominator), "24 小时跟进率", `${report.ranking_date.slice(5)} 下发 · ${count(t.numerator)} / ${count(t.denominator)}`],
  ];
  const metrics = items.map(([value, label, detail], i) =>
    `<div class="metric" style="display:inline-block;width:25%;vertical-align:top;padding:4px 16px;box-sizing:border-box;${i ? "border-left:1px solid " + line : ""}">` +
    `<b data-slot="metric-value" style="display:block;color:${accent};font-size:30px;line-height:1.2">${esc(value)}</b>` +
    `<strong data-slot="metric-label" style="display:block;margin:4px 0;font-size:14px">${label}</strong>` +
    `<span data-slot="metric-context" style="font-size:13px">${esc(detail)}</span></div>`).join("");
  return `<header class="report-masthead" data-component="report-masthead"><div class="report-subject" data-report-subject style="padding:24px 0 18px">` +
    `<div class="eyebrow dy149-label" data-slot="eyebrow" style="color:${graphite};font-size:14px">${esc(report.activity_date.replace("-", " 年 ").replace("-", " 月 "))} 日　/　全国门店　/　精诚养车商品</div>` +
    `<h1 class="dy149-title" data-slot="title" style="margin:8px 0;font-size:32px;line-height:1.3">抖音线索经营日报</h1>` +
    `<div class="meta dy149-meta" style="font-size:13px"><span data-slot="period">数据快照　${esc(snapshot)}</span>` +
    `<span class="dy149-jump" style="float:right"><a href="#follow-board" style="color:${graphite}">查看线索跟进</a>　·　<a href="#store-board" style="color:${graphite}">直达门店榜</a></span></div></div></header>` +
    `<div class="metrics" data-component="metric-grid" style="font-size:14px;padding:16px 0;border-top:1px solid ${line};border-bottom:1px solid ${line};background:${paper}">${metrics}</div>`;
}

function followSummary(report: DailyReport, rows: MailRow[], scope: MailScope) {
  const t = report.total;
  const fields = [
    ["昨日下发", count(t.assigned) + " 轮", `已跟进 ${count(t.asof_followed)}，待首跟 ${count(t.asof_pending)}，已结束未跟 ${count(t.asof_ended)}。昨日实际跟进 ${count(t.actions)} 次，覆盖 ${count(t.tasks)} 轮，首跟超时 ${count(t.overdue)} 轮。`],
    ["有效待办", count(t.todo) + " 轮", `待首跟 ${count(t.waiting_first)}，续跟 ${count(t.waiting_more)}，未联系上 ${count(t.waiting_contact)}。24 小时内到期 ${count(t.due_soon)} 轮，另有预约 ${count(t.open_appointments)} 轮。`],
    ["同批累计跟进率", ratio(t.cumulative, t.denominator), `${report.ranking_date} 下发，24 小时跟进率 ${ratio(t.numerator, t.denominator)}。${verificationRates(t)}。`],
  ];
  const columns = fields.map(([label, value, detail], i) =>
    `<div class="dy149-report-row" style="display:inline-block;box-sizing:border-box;width:33.33%;padding:0 16px;vertical-align:top;${i ? "border-left:1px solid " + line : ""}">` +
    `<strong class="dy149-label" style="font-size:14px">${label}　${esc(value)}</strong>` +
    `<div style="margin-top:4px;font-size:13px;color:${graphite}">${esc(detail)}</div></div>`).join("");
  const noSample = rows.filter(r => !r.sample).length;
  return `<div style="font-size:14px;padding:16px 0;border-bottom:1px solid ${line};border-top:1px solid ${line}">${columns}</div>` +
    `<div style="margin-top:18px;font-size:15px"><strong>门店跟进榜　${count(rows.length)} 家</strong>　` +
    `<span class="dy149-meta">昨日有新分配且邮箱已核对的门店。按 ${esc(report.ranking_date)} 下发批次的 24 小时跟进率排名，同分并列。${noSample ? count(noSample) + " 家无样本不排名。" : ""}</span></div>` +
    `<details style="font-size:13px;color:${graphite};margin-top:4px"><summary style="cursor:pointer">查看参榜门店合计与统计口径</summary>` +
    `<p>参榜门店${progress(scope.total)}。${rates(scope.total)}。</p>` +
    `<p>待办包含往日仍有效的任务。累计跟进率沿用同一批次。门店按接收轮次统计，从本轮分配计时。管理层按辖区内订单去重，从首次分配计时，转派不重置。门店按有效承接轮次考核自店核销，保留原店回补。管理层考核接收后在本辖区任一门店有效核销的订单，每单最多计一次。参考列使用相同分母，只看关联订单是否已核销，不限地点。</p></details>`;
}

export function organizationMail(report: DailyReport, scope: MailScope, rows: MailRow[]) {
  const groups = organizationRows(report, scope);
  const areas = groups.filter(g => g.level === 3 && g.data.eligible).sort((a, b) =>
    a.data.activated * b.data.eligible - b.data.activated * a.data.eligible ||
    b.data.inactive_assigned - a.data.inactive_assigned);
  const parents = groups.filter(g => g.level < 3 && g.data.eligible);
  const t = report.total;
  const title = `${report.activity_date} 抖音线索经营日报 · 精诚养车商品`;
  const snapshot = formatDateTime(report.snapshot_at) + "（北京时间）";
  const ranking = `门店跟进榜 · ${count(rows.length)} 家门店参报`;
  const ranked = rows.filter(row => row.sample).length;
  const rankSummary = `仅列昨日有新分配且邮箱已核对的门店。按 ${report.ranking_date} 分配批次的 24 小时跟进率排名，同分并列。${rows.length > ranked ? count(rows.length - ranked) + " 家无样本不排名。" : ""}参报门店${progress(scope.total)}。${rates(scope.total)}。`;
  const paragraphs: [string, string][] = [
    ["全国账号激活", `${count(t.activated)} / ${count(t.eligible)} 家（${ratio(t.activated, t.eligible)}），未激活 ${count(t.eligible - t.activated)} 家。`],
    ["潜在影响", `当前未激活门店中，${count(t.inactive_new_stores)} 家昨日共分到 ${count(t.inactive_assigned)} 轮线索。全部未激活门店仍有 ${count(t.inactive_todo)} 轮有效待办。两项可能重叠，不代表实际流失。`],
    ["昨日下发进度", `${progress(t)}。昨日实际跟进 ${count(t.actions)} 次，覆盖 ${count(t.tasks)} 轮，首跟超时 ${count(t.overdue)} 轮。`],
    ["当前有效待办", `${workload(t)}。含此前下发的有效任务，请优先处理即将到期的线索。`],
    [`${report.ranking_date} 下发批次`, `24 小时跟进率 ${ratio(t.numerator, t.denominator)}，同批累计跟进率 ${ratio(t.cumulative, t.denominator)}。${verificationRates(t)}。`],
  ];
  const paragraphText = paragraphs.map(pair => pair.join("　"));
  const first = "01　区域账号激活";
  const second = "02　线索下发与跟进";
  const plain = [title + "　" + snapshot, first, ...paragraphText.slice(0, 2), ...parents.map(activation),
    ...areas.map(g => [activation(g), ...g.inactive.map(s => `${s.name} · 昨日下发 ${count(s.assigned)}，有效待办 ${count(s.todo)}`)].join("\r\n")),
    second, ...paragraphText.slice(2), "各级组织表现（全部门店）",
    ...groups.map(g => [g.path + (g.owner ? " · " + g.owner : ""), progress(g.data), workload(g.data), rates(g.data)].join("\r\n")),
    ranking, rankSummary, ...rows.map(row =>
      `${row.store.rank ? "第 " + row.rank + " 名" : row.rank}　${row.name} · ${row.region}\r\n` +
      `${progress(row.store)}。\r\n${workload(row.store)}。\r\n${rates(row.store)}。24 小时样本 ${row.sample || "—"}`)].join("\r\n\r\n");
  const html = `<div class="dy149" lang="zh-CN" style="max-width:1120px;margin:auto;color:${ink};font:15px/1.65 ${bodyFont}">` +
    `<style>${reportStyles}</style><div class="dy149-bar" style="width:52px;height:3px;background:${accent}"></div>` +
    masthead(report, snapshot) +
    `<section data-component="comparison-table" class="section">` +
    heading("01", "区域账号激活", "按全部有效门店统计。区域按激活率从低到高排列，展开区域可查看未激活门店，昨日有下发的优先。") +
    `<div style="padding:12px 16px;background:${wash};font-size:14px;border-radius:8px"><strong>未激活 ${count(t.eligible - t.activated)} 家</strong>　` +
    `其中 ${count(t.inactive_new_stores)} 家昨日分到 <strong>${count(t.inactive_assigned)} 轮</strong>线索，全部未激活门店仍有 <strong>${count(t.inactive_todo)} 轮</strong>有效待办。` +
    `<small> 两项可能重叠，不代表实际流失。</small></div>` +
    activationDetails(areas, parents) + `</section><section id="follow-board" class="section" data-component="comparison-table">` +
    heading("02", "线索下发与跟进", "昨日下发按轮次统计。跟进率和线索核销率在门店按轮次统计，在中心、大区、区域按辖区内订单去重。") +
    followSummary(report, rows, scope) + followTable(groups, rows) + "</section></div>";
  return { paragraphs, plain, html, groups, areas, ranking, rankSummary };
}
