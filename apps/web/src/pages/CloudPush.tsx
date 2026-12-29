import { useEffect, useState } from "react";
import { fetchCloudPush, saveCloudPush, fetchPushPreview, startPushPreview, type PushPreview, type PushTarget } from "../api/client";
import { Button } from "../components/Button";
import { StatusChip } from "../components/Chips";
import { Tabs } from "../components/SelectionControls";
import { ConfirmDialog, Dialog } from "../components/Dialog";
import { PasswordField, TextField } from "../components/FormControls";
import { ResourcePanel } from "../components/ResourceState";
import { CalloutBanner, SectionCard, SplitWorkspace, SwitchField } from "../components/layout";
import { userFacingError } from "../utils/userFacingError";

const labels: Record<string, string> = {
  quiet: "未达到双增长条件，未推送", empty: "无符合条件的号码", accepted: "企微已受理",
  stopped: "配置已变更，本批已停止", running: "正在核对数据", waiting: "数据或服务未就绪，等待重试", failed: "失败，请核查",
  partial: "部分已投递，请核查", unknown: "回执不明，已停止重发",
};

function PreviewDialog({ job, account, close }: { job: string; account: string; close: () => void }) {
  const [result, setResult] = useState<PushPreview | null>(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [index, setIndex] = useState("0");
  const [zoom, setZoom] = useState(false);
  const title = job === "sales" ? "09:00 经营日报" : job === "surge" ? "15:00 爆单提醒" : "09:30 区域日报";
  useEffect(() => {
    const req = new AbortController();
    let timer: number | undefined;
    const deadline = Date.now() + 240000;
    function fail(reason: unknown) {
      if (!req.signal.aborted) setError(userFacingError(reason));
    }
    async function poll(ticket: string) {
      if (req.signal.aborted) return;
      const { data } = await fetchPushPreview(job, ticket, req.signal);
      if (req.signal.aborted) return;
      if (data.account !== account) throw new Error("登录账号已切换，请重新打开页面。");
      if (data.status === "pending") {
        if (Date.now() > deadline) { setError("生成时间较长，请稍后刷新预览。"); return; }
        timer = window.setTimeout(() => void poll(ticket).catch(fail), 2000);
      } else if (data.status === "error") setError(data.note);
      else setResult(data);
    }
    startPushPreview(job).then(({ data }) => {
      if (data.account !== account) throw new Error("登录账号已切换，请重新打开页面。");
      return poll(data.ticket);
    }).catch(fail);
    return () => { req.abort(); window.clearTimeout(timer); };
  }, [job, account, refresh]);
  const part = result?.parts?.[Number(index)];
  return <Dialog open title={title + " · 今日预览"} onClose={close}
    description="北京时间 · 仅预览，不会发送群消息。正式发送时重新核对数据。"
    panelStyle={{ width: "min(920px, 96vw)", maxWidth: "96vw" }}
    actions={<><Button icon="sync" disabled={!result && !error} onClick={() => {
      setResult(null); setError(""); setIndex("0"); setZoom(false); setRefresh(v => v + 1);
    }}>刷新预览</Button><Button variant="primary" onClick={close}>完成</Button></>}>
    {error ? <ResourcePanel tone="error">{error}</ResourcePanel> : !result || !part ?
      <ResourcePanel>正在核对今日数据并生成预览，请稍候…</ResourcePanel> :
      <div style={{ display: "grid", gap: 14, minWidth: 0, gridTemplateColumns: "minmax(0, 1fr)" }}>
        <CalloutBanner tone="info">{result.at} · {result.note}</CalloutBanner>
        {result.parts.length > 1 && <Tabs ariaLabel="预览区域" options={result.parts.map((p, i) => ({
          value: String(i), label: p.title,
        }))} value={index} onChange={v => { setIndex(v); setZoom(false); }} />}
        <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", lineHeight: 1.8 }}>{part.text}</div>
        {part.image && <>
          <div><Button onClick={() => setZoom(v => !v)}>{zoom ? "适应宽度" : "放大查看"}</Button></div>
          <div key={index} style={{ overflowX: "auto", borderRadius: 10 }}>
            <img src={"data:image/png;base64," + part.image} alt={part.title + "推送预览"}
              style={{ display: "block", width: zoom ? "max(1100px, 135%)" : "100%", maxWidth: "none" }} />
          </div>
        </>}
      </div>}
  </Dialog>;
}

function TargetForm({ item, busy, setBusy, reload, account }: {
  account: string;
  item: PushTarget; busy: boolean; setBusy: (flag: boolean) => void; reload: (message: string) => void;
}) {
  const [group, setGroup] = useState(item.group);
  const [hook, setHook] = useState("");
  const [enabled, setEnabled] = useState(item.enabled);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState("");
  const [confirming, setConfirming] = useState(false);
  const changed = item.group !== group.trim();
  const required = !item.version || changed;
  const disabled = busy || !group.trim() || (required && !hook.trim()) ||
    (!changed && !hook.trim() && enabled === item.enabled);
  const sms = item.target === "sms";
  const sales = item.target === "sales";
  const summary = sms ? "08:30 筛选下单第 7 天仍有可用权益的客户。17:00 核对前一日 17 点至当日 17 点前的订单，17:10 后查线索。两批名单由内网按文件名匹配短信模板。"
    : sales ? "09:00 发送昨日经营文字、近 7 天趋势图和三档核销率。15:00 对比今昨 00:00 至 15:00 前的成交，销量和销售额均增长至少 50% 时才通知本群。"
    : item.areas.join("、") + "。每天 09:30 起等待邮件日报数据就绪，每个区域一张图，仅显示区域负责人。";
  async function save() {
    if (disabled) return;
    setConfirming(false);
    setBusy(true);
    setError("");
    try {
      await saveCloudPush(item.target, { version: item.version, group: group.trim(), enabled, webhook: hook.trim() || undefined });
      setHook("");
      reload(item.label + (enabled ? "已启用，将从下一个计划时间开始运行。" : "配置已保存，定时任务已关闭。"));
    } catch (reason) {
      setError(userFacingError(reason));
    } finally { setBusy(false); }
  }
  return <SectionCard title={item.label} description={summary}
    footer={<Button variant="primary" disabled={disabled} loading={busy} onClick={() => setConfirming(true)}>保存配置</Button>}>
    <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center" }}>
      <StatusChip tone={item.enabled ? "success" : "neutral"}>{item.enabled ? "云端已启用" : item.version ? "已停用" : "未配置"}</StatusChip>
      {item.jobs.map(({name, at, last}) => <span key={name}>
        <strong>{at}　{name}</strong>　{last.day ? last.day + " " + labels[last.status ?? ""] : "暂无执行记录"}
        {last.count !== undefined && " · " + last.count + " 个号码"}
        {!!last.skipped && " · 跳过 " + last.skipped + " 笔异常订单"}
        {!!last.unresolved && " · " + last.unresolved + " 条密文待核"}
        {!!last.total && last.total > 1 && " · " + last.parts + "/" + last.total}
      </span>)}
    </div>
    {!sms && <div style={{ display: "flex", flexWrap: "wrap", gap: 10 }}>
      <Button disabled={busy} onClick={() => setPreview(item.target)}>
        {sales ? "预览经营日报" : "预览" + item.label + "日报"}
      </Button>
      {sales && <Button disabled={busy} onClick={() => setPreview("surge")}>预览爆单提醒</Button>}
    </div>}
    {preview && <PreviewDialog job={preview} account={account} close={() => setPreview("")} />}
    {error && <ResourcePanel tone="error">{error}</ResourcePanel>}
    <SplitWorkspace>
      <TextField label="目标群名称" value={group} disabled={busy} maxLength={80} placeholder={sms ? "仅限内网短信接收群" : "填写企微群名称"}
        onChange={e => setGroup(e.target.value)} />
      <PasswordField label="企微群机器人 Webhook" autoComplete="new-password" value={hook} disabled={busy}
        placeholder={item.version ? "留空保留已加密的链接" : "粘贴本群机器人完整链接"}
        helperText="群名仅供核对，实际接收群由链接决定。换群时请重新填写。"
        onChange={e => setHook(e.target.value)} />
    </SplitWorkspace>
    <SwitchField label="云端定时推送" checked={enabled} disabled={busy} onChange={setEnabled}
      description="北京时间执行。启用前的时段不会补发，保存不会发送测试消息。" />
    <ConfirmDialog open={confirming} title={"确认" + item.label + "配置"} onClose={() => setConfirming(false)}
      message={<><strong>{group.trim()}</strong><br />{enabled ? summary : "关闭该群定时任务。"}
        {enabled && <><br />请确认已核对首发模板和数据，并检查机器人所属群。启用后从下一计划时段自动推送。</>}
        {enabled && (sales || sms) && <><br />启用前请先暂停同类本机定时任务，避免重复推送。</>}
        {sms && <><br />名单含完整手机号，请核对链接属于内网短信专用群。</>}</>}
      onConfirm={() => void save()} confirmLabel={enabled ? "确认启用" : "确认保存"} />
  </SectionCard>;
}

export function CloudPush({ sms, account, busy, setBusy }: {
  sms: boolean; account: string; busy: boolean; setBusy: (flag: boolean) => void;
}) {
  const [data, setData] = useState<PushTarget[] | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [version, refresh] = useState(0);
  function reload(message: string) { if (!message) setData(null); setNotice(message); refresh(v => v + 1); }
  useEffect(() => {
    const req = new AbortController();
    setError("");
    fetchCloudPush(req.signal).then(({data}) => {
      if (req.signal.aborted) return;
      if (data.account !== account) { setError("登录账号已切换，请重新打开页面。"); return; }
      setData(data.targets);
    }).catch(e => { if (!req.signal.aborted) setError(userFacingError(e)); });
    return () => req.abort();
  }, [account, version]);
  return <>
    <div style={{display:"flex", justifyContent:"space-between", alignItems:"center", gap:12}}>
      <strong>{sms ? "短信名单 · 企微受理后仍需核对内网发送回执" : "按群配置 · 经营分析和区域日报独立启停"}</strong>
      <Button icon="sync" disabled={busy} onClick={() => reload("")}>刷新状态</Button>
    </div>
    {notice && !error && data && <CalloutBanner tone="success">{notice}</CalloutBanner>}
    {error ? <ResourcePanel tone="error">{error}</ResourcePanel> : !data ? <ResourcePanel>正在读取云端配置…</ResourcePanel> :
      data.filter(item => (item.target === "sms") === sms).map(item =>
        <TargetForm account={account} key={item.target + item.version} item={item} busy={busy} setBusy={setBusy} reload={reload} />)}
  </>;
}
