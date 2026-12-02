import { initialStatementMonth } from "../utils/statementMonth";
import { replaceBusinessFiltersInUrl } from "../utils/businessFilters";
import { useEffect, useState } from "react";
import {
  fetchSettlementFilterMeta,
  fetchSettlementStoreRanking,
} from "../api/client";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar, FilterField } from "../components/Filters";
import { FieldInput, SelectField } from "../components/FormControls";
import { MetricCard } from "../components/MetricCard";
import { ResourceNotice, ResourcePanel } from "../components/ResourceState";
import { TablePagination } from "../components/TablePagination";
import { MetricStrip, PageHeader, SectionCard } from "../components/layout";
import { usePublishedView } from "../hooks/usePublishedView";
import type {
  SettlementStoreRankingRow,
  RankingSortBy,
  StoreFinanceRankingBasis,
} from "../types/dashboard";
import { formatCurrency, formatInteger } from "../utils/format";
import { apiErrorText, isPublicationPeriodNotReady, PUBLICATION_PERIOD_NOT_READY_TEXT } from "../utils/apiErrors";

interface StoreRankingPageProps {
  searchParams: URLSearchParams;
}

const PAGE_SIZE = 20;
const displayMetricCurrency = (value: number | null | undefined) =>
  value === null ? "暂不可用" : value === undefined ? "暂无数据" : formatCurrency(value);
const displayMetricCount = (value: number | null | undefined, unit: string) =>
  value === null ? "暂不可用" : value === undefined ? "暂无数据" : `${formatInteger(value)} ${unit}`;

const RANKING_BASIS_OPTIONS: Array<{ value: StoreFinanceRankingBasis; label: string }> = [
  { value: "SALES_AMOUNT_CUMULATIVE", label: "销售金额（累计）" },
  { value: "VERIFIED_AMOUNT_CUMULATIVE", label: "核销金额（累计）" },
  { value: "PROMOTION_FEE_MONTH", label: "当期推广服务费" },
  { value: "PROMOTION_FEE_CUMULATIVE", label: "累计推广服务费" },
];

function rankingSortByForBasis(basis: StoreFinanceRankingBasis): RankingSortBy {
  if (basis === "SALES_AMOUNT_CUMULATIVE") return "SALES_AMOUNT";
  if (basis === "VERIFIED_AMOUNT_CUMULATIVE") return "VERIFIED_AMOUNT";
  return "PROMOTION_FEE";
}

export function StoreRankingPage({ searchParams }: StoreRankingPageProps) {
  const [periodKey, setPeriodKey] = useState(() => initialStatementMonth(searchParams));
  const [productType, setProductType] = useState(searchParams.get("productType") ?? searchParams.get("product_type") ?? "");
  const [query, setQuery] = useState(searchParams.get("q") ?? "");
  const [page, setPage] = useState(1);
  const [rankingBasis, setRankingBasis] = useState<StoreFinanceRankingBasis>(() => {
    const requested = searchParams.get("rankingBasis");
    // A legacy cumulative view must start from this month's default basis.
    return searchParams.get("periodType") !== "CUMULATIVE" &&
      RANKING_BASIS_OPTIONS.some((option) => option.value === requested)
      ? requested as StoreFinanceRankingBasis : "PROMOTION_FEE_MONTH";
  });

  // Old bookmarks cannot restore cumulative request state. This page has no
  // persisted filter cache; keep the URL canonical for copied links as well.
  useEffect(() => {
    const url = new URL(window.location.href);
    const legacyCumulative = url.searchParams.get("periodType") === "CUMULATIVE";
    const fixed: Record<string, string> = { periodType: "MONTHLY" };
    if (legacyCumulative) Object.assign(fixed, { rankingBasis: "PROMOTION_FEE_MONTH", sortBy: "PROMOTION_FEE", sortOrder: "DESC" });
    let changed = false;
    Object.entries(fixed).forEach(([key, value]) => {
      if (url.searchParams.has(key) && url.searchParams.get(key) !== value) {
        url.searchParams.set(key, value);
        changed = true;
      }
    });
    if (changed) window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
  }, [searchParams]);

  const rankingResource = usePublishedView(
    (id) => fetchSettlementFilterMeta("settlement", id, true),
    async (filters, publication_id) => {
      const readRanking = (basis: StoreFinanceRankingBasis) => fetchSettlementStoreRanking({
        publication_id,
        periodType: "MONTHLY",
        periodKey,
        productType: productType || filters.defaultProductType || "all",
        q: query || undefined,
        sortBy: rankingSortByForBasis(basis),
        sortOrder: "DESC",
        rankingBasis: basis,
        includeCalculated: true,
        page,
        pageSize: PAGE_SIZE,
      });
      try {
        return await readRanking(rankingBasis);
      } catch (error) {
        if (rankingBasis === "PROMOTION_FEE_MONTH" || !isPublicationPeriodNotReady(error)
          || !filters.calculatedPromotionMonths?.includes(periodKey)) throw error;
        const monthly = await readRanking("PROMOTION_FEE_MONTH");
        if (monthly.data.feeSource !== "CALCULATED") throw error;
        return monthly;
      }
    },
    [periodKey, productType, query, rankingBasis, page],
  );
  const metaResource = { ...rankingResource, data: rankingResource.filters };
  const meta = metaResource.data?.data;
  const activePeriodKey = periodKey;
  const activeProductType = productType || meta?.defaultProductType || "all";
  useEffect(() => replaceBusinessFiltersInUrl({ periodKey, month: undefined, productType: productType || undefined, product_type: undefined }), [periodKey, productType]);
  const ranking = rankingResource.data?.data;
  const metaError = metaResource.rawError ? apiErrorText(metaResource.rawError, "筛选条件暂不可用，请稍后重试。") : metaResource.error;
  const rankingError = rankingResource.rawError ? apiErrorText(rankingResource.rawError, "榜单暂不可用，请稍后重试。", { 403: "当前账号没有查看该榜单的权限。", 422: "榜单筛选条件不合法，请重新选择。" }) : rankingResource.error;
  const rows = ranking?.list ?? [];
  const totals = ranking?.totals;
  const availability = ranking?.periodAvailability;
  const periodReadiness = meta?.periodReadiness?.months[activePeriodKey];
  const monthlyClose = periodReadiness?.monthlyClose ?? availability?.monthlyClose;
  const periodBlocked = isPublicationPeriodNotReady(rankingResource.rawError);
  const showsCalculatedFees = ranking?.feeSource === "CALCULATED";
  const unavailableAmount = ranking ? undefined : "—";
  const unavailableNotice = rankingBasis === "PROMOTION_FEE_MONTH"
    ? PUBLICATION_PERIOD_NOT_READY_TEXT
    : "当前排行依据暂不可用，可切换为当期推广服务费。";
  const cumulativeUnavailable = availability?.cumulativeReady === false;
  const incompleteMonths = availability?.incompleteMonths.join("、");
  const periodNotice = showsCalculatedFees ? "本账期账单尚未发布。"
    : periodBlocked ? unavailableNotice
    : ranking && monthlyClose?.status === "partial" ? "当前显示已出账的门店，累计金额暂不可用。"
    : undefined;

  const columns: Column<SettlementStoreRankingRow>[] = [
    { key: "rank", title: "排名", align: "center", nowrap: true, render: (row) => <span className="rank-badge">{row.rank}</span> },
    {
      key: "store",
      title: "门店",
      align: "left",
      minWidth: 180,
      render: (row) => row.storeName,
    },
    { key: "salesAmount", title: "销售金额（累计）", align: "right", numeric: true, render: (row) => displayMetricCurrency(row.salesAmountCumulativeCent) },
    { key: "verifiedAmount", title: "核销金额（累计）", align: "right", numeric: true, render: (row) => displayMetricCurrency(row.verifiedAmountCumulativeCent) },
    { key: "promotionMonth", title: "当期推广服务费", align: "right", numeric: true, minWidth: 150, render: (row) => displayMetricCurrency(row.promotionMonthFeeCent) },
    { key: "promotionCumulative", title: "累计推广服务费", align: "right", numeric: true, minWidth: 150, render: (row) => displayMetricCurrency(row.promotionCumulativeFeeCent) },
  ];

  return (
    <div className="page-stack settlement-ranking-page">
      <PageHeader title="全国门店月度榜单" />
      <ResourceNotice analysis
        loading={rankingResource.loading || rankingResource.refreshing}
        fallbackReason={periodNotice}
        error={periodBlocked ? undefined : rankingError ?? metaError}
      />
      <FilterBar>
        <SelectField disabled={!meta} label="账期" value={activePeriodKey} onChange={(value) => { setPeriodKey(value); setPage(1); }} options={Array.from(new Set([activePeriodKey, ...(meta?.statementMonths ?? [])])).map((value) => ({ value, label: value }))} />
        <SelectField disabled={!meta} label="商品类型" value={activeProductType} onChange={(value) => { setProductType(value); setPage(1); }} options={Array.from(new Set(["all", ...(meta?.productTypes ?? []), activeProductType])).map((value) => ({ value, label: value === "all" ? "全部商品" : value }))} />
        <FilterField label="搜索门店"><FieldInput disabled={!meta} value={query} placeholder="输入门店名称" onChange={(event) => { setQuery(event.target.value); setPage(1); }} /></FilterField>
        <SelectField label="排行依据" value={ranking?.rankingBasis ?? rankingBasis} onChange={(value) => {
          setRankingBasis(value as StoreFinanceRankingBasis);
          setPage(1);
        }} options={RANKING_BASIS_OPTIONS.map((option) => ({
          ...option,
          disabled: cumulativeUnavailable && option.value !== "PROMOTION_FEE_MONTH",
        }))} />
      </FilterBar>
      {monthlyClose?.status !== "partial" && availability?.monthlyReady && cumulativeUnavailable ? (
        <ResourcePanel>本月数据已完整，累计数据{incompleteMonths ? `因 ${incompleteMonths} 尚未完成` : "尚未完成"}，暂不可用。</ResourcePanel>
      ) : null}
      {!ranking && !periodBlocked ? (
        <ResourcePanel tone={rankingResource.loading ? "loading" : "error"}>
          {rankingResource.loading ? "正在加载榜单…" : "榜单暂不可用，请稍后重试。"}
        </ResourcePanel>
      ) : (
        <>
          <MetricStrip className="store-summary-metrics" columns={4}>
            <MetricCard label="销售金额（累计）" value={unavailableAmount ?? displayMetricCurrency(totals?.salesAmountCumulativeCent)} meta={unavailableAmount ? undefined : displayMetricCount(totals?.salesOrderCountCumulative, "笔销售订单")} />
            <MetricCard label="核销金额（累计）" value={unavailableAmount ?? displayMetricCurrency(totals?.verifiedAmountCumulativeCent)} meta={unavailableAmount ? undefined : displayMetricCount(totals?.verifiedOrderCountCumulative, "笔核销订单")} />
            <MetricCard label="当期推广服务费" value={unavailableAmount ?? displayMetricCurrency(totals?.promotionMonthFeeCent)} meta={totals ? (showsCalculatedFees ? "当期已核算金额" : "当期调整后金额") : undefined} />
            <MetricCard label="累计推广服务费" value={unavailableAmount ?? displayMetricCurrency(totals?.promotionCumulativeFeeCent)} meta={totals ? "正式账期累计" : undefined} />
          </MetricStrip>
          <SectionCard
            className="content-section"
            description={ranking ? (ranking.scopeMode === "GLOBAL_TOP_20_EXCEPTION" ? "全国前 20 家门店；明细按门店权限查看" : `共 ${ranking.total} 家门店`) : undefined}
            title="门店排名"
          >
            {ranking ? (
              <DataTable columns={columns} rows={rows} emptyText="当前筛选下没有门店结果。"
                rowHref={ranking.scopeMode === "AUTHORIZED" ? (row) => `/settlement?storeId=${encodeURIComponent(row.storeId)}&month=${activePeriodKey}&productType=${encodeURIComponent(activeProductType)}` : undefined} />
            ) : <ResourcePanel>暂无已发布的排名。</ResourcePanel>}
            {ranking?.scopeMode === "AUTHORIZED" ? <TablePagination page={ranking.page} pageSize={ranking.pageSize} total={ranking.total} totalPages={Math.max(1, Math.ceil(ranking.total / ranking.pageSize))} rowsOnPage={rows.length} loading={rankingResource.loading} onPageChange={setPage} /> : null}
          </SectionCard>
        </>
      )}
    </div>
  );
}
