import { useEffect, useState } from "react";
import { fetchDailyOwners } from "../api/client";
import { Button } from "../components/Button";
import { StatusChip } from "../components/Chips";
import type { Column } from "../components/DataTable";
import { TextField } from "../components/FormControls";
import { MetricCard } from "../components/MetricCard";
import { ResourcePanel } from "../components/ResourceState";
import { SegmentedControl, SummaryFilter } from "../components/SelectionControls";
import { CalloutBanner, MetricStrip, SectionCard } from "../components/layout";
import type { DailyOrganization, DailyOwners, DailyReport, DailyStore, DailySummary } from "../types/clueDaily";
import { formatDateTime, formatInteger as count } from "../utils/format";
import { userFacingError } from "../utils/userFacingError";
import { ClueDailyTable } from "./ClueDailyTable";

type Row = DailyOrganization | DailyStore;
type Filter = "all" | "inactive" | "priority" | "existing" | "due";
type Period = "batch" | "month";
type Props = { report: DailyReport; date: string; account: string; scoped: boolean };
const labels = ["服务中心", "大区", "区域", "门店"];
const percent = (n: number, d: number) => d ? (100 * n / d).toFixed(1) + "%" : "—";
const fraction = (n: number, d: number) => d ? count(n) + " / " + count(d) : "无有效样本";
const cohort = (r: Row | DailySummary, period: Period) => period === "batch"
  ? [r.numerator, r.cumulative, r.denominator] : [r.month_numerator, r.month_cumulative, r.month_denominator];

function useOwners({ report, account, date }: Props) {
  const [owners, setOwners] = useState<DailyOwners>();
  const [error, setError] = useState("");
  useEffect(() => {
    const request = new AbortController();
    fetchDailyOwners(date, report.revision, report.publication_id, request.signal).then(({ data }) => {
      if (request.signal.aborted) return;
      if (data.account !== account || data.report_date !== date || data.revision !== report.revision ||
        data.publication_id !== report.publication_id) {
        setError("账号或日报版本已变化，请刷新后核对责任人。");
      } else setOwners(data);
    }).catch(cause => {
      if (!request.signal.aborted) setError(userFacingError(cause, "暂时无法核对责任人。"));
    });
    return () => request.abort();
  }, [date, report, account]);
  return { owners, error };
}

function fits(row: DailyStore, filter: Filter) {
  if (filter === "existing") return !row.assigned && row.todo > 0;
  if (filter === "due") return row.due_soon > 0;
  if (filter === "priority") return !!row.eligible && !row.activated && !!(row.assigned || row.todo);
  if (filter === "inactive") return !!row.eligible && !row.activated;
  return true;
}

export function ClueDailyOverview(props: Props) {
  const { report } = props;
  const { owners, error } = useOwners(props);
  const [trail, setTrail] = useState<DailyOrganization[]>([]);
  const [period, setPeriod] = useState<Period>("batch");
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const scope = trail[trail.length - 1];
  const depth = scope?.region === "" ? 3 : trail.length;
  const total = scope ?? report.total;
  const [timely, cumulative, denominator] = cohort(total, period);
  const within = (r: Row) => !scope || r.region === scope.region ||
    (!!scope.region && r.region.startsWith(scope.region + " / "));
  const stores = report.stores.filter(within);
  const storeMode = depth === 3 || filter !== "all";
  const groups = [report.centers, report.districts, report.regions][depth];
  const options: Row[] = storeMode ? stores.filter(row => fits(row, filter)) :
    groups.filter(row => row.stores && within(row));
  const term = query.trim().toLowerCase();
  const rows = options.filter(row => !term || [row.region, ...("store_id" in row ?
    [row.name, row.service_store_code, row.store_id] : [owners?.names[row.region]])]
    .some(value => value?.toLowerCase().includes(term)));
  const navigate = (next: DailyOrganization[], nextFilter: Filter = "all") => {
    setTrail(next);
    setFilter(nextFilter);
    setQuery("");
  };
  const owner = (path: string) => owners?.names[path] || (owners || error ? "待核对" : "核对中…");
  const rateCell = (n: number, d: number) => <>{percent(n, d)}{d > 0 && <><br /><small>{fraction(n, d)}</small></>}</>;
  const columns: Column<Row>[] = [
    { key: "org", title: storeMode ? "门店及所属区域" : labels[depth], align: "left", sticky: true,
      minWidth: storeMode ? 220 : 160, render: row => "store_id" in row ?
        <>{row.name}<br /><small>{row.region || "归属待核对"}</small></> :
        <Button variant="text" size="sm" onClick={() => navigate([...trail, row])}>
          {row.region.split(" / ").pop() || "归属待核对"}
        </Button> },
  ];
  if (!storeMode && depth > 0) columns.push({ key: "owner", title: depth === 1 ? "大区督导" : "区域负责人",
    align: "left", minWidth: 108, render: row => owner(row.region) });
  if (storeMode) {
    columns.push({ key: "state", title: "账号状态", align: "left", width: 112, render: row =>
      !row.eligible ? <StatusChip tone="neutral">名册外</StatusChip> :
        <StatusChip tone={row.activated ? "success" : "warning"}>{row.activated ? "已激活" : "未激活"}</StatusChip> });
  } else {
    columns.push(
      { key: "activation", title: "激活 / 有效门店", align: "right", numeric: true, width: 142,
        render: row => rateCell(row.activated, row.eligible) },
      { key: "inactive", title: "未激活", align: "right", numeric: true, width: 104, render: row =>
        "store_id" in row || row.eligible === row.activated ? "0" :
          <Button size="sm" variant="text" aria-label={`查看${row.region || "归属待核对"}未激活门店`}
            onClick={() => navigate([...trail, row], "inactive")}>{count(row.eligible - row.activated)} 家</Button> },
    );
  }
  columns.push(
    { key: "todo", title: "有效待办", align: "right", numeric: true, width: 110, render: row => <strong>{count(row.todo)}</strong> },
    { key: "due", title: "24h 内到期", align: "right", numeric: true, width: 118, render: row => count(row.due_soon) },
    { key: "assigned", title: "昨日下发", align: "right", numeric: true, width: 108, render: row => count(row.assigned) },
    { key: "follow", title: "已跟 / 待首跟", align: "right", numeric: true, width: 136,
      render: row => `${count(row.asof_followed)} / ${count(row.asof_pending)}` },
    { key: "ended", title: "结束未跟", align: "right", numeric: true, width: 104, render: row => count(row.asof_ended) },
    { key: "timely", title: "24 小时跟进率（考核）", align: "right", numeric: true, width: 140,
      render: row => rateCell(cohort(row, period)[0], cohort(row, period)[2]) },
    { key: "cumulative", title: "累计跟进率", align: "right", numeric: true, width: 120,
      render: row => rateCell(cohort(row, period)[1], cohort(row, period)[2]) },
    { key: "verified", title: "近30天线索自店核销率（考核）", align: "right", numeric: true, width: 158,
      render: row => rateCell(row.verified, row.received) },
    { key: "linked_verified", title: "近30天线索核销率（参考）", align: "right", numeric: true, width: 158,
      render: row => row.linked_verified == null ? "—" : rateCell(row.linked_verified, row.received) },
    { key: "working", title: "待首跟 / 续跟 / 未联系上", align: "right", numeric: true, width: 200,
      render: row => [row.waiting_first, row.waiting_more, row.waiting_contact].map(count).join(" / ") },
    { key: "appointments", title: "另有预约", align: "right", numeric: true, width: 108, render: row => count(row.open_appointments) },
  );
  if (total.asof_unresolved) columns.push({ key: "unknown", title: "待核对", align: "right", numeric: true,
    width: 96, render: row => count(row.asof_unresolved) });
  if (storeMode) columns.push({ key: "code", title: "服务店编码", mono: true, nowrap: true, align: "left",
    minWidth: 148, render: row => "store_id" in row && (row.service_store_code || "—") });
  const range = (period === "month" ? report.month_start.slice(5) + " 至 " : "") + report.ranking_date.slice(5);

  return <>
    <CalloutBanner icon="details" title={scope ? scope.region || "归属待核对" : props.scoped ? "我的管理范围" : "全国"}
      actions={<>{trail.length > 1 && <Button size="sm" onClick={() => navigate([])}>{props.scoped ? "回到汇总" : "回全国"}</Button>}
        {scope && <Button size="sm" onClick={() => navigate(trail.slice(0, -1))}>返回上级</Button>}
        <SegmentedControl<Period> compact ariaLabel="跟进率统计范围" value={period} onChange={setPeriod}
          options={[{ value: "batch", label: "前天批次" }, { value: "month", label: "月度累计" }]} /></>}>
      {scope?.region && depth >= 2 && <>{depth === 2 ? "大区督导" : "区域负责人"} {owner(scope.region)} · </>}
      快照 {formatDateTime(report.snapshot_at)} · 跟进率按 {range} 下发批次统计
    </CalloutBanner>
    <MetricStrip columns={4} compact ariaLabel="线索与激活">
      <MetricCard label="昨日下发" value={count(total.assigned) + " 轮"}
        meta={`已跟 ${count(total.asof_followed)} · 待首跟 ${count(total.asof_pending)} · 结束未跟 ${count(total.asof_ended)}`}
        description="按昨日正式接收轮次统计，进度截至发报快照。与当前待办有重叠，请勿相加。" interactiveTooltip />
      <MetricCard label="当前有效待办" value={count(total.todo) + " 轮"}
        meta={`待首跟 ${count(total.waiting_first)} · 续跟 ${count(total.waiting_more)} · 未联系上 ${count(total.waiting_contact)}`}
        description="含所有日期、仍由本店承接且有效的任务。预约单列，已转派、结束及已到期的任务不计入。" interactiveTooltip />
      <MetricCard label="24 小时内到期" value={count(total.due_soon) + " 轮"}
        meta={`另有预约 ${count(total.open_appointments)} 轮`}
        description="有效待办中将在快照后 24 小时内达到首跟或保护期限的任务，届时可能流转或结束。" interactiveTooltip />
      <MetricCard label="门店账号激活率" value={percent(total.activated, total.eligible)}
        meta={total.eligible ? `已激活 ${fraction(total.activated, total.eligible)} 家` : "无有效门店"}
        description="范围内全部有效门店。同店至少有一个已初始化门店账号即算激活，与昨日下发和邮箱状态无关。" interactiveTooltip />
    </MetricStrip>
    <MetricStrip columns={4} ariaLabel="跟进与核销">
      <MetricCard label="24 小时跟进率（考核）" value={percent(timely, denominator)}
        meta={range + " · " + fraction(timely, denominator)} description="门店从本轮分配起算，管理层从首次正式分配起算，转派不重置。" interactiveTooltip />
      <MetricCard label="累计跟进率" value={percent(cumulative, denominator)}
        meta={range + " · " + fraction(cumulative, denominator)} description="同批次截至快照有效跟进的比例，含超时跟进。门店按轮次，管理层按辖区内订单去重。" interactiveTooltip />
      <MetricCard label="近30天线索自店核销率（考核）" value={percent(total.verified, total.received)}
        meta={"截至昨日 · " + fraction(total.verified, total.received)}
        description="门店按承接轮次考核自店核销，保留原店回补。管理层按正式接收的订单去重，接收后在辖区内任一门店有效核销即计一次。" interactiveTooltip />
      <MetricCard label="近30天线索核销率（参考）" value={total.linked_verified == null ? "—" : percent(total.linked_verified, total.received)}
        meta={total.linked_verified == null ? "历史版本无此项" : "截至昨日 · " + fraction(total.linked_verified, total.received)}
        description="与考核列共用分母，按关联订单的有效核销状态统计，不限核销门店或辖区。" interactiveTooltip />
    </MetricStrip>
    <SectionCard title={storeMode ? "门店明细" : labels[depth] + "表现"} ariaLabel="组织明细"
      description={storeMode ? "筛选只影响下方明细，上方保留当前组织的汇总。" : "选择名称逐级查看，选择未激活数量可直接查看门店。"}
      footer={owners?.source_date && (depth > 0 || storeMode) ? "责任人来源于服务店总表 · " + owners.source_date : undefined}>
      <SummaryFilter<Filter> compact ariaLabel="重点门店" value={filter} onChange={next => navigate(trail, next)}
        options={[{ value: "all", label: "全部" }, { value: "inactive", label: "未激活", count: total.eligible - total.activated },
          { value: "priority", label: "未激活有线索", count: total.inactive_leads },
          { value: "existing", label: "昨日无新增仍有待办", count: total.existing_only },
          { value: "due", label: "即将到期", count: stores.filter(row => row.due_soon).length }]} />
      {error && depth > 0 && <ResourcePanel tone="error">{error}</ResourcePanel>}
      <TextField type="search" label={storeMode ? "查找门店" : "查找" + labels[depth]}
        placeholder={storeMode ? "门店名称、编码或组织路径" : depth ? "组织名称或责任人" : "服务中心名称"}
        value={query} onChange={event => setQuery(event.target.value)} />
      {rows.length ? <ClueDailyTable key={[scope?.region, depth, filter, query].join(":")} columns={columns} rows={rows} /> :
        <ResourcePanel>没有符合条件的{storeMode ? "门店" : labels[depth]}。</ResourcePanel>}
    </SectionCard>
  </>;
}
