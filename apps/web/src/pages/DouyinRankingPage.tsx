import { useMemo, useState } from "react";
import { Button } from "../components/Button";
import { DouyinRankingExportDialog } from "../components/DouyinRankingExportDialog";
import { RANKING_METRIC_OPTIONS, type RankingMetric } from "../utils/rankingOptions";
import { fetchDouyinRanking } from "../api/client";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar, FilterField } from "../components/Filters";
import { FieldInput, SelectField } from "../components/FormControls";
import { TooltipLabel } from "../components/TooltipLabel";
import { MetricCard } from "../components/MetricCard";
import { MetricStrip, PageHeader, SectionCard } from "../components/layout";
import { TablePagination } from "../components/TablePagination";
import { ResourceNotice, ResourcePanel, resourceSourceLabel } from "../components/ResourceState";
import { usePublishedResource } from "../hooks/usePublishedResource";
import type { DouyinRankingLevel, DouyinRankingRow } from "../types/dashboard";
import { formatInteger, formatPercent } from "../utils/format";
import {
  CLUE_PRODUCT_SCOPE_OPTIONS,
  FOLLOW_24H_DESCRIPTION,
  FOLLOW_ANY_DESCRIPTION,
  SELF_STORE_VERIFICATION_DESCRIPTION,
  ORDER_VERIFICATION_DESCRIPTION,
  VERIFICATION_RATE_DESCRIPTION,
  LINKED_VERIFICATION_DESCRIPTION,
} from "../utils/clueMetrics";
import {
  RANKING_EARLIEST_DATE,
  normalizeRankingDateRange,
  updateRankingPeriodEnd,
  updateRankingPeriodStart,
} from "../utils/douyinRankingDates";

interface DouyinRankingPageProps {
  searchParams: URLSearchParams;
}

const PAGE_SIZE = 50;
const LEVEL_OPTIONS: Array<{ value: DouyinRankingLevel; label: string }> = [
  { value: "group", label: "集团" },
  { value: "service_center", label: "服务中心" },
  { value: "district", label: "大区" },
  { value: "area", label: "区域" },
  { value: "store", label: "门店" },
];

function displayRate(value: number | null | undefined) {
  return value === undefined ? "暂不可用" : value === null ? "暂无样本" : formatPercent(value);
}

function displayAverage(value: number | null | undefined) {
  return value === null || value === undefined ? "暂无数据" : value.toFixed(2);
}

function displayCount(value: number | null | undefined) {
  return value === null || value === undefined ? "—" : formatInteger(value);
}

function AuxiliaryFollowRates({ metrics }: { metrics: Pick<DouyinRankingRow, "followAnyRate" | "followRate" | "followAnyNumerator" | "followAnyDenominator" | "followDenominator"> | undefined }) {
  const rate = metrics?.followAnyRate !== undefined ? metrics.followAnyRate : metrics?.followRate;
  return <span className="ranking-follow-auxiliary">
    <small><TooltipLabel label="累计跟进率（辅助）" description={FOLLOW_ANY_DESCRIPTION} interactive hideIcon /> {displayRate(rate)}（{displayCount(metrics?.followAnyNumerator)}/{displayCount(metrics?.followAnyDenominator ?? metrics?.followDenominator)}）</small>
  </span>;
}

function drilldownHref(
  row: DouyinRankingRow,
  level: DouyinRankingLevel,
  periodStart: string,
  periodEnd: string,
  groupName: string,
  serviceCenterName: string,
  districtName: string,
  areaName: string,
  sortBy: RankingMetric,
  productScope: string,
) {
  const params = new URLSearchParams({ periodStart, periodEnd, sortBy, productScope });
  if (level === "group") {
    params.set("level", "service_center");
    params.set("groupName", row.name);
  } else if (level === "service_center") {
    params.set("level", "district");
    params.set("groupName", groupName);
    params.set("serviceCenterName", row.name);
  } else if (level === "district") {
    params.set("level", "area");
    params.set("groupName", groupName);
    params.set("serviceCenterName", serviceCenterName);
    params.set("districtName", row.name);
  } else if (level === "area") {
    params.set("level", "store");
    params.set("groupName", groupName);
    params.set("serviceCenterName", serviceCenterName);
    params.set("districtName", districtName);
    params.set("areaName", row.name);
  } else {
    return undefined;
  }
  return `/metrics/douyin-ranking?${params.toString()}`;
}

export function DouyinRankingPage({ searchParams }: DouyinRankingPageProps) {
  const initialRange = useMemo(() => normalizeRankingDateRange(searchParams), [searchParams]);
  const [periodStart, setPeriodStart] = useState(initialRange.periodStart);
  const [periodEnd, setPeriodEnd] = useState(initialRange.periodEnd);
  const [level, setLevel] = useState<DouyinRankingLevel>(
    (searchParams.get("level") as DouyinRankingLevel) || "group",
  );
  const [groupName, setGroupName] = useState(searchParams.get("groupName") ?? "");
  const [serviceCenterName, setServiceCenterName] = useState(searchParams.get("serviceCenterName") ?? "");
  const [districtName, setDistrictName] = useState(searchParams.get("districtName") ?? "");
  const [areaName, setAreaName] = useState(searchParams.get("areaName") ?? "");
  const [page, setPage] = useState(1);
  const [sortBy, setSortBy] = useState<RankingMetric>(() => RANKING_METRIC_OPTIONS.find((item) => item.value === searchParams.get("sortBy"))?.value ?? "order_average");
  const [productScope, setProductScope] = useState(() => ["all", "jingcheng", "byd"].includes(searchParams.get("productScope") ?? "") ? searchParams.get("productScope")! : "jingcheng");
  const productLabel = CLUE_PRODUCT_SCOPE_OPTIONS.find((item) => item.value === productScope)?.label ?? "全部商品";
  const [exportOpen, setExportOpen] = useState(false);

  const rankingResource = usePublishedResource(
    (publication_id) => fetchDouyinRanking({
      publication_id,
      productScope,
      periodStart,
      periodEnd,
      level,
      groupName: groupName || undefined,
      serviceCenterName: serviceCenterName || undefined,
      districtName: districtName || undefined,
      areaName: areaName || undefined,
      page,
      pageSize: PAGE_SIZE,
      sortBy,
      sortOrder: "DESC",
    }),
    [productScope, periodStart, periodEnd, level, groupName, serviceCenterName, districtName, areaName, page, sortBy],

  );
  const ranking = rankingResource.data?.data;
  const publication = rankingResource.data?.meta.publication;
  const metricsWarming = Boolean(publication && publication.taskMetricsContract !== "clue-task-v3");
  const hasQualityIssues = Object.entries(ranking?.qualityJson ?? {}).some(
    ([key, count]) => key !== "followRoundsUnderObservation" && count > 0,
  );
  const error = rankingResource.error;
  const rows = ranking?.rows ?? [];
  const totals = ranking?.totals;
  const sourceLabel = ranking?.dataMode === "synthetic" ? "虚拟测试快照" : resourceSourceLabel(rankingResource.data, rankingResource.loading);

  const orderDescription = `所选日期内门店及所属职人的全渠道${productLabel}订单数，按订单去重、期初组织归属汇总。`;
  const averageDescription = "订单量 ÷ 适用门店数（含零销量门店）。名单和组织归属按统计开始日固定。";
  const metricTitle = (label: string, description: string) => <TooltipLabel label={label} description={description} interactive hideIcon />;
  const columns: Column<DouyinRankingRow>[] = [
    { key: "rank", title: "排名", align: "center", nowrap: true, render: (row) => <span className="rank-badge">{row.rank ?? "—"}</span> },
    {
      key: "name",
      title: LEVEL_OPTIONS.find((item) => item.value === level)?.label ?? "组织",
      align: "left",
      minWidth: level === "store" ? 180 : 100,
      render: (row) => {
        const href = drilldownHref(row, level, periodStart, periodEnd, groupName, serviceCenterName, districtName, areaName, sortBy, productScope);
        return href ? <a href={href}>{row.name}</a> : row.name;
      },
    },
    { key: "storeCount", title: metricTitle("适用门店数", averageDescription), align: "right", numeric: true, render: (row) => formatInteger(row.storeCount) },
    { key: "orderCount", title: metricTitle("抖音订单量", orderDescription), align: "right", numeric: true, render: (row) => formatInteger(row.orderCount) },
    { key: "orderAverage", title: metricTitle("店均订单量", averageDescription), align: "right", numeric: true, render: (row) => displayAverage(row.orderAverage) },
    { key: "follow24hRate", title: metricTitle("24小时跟进率（考核）", FOLLOW_24H_DESCRIPTION), align: "right", numeric: true, render: (row) => <><span className="ranking-follow-main">{displayRate(metricsWarming ? undefined : row.follow24hRate)}（{displayCount(metricsWarming ? undefined : row.followNumerator)}/{displayCount(metricsWarming ? undefined : row.followDenominator)}）</span><AuxiliaryFollowRates metrics={metricsWarming ? undefined : row} /></> },
    { key: "verificationRate", title: metricTitle("线索自店核销率（考核）", VERIFICATION_RATE_DESCRIPTION), align: "right", numeric: true, render: (row) => `${displayRate(metricsWarming ? undefined : row.verificationRate)}（${displayCount(metricsWarming ? undefined : row.verificationNumerator)}/${displayCount(metricsWarming ? undefined : row.verificationDenominator)}）` },
    { key: "linkedVerificationRate", title: metricTitle("线索核销率（参考）", LINKED_VERIFICATION_DESCRIPTION), align: "right", numeric: true, render: (row) => `${displayRate(metricsWarming ? undefined : row.linkedVerificationRate)}（${displayCount(metricsWarming ? undefined : row.linkedVerificationNumerator)}/${displayCount(metricsWarming ? undefined : row.verificationDenominator)}）` },
    { key: "orderVerificationRate", title: metricTitle("订单核销率（非考核）", ORDER_VERIFICATION_DESCRIPTION), align: "right", numeric: true, render: (row) => `${displayRate(metricsWarming ? undefined : row.orderVerificationRate)}（${displayCount(metricsWarming ? undefined : row.orderVerificationNumerator)}/${displayCount(metricsWarming ? undefined : row.orderVerificationDenominator)}）` },
    { key: "selfStoreVerificationCount", title: metricTitle("抖音核销量（非考核）", SELF_STORE_VERIFICATION_DESCRIPTION), align: "right", numeric: true, render: (row) => metricsWarming || row.selfStoreVerificationCount == null ? "暂不可用" : formatInteger(row.selfStoreVerificationCount) },
  ];

  return (
    <div className="page-stack">
      <PageHeader
        description="按集团、服务中心、大区、区域和门店查看抖音订单、线索跟进与核销表现。"
        eyebrow="指标看板 · 抖音打榜"
        title="抖音经营打榜看板"
      />
      {exportOpen && <DouyinRankingExportDialog publicationId={rankingResource.data?.meta.publication?.id} periodStart={periodStart} periodEnd={periodEnd} today={initialRange.today} level={level}
        productScope={productScope} filters={{ groupName, serviceCenterName, districtName, areaName }} onClose={() => setExportOpen(false)} />}
      <ResourceNotice analysis loading={rankingResource.loading} error={error} fallbackReason={rankingResource.data?.fallbackReason} />
      {ranking?.dataMode === "synthetic" && <ResourcePanel>{ranking.previewNote} 快照：{ranking.snapshotId}</ResourcePanel>}
      {ranking?.dataMode === "business" && hasQualityIssues && <ResourcePanel>部分数据的门店归属或历史绑定资料尚待核验，当前排名仅供参考；未能唯一归属的数据暂未计入。</ResourcePanel>}
      <FilterBar
        actions={
          <>
            <Button disabled={!rankingResource.data} onClick={() => setExportOpen(true)} variant="secondary">导出排行</Button>
            <Button type="button" disabled={rankingResource.loading || rankingResource.refreshing} onClick={rankingResource.reload} variant="secondary">刷新数据</Button>
          </>
        }
      >
        <SelectField label="商品范围" value={productScope} onChange={(value) => { setProductScope(value); setPage(1); }} options={CLUE_PRODUCT_SCOPE_OPTIONS} />
        <FilterField label="开始日期"><FieldInput type="date" min={RANKING_EARLIEST_DATE} max={initialRange.today} value={periodStart} onChange={(event) => { const next = updateRankingPeriodStart(event.target.value, periodEnd, initialRange.today); setPeriodStart(next.periodStart); setPeriodEnd(next.periodEnd); setPage(1); }} /></FilterField>
        <FilterField label="结束日期"><FieldInput type="date" min={periodStart} max={initialRange.today} value={periodEnd} onChange={(event) => { setPeriodEnd(updateRankingPeriodEnd(event.target.value, periodStart, initialRange.today)); setPage(1); }} /></FilterField>
        <SelectField label="查看层级" value={level} onChange={(value) => { setLevel(value as DouyinRankingLevel); setPage(1); }} options={LEVEL_OPTIONS} />
        <SelectField label="排名依据" value={sortBy} onChange={(value) => { setSortBy(value as RankingMetric); setPage(1); }} options={RANKING_METRIC_OPTIONS} />
        <FilterField label="集团"><FieldInput value={groupName} placeholder="按名称筛选" onChange={(event) => { setGroupName(event.target.value); setPage(1); }} /></FilterField>
        <FilterField label="服务中心"><FieldInput value={serviceCenterName} placeholder="按名称筛选" onChange={(event) => { setServiceCenterName(event.target.value); setPage(1); }} /></FilterField>
        <FilterField label="大区"><FieldInput value={districtName} placeholder="按名称筛选" onChange={(event) => { setDistrictName(event.target.value); setPage(1); }} /></FilterField>
        <FilterField label="区域"><FieldInput value={areaName} placeholder="按名称筛选" onChange={(event) => { setAreaName(event.target.value); setPage(1); }} /></FilterField>
      </FilterBar>
      {!ranking && rankingResource.loading ? <ResourcePanel>正在加载打榜指标…</ResourcePanel> : !ranking ? <ResourcePanel tone="error">打榜看板暂不可用。</ResourcePanel> : (
        <>
          <MetricStrip columns={6}>
            <MetricCard interactiveTooltip hideTooltipIcon label="抖音订单量" value={formatInteger(totals?.orderCount ?? 0)} meta={<><TooltipLabel label="店均订单量" description={averageDescription} interactive hideIcon /> {displayAverage(totals?.orderAverage)}</>} description={orderDescription} />
            <MetricCard interactiveTooltip hideTooltipIcon label="24小时跟进率（考核）" value={displayRate(metricsWarming ? undefined : totals?.follow24hRate)} meta={<><div>有效 {displayCount(metricsWarming ? undefined : totals?.followNumerator)} / 样本 {displayCount(metricsWarming ? undefined : totals?.followDenominator)}</div><AuxiliaryFollowRates metrics={metricsWarming ? undefined : totals} /></>} description={`${productLabel}对应的正式分配任务。${FOLLOW_24H_DESCRIPTION}`} />
            <MetricCard interactiveTooltip hideTooltipIcon label="线索自店核销率（考核）" value={displayRate(metricsWarming ? undefined : totals?.verificationRate)} meta={`核销 ${displayCount(metricsWarming ? undefined : totals?.verificationNumerator)} / 接收线索 ${displayCount(metricsWarming ? undefined : totals?.verificationDenominator)}`} description={VERIFICATION_RATE_DESCRIPTION} />
            <MetricCard interactiveTooltip hideTooltipIcon label="线索核销率（参考）" value={displayRate(metricsWarming ? undefined : totals?.linkedVerificationRate)} meta={`核销 ${displayCount(metricsWarming ? undefined : totals?.linkedVerificationNumerator)} / 接收线索 ${displayCount(metricsWarming ? undefined : totals?.verificationDenominator)}`} description={LINKED_VERIFICATION_DESCRIPTION} />
            <MetricCard interactiveTooltip hideTooltipIcon label="订单核销率（非考核）" value={displayRate(metricsWarming ? undefined : totals?.orderVerificationRate)} meta={`核销 ${displayCount(metricsWarming ? undefined : totals?.orderVerificationNumerator)} / 售出 ${displayCount(metricsWarming ? undefined : totals?.orderVerificationDenominator)}`} description={ORDER_VERIFICATION_DESCRIPTION} />
            <MetricCard interactiveTooltip hideTooltipIcon label="抖音核销量（非考核）" value={metricsWarming || totals?.selfStoreVerificationCount == null ? "暂不可用" : formatInteger(totals.selfStoreVerificationCount)} meta="按该店首次有效核销日期计单" description={SELF_STORE_VERIFICATION_DESCRIPTION} />
          </MetricStrip>
          <SectionCard
            className="content-section"
            description={`共 ${ranking.total} 个结果 · 统计 ${ranking.periodStart.slice(0, 10)} 至 ${ranking.periodEnd.slice(0, 10)} · 数据源：${sourceLabel}`}
            title={`${LEVEL_OPTIONS.find((item) => item.value === level)?.label ?? "组织"}排名 · ${RANKING_METRIC_OPTIONS.find((item) => item.value === sortBy)?.label}`}
          >
            {rows.length ? <DataTable tableClassName="douyin-metric-table" columns={columns} rows={rows} /> : <ResourcePanel>当前统计范围没有可展示数据，请检查筛选范围及快照更新状态。</ResourcePanel>}
            <TablePagination page={page} pageSize={PAGE_SIZE} total={ranking.total}
              totalPages={Math.max(1, Math.ceil(ranking.total / PAGE_SIZE))}
              rowsOnPage={rows.length} loading={rankingResource.loading || rankingResource.refreshing}
              onPageChange={setPage} />
          </SectionCard>
        </>
      )}
    </div>
  );
}
