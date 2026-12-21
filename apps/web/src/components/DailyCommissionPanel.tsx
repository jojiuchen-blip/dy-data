import { useState, type ReactNode } from "react";
import { fetchDailyCommission, type EstimateRow, type EstimateView } from "../api/client";
import { useApiResource } from "../hooks/useApiResource";
import { formatCurrency, formatDateTime } from "../utils/format";
import { currentEstimateMonth } from "../utils/statementMonth";
import { DataTable, type Column } from "./DataTable";
import { SelectField } from "./FormControls";
import { MetricCard } from "./MetricCard";
import { ResourcePanel } from "./ResourceState";
import { TablePagination } from "./TablePagination";
import { MetricStrip, SectionCard } from "./layout";
import { Button } from "./Button";

interface Props {
  view: EstimateView;
  month: string;
  storeId?: string;
  productType?: string;
  q?: string;
  sort?: string;
  direction?: string;
  children?: ReactNode;
}

function money(title: string, key: "promotion" | "management" | "promotionBase" | "managementBase" | "baseCent" | "feeCent"): Column<EstimateRow> {
  return { key, title, align: "right", numeric: true, nowrap: true, render: (row) => formatCurrency(row[key]) };
}

const detail: Column<EstimateRow>[] = [
  { key: "couponId", title: "券 ID", sticky: true, nowrap: true, render: (row) => row.couponId },
  { key: "day", title: "计费日期", nowrap: true, render: (row) => row.day },
  { key: "store", title: "门店", minWidth: 150, render: (row) => row.store },
  { key: "direction", title: "费用", nowrap: true, render: (row) => row.direction === "promotion" ? "推广费 · 应收" : "管理费 · 应付" },
  money("分佣基数", "baseCent"),
  { key: "rate", title: "费率", numeric: true, align: "right", render: (row) => Number(row.rate).toLocaleString("zh-CN", { style: "percent", maximumFractionDigits: 4 }) },
  money("预估费用", "feeCent"),
  { key: "seller", title: "带货账号", minWidth: 160, render: (row) => [row.seller, row.handle].filter(Boolean).join(" · ") || "—" },
  { key: "channel", title: "渠道", nowrap: true, render: (row) => row.channel },
  { key: "product", title: "商品", minWidth: 160, render: (row) => row.product },
  { key: "verifiedAt", title: "核销时间", nowrap: true, render: (row) => row.verifiedAt },
  { key: "orderId", title: "订单编号", nowrap: true, render: (row) => row.orderId },
];

export function DailyCommissionPanel(props: Props) {
  const { view, month, storeId, productType, direction, q, sort, children } = props;
  if (month < "2026-12" || month > currentEstimateMonth() || (view === "store" && !storeId)) return <>{children}</>;
  // A new store, period or filter must not retain the previous store's rows, page or version.
  return <Estimate key={JSON.stringify([view, month, storeId, productType, direction, q, sort])} {...props} />;
}

function Estimate({ view, month, storeId, productType, q, direction, sort, children }: Props) {
  const [page, setPage] = useState(1);
  const [day, setDay] = useState("");
  const [version, setVersion] = useState<string>();
  const resource = useApiResource(
    () => fetchDailyCommission(view, { month, storeId, day: day || undefined, productType, q, page, direction,
      sort, publication_id: version }),
    [day, page, version], { clearOnReload: true },
  );
  const data = resource.data?.data;
  const publication = resource.data?.meta.publication;
  if (resource.error) return <><ResourcePanel tone="error">预估读取失败，请刷新重试。</ResourcePanel>{children}</>;
  if (!data) return <ResourcePanel>正在读取分佣预估…</ResourcePanel>;
  if (data.status === "formal") return <>{children}</>;
  if (data.status !== "estimate") return <>{month === currentEstimateMonth() &&
    <ResourcePanel>本月预估尚未更新。每天北京时间 8 点开始核对前一天的数据。</ResourcePanel>}{children}</>;
  const asOf = `数据截至 ${data.through} · 销售归属按 ${data.rosterAt.slice(0, 10)} 名册 · 更新于 ${formatDateTime(publication?.publishedAt)}`;
  const warning = publication && ["failed", "stale"].includes(publication.status)
    ? "本次更新尚未完成，当前展示上次核对结果。" : "";
  if (view === "status") return <SectionCard title="每日分佣预估" description={asOf}>
    <p>{warning}每天北京时间 8 点开始核对，月底单独锁账。</p>
    {data.stores !== undefined && <p>已覆盖 {data.coverageDays} 天，{data.stores} 家门店，{data.matched} 张核销券通过核对。</p>}
    {data.reasons && <details><summary>查看单列及排除原因</summary>
      {Object.entries(data.reasons).map(([key, count]) => <p key={key}>{key} · {count}</p>)}</details>}
  </SectionCard>;
  const grouped = ["ranking", "management", "promotion"].includes(view);
  const showPromotion = direction !== "management" && view !== "management";
  const showManagement = direction !== "promotion" && view !== "promotion";
  const columns: Column<EstimateRow>[] = [
    { key: "rank", title: "排名", sticky: true, numeric: true, render: (row) => row.rank },
    { key: "store", title: "门店", minWidth: 160, render: (row) => row.store },
    ...(showPromotion ? [money("分佣销售基数", "promotionBase"), money("预估推广服务费", "promotion")] : []),
    ...(showManagement ? [money("分佣核销基数", "managementBase"), money("预估管理服务费", "management")] : []),
  ];
  const count = Number(data.through.slice(-2));
  const dates = Array.from({ length: count }, (_, i) => `${month}-${String(count - i).padStart(2, "0")}`);
  const totals = data.totals;
  return <>
    <SectionCard title={`${month} 分佣预估`} description={asOf}
      actions={<Button variant="secondary" size="sm" onClick={() => { setVersion(undefined); setPage(1); resource.reload(); }}>刷新</Button>}>
      <MetricStrip columns={showPromotion && showManagement ? 4 : 3} ariaLabel="月内分佣预估">
        {showPromotion && <MetricCard label="分佣销售基数" value={formatCurrency(totals.promotionBase)} meta="按核销月" />}
        {showPromotion && <MetricCard label="预估应收推广服务费" value={formatCurrency(totals.promotion)} meta={`${data.through} 新增 ${formatCurrency(totals.promotionLatest)}`} />}
        {showManagement && <MetricCard label="分佣核销基数" value={formatCurrency(totals.managementBase)} meta="按核销月" />}
        {showManagement && <MetricCard label="预估应付管理服务费" value={formatCurrency(totals.management)} meta={`${data.through} 新增 ${formatCurrency(totals.managementLatest)}`} />}
      </MetricStrip>
      <p>{warning}仅含已核对的直播、短视频分佣。负数为退款冲减，异常券单列。月底按最终归属锁账后再确认。{data.hasFormal && "已出账门店请查看正式账单。"}</p>
    </SectionCard>
    <SectionCard title={grouped ? "预估门店排名" : "逐券预估明细"} description={`共 ${data.total} ${grouped ? "家门店" : "条收付记录"}`}
      actions={!grouped && <SelectField label="明细日期" value={day}
        onChange={(value) => { setVersion(publication?.id); setPage(1); setDay(value); }}
        options={[{ value: "", label: "本月全部" }, ...dates.map((value) => ({ value, label: value }))]} />}>
      <DataTable columns={grouped ? columns : detail} rows={data.list} stickyHeader="container"
        rowHref={view === "ranking" ? (row) => `/settlement?month=${month}&storeId=${encodeURIComponent(row.storeId)}&productType=${encodeURIComponent(productType || "all")}` : undefined}
        emptyText="当前范围内没有已核对的分佣记录。" />
      <TablePagination page={page} pageSize={data.pageSize} total={data.total}
        totalPages={Math.max(1, Math.ceil(data.total / data.pageSize))} rowsOnPage={data.list.length}
        loading={resource.loading} onPageChange={(value) => { setVersion(publication?.id); setPage(value); }} />
    </SectionCard>
    {data.hasFormal && children}
  </>;
}
