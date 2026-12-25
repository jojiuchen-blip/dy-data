import { useState } from "react";
import { StatusChip } from "./Chips";
import { DataTable, type Column } from "./DataTable";
import { MetricStrip, SectionCard } from "./layout";
import { MetricCard } from "./MetricCard";
import { ResourcePanel } from "./ResourceState";
import { TablePagination } from "./TablePagination";
import type { StoreHistoryData, StoreHistoryLine } from "../types/dashboard";
import { formatCurrency } from "../utils/format";

const money = (value: number | null) => value === null ? "—" : formatCurrency(value);
const columns: Column<StoreHistoryLine>[] = [
  { key: "voucher", title: "券码尾号", sticky: true, mono: true, nowrap: true, render: r => r.voucherTail },
  { key: "order", title: "订单尾号", mono: true, nowrap: true, render: r => r.orderTail },
  { key: "verifiedAt", title: "核销时间", nowrap: true, render: r => r.verifiedAt },
  { key: "product", title: "商品名称", render: r => r.product },
  { key: "channel", title: "成交渠道", nowrap: true, render: r => r.channel },
  { key: "status", title: "原表状态", render: r => <StatusChip tone="neutral">{r.status}</StatusChip> },
  { key: "promotion", title: "推广服务费", align: "right", numeric: true, render: r => money(r.promotionCent) },
  { key: "management", title: "管理服务费", align: "right", numeric: true, render: r => money(r.managementCent) },
  { key: "source", title: "明细表行号", align: "right", numeric: true, render: r => r.sourceRow },
];

export function StoreHistoryPanel({ data }: { data: StoreHistoryData }) {
  const [page, setPage] = useState(1);
  const record = data.registration;
  if (!record) {
    return <ResourcePanel>{data.month} 财务原表已登记，该门店当月没有分账记录。</ResourcePanel>;
  }
  const pageSize = 20;
  const rows = record.lines.slice((page - 1) * pageSize, page * pageSize);
  return (
    <>
      <MetricStrip columns={3}>
        <MetricCard label="当期推广服务费" value={money(record.promotionCent)} meta="本店应收" />
        <MetricCard label="当期管理服务费" value={money(record.managementCent)} meta="本店应付" />
        <MetricCard label="分账券数" value={record.lines.length} meta="同一张券在本店只计一次" />
      </MetricStrip>
      <SectionCard title={`${data.month} 财务原表明细`}
        description={`${record.subject} · 汇总表第 ${record.summaryRows.join("、")} 行。金额按原表登记，空栏显示为“—”。`}>
        <DataTable columns={columns} rows={rows} stickyHeader="container" emptyText="原表有门店汇总行，当月没有分账券。" />
        <TablePagination page={page} pageSize={pageSize} total={record.lines.length} rowsOnPage={rows.length}
          totalPages={Math.max(1, Math.ceil(record.lines.length / pageSize))} onPageChange={setPage} />
      </SectionCard>
    </>
  );
}
