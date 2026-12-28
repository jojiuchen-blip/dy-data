import { StatusChip } from "../components/Chips";
import type { Column } from "../components/DataTable";
import { MetricCard } from "../components/MetricCard";
import { ClueDailyTable } from "./ClueDailyTable";
import { MetricStrip } from "../components/layout";
import type { DailyRecipients, DailyStore } from "../types/clueDaily";
import { formatInteger, formatPercent } from "../utils/format";

type Gap = DailyRecipients["issues"][number] & { store: DailyStore };

export function validImpact(data: DailyRecipients, stores: DailyStore[]) {
  const ids = new Set(stores.map(store => store.store_id));
  // The confirmed and unresolved IDs must partition yesterday's assigned stores.
  return ids.size === stores.length && data.mail?.total?.stores === data.matched &&
    Array.isArray(data.mail.ranking) && data.mail.ranking.length === data.matched &&
    data.mail.ranking.every(row => ids.delete(row.store_id) &&
      (row.rank === null || (Number.isSafeInteger(row.rank) && row.rank > 0 && row.rank <= data.matched))) &&
    Number.isSafeInteger(data.total_leads) && data.total_leads > 0 &&
    Number.isSafeInteger(data.affected_leads) && data.affected_leads >= 0 && data.affected_leads <= data.total_leads &&
    (data.affected_leads === 0) === (data.issues.length === 0) &&
    (data.matched !== 0 || data.affected_leads === data.total_leads) &&
    data.issues.every(issue => ids.delete(issue.store_id) && Number.isSafeInteger(issue.lead_count) &&
      issue.lead_count > 0 && issue.lead_count <= data.affected_leads) &&
    ids.size === 0 && data.issues.reduce((sum, issue) => sum + issue.lead_count, 0) >= data.affected_leads;
}

export function CoverageMetrics({ list, total, addresses }: { list: DailyRecipients; total: number; addresses: number }) {
  const gaps = list.issues.length;
  return <MetricStrip columns={4} compact ariaLabel="门店邮箱覆盖情况">
    <MetricCard label="门店邮箱覆盖率" value={formatPercent(list.matched / total)}
      meta={`已覆盖 ${formatInteger(list.matched)} / ${formatInteger(total)} 家`}
      description="通过邮箱和归属核对的门店数除以昨日有新分配的门店数。管理人员邮箱不计入门店数。" interactiveTooltip />
    <MetricCard label="未覆盖门店" value={`${formatInteger(gaps)} 家`}
      meta={gaps ? `未匹配 ${formatInteger(list.missing)} 家 · 待核实 ${formatInteger(gaps - list.missing)} 家` : "全部参报门店已匹配"} />
    <MetricCard label="未覆盖门店线索" value={`${formatInteger(list.affected_leads)} 条`}
      meta={`占全部 ${formatInteger(list.total_leads)} 条的 ${formatPercent(list.affected_leads / list.total_leads)}`}
      description="仅统计昨日有新分配的门店。关联线索含前日考核样本、昨日新分配、有效跟进、首跟超时和日末待跟。按订单去重，同一条线索跨店转派也只算一次。" interactiveTooltip />
    <MetricCard label="密送地址" value={`${formatInteger(addresses)} 个`}
      meta={`门店 ${formatInteger(list.branches.length)} · 管理人员 ${formatInteger(list.managers.length)}`} />
  </MetricStrip>;
}

const region = (store: DailyStore) => store.region.split(" / ").slice(-2).join(" / ") || "归属待核对";

const columns: Column<Gap>[] = [
  { key: "store", title: "未覆盖门店", align: "left", sticky: true, minWidth: 220, render: row => row.store.name },
  { key: "count", title: "涉及线索（条）", align: "right", numeric: true, width: 140,
    render: row => <strong>{formatInteger(row.lead_count)}</strong> },
  { key: "region", title: "大区 / 区域", align: "left", minWidth: 165,
    render: row => region(row.store) },
  { key: "code", title: "服务店编码", align: "left", nowrap: true, mono: true, width: 155,
    render: row => row.store.service_store_code || "—" },
  { key: "reason", title: "未覆盖原因", align: "left", minWidth: 198,
    render: row => <StatusChip tone="warning">{row.reason}</StatusChip> },
];

export function UncoveredStores({ list, stores }: { list: DailyRecipients; stores: DailyStore[] }) {
  const byId = new Map(stores.map(store => [store.store_id, store]));
  const rows = list.issues.map(issue => ({ ...issue, store: byId.get(issue.store_id)! }));
  return <ClueDailyTable rows={rows} columns={columns} />;
}
