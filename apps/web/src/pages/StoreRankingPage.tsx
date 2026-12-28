import { currentEstimateMonth } from "../utils/statementMonth";
import { DailyCommissionPanel } from "../components/DailyCommissionPanel";
import { useEffect, useState } from "react";
import { fetchCommissionRanking, fetchSettlementFilterMeta } from "../api/client";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar, FilterField } from "../components/Filters";
import { FieldInput, SelectField } from "../components/FormControls";
import { MetricCard } from "../components/MetricCard";
import { ResourceNotice, ResourcePanel } from "../components/ResourceState";
import { TablePagination } from "../components/TablePagination";
import { MetricStrip, PageHeader, SectionCard } from "../components/layout";
import { usePublishedView } from "../hooks/usePublishedView";
import type {
  CommissionRankingBasis,
  CommissionRankingRow,
  SettlementFilterMetaData,
} from "../types/dashboard";
import { apiErrorText, isPublicationPeriodNotReady } from "../utils/apiErrors";
import { replaceBusinessFiltersInUrl } from "../utils/businessFilters";
import { formatCurrency } from "../utils/format";
import { initialStatementMonth } from "../utils/statementMonth";

interface StoreRankingPageProps {
  searchParams: URLSearchParams;
}

const PAGE_SIZE = 20;
const SEARCH_MAX_LENGTH = 255;
const DEFAULT_RANKING_BASIS = "PROMOTION_FEE_MONTH";
const PERIOD_UNAVAILABLE = "本账期分佣数据尚未准备完成，可切换账期查看。";
const PARTIAL_RESULTS = "本账期数据尚未齐全，当前显示可用结果。";
const METRICS = [
  { key: "salesCommissionBaseCent", value: "SALES_BASE_MONTH", label: "分佣销售基数", period: "按支付月" },
  { key: "verifiedCommissionBaseCent", value: "VERIFIED_BASE_MONTH", label: "分佣核销基数", period: "按核销月" },
  { key: "promotionMonthFeeCent", value: "PROMOTION_FEE_MONTH", label: "当期推广服务费", period: "按核销账期" },
] as const;

function displayAmount(value: number | undefined): string {
  return value == null ? "—" : formatCurrency(value);
}

const columns: Column<CommissionRankingRow>[] = [
  { key: "rank", title: "排名", align: "center", sticky: true, render: (row) => <span className="rank-badge">{row.rank}</span> },
  { key: "store", title: "门店", align: "left", minWidth: 180, render: (row) => row.storeName },
  ...METRICS.map<Column<CommissionRankingRow>>(({ key, label }) => ({
    key,
    title: label,
    align: "right",
    numeric: true,
    minWidth: 130,
    render: (row) => displayAmount(row[key]),
  })),
];

function initialRankingBasis(searchParams: URLSearchParams): CommissionRankingBasis {
  switch (searchParams.get("rankingBasis") ?? searchParams.get("sortBy")) {
    case "SALES_BASE_MONTH":
    case "SALES_AMOUNT_CUMULATIVE":
    case "SALES_AMOUNT":
    case "salesAmountCent":
      return "SALES_BASE_MONTH";
    case "VERIFIED_BASE_MONTH":
    case "VERIFIED_AMOUNT_CUMULATIVE":
    case "VERIFIED_AMOUNT":
    case "verifiedAmountCent":
      return "VERIFIED_BASE_MONTH";
    default:
      return DEFAULT_RANKING_BASIS;
  }
}

function selectedProductType(productType: string, meta?: SettlementFilterMetaData): string {
  const allowedTypes = meta?.commissionRankingProductTypes;
  if (productType && (!meta || productType === "all" || allowedTypes?.includes(productType))) {
    return productType;
  }

  const defaultType = meta?.defaultProductType;
  return defaultType && allowedTypes?.includes(defaultType) ? defaultType : "all";
}

function productLabel(value: string): string {
  return value === "all" ? "全部商品" : value;
}

export function StoreRankingPage({ searchParams }: StoreRankingPageProps) {
  const [periodKey, setPeriodKey] = useState(() => initialStatementMonth(searchParams));
  const [productType, setProductType] = useState(searchParams.get("productType") ?? searchParams.get("product_type") ?? "");
  const [query, setQuery] = useState(() => Array.from(searchParams.get("q") ?? "").slice(0, SEARCH_MAX_LENGTH).join(""));
  const [page, setPage] = useState(1);
  const [rankingBasis, setRankingBasis] = useState(() => initialRankingBasis(searchParams));

  const searchQuery = query.trim();

  const rankingResource = usePublishedView(
    (id) => fetchSettlementFilterMeta("settlement", id, { includeCommissionRanking: true }),
    (filters, publication_id) => fetchCommissionRanking({
      publication_id,
      periodKey,
      productType: selectedProductType(productType, filters),
      q: searchQuery || undefined,
      rankingBasis,
      page,
      pageSize: PAGE_SIZE,
    }),
    [periodKey, productType, searchQuery, rankingBasis, page],
  );
  const meta = rankingResource.filters?.data;
  const activeProductType = selectedProductType(productType, meta);

  useEffect(() => replaceBusinessFiltersInUrl({
    periodKey,
    month: undefined,
    productType: productType ? activeProductType : undefined,
    product_type: undefined,
    q: searchQuery || undefined,
    rankingBasis,
    periodType: undefined,
    sortBy: undefined,
    sortOrder: undefined,
  }), [periodKey, productType, activeProductType, searchQuery, rankingBasis]);

  const monthOptions = [...new Set([periodKey, currentEstimateMonth(), ...(meta?.commissionRankingMonths ?? []), ...(meta?.statementMonths ?? [])])];
  const productOptions = [...new Set(["all", ...(meta?.commissionRankingProductTypes ?? []), activeProductType])];
  const ranking = rankingResource.data?.data;
  const rows = ranking?.list ?? [];
  const periodBlocked = isPublicationPeriodNotReady(rankingResource.rawError);
  const partial = ranking?.dataStatus === "PARTIAL";
  const totals = partial && !ranking?.total ? undefined : ranking?.totals;
  const rankingError = rankingResource.rawError
    ? apiErrorText(rankingResource.rawError, "榜单暂不可用，请稍后重试。", {
        403: "当前账号没有查看该榜单的权限。",
        422: "榜单筛选条件不合法，请重新选择。",
      })
    : rankingResource.error;

  const productNotice = meta && productType && productType !== activeProductType
    ? `原商品类型当前不可用，已切换为${productLabel(activeProductType)}。`
    : undefined;
  const statusNotice = periodBlocked ? PERIOD_UNAVAILABLE : partial ? PARTIAL_RESULTS : rankingResource.data?.fallbackReason;
  const notice = [statusNotice, productNotice].filter(Boolean).join(" ");

  return (
    <div className="page-stack settlement-ranking-page">
      <PageHeader title="全国门店月度榜单" description="仅统计直播和短视频渠道。" />
      <FilterBar>
        <SelectField
          disabled={!meta}
          label="账期"
          value={periodKey}
          onChange={(value) => { setPeriodKey(value); setPage(1); }}
          options={monthOptions.map((value) => ({ value, label: value }))}
        />
        <SelectField
          disabled={!meta}
          label="商品类型"
          value={activeProductType}
          onChange={(value) => { setProductType(value); setPage(1); }}
          options={productOptions.map((value) => ({ value, label: productLabel(value) }))}
        />
        <FilterField label="搜索门店">
          <FieldInput
            value={query}
            maxLength={SEARCH_MAX_LENGTH}
            placeholder="输入门店名称"
            onChange={(event) => {
              setQuery(event.target.value);
              setPage(1);
            }}
          />
        </FilterField>
        <SelectField
          disabled={!meta}
          label="排行依据"
          value={rankingBasis}
          onChange={(value) => {
            setRankingBasis(value as CommissionRankingBasis);
            setPage(1);
          }}
          options={METRICS.map(({ value, label }) => ({ value, label }))}
        />
      </FilterBar>
      <DailyCommissionPanel view="ranking" month={periodKey} productType={activeProductType} q={searchQuery}
        sort={rankingBasis === "SALES_BASE_MONTH" ? "promotion_base" : rankingBasis === "VERIFIED_BASE_MONTH" ? "management_base" : "promotion"}>
      <ResourceNotice analysis
        loading={rankingResource.loading || rankingResource.refreshing}
        fallbackReason={notice}
        error={periodBlocked ? undefined : rankingError}
      />
      {ranking || periodBlocked ? (
        <>
          <MetricStrip columns={3} className="store-summary-metrics" ariaLabel="当月分佣指标">
            {METRICS.map(({ key, label, period }) => (
              <MetricCard key={key} label={label} value={displayAmount(totals?.[key])} meta={periodKey >= "2026-12" ? "按核销月" : period} />
            ))}
          </MetricStrip>
          <SectionCard className="content-section" title="门店排名" description={ranking ? `共 ${ranking.total} 家门店` : undefined}>
            {ranking ? (
              <DataTable
                columns={columns}
                rows={rows}
                stickyHeader="container"
                emptyText={partial ? "当前筛选下暂无可用的门店结果。" : "当前筛选下没有门店结果。"}
                rowHref={ranking.scopeMode === "AUTHORIZED" ? (row) => `/settlement?storeId=${encodeURIComponent(row.storeId)}&month=${periodKey}&productType=${encodeURIComponent(activeProductType)}` : undefined}
              />
            ) : <ResourcePanel>暂无已发布的排名。</ResourcePanel>}
            {ranking?.scopeMode === "AUTHORIZED" ? (
              <TablePagination
                page={ranking.page}
                pageSize={ranking.pageSize}
                total={ranking.total}
                totalPages={Math.max(1, Math.ceil(ranking.total / ranking.pageSize))}
                rowsOnPage={rows.length}
                loading={rankingResource.loading}
                onPageChange={setPage}
              />
            ) : null}
          </SectionCard>
        </>
      ) : null}
      </DailyCommissionPanel>
    </div>
  );
}
