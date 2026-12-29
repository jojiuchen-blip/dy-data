import { userFacingError } from "../utils/userFacingError";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { fetchClueDaily, fetchDailyRecipients } from "../api/client";
import { Button } from "../components/Button";
import type { Column } from "../components/DataTable";
import { ClueDailyTable } from "./ClueDailyTable";
import { ConfirmDialog, Dialog } from "../components/Dialog";
import { TextField, TextareaField } from "../components/FormControls";
import { SegmentedControl } from "../components/SelectionControls";
import { ResourcePanel } from "../components/ResourceState";
import { CalloutBanner, SectionCard, SplitWorkspace } from "../components/layout";
import { CoverageMetrics, UncoveredStores, validImpact } from "./ClueDailyCoverage";
import { formatInteger, formatPercent } from "../utils/format";
import type { DailyRecipients, DailyReport, DailyView } from "../types/clueDaily";
import { download, eml, mailBody, mailSubject, validAddress, type MailRow } from "../utils/clueDailyMail";
import { mailPreviewDocument } from "../utils/clueDailyPreview";
import { activationLabel, ratio } from "../utils/clueDailyOrganizationMail";
import { activationClipboardStyles } from "../utils/clueDailyBrand";

interface Props {
  view: DailyView;
  account: string;
  directory: boolean;
}

type ReportMail = ReturnType<typeof mailBody>;

async function copyBody(mail: ReportMail) {
  if (!window.ClipboardItem || !navigator.clipboard?.write) throw new Error();
  await navigator.clipboard.write([new ClipboardItem({
    "text/html": new Blob([mail.current ? activationClipboardStyles : "", mail.html], { type: "text/html" }),
    "text/plain": new Blob([mail.plain], { type: "text/plain" }),
  })]);
}

const mailColumns: Column<MailRow>[] = [
  { key: "rank", title: "名次", align: "right", numeric: true, sticky: true, width: 80, render: row => row.rank },
  { key: "name", title: "门店及所属区域", align: "left", minWidth: 240,
    render: row => <>{row.name}<br /><small>{row.region}</small></> },
  { key: "percent", title: "24 小时跟进率（考核）", align: "right", numeric: true, width: 135,
    render: row => <>{row.percent}{row.sample && <><br />{row.sample}</>}</> },
  { key: "assigned", title: "新分配", align: "right", numeric: true, width: 96, render: row => row.store.assigned },
  { key: "followed", title: "其中已跟进", align: "right", numeric: true, width: 112, render: row => row.store.followed },
  { key: "actual", title: "实际跟进（次 / 轮）", align: "right", numeric: true, width: 162, render: row => row.actual },
  { key: "backlog", title: "日末待跟", align: "right", numeric: true, width: 100, render: row => row.store.backlog },
  { key: "overdue", title: "首跟超时", align: "right", numeric: true, width: 100, render: row => row.store.overdue },
];

const currentColumns: Column<MailRow>[] = [
  ...mailColumns.slice(0, 4),
  { key: "progress", title: "已跟 / 待首跟 / 已结束未跟", align: "right", numeric: true, width: 225,
    render: ({ store }) => [store.asof_followed, store.asof_pending, store.asof_ended].join(" / ") },
  { key: "cumulative", title: "累计跟进率", align: "right", numeric: true, width: 122, render: row => row.cumulative },
  { key: "verified", title: "近30天线索自店核销率（考核）", align: "right", numeric: true, width: 160, render: row => row.verification },
  { key: "linked_verified", title: "近30天线索核销率（参考）", align: "right", numeric: true, width: 160, render: row => row.linkedVerification },
  { key: "todo", title: "待办（首跟 / 续跟 / 未联）", align: "right", numeric: true, width: 214,
    render: row => <>{row.store.todo}<br /><small>{row.breakdown}</small></> },
  { key: "appointment", title: "另有预约", align: "right", numeric: true, width: 102, render: row => row.store.open_appointments },
  { key: "due", title: "24h 内到期", align: "right", numeric: true, width: 120, render: row => row.store.due_soon },
];

type MailGroup = ReportMail["groups"][number];
const activationColumns: Column<MailGroup>[] = [
  { key: "area", title: "区域 / 负责人", align: "left", sticky: true, minWidth: 242,
    render: row => <><strong>{row.name}</strong> · {row.owner}
      {row.inactive.length > 0 && <details><summary>查看 {row.inactive.length} 家未激活门店</summary>
        {row.inactive.map((s, i) => <p key={i}>{s.name} · 昨日下发 {s.assigned}，有效待办 {s.todo}</p>)}</details>}</> },
  { key: "path", title: "中心 / 大区 / 督导", align: "left", minWidth: 215,
    render: row => <>{row.path.split(" / ").slice(0, -1).join(" / ") || "归属待核对"}<br /><small>{row.supervisor}</small></> },
  { key: "active", title: "已激活 / 总数", align: "right", numeric: true, width: 136,
    render: ({ data }) => data.activated + " / " + data.eligible },
  { key: "rate", title: "激活率", align: "right", numeric: true, width: 112,
    render: ({ data }) => ratio(data.activated, data.eligible) },
  { key: "gap", title: "未激活", align: "right", numeric: true, width: 104,
    render: ({ data }) => data.eligible - data.activated },
  { key: "sent", title: "未激活店昨日下发", align: "right", numeric: true, width: 164,
    render: ({ data }) => data.inactive_assigned },
  { key: "pending", title: "未激活店有效待办", align: "right", numeric: true, width: 164,
    render: ({ data }) => data.inactive_todo },
];
const groupColumns: Column<MailGroup>[] = [
  { key: "path", title: "组织及责任人", align: "left", sticky: true, minWidth: 228,
    render: row => <><strong>{row.name}</strong>{row.owner && <> · {row.owner}</>}<br />
      <small>{row.level === 1 ? "中心" : row.path.split(" / ").slice(0, -1).join(" / ")}</small>
      </> },
  { key: "assigned", title: "昨日下发", align: "right", numeric: true, width: 106, render: ({ data }) => data.assigned },
  { key: "progress", title: "已跟 / 待首跟 / 已结束未跟", align: "right", numeric: true, width: 216,
    render: ({ data }) => [data.asof_followed, data.asof_pending, data.asof_ended].join(" / ") },
  { key: "todo", title: "待办（首跟 / 续跟 / 未联）", align: "right", numeric: true, width: 212,
    render: ({ data }) => <>{data.todo}<br /><small>{[data.waiting_first, data.waiting_more, data.waiting_contact].join(" / ")}</small></> },
  { key: "due", title: "24h 内到期 / 另有预约", align: "right", numeric: true, width: 183,
    render: ({ data }) => data.due_soon + " / " + data.open_appointments },
  { key: "timely", title: "24 小时跟进率（考核）", align: "right", numeric: true, width: 144,
    render: ({ data }) => ratio(data.numerator, data.denominator) },
  { key: "cumulative", title: "累计跟进率", align: "right", numeric: true, width: 124,
    render: ({ data }) => ratio(data.cumulative, data.denominator) },
  { key: "verification", title: "近30天线索自店核销率（考核）", align: "right", numeric: true, width: 160,
    render: ({ data }) => ratio(data.verified, data.received) },
  { key: "linkedVerification", title: "近30天线索核销率（参考）", align: "right", numeric: true, width: 160,
    render: ({ data }) => ratio(data.linked_verified, data.received) },
];

function ActivationPreview({ mail }: { mail: ReportMail }) {
  const [search, setSearch] = useState("");
  const [open, setOpen] = useState(false);
  const areaId = useId();
  const lookup = search.trim();
  const areas = lookup ? mail.areas.filter(row => row.path.includes(lookup) || row.owner.includes(lookup) ||
    row.supervisor.includes(lookup) || row.inactive.some(s => s.name.includes(lookup))) : mail.areas;
  const parents = mail.groups.filter(g => g.level < 3 && g.data.eligible);
  const overview = parents.length > 0 && <details><summary>查看各中心及大区激活情况</summary>
    {parents.map(g => <p key={g.path}>
      {g.path} {g.owner}　{g.data.activated} / {g.data.eligible}（{ratio(g.data.activated, g.data.eligible)}）
    </p>)}
  </details>;

  return <article className="page-stack" aria-label="区域账号激活">
    <div>
      <h3>01　区域账号激活</h3>
      {mail.paragraphs.slice(0, 2).map(([title, text]) => <p key={title}><strong>{title}</strong>　{text}</p>)}
    </div>
    {mail.areas.length ? <>
      <div>
        <Button size="sm" icon={open ? "eyeClosed" : "eye"} aria-controls={areaId}
          aria-expanded={open} onClick={() => setOpen(value => !value)}>
          {open ? "收起" : "展开"}{activationLabel(mail.areas.length)}
        </Button>
      </div>
      <div id={areaId} hidden={!open}>
        <div className="page-stack">
          {overview}
          <TextField label="查找区域或未激活门店" placeholder="组织名称、负责人、店名或编码" type="search"
            value={search} onChange={event => setSearch(event.target.value)} />
          {areas.length ? <ClueDailyTable key={lookup} rows={areas} columns={activationColumns} /> :
            <ResourcePanel>没有符合条件的区域。</ResourcePanel>}
        </div>
      </div>
    </> : overview}
  </article>;
}

function MailPreview({ subject, mail, actions }: {
  subject: string;
  mail: ReportMail | null;
  actions: ReactNode;
}) {
  const [filter, setFilter] = useState("");
  const [section, setSection] = useState<"groups" | "stores">("groups");
  if (!mail) return <SectionCard title={subject} eyebrow="邮件正文" actions={actions} ariaLabel="邮件正文">
    <ResourcePanel>确认门店邮箱后才会显示昨日有新分配的门店榜单。</ResourcePanel>
  </SectionCard>;
  const query = filter.trim();
  const groupMode = mail.current && section === "groups";
  const groups = query ? mail.groups.filter(row => row.path.includes(query) || row.owner.includes(query)) : mail.groups;
  const rows = query ? mail.rows.filter(row => row.name.includes(query) || row.store.store_id.includes(query) ||
    row.region.includes(query)) : mail.rows;
  return <SectionCard title={mail.subject} eyebrow="邮件正文" actions={actions} ariaLabel="邮件正文"
    description={mail.current ? "正文包含全国概览、各级组织表现和门店跟进榜。切换、查找和翻页不影响完整邮件。"
      : "仅列昨日有新分配且邮箱已核对的门店。查找和翻页不影响预览、复制或下载。"}>
    {mail.current && <ActivationPreview key={mail.subject} mail={mail} />}
    <article aria-label="邮件概览">
      {mail.current && <h3>02　线索下发与跟进</h3>}
      {mail.paragraphs.slice(mail.current ? 2 : 0).map(([title, text]) => <p key={title}><strong>{title}</strong><br />{text}</p>)}
    </article>
    {mail.current && <SegmentedControl<"groups" | "stores"> compact ariaLabel="邮件明细" value={section}
      onChange={next => { setSection(next); setFilter(""); }}
      options={[{ value: "groups", label: "各级组织表现" }, { value: "stores", label: "门店跟进榜" }]} />}
    {mail.current && <article><strong>{mail.ranking}</strong><p>{mail.rankSummary}</p></article>}
    <TextField label={groupMode ? "查找组织或责任人" : "查找参报门店"}
      placeholder={groupMode ? "中心、大区、区域或责任人" : "输入门店名称、ID 或所属区域"} type="search"
      value={filter} onChange={event => setFilter(event.target.value)} />
    {groupMode ? groups.length ? <ClueDailyTable key={"org" + query} rows={groups} columns={groupColumns} /> :
      <ResourcePanel>没有符合条件的组织。</ResourcePanel> :
      rows.length ? <ClueDailyTable key={query} rows={rows} columns={mail.current ? currentColumns : mailColumns} /> :
      <ResourcePanel>没有符合条件的门店。</ResourcePanel>}
  </SectionCard>;
}

function sameEdition(data: DailyRecipients, view: DailyView, account: string) {
  return data.account === account && data.report_date === view.report_date &&
    data.revision === view.report?.revision && data.publication_id === view.report.publication_id;
}

export function ClueDailyMail({ view, account, directory }: Props) {
  const report = view.report;
  const [list, setList] = useState<DailyRecipients | null>(null);
  const stores = useMemo(() => report?.stores.filter(store => store.assigned > 0) ?? [], [report]);
  const mail = useMemo(() => report && list?.matched ? mailBody(report, list.mail) : null, [report, list]);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [fallback, setFallback] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [confirming, setConfirming] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [instructions, setInstructions] = useState(false);
  const [popupBlocked, setPopupBlocked] = useState(false);
  const [acceptedList, setAcceptedList] = useState<DailyRecipients | null>(null);
  const accepted = !!list && list === acceptedList;
  const [busy, setBusy] = useState(false);
  const exportCheck = useRef<AbortController | null>(null);
  const all = [...new Set([...(list?.branches ?? []), ...(list?.managers ?? [])])];
  const excluded = list?.issues.length ?? 0;
  const canUseList = !!list && !!mail && !view.mail_blocked && all.length > 0 && (!excluded || accepted);
  const blocked = !canUseList || busy;

  useEffect(() => {
    clearList();
    if (!report || view.mail_blocked) return;
    const check = new AbortController();
    // Skip a mount cancelled before the request starts (including the development remount).
    queueMicrotask(async () => {
      if (check.signal.aborted) return;
      try {
        const { data } = await fetchDailyRecipients(view.report_date, report.revision, report.publication_id, check.signal);
        if (check.signal.aborted) return;
        if (!sameEdition(data, view, account)) {
          setError("日报或登录状态已变化，请刷新页面。");
        } else if (!validImpact(data, stores) || data.branches.length !== data.matched ||
            new Set(data.branches).size !== data.matched || !!data.matched !== !!data.managers.length ||
            ![...data.branches, ...data.managers].every(validAddress)) {
          setError("收件名单、线索统计或邮箱格式异常，请刷新后重新核对。");
        } else {
          setList(data);
        }
      } catch (cause) {
        if (!check.signal.aborted) setError(userFacingError(cause, "无法读取服务店总表，请重试。"));
      }
    });
    return () => check.abort();
  }, [account, report, stores, view, refresh]);

  useEffect(() => {
    setBusy(false);
    setFallback("");
    setPopupBlocked(false);
    return () => exportCheck.current?.abort();
  }, [directory, view]);

  function clearList() {
    exportCheck.current?.abort();
    setList(null);
    setAcceptedList(null);
    setConfirming(false);
    setExpanded(false);
    setPopupBlocked(false);
    setFallback("");
    setFeedback("");
    setError("");
  }

  async function current(action: "addresses" | "preview" | "subject" | "body") {
    if (busy || view.mail_blocked || !report || (action === "addresses" && blocked) ||
        (action === "body" && !mail)) return false;
    exportCheck.current?.abort();
    const check = new AbortController();
    exportCheck.current = check;
    setBusy(true);
    setFeedback("");
    try {
      if (list && action !== "subject") {
        const { data } = await fetchDailyRecipients(view.report_date, report.revision, report.publication_id, check.signal);
        if (check.signal.aborted) return false;
        if (sameEdition(data, view, account) && data.version === list.version && data.matched === list.matched &&
            data.affected_leads === list.affected_leads && data.total_leads === list.total_leads &&
            JSON.stringify([data.branches, data.managers, data.issues, data.mail]) ===
            JSON.stringify([list.branches, list.managers, list.issues, list.mail])) return true;
      } else {
        const { data } = await fetchClueDaily(view.report_date, view.target, check.signal);
        if (check.signal.aborted) return false;
        if (!data.mail_blocked && data.account === account && data.report_date === view.report_date &&
            data.report?.revision === report.revision && data.report.publication_id === report.publication_id) return true;
      }
      clearList();
      setError("日报、总表或登录状态已变化，请刷新后重新核对。");
    } catch (cause) {
      if (!check.signal.aborted) {
        clearList();
        setError(userFacingError(cause, "无法确认最新版本与操作权限，请刷新后重试。"));
      }
    } finally {
      if (exportCheck.current === check) setBusy(false);
    }
    return false;
  }

  async function copy(value: string, kind: "addresses" | "subject" | "body" = "addresses") {
    if (!await current(kind)) return;
    try {
      if (kind === "body" && mail) await copyBody(mail);
      else await navigator.clipboard.writeText(value);
      setFeedback(kind === "body" ? "已复制排版正文及纯文本备用内容。" : "已复制，请核对粘贴结果。");
    } catch {
      if (!exportCheck.current?.signal.aborted) setFallback(value);
    }
  }

  async function exportMail() {
    if (!mail || !report || !await current("addresses")) return;
    download(eml(mail, all), `线索日报-${view.report_date}-V${report.revision}.eml`, "message/rfc822");
    setFeedback(`已生成 ${all.length} 个密送地址的邮件，尚未发送。请在公司客户端点「回复全部」后核对名单与正文。`);
  }

  function openPreview() {
    // Open on the user gesture. Never put report content in the tab until revalidation succeeds.
    const tab = window.open("about:blank", "_blank");
    if (!tab) {
      setPopupBlocked(true);
      return;
    }
    tab.opener = null;
    tab.document.body.textContent = "正在核对日报和收件范围…";
    void previewMail(tab);
  }

  async function previewMail(tab: Window | null) {
    if (!report || !await current("preview")) {
      tab?.close();
      return;
    }
    if (tab?.closed) return;
    const coverage = list && { matched: list.matched, managers: list.managers.length, addresses: all.length,
      affected_leads: list.affected_leads, issues: list.issues };
    const html = mailPreviewDocument(view.report_date, report, coverage, mail, document.documentElement.dataset.theme === "dark");
    if (!tab) {
      download(html, `线索日报-发送前核对-${view.report_date}-V${report.revision}.html`, "text/html;charset=utf-8");
      setFeedback("已生成 HTML 预览。文件仅供内部核对，请勿转发。");
      return;
    }
    const url = URL.createObjectURL(new Blob([html], { type: "text/html;charset=utf-8" }));
    tab.location.replace(url);
    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  const needsReview = !!list && excluded > 0 && !accepted;
  const sortNote = "按线索数从多到少排列。转派线索在各相关门店分别计入，顶部合计只计一次。";
  return <>
    {list && <CoverageMetrics list={list} total={stores.length} addresses={all.length} />}
    <SectionCard title={directory ? "服务店总表" : "发送前核对"}
      description={list ? `昨日有新分配 ${formatInteger(stores.length)} 家 · 服务店总表 ${list.source_date ?? "日期未注明"} · 版本 ${list.version.slice(0, 8)}`
        : "仅核对昨日有新分配的门店及对应区域负责人、大区督导的邮箱。"}
      footer={((!directory && !!mail) || excluded > 0) && <>
        {excluded > 0 && <span>{sortNote}</span>}
        {!directory && canUseList && <Button size="sm" icon={expanded ? "eyeClosed" : "eye"}
          aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
          {expanded ? "收起密送地址" : "核对密送地址"}（{formatInteger(all.length)}）
        </Button>}
        {!directory && mail && <Button size="sm" icon="question" onClick={() => setInstructions(true)}>发送说明</Button>}
      </>}
      actions={<>
        {report && !view.mail_blocked && <Button size="sm" icon="sync" disabled={busy || (!list && !error)}
          onClick={() => { clearList(); setRefresh(n => n + 1); }}>刷新总表</Button>}
        {report && <Button size="sm" icon="copy" title="复制全部密送地址" disabled={blocked}
          onClick={() => void copy(all.join("; "))}>复制收件人</Button>}
        {!directory && <Button size="sm" icon="fileDownload" variant={needsReview ? "secondary" : "primary"}
          disabled={blocked} onClick={exportMail}>下载 EML</Button>}
      </>}>
      {!report && <ResourcePanel>日报发布后可核对参报范围和密送人数。</ResourcePanel>}
      {error && <ResourcePanel tone="error">{error}</ResourcePanel>}
      {feedback && <CalloutBanner tone="success" role="status">{feedback}</CalloutBanner>}
      {report && !view.mail_blocked && !list && !error && <ResourcePanel>正在读取服务店总表并核对地址…</ResourcePanel>}
      {busy && <CalloutBanner tone="info" role="status" icon="sync">正在核对最新版本和操作权限…</CalloutBanner>}
      {list && excluded > 0 && <>
        <CalloutBanner tone={accepted ? "neutral" : "warning"} icon="details"
          title={`${formatInteger(excluded)} 家门店未纳入收件名单，涉及 ${formatInteger(list.affected_leads)} 条线索`}
          actions={needsReview && !!list.matched &&
            <Button variant="primary" size="sm" onClick={() => setConfirming(true)}>仅使用已匹配名单</Button>}>
          {!list.matched ? "没有可用的门店邮箱，请核对总表与门店归属后刷新。" :
            accepted ? `已确认门店跟进榜仅列 ${formatInteger(list.matched)} 家匹配门店，密送这些门店及对应管理人员。` :
            "未匹配门店不进入门店榜单和密送名单。可更新总表后刷新，或确认使用已匹配名单。"}
        </CalloutBanner>
        <UncoveredStores list={list} stores={stores} />
      </>}
      {canUseList && (directory || expanded) && <SplitWorkspace>
        <TextareaField label={`门店邮箱（${formatInteger(list.branches.length)}）`} readOnly rows={5}
          meta={<Button size="sm" icon="copy" disabled={blocked}
            onClick={() => void copy(list.branches.join("; "))}>仅复制门店邮箱</Button>}
          value={list.branches.join("; ")} />
        <TextareaField label={`区域管理邮箱（${formatInteger(list.managers.length)}）`} readOnly rows={5}
          meta={<Button size="sm" icon="copy" disabled={blocked}
            onClick={() => void copy(list.managers.join("; "))}>仅复制区域邮箱</Button>}
          helperText="包含对应区域负责人和大区督导，兼管多个区域时只保留一次。" value={list.managers.join("; ")} />
      </SplitWorkspace>}
    </SectionCard>
    <Dialog open={instructions && !directory} title="公司邮件发送说明" onClose={() => setInstructions(false)}>
      <div className="page-stack">
        <p>打开 EML 后点「回复全部」，核对发件账号、密送地址数、首末门店和排版。收件和抄送栏应为空，正文不能出现邮箱。清理回复前缀和引用头后再手动发送。</p>
        <p>如果地址丢失或正文被截断，请新建邮件，将收件人粘贴到密送栏，再复制主题和排版正文。请勿转发原文件。</p>
        <p>区域激活明细默认收起。点开后可查看各中心、大区及各区域的未激活门店，再点一次收起。保存草稿后请重新打开，确认区域明细完整。</p>
        <p>跟进榜可按层级、服务中心、昨日下发和跟进情况组合筛选。客户端若移除筛选功能，请直接查找店名。</p>
      </div>
    </Dialog>
    {!directory && report && <MailPreview subject={mailSubject(report)} mail={mail} actions={<>
      <Button icon="eye" size="sm" title="在新窗口核对收件范围和完整正文"
        disabled={busy || !!view.mail_blocked || (!list && !error)} onClick={openPreview}>预览 HTML</Button>
      <Button icon="copy" size="sm" disabled={busy || !!view.mail_blocked} onClick={() => void copy(mailSubject(report), "subject")}>复制主题</Button>
      <Button icon="copy" size="sm" title="复制排版正文" disabled={busy || !!view.mail_blocked || !mail}
        onClick={() => mail && void copy(mail.plain, "body")}>复制正文</Button>
    </>} />}
    <ConfirmDialog open={popupBlocked} title="浏览器拦截了预览窗口" confirmLabel="下载 HTML"
      message="可以下载 HTML 文件在本机查看，或允许弹出窗口后重试。文件仅供内部核对，请勿转发。"
      onClose={() => setPopupBlocked(false)} onConfirm={() => { setPopupBlocked(false); void previewMail(null); }} />
    <ConfirmDialog open={confirming} title="确认收件范围" confirmLabel="确认使用已匹配名单"
      message={list ? `门店邮箱覆盖率 ${formatPercent(list.matched / stores.length)}。${excluded} 家门店未覆盖，涉及 ${formatInteger(list.affected_leads)} 条线索。区域激活明细包含全部未激活门店，跟进榜仅列昨日有新分配且已匹配的 ${formatInteger(list.matched)} 家门店，密送这些门店和对应管理人员的 ${formatInteger(all.length)} 个地址。确认不会发送邮件。` : ""}
      onClose={() => setConfirming(false)} onConfirm={() => { setConfirming(false); setAcceptedList(list); }} />
    <Dialog open={!!fallback} title="浏览器已限制复制" onClose={() => setFallback("")}>
      <TextareaField label="请全选复制下方纯文本" rows={10} readOnly value={fallback} onFocus={event => event.target.select()} />
    </Dialog>
  </>;
}
