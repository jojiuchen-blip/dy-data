import { mailColor } from "./clueDailyBrand";
import type { DailyCounts, DailyRecipients, DailyReport, DailyStore } from "../types/clueDaily";
import { escapeMailText, organizationMail, ratio, safeLabel } from "./clueDailyOrganizationMail";
export { escapeMailText } from "./clueDailyOrganizationMail";

export class DirectoryError extends Error {}

const encoder = new TextEncoder();

export function validAddress(address: string) {
  return address.length <= 254 && !address.includes("..") &&
    /^[a-z0-9_+%-][a-z0-9._+%-]{0,63}(?<!\.)@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/i.test(address);
}

export function rate(row: DailyCounts, showSample = true) {
  if (!row.denominator) return "无有效样本";
  const sample = showSample ? `（${row.numerator}/${row.denominator}）` : "";
  return `${(row.numerator * 100 / row.denominator).toFixed(1)}%${sample}`;
}

function mailName(store: DailyStore, duplicates: Set<string>) {
  const name = safeLabel(store.name) ? store.name : "门店名称待核对";
  return (name !== store.name || duplicates.has(name)) && safeLabel(store.store_id)
    ? `${name}（${store.store_id}）` : name;
}

export function mailStoreNames(stores: DailyStore[]) {
  const storeNames = new Set<string>();
  const duplicates = new Set<string>();
  for (const store of stores) {
    if (storeNames.has(store.name)) duplicates.add(store.name);
    storeNames.add(store.name);
  }
  return new Map(stores.map(store => [store.store_id, mailName(store, duplicates)]));
}

// Keep the mail payload independent of the admin table's search and pagination.
function mailRows(stores: DailyStore[]) {
  const names = mailStoreNames(stores);
  return stores.map(store => ({
    store, name: names.get(store.store_id)!,
    region: safeLabel(store.region) ? store.region : "区域待核对",
    rank: store.rank === null ? "未排名" : String(store.rank),
    percent: rate(store, false),
    sample: store.denominator ? `${store.numerator}/${store.denominator}` : "",
    actual: `${store.actions} / ${store.tasks}`,
    cumulative: ratio(store.cumulative, store.denominator),
    verification: ratio(store.verified, store.received),
    linkedVerification: ratio(store.linked_verified, store.received),
    breakdown: [store.waiting_first, store.waiting_more, store.waiting_contact].join(" / "),
  }));
}

export type MailRow = ReturnType<typeof mailRows>[number];

const cellText = (value: number | string) => escapeMailText(String(value));

function rankingTable(report: DailyReport, rows: MailRow[]) {
  const ink = mailColor("ink");
  const paper = mailColor("surface");
  const stripe = mailColor("surface-muted");
  const warning = mailColor("danger");
  const columns: [number, string][] = [
    [7, "名次"], [34, "门店及所属区域"],
    [14, `${escapeMailText(report.ranking_date.slice(5))} 分配<br>24 小时跟进率`],
    [8, `${escapeMailText(report.activity_date.slice(5))}<br>新分配`],
    [9, "其中<br>已跟进"], [10, "实际跟进<br>次数 / 轮次"], [9, "日末<br>待跟"], [9, "首跟<br>超时"],
  ];
  const headers = columns.map(([width, text], i) =>
    `<th scope="col" width="${width}%" align="${i === 1 ? "left" : "right"}" style="position:sticky;top:0;background:${stripe}">${text}</th>`).join("");
  const body = rows.map((row, i) => {
    const s = row.store;
    const result = row.sample ? `<strong>${cellText(row.percent)}</strong><br>${cellText(row.sample)}` : cellText(row.percent);
    const late = s.overdue ? `<strong style="color:${warning}">${cellText(s.overdue)}</strong>` : "0";
    const first = `<tr bgcolor="${i % 2 ? stripe : paper}" align="right">` +
      `<td>${escapeMailText(row.rank)}</td><td align="left">${escapeMailText(row.name)}<br><small>${escapeMailText(row.region)}</small></td>` +
      `<td>${result}</td><td>${cellText(s.assigned)}</td>`;
    return first + `<td>${cellText(s.followed)}</td>` +
      `<td>${cellText(row.actual)}</td><td>${cellText(s.backlog)}</td><td>${late}</td></tr>`;
  }).join("");
  return `<div style="overflow-x:auto"><table width="100%" cellpadding="5" cellspacing="0"` +
    ` style="border-collapse:collapse;table-layout:fixed;min-width:760px;font:13px/1.4 Microsoft YaHei,sans-serif;color:${ink}">` +
    `<thead><tr bgcolor="${stripe}" style="color:${ink}">${headers}</tr></thead><tbody>${body}</tbody></table></div>`;
}

export function mailSubject(report: DailyReport) {
  if (report.snapshot_at) return `线索日报｜${report.activity_date} 精诚养车 · 账号激活、线索跟进与线索核销`;
  return `线索日报｜${report.activity_date} 精诚养车 · 门店执行情况与 24 小时跟进排名`;
}

export function mailBody(report: DailyReport, scope: DailyRecipients["mail"]) {
  const byId = new Map(report.stores.map(store => [store.store_id, store]));
  const rows = mailRows(scope.ranking.map(({ store_id, rank }) => {
    const store = byId.get(store_id);
    if (!store || !store.assigned) throw new DirectoryError("请重新核对门店名单。");
    return { ...store, rank };
  }));
  const ranked = rows.filter(row => row.sample).length;
  const t = scope.total;
  const subject = mailSubject(report);
  if (report.snapshot_at) {
    return { subject, rows, total: t, current: true, ...organizationMail(report, scope, rows) };
  }
  const paragraphs: [string, string][] = [
    ["参报门店概览", `${t.stores} 家门店参报。${report.ranking_date} 分配任务的 24 小时跟进率为 ${rate(t)}。`],
    [`${report.activity_date} 执行情况`, `新分配 ${t.assigned} 轮，当日已跟进 ${t.followed}，仍待跟 ${t.pending}，已结束未跟 ${t.ended}。${t.unresolved ? `另有 ${t.unresolved} 轮日末状态待核对。` : ""}实际跟进 ${t.actions} 次，覆盖 ${t.tasks} 轮（含此前分配）。日末待跟 ${t.backlog} 轮，首跟超时 ${t.overdue} 轮，涉及 ${t.affected} 家门店。`],
    ["按每轮当日最后一次有效跟进统计", `已预约 ${t.appointment}，待进一步跟进 ${t.further_follow_up}，未联系上 ${t.unreachable}，线索战败 ${t.lost}，客户要求换门店 ${t.request_store_change}。` + (t.legacy ? `另有历史分类 ${t.legacy} 轮。` : "")],
    [`门店排名 · ${report.ranking_date} 分配批次`, `按精诚养车商品正式任务的 24 小时跟进率降序排列，同分并列。${ranked} 家参与排名，${t.stores - ranked} 家无有效样本，列在榜末。仅统计昨日有新分配且邮箱已核对的门店。跟进率下方为 24 小时内已跟进轮数 / 有效样本数。其余各列为 ${report.activity_date} 的工作量，实际跟进含此前分配。`],
  ];
  const plainRows = rows.map(({ store: s, name, region }) =>
    `${s.rank ? "第 " + s.rank + " 名" : "未排名"}　${name} · ${rate(s)}\r\n` +
    `${region}｜新分配 ${s.assigned}，其中已跟进 ${s.followed}。实际 ${s.actions} 次 / ${s.tasks} 轮，日末待跟 ${s.backlog}，首跟超时 ${s.overdue}。`);
  const plain = [...paragraphs.map(([title, text]) => title + "\r\n" + text), ...plainRows].join("\r\n\r\n");
  const html = '<div lang="zh-CN" style="font-family:Microsoft YaHei,sans-serif;line-height:1.7">' +
    paragraphs.map(([title, text]) => `<p><strong>${escapeMailText(title)}</strong><br>${escapeMailText(text)}</p>`).join("") +
    rankingTable(report, rows) + "</div>";
  return { subject, plain, html, paragraphs, rows, total: t, current: false, groups: [], areas: [], ranking: "", rankSummary: "" };
}

function encode(value: string) {
  const bytes = encoder.encode(value);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(binary);
}

export function eml(mail: ReturnType<typeof mailBody>, addresses: string[]) {
  const recipients = [...new Set(addresses.map(address => address.toLowerCase()))];
  if (!recipients.length || !recipients.every(validAddress)) throw new DirectoryError("请先核对密送名单。");
  const boundary = "=_dy_clue_daily";
  const part = (type: string, content: string) => [
    "--" + boundary, `Content-Type: text/${type}; charset=UTF-8`, "Content-Transfer-Encoding: base64", "",
    encode(content).match(/.{1,76}/g)!.join("\r\n"),
  ];
  const subject = mail.subject.match(/.{1,14}/gu)!.map(s => `=?UTF-8?B?${encode(s)}?=`).join("\r\n ");
  return ["X-Unsent: 1", "Subject: " + subject, "Bcc: " + recipients.join(",\r\n "), "MIME-Version: 1.0",
    `Content-Type: multipart/alternative; boundary="${boundary}"`, "",
    ...part("plain", mail.plain), ...part("html", "<!doctype html><html><body>" + mail.html + "</body></html>"),
    "--" + boundary + "--", ""].join("\r\n");
}

export function download(content: string, name: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 30000);
}
