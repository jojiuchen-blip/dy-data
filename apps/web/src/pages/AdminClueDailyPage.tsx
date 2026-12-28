import { CloudPush } from "./CloudPush";
import { useEffect, useState } from "react";
import { fetchClueDaily, fetchDailyPoster, saveDailyRobot, sendDailyReport } from "../api/client";
import { Button } from "../components/Button";
import { StatusChip, type ChipTone } from "../components/Chips";
import type { Column } from "../components/DataTable";
import { ConfirmDialog } from "../components/Dialog";
import { DateField, PasswordField, TextareaField, TextField } from "../components/FormControls";
import { MetricCard } from "../components/MetricCard";
import { ResourcePanel } from "../components/ResourceState";
import { SegmentedControl, Tabs } from "../components/SelectionControls";
import { CalloutBanner, MetricStrip, PageHeader, SectionCard, SplitWorkspace, SwitchField } from "../components/layout";
import type { DailyRobot, DailyTarget, DailyView } from "../types/clueDaily";
import { rate } from "../utils/clueDailyMail";
import { formatDateTime, formatInteger } from "../utils/format";
import { userFacingError } from "../utils/userFacingError";
import { ClueDailyMail } from "./ClueDailyMail";
import { ClueDailyOverview } from "./ClueDailyOverview";
import { ClueDailyTable } from "./ClueDailyTable";

type Tab = "overview" | "mail" | "book" | "region" | "robot" | "cloud" | "sms";
const sections = [
  { value: "mail", label: "门店邮件" }, { value: "overview", label: "经营概览" },
  { value: "book", label: "收件名册" },
  { value: "region", label: "企微通报" }, { value: "robot", label: "机器人配置" },
  { value: "cloud", label: "企微日报" }, { value: "sms", label: "短信名单" },
] satisfies { value: Tab; label: string }[];
const groups = [{ value: "test", label: "测试群" }, { value: "live", label: "正式群" }] satisfies
  { value: DailyTarget; label: string }[];
type Receipt = DailyView["receipts"][number];
const states: Record<Receipt["status"], { label: string; tone: ChipTone }> = {
  queued: { label: "待发送", tone: "info" }, accepted: { label: "已受理", tone: "success" },
  failed: { label: "发送失败", tone: "danger" }, unknown: { label: "结果未知", tone: "warning" },
};
function receiptColumns(image: boolean, revision?: number): Column<Receipt>[] {
  return [
    { key: "part", title: image ? "版本 / 图片" : "版本 / 分段", align: "left", sticky: true, nowrap: true, width: 140,
      render: row => image && row.revision === revision ? `V${row.revision} · ${row.part === 1 ? "中心总览" : "大区明细"}` :
        `V${row.revision} · 第 ${row.part} 段` },
    { key: "state", title: "投递状态", align: "left", width: 116,
      render: row => <StatusChip tone={states[row.status].tone}>{states[row.status].label}</StatusChip> },
    { key: "group", title: "目标群", align: "left", minWidth: 168, render: row => row.group_name },
    { key: "operator", title: "操作人", align: "left", minWidth: 112, render: row => row.operator },
    { key: "attempts", title: "尝试次数", align: "right", numeric: true, width: 100, render: row => formatInteger(row.attempts) },
    { key: "updated", title: "更新时间", align: "left", nowrap: true, width: 168, render: row => formatDateTime(row.updated_at) },
  ];
}

interface GroupProps {
  view: DailyView;
  robot?: DailyRobot;
  busy: boolean;
  setBusy: (value: boolean) => void;
  completed: (message: string) => void;
}

function RobotSettings({ view, robot, completed, busy, setBusy }: GroupProps) {
  const [name, setName] = useState(robot?.name ?? "");
  const [group, setGroup] = useState(robot?.group_name ?? "");
  const [hook, setHook] = useState("");
  const [enabled, setEnabled] = useState(!!robot?.enabled);
  const [auto, setAuto] = useState(!!robot?.send_at);
  const [time, setTime] = useState(robot?.send_at ?? "09:00");
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");
  const scheduled = view.target === "live" && enabled && auto;
  const sendAt = scheduled ? time : null;
  const address = hook.trim();
  const groupChanged = !!robot && group.trim() !== robot.group_name;
  const unchanged = robot && !address && !groupChanged && name.trim() === robot.name &&
    robot.enabled === enabled && robot.send_at === sendAt;
  const disabled = !!unchanged || !name.trim() || !group.trim() || ((!robot || groupChanged) && !address) ||
    (scheduled && !time) || (!view.secret_ready && (enabled || !!address || !robot));
  const targetLabel = view.target === "test" ? "测试群" : "正式群";
  async function save() {
    if (disabled || busy) return;
    setConfirming(false);
    setBusy(true);
    setError("");
    try {
      await saveDailyRobot(view.target, { version: robot?.version ?? 0, name, group_name: group,
        webhook: address || undefined, enabled, send_at: sendAt });
      setHook("");
      completed("配置已保存。请在企微通报中核对目标群及内容。");
    } catch (cause) {
      setError(userFacingError(cause));
    } finally {
      setBusy(false);
    }
  }
  return <SectionCard title={`${targetLabel}机器人`}
    description="请使用业务群专用机器人。群名用于核对，实际投递由机器人地址决定。更改配置会停止尚未发送的分段。"
    footer={<Button variant="primary" loading={busy} disabled={disabled} onClick={() => setConfirming(true)}>保存配置</Button>}>
    {error && <ResourcePanel tone="error">{error}</ResourcePanel>}
    {!view.secret_ready && <CalloutBanner tone="warning">尚未配置日报专用密钥，仍可预览。启用前请由部署人员为服务端和后台任务配置同一密钥。</CalloutBanner>}
    <SplitWorkspace>
      <TextField label="机器人名称" value={name} disabled={busy} maxLength={60} onChange={e => setName(e.target.value)} />
      <TextField label="目标群名称" value={group} disabled={busy} maxLength={80} onChange={e => setGroup(e.target.value)} />
    </SplitWorkspace>
    <PasswordField label="企微机器人 Webhook" autoComplete="new-password" value={hook} disabled={busy}
      placeholder={robot ? "••••••••" : "粘贴群机器人提供的完整地址"}
      helperText={robot && !groupChanged ? "留空保留原地址。更改目标群名称时须重新填写地址。" : undefined}
      error={groupChanged && !address ? "目标群名称已更改，请重新填写该群的 Webhook。" : undefined}
      onChange={e => setHook(e.target.value)} />
    <SplitWorkspace>
      <SwitchField label="启用机器人" checked={enabled} disabled={busy} onChange={setEnabled} description="停用后不再接受新的发送请求。" />
      {view.target === "live" && enabled && <SwitchField label="每日定时推送" checked={auto} disabled={busy} onChange={setAuto}
        description="到点后等待当天日报就绪。当天已发送则跳过，不自动补发更正或重试失败分段。" />}
    </SplitWorkspace>
    {scheduled && <TextField type="time" label="每日发送时间（北京时间）" value={time} disabled={busy} onChange={e => setTime(e.target.value)} />}
    <ConfirmDialog open={confirming} title={`确认${targetLabel}配置`} onClose={() => setConfirming(false)} onConfirm={() => void save()}
      message={<>
        <strong>目标群</strong>　{group.trim()}<br />
        <strong>机器人</strong>　{name.trim()}<br />
        {scheduled ? `每天北京时间 ${time} 起自动发送。若今日已过该时间且尚未发送，可能立即推送。`
          : enabled ? "仅允许手动确认发送。" : "将停用机器人。"}
        {robot && "保存会停止该群尚未发送的分段。"}
      </>}
      confirmLabel={scheduled ? "确认启用定时" : "确认保存"} />
  </SectionCard>;
}

function usePosters({ account, report_date, target, preview }: DailyView) {
  const [documents, setDocuments] = useState<string[]>([]);
  const [error, setError] = useState("");
  const digest = preview?.digest;
  const version = preview?.mode === "image" ? preview.revision : undefined;
  useEffect(() => {
    if (!version || !digest) return;
    const controller = new AbortController();
    const { signal } = controller;
    const load = async (part: number) => {
      const { data } = await fetchDailyPoster(report_date, target, version, digest, part, signal);
      if (data.account !== account || data.report_date !== report_date || data.target !== target ||
          data.revision !== version || data.digest !== digest || data.part !== part || !data.html) {
        throw new Error("通报已更新，请刷新后重试。");
      }
      return data.html;
    };
    // Both previews embed brand fonts. Skip an effect disposed before its first request.
    queueMicrotask(async () => {
      if (signal.aborted) return;
      try {
        const items = await Promise.all([load(1), load(2)]);
        if (!signal.aborted) setDocuments(items);
      } catch (cause) {
        if (!signal.aborted) setError(userFacingError(cause));
      }
    });
    return () => controller.abort();
  }, [account, report_date, target, version, digest]);
  return { documents, error };
}

function RegionPreview({ view, robot, completed, busy, setBusy }: GroupProps) {
  const { report, preview, target, receipts } = view;
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");
  const image = preview?.mode === "image";
  const revision = image ? preview.revision : report?.revision;
  const unit = image ? "张" : "段";
  const posters = usePosters(view);
  const [part, setPart] = useState("1");
  const index = Number(part) - 1;
  const current = receipts.filter(r => r.revision === revision);
  const failed = current.filter(r => r.status === "failed");
  const pending = receipts.some(r => r.status === "queued");
  const accepted = current.filter(r => r.status === "accepted").length;
  const unknown = current.filter(r => r.status === "unknown").length;
  const waiting = current.filter(r => r.status === "queued").length;
  const unresolved = receipts.some(r => r.revision !== revision && r.status === "unknown");
  const action = failed.length ? "retry" : preview?.correction ? "correct" : "send";
  const label = image && unknown ? "请核实群内消息" : failed.length ? `重试失败的 ${failed.length} ${unit}` : current.length ? "已提交" :
    target === "test" ? "试发到测试群" : preview?.correction ? "发送更正通报" : "发送到正式群";
  const disabled = !preview || !robot?.enabled || !view.secret_ready || !!view.blocked ||
    (image && (posters.documents.length !== 2 || unknown > 0)) || pending || unresolved || (!!current.length && !failed.length);

  async function send() {
    if (!robot || !report || !revision || !preview || disabled || busy) return;
    setBusy(true);
    setConfirming(false);
    setError("");
    try {
      await sendDailyReport(target, { report_date: view.report_date, revision, version: robot.version,
        digest: preview.digest, action, confirm: true });
      completed(image ? "已加入发送队列，请查看图片回执。" : "已加入发送队列，请查看分段回执。");
    } catch (cause) {
      setError(userFacingError(cause));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <SectionCard title={robot ? robot.group_name : image ? "企微双图预览" : "区域通报预览"} eyebrow={target === "test" ? "测试群" : "正式群"}
      description={robot ? `${robot.name} · ${robot.enabled ? robot.send_at ? `每日 ${robot.send_at}` : "手动发送" : "已停用"} · ${preview?.parts.length ?? 0} ${unit}` :
        "未配置机器人。可先预览通报，试发请单独配置测试群。"}
      footer={<Button variant="primary" loading={busy} disabled={disabled} onClick={() => setConfirming(true)}>{label}</Button>}>
      {error && <ResourcePanel tone="error">{error}</ResourcePanel>}
      {image ? <>
        <span>V{revision} · 数据截至 {formatDateTime(preview.snapshot_at)} · 先发中心总览，再发大区明细</span>
        {revision != null && revision !== report?.revision && <CalloutBanner tone="info">中心图已受理，大区图沿用同一版数据。</CalloutBanner>}
        <Tabs ariaLabel="通报图片" options={preview.parts.map((name, i) => ({ value: String(i + 1), label: name }))}
          value={part} onChange={setPart} />
        {posters.error ? <ResourcePanel tone="error">{posters.error}</ResourcePanel> :
          posters.documents[index] ? <iframe key={part} title={preview.parts[index]} width="100%" height="680"
            sandbox="" frameBorder="0" referrerPolicy="no-referrer" srcDoc={posters.documents[index]} /> :
          <ResourcePanel>正在加载通报图片…</ResourcePanel>}
      </> : preview?.parts.map((part, i) => <TextareaField key={i} label={`通报正文 · 第 ${i + 1} / ${preview.parts.length} 段`}
        readOnly rows={Math.min(16, Math.max(5, part.split("\n").length))} value={part} />)}
    </SectionCard>
    <SectionCard title={image ? "图片回执" : "分段回执"} description="受理仅表示企微接口已接收。结果未知时请先核对群内消息，系统不会自动重发。">
      {!receipts.length && <ResourcePanel>所选日期与目标群暂无发送记录。</ResourcePanel>}
      {unresolved && <CalloutBanner tone="warning">旧版有{image ? "图片" : "分段"}回执未知，请先在群内核实，暂不能发送更正。</CalloutBanner>}
      {!!current.length && <CalloutBanner tone={unknown || failed.length ? "warning" : waiting ? "info" : "success"}
        title={unknown ? "有回执结果未知" : waiting ? "发送中" : !failed.length ? "全部已受理" : accepted ? "部分失败" : "全部失败"}>
        当前版本共 {current.length} {unit}，已受理 {accepted} {unit}，失败 {failed.length} {unit}，结果未知 {unknown} {unit}，待发送 {waiting} {unit}。
      </CalloutBanner>}
      {!!receipts.length && <ClueDailyTable rows={receipts} columns={receiptColumns(image, revision)} />}
    </SectionCard>
    <ConfirmDialog open={confirming} title={label} confirmLabel="确认发送" danger={target === "live"}
      message={`将向${target === "test" ? "测试" : "正式"}群「${robot?.group_name}」发送 ${view.report_date} 日报 V${revision}，共 ${failed.length || preview?.parts.length} ${unit}。${image ? failed.length === 1 ? "仅补发大区明细。" : "依次发送中心总览和大区明细。" : ""}请确认已核对上方内容。`}
      onClose={() => setConfirming(false)} onConfirm={() => void send()} />
  </>;
}

export function AdminClueDailyPage({ account, canManage }: { account: string; canManage: boolean }) {
  const [date, setDate] = useState(() => new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" }));
  const [tab, setTab] = useState<Tab>(canManage ? "mail" : "overview");
  const [target, setTarget] = useState<DailyTarget>("test");
  const [view, setView] = useState<DailyView | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const active = view?.account === account && view.report_date === date && view.target === target ? view : null;
  const report = active?.report;
  const snapshot = tab === "region" && active?.preview?.mode === "image" ? active.preview.snapshot_at : report?.data_as_of;
  const robot = active?.robots.find(r => r.target === target);
  const cloud = canManage && (tab === "cloud" || tab === "sms");
  const groupTab = tab === "robot" || tab === "region";
  const blocked = tab === "overview" ? active?.report_blocked : groupTab ? active?.blocked : active?.mail_blocked;
  const reload = (notice = "") => { setMessage(notice); setView(null); setRefresh(n => n + 1); };
  const groupActions = { busy, setBusy, completed: reload, robot };

  useEffect(() => {
    const request = new AbortController();
    setError("");
    if (!cloud && date) fetchClueDaily(date, target, request.signal).then(response => {
      if (request.signal.aborted) return;
      if (response.data.account !== account) { setView(null); setError("登录账号已切换，请重新打开页面。"); return; }
      setView(response.data);
    }).catch(cause => {
      if (!request.signal.aborted) { setView(null); setError(userFacingError(cause)); }
    });
    return () => request.abort();
  }, [date, target, refresh, account, cloud]);

  useEffect(() => {
    if (tab !== "region" || !active?.receipts.some(r => r.status === "queued" ||
      (r.status === "unknown" && Date.now() - Date.parse(r.updated_at) < 30000))) return;
    const timer = window.setTimeout(() => setRefresh(n => n + 1), 5000);
    return () => window.clearTimeout(timer);
  }, [active, tab]);

  return <div className="page-stack">
    <PageHeader eyebrow="管理后台" title="线索日报"
      description={cloud ? "在云服务器上定时执行，群机器人链接仅可替换。" : tab === "region" && active?.preview?.mode === "image" ? "精诚养车 · 近 30 天线索跟进与订单去向，按订单核销率排名" : report ? `精诚养车 · ${report.ranking_date.slice(5)} 分配的 24 小时跟进率排名 · ${report.activity_date.slice(5)} 分配与跟进` : "按北京时间选择发报日，查看精诚养车线索及门店账号激活情况。"}
      actions={!cloud && <><DateField label="发报日" value={date} min="2026-09-03" disabled={busy}
        onChange={event => { if (date !== event.target.value) { setDate(event.target.value); setView(null); setMessage(""); } }} />
        <Button icon="sync" disabled={busy} onClick={() => reload()}>刷新</Button></>}
      meta={!cloud && report && <>
        <StatusChip tone={blocked ? "warning" : "success"}>{blocked ? "待核对" : "已发布"} V{report.revision}</StatusChip>
        <span>更新于 {formatDateTime(report.published_at)}</span>
        <span>{snapshot ? "数据截至 " + formatDateTime(snapshot) : "数据截止时间待确认"}</span>
      </>} />
    {canManage && <Tabs<Tab> variant="sections" ariaLabel="日报管理" options={sections.map(item => ({ ...item, disabled: busy }))}
      value={tab} onChange={next => { setTab(next); setMessage(""); }} />}
    {cloud ? <CloudPush key={account + tab} sms={tab === "sms"} account={account} busy={busy} setBusy={setBusy} /> : <>
    {report && tab === "region" && active?.preview && active.preview.mode !== "image" && <MetricStrip columns={4} compact ariaLabel="区域通报概览">
      <MetricCard label="24 小时跟进率" value={rate(report.total, false)}
        meta={`${report.ranking_date.slice(5)} 分配 · ${formatInteger(report.total.numerator)}/${formatInteger(report.total.denominator)}`} />
      <MetricCard label="昨日新分配" value={`${formatInteger(report.total.assigned)} 轮`}
        meta={`${report.activity_date.slice(5)} 已跟进 ${formatInteger(report.snapshot_at ? report.total.asof_followed : report.total.followed)} 轮`} />
      <MetricCard label="昨日实际跟进" value={`${formatInteger(report.total.actions)} 次`}
        meta={`覆盖 ${formatInteger(report.total.tasks)} 轮 · 日末待跟 ${formatInteger(report.total.backlog)} 轮`} />
      <MetricCard label="昨日首跟超时" value={`${formatInteger(report.total.overdue)} 轮`} meta={`涉及 ${formatInteger(report.total.affected)} 家门店`} />
    </MetricStrip>}
    {groupTab && <SegmentedControl<DailyTarget> compact ariaLabel="目标群" options={groups.map(item => ({ ...item, disabled: busy }))} value={target}
      onChange={next => { if (target !== next) { setTarget(next); setMessage(""); setView(null); } }} />}
    {error && <ResourcePanel tone="error">{error}</ResourcePanel>}
    {message && <CalloutBanner tone="success" role="status">{message}</CalloutBanner>}
    {blocked && tab !== "robot" && <CalloutBanner tone="warning">{blocked}</CalloutBanner>}
    {!active && !error && <ResourcePanel>{date ? "正在读取日报…" : "请选择发报日。"}</ResourcePanel>}
    {active && (tab === "overview" ? report?.snapshot_at ?
      <ClueDailyOverview key={`${account}:${date}:${report.publication_id}:${report.revision}`}
        report={report} date={date} account={account} scoped={!canManage} /> :
      report && <ResourcePanel>此版本仅有日末统计，暂无同期账号激活和有效待办快照。</ResourcePanel> :
      !groupTab ? <ClueDailyMail key={`${account}:${date}:${report?.publication_id}:${report?.revision}`}
      account={account} view={active} directory={tab === "book"} /> :
      tab === "robot" ? <RobotSettings view={active} {...groupActions} /> :
      <RegionPreview key={`${account}:${date}:${target}:${active.preview?.digest}`} view={active} {...groupActions} />)}
    </>}
  </div>;
}
