import type { DailyOwners, DailyPoster, DailyRecipients, DailyRobot, DailySendRequest, DailyTarget, DailyView } from "../types/clueDaily";
import { previousShanghaiStatementMonth } from "../utils/statementMonth";
import type { ClueListFilters, ClueStoreResolution } from "../types/clueFilters";
import type { PublicationModule } from "../types/dashboard";
import type { MonthlyTrialData, MonthlyTrialQuery, MonthlyTrialStoreData } from "../types/monthlyTrial";
import {
  defaultMonth,
  defaultStore,
  clueCenterResponses,
  monthlySummaryResponse,
  orderDetails,
  page1Definitions,
  page2Definitions,
  skuProductRulesResponse,
  storeRankingResponse,
} from "../data/mockData";
import {
  CLUE_DEMO_ADMIN_USER,
  CLUE_DEMO_MODE,
  isClueDemoPathname,
} from "../demo/clueDemoMode";
import {
  ClueDemoRepositoryError,
  clueDemoRepository,
} from "../demo/clueDemoRepository";
import type {
  ApiResponse,
  AccountActivationCheckData,
  AccountActivationCheckPayload,
  AccountActivationPayload,
  AccountListData,
  AccountPagePermissionPayload,
  AccountPermissionAuditListData,
  AccountPasswordResetPayload,
  AccountPasswordPayload,
  AccountRow,
  AccountUpsertPayload,
  AccessControlData,
  AdminJobControlAction,
  AdminOperationJob,
  AdminOperationJobDetail,
  AdminOperationsOverview,
  AdminOpsCommand,
  AdminOpsCommandListData,
  AdminUser,
  ClueAssignmentRoundData,
  ClueAllocationAuditLogData,
  ClueAllocationCycleData,
  ClueAllocationCycleDetailData,
  ClueAllocationCycleExecution,
  ClueAllocationCyclePreview,
  ClueAllocationCyclePreviewRequest,
  ClueAllocationCycleRequest,
  ClueAllocationCycleRebuildRequest,
  ClueAllocationDecisionData,
  ClueAllocationEligibleLeadData,
  ClueAllocationRule,
  ClueAllocationRuleCreate,
  ClueAllocationRuleDetailData,
  ClueAllocationRuleListData,
  ClueAllocationRuleVersion,
  ClueAllocationRuleVersionWrite,
  CliAuthorizationApproval,
  McpAuthorizationDecisionResponse,
  McpAuthorizationRequestDetails,
  ClueFilterMetadata,
  ClueFollowUpPayload,
  ClueFollowUpRecord,
  ClueOrderDetail,
  ClueOverviewFilters,
  ClueOverviewMetrics,
  CluePhoneReveal,
  ClueStoreOptionQuery,
  ClueStoreOptionsData,
  ClueHeadquartersPoolData,
  CommissionRulesSummaryData,
  DetailFilters,
  FeedbackCategory,
  FeedbackListData,
  FeedbackRow,
  FeedbackSubmissionPayload,
  FeedbackSubmissionReceipt,
  FeedbackStatus,
  FilterMetaData,
  FeeDirection,
  BillingMetricScope,
  FinanceDisputeDetection,
  FinanceDisputeListData,
  FinanceDisputeRow,
  FinanceImportBatchDetailData,
  FinanceImportBatchListData,
  FinanceImportBatchRow,
  FinanceImportPreviewData,
  FinanceInvoiceListData,
  FinanceInvoiceRow,
  FinanceOrderDetailListData,
  FinanceOrderDetailsQuery,
  FinanceStoreListData,
  FinanceSummaryData,
  SubmittedPromotionInvoiceListData,
  SapSuggestionListData,
  SapSuggestionRow,
  PromotionInvoiceListData,
  PromotionInvoiceDetail,
  PromotionInvoiceLifecycleEventType,
  PromotionInvoiceLifecycleResult,
  PromotionInvoiceReplacementCandidateListData,
  PromotionInvoiceRegistrationPayload,
  PromotionInvoiceRegistrationResult,
  PromotionInvoiceRow,
  StoreBillingConfirmationPayload,
  StoreBillingConfirmationResult,
  StoreBillingDisputeListData,
  StoreBillingDisputePayload,
  StoreBillingDispute,
  StoreBillingStatement,
  StoreBillingStatementListData,
  StoreSettlementDisputeListData,
  StoreSettlementDisputePayload,
  StoreInvoiceStatusData,
  MonthlySettlementData,
  OrderFeeDetailsData,
  CommissionRankingAmounts,
  CommissionRankingBasis,
  NonCommissionOwnerAccountListData,
  NonCommissionOwnerAccountUpdateResult,
  OrderDetailsData,
  ProductTypeVisibilityData,
  ProductTypeVisibilityUpdate,
  RolePermissionImpactData,
  SelectOption,
  SalesDashboardData,
  SettlementViewData,
  ManualSyncResult,
  ManualSyncTarget,
  ImportBatchCommitData,
  ImportBatchDetailData,
  ImportBatchListData,
  ImportBatchUploadData,
  ProductSyncMode,
  ProductSyncRunDetailData,
  ProductSyncRunListData,
  ProductSyncTriggerData,
  SkuFeeRuleCreate,
  SkuFeeRuleItem,
  SkuFeeRuleListData,
  SettlementRebuildResult,
  SkuProductItem,
  SkuProductBulkUpdate,
  SkuProductImportBatch,
  SkuProductImportUploadData,
  SkuProductListData,
  SkuProductManualUpdate,
  SkuSyncHistoryListData,
  SkuProductCommissionRule,
  SkuRuleListData,
  SkuRuleLookupData,
  SkuRuleUpdateResult,
  SyncAdminData,
  SyncConfigUpdate,
  StoreRankingData,
  SettlementFilterMetaData,
  SettlementMonthlyData,
  CommissionRankingData,
  DouyinRankingData,
  DouyinRankingLevel,
  DouyinStoreOrgImportData,
  DouyinRankingConfigurationImportData,
  StoreScoreSnapshotData,
  UnactivatedStoreAccountListData,
} from "../types/dashboard";
import {
  buildSalesDashboardView,
  filterOrderDetails,
  getProductOptions,
  getRankingRows,
  getRankingTotals,
  getSaleMonthOptions,
  getSettlementView,
  getStoreOptions,
  getVerifyMonthOptions,
} from "../utils/settlement";
import {
  clueAssignedDateInShanghai,
  isClueAssignedAtVisible,
} from "../utils/clueVisibility";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "/api/v1";
const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === "true";
const DEFAULT_DETAIL_PAGE_SIZE = 50;
const ALL_MONTHS = "all";
const mockFollowUpRecordsByOrder: Record<string, ClueFollowUpRecord[]> = {};

function isClueDemoRuntime(): boolean {
  return CLUE_DEMO_MODE && isClueDemoPathname(window.location.pathname);
}

type QueryParamValue =
  | string
  | number
  | boolean
  | Array<string | number | boolean>
  | null
  | undefined;
type QueryParams = Record<string, QueryParamValue>;

interface RequestJsonOptions {
  cacheKey?: string;
  forceRefresh?: boolean;
  maxAgeMs?: number;
  signal?: AbortSignal;
}

interface CachedGetResponse {
  expiresAt: number;
  response: ApiResponse<unknown>;
}

const MAX_CACHED_GET_RESPONSES = 100;
const inFlightGetRequests = new Map<
  string,
  Promise<ApiResponse<unknown>>
>();
const cachedGetResponses = new Map<string, CachedGetResponse>();
let requestJsonCacheGeneration = 0;

export interface ApiLoadResult<T> extends ApiResponse<T> {
  usingMock: boolean;
  fallbackReason?: string;
}

interface DetailQuery {
  filters: DetailFilters;
  page: number;
  pageSize: number;
}

interface SalesDashboardQuery {
  store: { store_id: string; store_name: string };
  month: string;
  productType: string;
  trendMonths?: string[];
  year?: number;
  publication_id?: string;
}

interface ClueRoundQuery {
  filters: ClueListFilters;
  page: number;
  pageSize: number;
}

export class ApiRequestError extends Error {
  status: number;
  code?: string;
  requestId?: string;
  fieldErrors?: unknown;
  returnPath?: string;
  reasonCode?: string;
  certificationStatus?: string;

  constructor(status: number, message?: string, detail?: Record<string, unknown>) {
    super(message ?? `API ${status}`);
    this.name = "ApiRequestError";
    this.status = status;
    this.code = typeof detail?.code === "string" ? detail.code : undefined;
    this.requestId = typeof detail?.requestId === "string" ? detail.requestId : undefined;
    this.fieldErrors = detail?.fieldErrors ?? detail?.errors;
    this.returnPath = typeof detail?.returnPath === "string" ? detail.returnPath : undefined;
    this.reasonCode = typeof detail?.reason_code === "string" ? detail.reason_code : undefined;
    this.certificationStatus = typeof detail?.certification_status === "string" ? detail.certification_status : undefined;
  }
}

function demoLoad<T>(factory: () => ApiResponse<T>): Promise<ApiLoadResult<T>> {
  try {
    return Promise.resolve({
      ...factory(),
      usingMock: true,
      fallbackReason: "当前展示合成演示数据。",
    });
  } catch (error) {
    if (error instanceof ClueDemoRepositoryError) {
      return Promise.reject(new ApiRequestError(error.status, error.message));
    }
    return Promise.reject(error);
  }
}

async function apiRequestError(response: Response): Promise<ApiRequestError> {
  let payload: unknown;
  try {
    payload = await response.clone().json();
  } catch {
    payload = undefined;
  }
  const envelope = payload && typeof payload === "object"
    ? payload as Record<string, unknown>
    : undefined;
  const detailValue = envelope?.detail ?? envelope?.error ?? envelope;
  const detail = detailValue && typeof detailValue === "object"
    ? detailValue as Record<string, unknown>
    : undefined;
  const message = typeof detailValue === "string"
    ? detailValue
    : typeof detail?.message === "string"
      ? detail.message
      : undefined;
  return new ApiRequestError(response.status, message, detail);
}

function generatedAt(): string {
  return new Date().toISOString();
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "未知错误";
}

function apiUrl(path: string, params: QueryParams = {}): string {
  const base = API_BASE_URL.startsWith("http")
    ? API_BASE_URL
    : new URL(API_BASE_URL, window.location.origin).toString();
  const url = new URL(`${base.replace(/\/$/, "")}${path}`);

  Object.entries(params).forEach(([key, value]) => {
    if (Array.isArray(value)) {
      value.forEach((item) => {
        url.searchParams.append(key, String(item));
      });
      return;
    }
    if (value !== undefined && value !== null && value !== "") {
      url.searchParams.set(key, String(value));
    }
  });

  return url.toString();
}

function isAuthError(error: unknown): boolean {
  return error instanceof ApiRequestError && [401, 403].includes(error.status);
}

async function requestJson<T>(
  path: string,
  params?: QueryParams,
  options: RequestJsonOptions = {},
): Promise<ApiResponse<T>> {
  const url = apiUrl(path, params);
  const requestKey = `${options.cacheKey ?? "default"}:${url}`;
  const maxAgeMs = Math.max(0, options.maxAgeMs ?? 0);
  const cached = cachedGetResponses.get(requestKey);
  if (!options.forceRefresh && cached) {
    if (cached.expiresAt > Date.now()) {
      return cached.response as ApiResponse<T>;
    }
    cachedGetResponses.delete(requestKey);
  }

  const inFlight = options.signal ? undefined : inFlightGetRequests.get(requestKey);
  if (inFlight) {
    return inFlight as Promise<ApiResponse<T>>;
  }

  const cacheGeneration = requestJsonCacheGeneration;
  const request = fetch(url, {
    credentials: "include",
    headers: { Accept: "application/json" },
    signal: options.signal,
  })
    .then(async (response) => {
      if (!response.ok) {
        throw await apiRequestError(response);
      }
      return response.json() as Promise<ApiResponse<T>>;
    })
    .then((response) => {
      if (maxAgeMs > 0 && cacheGeneration === requestJsonCacheGeneration) {
        if (
          !cachedGetResponses.has(requestKey) &&
          cachedGetResponses.size >= MAX_CACHED_GET_RESPONSES
        ) {
          const oldestKey = cachedGetResponses.keys().next().value;
          if (oldestKey !== undefined) {
            cachedGetResponses.delete(oldestKey);
          }
        }
        cachedGetResponses.set(requestKey, {
          expiresAt: Date.now() + maxAgeMs,
          response,
        });
      }
      return response;
    });
  const trackedRequest = request.finally(() => {
    if (inFlightGetRequests.get(requestKey) === trackedRequest) {
      inFlightGetRequests.delete(requestKey);
    }
  });
  if (!options.signal) {
    inFlightGetRequests.set(
      requestKey,
      trackedRequest as Promise<ApiResponse<unknown>>,
    );
  }
  return trackedRequest;
}

export function clearRequestJsonCache(): void {
  requestJsonCacheGeneration += 1;
  cachedGetResponses.clear();
  inFlightGetRequests.clear();
}

function filenameFromContentDisposition(disposition: string | null): string | null {
  if (!disposition) {
    return null;
  }
  const utf8Match = disposition.match(/filename\*=UTF-8'[^']*'"?([^";]+)/i);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim());
    } catch {
      // An invalid extended filename can still use the server's fallback.
    }
  }
  const asciiMatch = disposition.match(/filename="?([^";]+)"?/i);
  return asciiMatch?.[1] ?? null;
}

async function requestDownload(
  path: string,
  params?: QueryParams,
  body?: unknown,
): Promise<void> {
  const response = await fetch(apiUrl(path, { ...params, locale: "zh-CN" }), {
    credentials: "include",
    method: body === undefined ? "GET" : "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
    headers: { Accept: "text/csv", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
  });

  if (!response.ok) {
    throw await apiRequestError(response);
  }

  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download =
    filenameFromContentDisposition(response.headers.get("Content-Disposition")) ??
    (path.includes("format=xlsx") ? "导入模板.xlsx" : "导出结果.csv");
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(objectUrl);
}

export interface DownloadResult {
  fileName: string;
  result: "SUCCESS" | "EMPTY";
}

async function requestDownloadResult(
  path: string,
  params?: QueryParams,
): Promise<DownloadResult> {
  const response = await fetch(apiUrl(path, { ...params, locale: "zh-CN" }), {
    credentials: "include",
    headers: { Accept: "text/csv" },
  });
  if (!response.ok) {
    throw await apiRequestError(response);
  }
  const blob = await response.blob();
  const fileName =
    filenameFromContentDisposition(response.headers.get("Content-Disposition")) ??
    "财务导出结果.csv";
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = fileName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(objectUrl);
  return {
    fileName,
    result: response.headers.get("X-Export-Result") === "EMPTY" ? "EMPTY" : "SUCCESS",
  };
}

export function fetchClueDaily(date: string, target: DailyTarget, signal: AbortSignal) {
  return requestJson<DailyView>("/admin/clue-daily", { report_date: date || undefined, target }, { signal, forceRefresh: true });
}

export function fetchDailyPoster(date: string, target: DailyTarget, revision: number, digest: string, part: number, signal: AbortSignal) {
  return requestJson<DailyPoster>("/admin/clue-daily/poster", {
    report_date: date, target, revision, digest, part,
  }, { signal, forceRefresh: true });
}

export function fetchDailyOwners(date: string, revision: number, publicationId: string, signal: AbortSignal) {
  return requestJson<DailyOwners>("/admin/clue-daily/owners", {
    report_date: date, revision, publication_id: publicationId,
  }, { signal, forceRefresh: true });
}

export function fetchDailyRecipients(date: string, revision: number, publicationId: string, signal: AbortSignal) {
  return requestJson<DailyRecipients>("/admin/clue-daily/recipients", {
    report_date: date, revision, publication_id: publicationId,
  }, { signal, forceRefresh: true });
}

export function saveDailyRobot(target: DailyTarget, body: Omit<DailyRobot, "target">) {
  return sendJson<DailyRobot>(`/admin/clue-daily/robots/${target}`, { method: "PUT", body });
}

export function sendDailyReport(target: DailyTarget, body: DailySendRequest) {
  return sendJson<{ queued: boolean }>(`/admin/clue-daily/send/${target}`, { body });
}

async function sendJson<T>(
  path: string,
  {
    body,
    headers,
    method = "POST",
    params,
  }: {
    body?: unknown;
    headers?: Record<string, string>;
    method?: "DELETE" | "POST" | "PUT";
    params?: QueryParams;
  } = {},
): Promise<ApiResponse<T>> {
  const response = await fetch(apiUrl(path, params), {
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "include",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      ...headers,
    },
    method,
  });

  if (!response.ok) {
    throw await apiRequestError(response);
  }

  return response.json() as Promise<ApiResponse<T>>;
}

async function sendBareJson<T>(
  path: string,
  {
    body,
    method = "POST",
  }: {
    body?: unknown;
    method?: "POST" | "PUT";
  } = {},
): Promise<T> {
  const response = await fetch(apiUrl(path), {
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "include",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    method,
  });

  if (!response.ok) {
    throw new ApiRequestError(response.status);
  }

  return response.json() as Promise<T>;
}

async function withMockFallback<T>(
  request: () => Promise<ApiResponse<T>>,
  fallback: () => ApiResponse<T>,
  options: { fallbackOnError?: boolean } = {},
): Promise<ApiLoadResult<T>> {
  if (USE_MOCKS) {
    return {
      ...fallback(),
      usingMock: true,
      fallbackReason: "当前展示演示数据。",
    };
  }

  try {
    return { ...(await request()), usingMock: false };
  } catch (error) {
    if (isAuthError(error) || options.fallbackOnError !== true) {
      throw error;
    }
    return {
      ...fallback(),
      usingMock: true,
      fallbackReason: "服务暂不可用，当前展示演示数据。",
    };
  }
}

function optionValues(options: SelectOption[]): string[] {
  return options.map((option) => option.value);
}

function mockMetaResponse(): ApiResponse<FilterMetaData> {
  const productTypes = optionValues(getProductOptions());
  return {
    data: {
      stores: getStoreOptions().map((option) => ({
        store_id: option.value,
        store_name: option.label,
      })),
      product_scopes: [],
      product_scope_type_map: {},
      product_types: productTypes,
      default_product_type: "all",
      sale_months: optionValues(getSaleMonthOptions()),
      verify_months: optionValues(getVerifyMonthOptions()),
    },
    meta: {
      generated_at: generatedAt(),
      source: "mock",
    },
  };
}

function mockCommissionRulesSummaryResponse(): ApiResponse<CommissionRulesSummaryData> {
  return {
    data: {
      non_commission_owner_accounts: [],
      commission_skus: skuProductRulesResponse.data.rows
        .filter(
          (rule) =>
            (rule.is_service_product ?? true) && (rule.commission_rate ?? 0) > 0,
        )
        .map((rule) => ({
          commission_rate: rule.commission_rate ?? 0,
          product_name: rule.product_name ?? "",
          sku_id: rule.sku_id,
        })),
    },
    meta: { generated_at: generatedAt(), source: "contract-mock" },
  };
}

function mockStoreRankingResponse(
  month: string,
  productType: string,
  limit: number,
): ApiResponse<StoreRankingData> {
  const rows = getRankingRows(month, productType).slice(0, limit);
  return {
    data: {
      month,
      product_scope: "all",
      product_type: productType,
      limit,
      totals: getRankingTotals(month, productType),
      rows,
    },
    definitions: page1Definitions,
    meta: {
      ...storeRankingResponse.meta,
      source: "mock",
    },
  };
}

function mockSettlementResponse(
  storeId: string,
  month: string,
  productType: string,
): ApiResponse<SettlementViewData> {
  const view = getSettlementView(
    storeId,
    month,
    productType,
  );
  return {
    data: view,
    definitions: page2Definitions,
    meta: {
      ...monthlySummaryResponse.meta,
      source: `mock:${view.source}`,
    },
  };
}

const SALES_DASHBOARD_DEFINITIONS = [
  {
    key: "total_sales_order_count",
    label: "总销售订单量",
    description:
      "销售归属门店在所选期间卖出的有效订单数，按订单编号去重，退款订单不计入。",
  },
  {
    key: "self_verify_order_count",
    label: "自店核销数",
    description:
      "销售归属门店和实际核销门店都是当前门店的订单数，按订单编号去重，退款订单不计入。",
  },
  {
    key: "self_verify_rate",
    label: "自店核销率",
    description: "自店核销数 / 总销售订单量；总销售订单量为 0 时显示 0。",
  },
  {
    key: "total_verify_order_count",
    label: "实际核销总数",
    description:
      "不管销售归属门店，只要在当前门店于所选期间完成核销即计入，按订单编号去重；一单核销多券也只算一单。",
  },
  {
    key: "actual_verify_amount_cent",
    label: "实际核销金额",
    description:
      "当前门店产生核销后的实收金额合计，退款订单不计入。",
  },
  {
    key: "avg_verify_cycle_days",
    label: "平均核销周期",
    description:
      "当前门店已核销订单从销售时间到核销时间的平均天数，按订单编号去重。",
  },
  {
    key: "cycle_distribution",
    label: "核销周期分布",
    description:
      "按商品类型展示当前门店核销订单从销售时间到核销时间的周期，箱线图展示四分位，散点展示订单样本。",
  },
];

function salesTrendMonths(month: string, trendMonths: string[] = []): string[] {
  return [...new Set([month, ...trendMonths].filter((value) => /^\d{4}-\d{2}$/.test(value)))];
}

function mockSalesDashboardResponse({
  store,
  month,
  productType,
  trendMonths = [],
  year,
  publication_id,
}: SalesDashboardQuery): ApiResponse<SalesDashboardData> {
  return {
    data: buildSalesDashboardView({
      rows: orderDetails,
      store,
      month,
      productType,
      trendMonths: salesTrendMonths(month, trendMonths),
    }),
    definitions: SALES_DASHBOARD_DEFINITIONS,
    meta: {
      generated_at: generatedAt(),
      source: "mock:order-details",
    },
  };
}

function mockOrderDetailsResponse({
  filters,
  page,
  pageSize,
}: DetailQuery): ApiResponse<OrderDetailsData> {
  const filteredRows = filterOrderDetails(orderDetails, filters);
  const safePageSize =
    Number.isFinite(pageSize) && pageSize > 0
      ? Math.min(Math.floor(pageSize), 500)
      : DEFAULT_DETAIL_PAGE_SIZE;
  const totalPages = Math.max(1, Math.ceil(filteredRows.length / safePageSize));
  const safePage =
    Number.isFinite(page) && page > 0
      ? Math.min(Math.floor(page), totalPages)
      : 1;
  const startIndex = (safePage - 1) * safePageSize;

  return {
    data: {
      rows: filteredRows.slice(startIndex, startIndex + safePageSize),
      pagination: {
        page: safePage,
        page_size: safePageSize,
        total: filteredRows.length,
        total_pages: totalPages,
      },
    },
    meta: {
      generated_at: generatedAt(),
      source: "mock",
    },
  };
}

async function requestSalesDashboard({
  store,
  month,
  productType,
  trendMonths = [],
  year,
  publication_id,
}: SalesDashboardQuery): Promise<ApiResponse<SalesDashboardData>> {
  return requestJson<SalesDashboardData>("/dashboard/sales", {
    store_id: store.store_id,
    month,
    product_type: productType,
    trend_months: salesTrendMonths(month, trendMonths),
    year,
    publication_id,
  });
}

function mockClueFiltersResponse(): ApiResponse<ClueFilterMetadata> {
  const visibleRows = mockFilterClueRounds({});
  const visibleStoreIds = new Set(
    visibleRows
      .map((row) => row.assigned_store_id)
      .filter((storeId): storeId is string => Boolean(storeId)),
  );
  const visibleProductTypes = new Set(
    visibleRows
      .map((row) => row.product_type)
      .filter((productType): productType is string => Boolean(productType)),
  );
  const visibleLeadStatuses = new Set(visibleRows.map((row) => row.lead_status));
  const visibleRoundStatuses = new Set(visibleRows.map((row) => row.round_status));
  return {
    data: {
      ...clueCenterResponses.filters.data,
      assigned_stores: clueCenterResponses.filters.data.assigned_stores.filter(
        (store) => visibleStoreIds.has(store.store_id),
      ),
      product_types: clueCenterResponses.filters.data.product_types.filter(
        (productType) => visibleProductTypes.has(productType),
      ),
      lead_statuses: clueCenterResponses.filters.data.lead_statuses.filter(
        (status) => visibleLeadStatuses.has(status),
      ),
      round_statuses: clueCenterResponses.filters.data.round_statuses.filter(
        (status) => visibleRoundStatuses.has(status),
      ),
      default_product_type: "all",
    },
    definitions: clueCenterResponses.filters.definitions,
    meta: {
      ...clueCenterResponses.filters.meta,
      generated_at: generatedAt(),
      source: "mock",
    },
  };
}

function mockStoreDisplayStatus(row: ClueAssignmentRoundData["rows"][number]): string {
  if (row.store_display_status) {
    return row.store_display_status;
  }
  if (row.lead_status === "converted") {
    return "已核销";
  }
  if (row.lead_status === "refunded" || row.order_current_status === "refunded") {
    return "已退款";
  }
  if (row.round_status === "expired_pending_reassign") {
    return "超期失效";
  }
  if (
    row.round_status === "failed_pending_reassign" ||
    row.follow_result === "lost" ||
    row.follow_result === "failed"
  ) {
    return "主动战败";
  }
  if (row.lead_status === "active" && row.round_status === "active_followed") {
    return "已跟进";
  }
  if (row.lead_status === "active" && row.round_status === "active_unfollowed") {
    return "待跟进";
  }
  return "不可跟进";
}

function mockFilterClueRounds(
  filters: ClueListFilters,
): ClueAssignmentRoundData["rows"] {
  return clueCenterResponses.assignment_rounds.data.rows.filter((row) => {
    if (!isClueAssignedAtVisible(row.assigned_at)) {
      return false;
    }
    if (
      filters.assigned_store_id &&
      row.assigned_store_id !== filters.assigned_store_id
    ) {
      return false;
    }
    if (filters.assigned_store_ids != null && !filters.assigned_store_ids.includes(row.assigned_store_id ?? "")) return false;
    const assignedDate = clueAssignedDateInShanghai(row.assigned_at);
    if (filters.assigned_date_start && assignedDate < filters.assigned_date_start) {
      return false;
    }
    if (filters.assigned_date_end && assignedDate > filters.assigned_date_end) {
      return false;
    }
    if (filters.lead_status && row.lead_status !== filters.lead_status) {
      return false;
    }
    if (
      filters.store_display_status &&
      mockStoreDisplayStatus(row) !== filters.store_display_status
    ) {
      return false;
    }
    if (filters.round_status && row.round_status !== filters.round_status) {
      return false;
    }
    if (
      filters.product_type &&
      filters.product_type !== "all" &&
      row.product_type !== filters.product_type
    ) {
      return false;
    }
    return true;
  });
}

function mockClueOverviewResponse(
  filters: ClueOverviewFilters = {},
): ApiResponse<ClueOverviewMetrics> {
  const rows = mockFilterClueRounds(filters);
  const total = rows.length;
  const followed = rows.filter((row) => row.followed_at).length;
  const successful = rows.filter((row) => row.follow_result === "success").length;
  const verified = rows.filter((row) => row.is_self_store_verified).length;

  return {
    data: {
      total_clues: total,
      active_clues: rows.filter(
        (row) =>
          row.is_current_round &&
          ["active_unfollowed", "active_followed"].includes(row.round_status),
      ).length,
      follow_rate: total ? followed / total : 0,
      follow_success_rate: total ? successful / total : 0,
      verified_count: verified,
      self_store_verify_rate: total ? verified / total : 0,
      pending_reassign_count: rows.filter((row) =>
        ["failed_pending_reassign", "expired_pending_reassign"].includes(
          row.round_status,
        ),
      ).length,
    },
    meta: {
      ...clueCenterResponses.overview.meta,
      generated_at: generatedAt(),
      source: "mock",
    },
  };
}

function mockClueAssignmentRoundsResponse({
  filters,
  page,
  pageSize,
}: ClueRoundQuery): ApiResponse<ClueAssignmentRoundData> {
  const rows = mockFilterClueRounds(filters);
  const safePageSize =
    Number.isFinite(pageSize) && pageSize > 0
      ? Math.min(Math.floor(pageSize), 100)
      : 20;
  const totalPages = Math.max(1, Math.ceil(rows.length / safePageSize));
  const safePage =
    Number.isFinite(page) && page > 0
      ? Math.min(Math.floor(page), totalPages)
      : 1;
  const startIndex = (safePage - 1) * safePageSize;

  return {
    data: {
      rows: rows.slice(startIndex, startIndex + safePageSize),
      pagination: {
        page: safePage,
        page_size: safePageSize,
        total: rows.length,
        total_pages: totalPages,
      },
    },
    meta: {
      generated_at: generatedAt(),
      source: "mock",
    },
  };
}

function mockClueOrderDetailResponse(
  orderId: string,
): ApiResponse<ClueOrderDetail> {
  const stored = clueCenterResponses.order_details?.[orderId];
  const extraRecords = mockFollowUpRecordsByOrder[orderId] ?? [];
  const visibleRounds = (stored?.data.rounds ??
    clueCenterResponses.assignment_rounds.data.rows.filter(
      (row) => row.order_id === orderId,
    )).filter((row) => isClueAssignedAtVisible(row.assigned_at));
  if (!visibleRounds.length) {
    throw new ApiRequestError(404, "演示线索不存在");
  }
  const visibleRoundIds = new Set(
    visibleRounds.map((round) => round.assignment_round_id),
  );
  if (stored) {
    return {
      data: {
        ...stored.data,
        rounds: visibleRounds,
        follow_up_records: [
          ...(stored.data.follow_up_records ?? []).filter((record) =>
            visibleRoundIds.has(record.assignment_round_id),
          ),
          ...extraRecords.filter((record) =>
            visibleRoundIds.has(record.assignment_round_id),
          ),
        ],
      },
      meta: {
        ...stored.meta,
        generated_at: generatedAt(),
        source: "mock",
      },
    };
  }

  const firstRound = visibleRounds[0];

  return {
    data: {
      order_id: orderId,
      canonical_clue_id: null,
      lead_status: firstRound?.lead_status ?? "active",
      phone_masked: firstRound?.phone_masked ?? "",
      product_id: null,
      product_name: firstRound?.product_name ?? null,
      product_type: firstRound?.product_type ?? null,
      author_nickname: firstRound?.author_nickname ?? null,
      assigned_city: null,
      assigned_province: null,
      rounds: visibleRounds,
      follow_up_records: extraRecords.filter((record) =>
        visibleRoundIds.has(record.assignment_round_id),
      ),
    },
    meta: {
      generated_at: generatedAt(),
      source: "mock",
    },
  };
}

function mockClueFollowUpResponse(
  orderId: string,
  payload: ClueFollowUpPayload,
): ApiResponse<ClueFollowUpRecord> {
  const createdAt = generatedAt();
  const row = clueCenterResponses.assignment_rounds.data.rows.find(
    (candidate) =>
      candidate.order_id === orderId &&
      candidate.assignment_round_id === payload.assignment_round_id &&
      isClueAssignedAtVisible(candidate.assigned_at),
  );
  if (!row) {
    throw new ApiRequestError(404, "演示分配轮次不存在");
  }
  const record: ClueFollowUpRecord = {
    follow_up_record_id: `mock-follow-up-${orderId}-${Date.now()}`,
    order_id: orderId,
    assignment_round_id: payload.assignment_round_id,
    round_no: row?.round_no ?? 1,
    assigned_store_id: row?.assigned_store_id ?? null,
    assigned_store_name: row?.assigned_store_name ?? null,
    follow_result: payload.follow_result,
    appointment_at: payload.follow_result === "appointment" ? payload.appointment_at ?? null : null,
    note: payload.note,
    timing_state:
      payload.follow_result === "appointment" ? "protected" : "active",
    operator_user_id: "mock-store-user",
    operator_username: "本店账号",
    created_at: createdAt,
  };

  mockFollowUpRecordsByOrder[orderId] = [
    ...(mockFollowUpRecordsByOrder[orderId] ?? []),
    record,
  ];

  if (row) {
    row.followed_at = createdAt;
    row.follow_result = payload.follow_result;
    row.appointment_at = record.appointment_at;
    row.round_status =
      payload.follow_result === "lost" ||
      payload.follow_result === "request_store_change"
        ? "failed_pending_reassign"
        : "active_followed";
    if (
      payload.follow_result === "lost" ||
      payload.follow_result === "request_store_change"
    ) {
      row.lead_status = "pending_reassign";
      row.expires_at = createdAt;
      row.remaining_reassign_seconds = 0;
      row.reassign_reason =
        payload.follow_result === "request_store_change"
          ? "request_store_change"
          : "follow_lost";
      row.can_operate_current_round = false;
    }
  }

  return {
    data: record,
    meta: {
      generated_at: createdAt,
      source: "mock",
    },
  };
}

function mockDeleteClueFollowUpRecordResponse(
  followUpRecordId: string,
): ApiResponse<ClueFollowUpRecord> {
  for (const records of Object.values(mockFollowUpRecordsByOrder)) {
    const index = records.findIndex(
      (record) => record.follow_up_record_id === followUpRecordId,
    );
    if (index >= 0) {
      const record = records[index];
      record.is_deleted = true;
      record.deleted_at = generatedAt();
      record.deleted_by_username = "管理员";
      record.deletion_reason = "reversed_by_admin";
      return {
        data: record,
        meta: {
          generated_at: generatedAt(),
          source: "mock",
        },
      };
    }
  }

  for (const detail of Object.values(clueCenterResponses.order_details ?? {})) {
    const records = detail.data.follow_up_records ?? [];
    const index = records.findIndex(
      (record) => record.follow_up_record_id === followUpRecordId,
    );
    if (index >= 0) {
      const record = records[index];
      record.is_deleted = true;
      record.deleted_at = generatedAt();
      record.deleted_by_username = "管理员";
      record.deletion_reason = "reversed_by_admin";
      return {
        data: record,
        meta: {
          generated_at: generatedAt(),
          source: "mock",
        },
      };
    }
  }

  throw new ApiRequestError(404);
}

function mockClueOrderPhoneResponse(orderId: string): ApiResponse<CluePhoneReveal> {
  const visibleRounds = clueCenterResponses.assignment_rounds.data.rows.filter(
    (row) => row.order_id === orderId && isClueAssignedAtVisible(row.assigned_at),
  );
  if (!visibleRounds.length) {
    throw new ApiRequestError(404, "演示线索不存在");
  }
  const stored = clueCenterResponses.order_details?.[orderId];
  const phoneMasked =
    stored?.data.phone_masked ??
    clueCenterResponses.assignment_rounds.data.rows.find(
      (row) => row.order_id === orderId,
    )?.phone_masked ??
    "";
  const phone = phoneMasked ? "MOCK_PHONE_REDACTED" : "";
  return {
    data: {
      order_id: orderId,
      phone,
      phone_masked: phoneMasked,
    },
    meta: {
      generated_at: generatedAt(),
      source: "mock",
    },
  };
}

export function fetchFilterMeta(module?: PublicationModule, publication_id?: string): Promise<ApiLoadResult<FilterMetaData>> {
  return withMockFallback(
    async () => {
      const response = await requestJson<SettlementFilterMetaData>(module ? `/dashboard/publications/${module}/filters` : "/meta/filters", { publication_id });
      return {
        ...response,
        data: {
          stores: response.data.stores.map((store) => ({
            store_id: store.storeId,
            store_name: store.storeName,
          })),
          product_scopes: response.data.productScopes,
          product_scope_type_map: response.data.productScopeTypeMap,
          product_types: response.data.productTypes,
          default_product_type: response.data.defaultProductType,
          sale_months: response.data.saleMonths,
          verify_months: response.data.verifyMonths,
        },
      };
    },
    mockMetaResponse,
    { fallbackOnError: module ? false : undefined },
  );
}

async function sendForm<T>(
  path: string,
  body: FormData,
  headers?: Record<string, string>,
): Promise<ApiResponse<T>> {
  const response = await fetch(apiUrl(path), {
    body,
    credentials: "include",
    headers: { Accept: "application/json", ...headers },
    method: "POST",
  });
  if (!response.ok) {
    throw await apiRequestError(response);
  }
  return response.json() as Promise<ApiResponse<T>>;
}

const demoCommissionProducts = ["养车服务", "商品零售"];

function demoCommissionMonths(): string[] {
  return [...new Set([previousShanghaiStatementMonth(), "2026-09", "2026-08"])];
}

function mockSettlementFilterMetaResponse(includeCommissionRanking: boolean): ApiResponse<SettlementFilterMetaData> {
  const legacy = mockMetaResponse().data;
  const targetDemoStore = {
    storeId: "ST-SH-001",
    storeName: "上海浦东体验中心",
  };
  return {
    data: {
      stores: [
        targetDemoStore,
        ...legacy.stores
          .filter(
            (store) =>
              Boolean(store.store_id) && store.store_id !== targetDemoStore.storeId,
          )
          .map((store) => ({
            storeId: store.store_id,
            storeName: store.store_name,
          })),
      ],
      productScopes: legacy.product_scopes ?? ["all"],
      productScopeTypeMap: legacy.product_scope_type_map ?? {},
      productTypes: legacy.product_types,
      defaultProductType: legacy.default_product_type,
      saleMonths: legacy.sale_months,
      verifyMonths: legacy.verify_months,
      statementMonths: [
        "2026-08",
        ...legacy.verify_months.filter((month) => month !== "2026-08"),
      ],
      periodTypes: ["MONTHLY", "CUMULATIVE"],
      feeDirections: ["PROMOTION", "MANAGEMENT"],
      formalPeriodStartMonth: "2026-08",
      timezone: "Asia/Shanghai",
      ...(includeCommissionRanking ? {
        commissionRankingMonths: demoCommissionMonths(),
        commissionRankingProductTypes: ["all", ...demoCommissionProducts],
      } : {}),
    },
    meta: { generated_at: generatedAt(), source: "mock" },
  };
}

export function fetchSettlementFilterMeta(
  module?: PublicationModule,
  publication_id?: string,
  { includeCommissionRanking }: { includeCommissionRanking?: boolean } = {},
): Promise<ApiLoadResult<SettlementFilterMetaData>> {
  return withMockFallback(
    () => requestJson<SettlementFilterMetaData>(
      module ? `/dashboard/publications/${module}/filters` : "/meta/filters",
      { publication_id, includeCommissionRanking },
    ),
    () => mockSettlementFilterMetaResponse(Boolean(includeCommissionRanking)),
    { fallbackOnError: false },
  );
}

interface CommissionRankingQuery {
  publication_id?: string;
  periodKey: string;
  productType: string;
  q?: string;
  rankingBasis: CommissionRankingBasis;
  page: number;
  pageSize: number;
}

function mockCommissionRankingResponse({
  periodKey, productType, q, rankingBasis, page, pageSize,
}: CommissionRankingQuery): ApiResponse<CommissionRankingData> {
  const sortMetric: Record<CommissionRankingBasis, keyof CommissionRankingAmounts> = {
    SALES_BASE_MONTH: "salesCommissionBaseCent",
    VERIFIED_BASE_MONTH: "verifiedCommissionBaseCent",
    PROMOTION_FEE_MONTH: "promotionMonthFeeCent",
  };
  const metric = sortMetric[rankingBasis];
  const multiplier = periodKey === "2026-08" ? 1 : periodKey === "2026-09" ? 2 : 3;
  const keyword = q?.trim().toLowerCase() ?? "";
  const sample = [
    {
      storeId: "ST-SH-001", storeName: "上海浦东体验中心", productType: demoCommissionProducts[0],
      salesCommissionBaseCent: 428600 * multiplier,
      verifiedCommissionBaseCent: 368000 * multiplier,
      promotionMonthFeeCent: 28640 * multiplier,
    },
    {
      storeId: "ST-SH-002", storeName: "上海嘉定体验中心", productType: demoCommissionProducts[1],
      salesCommissionBaseCent: 360000 * multiplier,
      verifiedCommissionBaseCent: 396000 * multiplier,
      promotionMonthFeeCent: 24400 * multiplier,
    },
  ];
  const rows = demoCommissionMonths().includes(periodKey)
    ? sample.filter((row) => (productType === "all" || row.productType === productType)
        && row.storeName.toLowerCase().includes(keyword)).sort((a, b) => b[metric] - a[metric])
    : [];
  const offset = (page - 1) * pageSize;
  return {
    data: {
      periodKey, productType, rankingBasis, page, pageSize,
      dataStatus: "READY",
      scopeMode: "AUTHORIZED",
      totals: rows.reduce((totals, row) => ({
        salesCommissionBaseCent: totals.salesCommissionBaseCent + row.salesCommissionBaseCent,
        verifiedCommissionBaseCent: totals.verifiedCommissionBaseCent + row.verifiedCommissionBaseCent,
        promotionMonthFeeCent: totals.promotionMonthFeeCent + row.promotionMonthFeeCent,
      }), { salesCommissionBaseCent: 0, verifiedCommissionBaseCent: 0, promotionMonthFeeCent: 0 }),
      list: rows.slice(offset, offset + pageSize).map(({ productType: _product, ...row }, index) => ({
        ...row, rank: offset + index + 1,
      })),
      total: rows.length,
    },
    meta: { generated_at: generatedAt(), source: "mock" },
  };
}

export type EstimateView = "ranking" | "store" | "details" | "management" | "promotion" | "finance" | "status";
export type EstimateAmounts = {
  promotion: number; management: number; promotionLatest: number; managementLatest: number;
  promotionBase: number; managementBase: number;
};
export interface EstimateRow extends EstimateAmounts {
  storeId: string; store: string; rank: number; day: string; seller: string; handle: string;
  direction: string; orderId: string; couponId: string; product: string; verifiedAt: string; channel: string;
  baseCent: number; rate: string; feeCent: number;
}
interface EstimateResponse {
  status: "pending" | "formal" | "estimate";
  through: string; rosterAt: string; stores?: number; matched?: number; coverageDays?: number;
  list: EstimateRow[]; totals: EstimateAmounts; total: number; page: number; pageSize: number;
  reasons?: Record<string, number>; hasFormal?: boolean;
}
export function fetchDailyCommission(view: EstimateView, query: QueryParams): Promise<ApiLoadResult<EstimateResponse>> {
  return requestJson<EstimateResponse>(`/daily-commission/${view}`, query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function fetchCommissionRanking(query: CommissionRankingQuery): Promise<ApiLoadResult<CommissionRankingData>> {
  return withMockFallback(
    () => requestJson<CommissionRankingData>("/dashboard/store-ranking/commission", { ...query }),
    () => mockCommissionRankingResponse(query),
    { fallbackOnError: false },
  );
}

export function downloadDouyinRanking(query: {
  publication_id?: string;
  periodStart: string; periodEnd: string; levels: string; metrics: string; productScope?: string;
  groupName?: string; serviceCenterName?: string; districtName?: string; areaName?: string;
}): Promise<void> {
  return requestDownload("/dashboard/douyin-ranking/export", query);
}

export function fetchDouyinRanking({
  productScope = "jingcheng",
  periodStart,
  periodEnd,
  level,
  groupName,
  serviceCenterName,
  districtName,
  areaName,
  storeId,
  page,
  pageSize,
  sortBy = "order_count",
  sortOrder = "DESC",
  publication_id,
}: {
  publication_id?: string;
  productScope?: string;
  periodStart: string;
  periodEnd: string;
  level: DouyinRankingLevel;
  groupName?: string;
  serviceCenterName?: string;
  districtName?: string;
  areaName?: string;
  storeId?: string;
  page: number;
  pageSize: number;
  sortBy?: "order_count" | "order_average" | "follow_24h_rate" | "verification_rate" | "linked_verification_rate" | "order_verification_rate";
  sortOrder?: "ASC" | "DESC";
}): Promise<ApiLoadResult<DouyinRankingData>> {
  const emptyResponse = (): ApiResponse<DouyinRankingData> => ({
    data: {
      periodStart,
      periodEnd,
      level,
      total: 0,
      page,
      pageSize,
      rows: [],
      totals: {
        storeCount: 0,
        orderCount: 0,
        orderAverage: null,
        followNumerator: 0,
        followDenominator: 0,
        follow24hRate: null,
        verificationNumerator: 0,
        verificationDenominator: 0,
        verificationRate: null,
        linkedVerificationNumerator: null,
        linkedVerificationRate: null,
      },
      latestObservedAt: null,
      metricDefinitions: {},
    },
    meta: { generatedAt: generatedAt(), source: "mock" },
  });
  return withMockFallback(
    () => requestJson<DouyinRankingData>("/dashboard/douyin-ranking", {
      publication_id,
      productScope,
      periodStart,
      periodEnd,
      level,
      groupName,
      serviceCenterName,
      districtName,
      areaName,
      storeId,
      page,
      pageSize,
      sortBy,
      sortOrder,
    }),
    emptyResponse,
    { fallbackOnError: false },
  );
}

export function fetchSettlementMonthly({
  storeId,
  month,
  productType,
  publication_id,
}: {
  publication_id?: string;
  storeId: string;
  month: string;
  productType: string;
}): Promise<ApiLoadResult<SettlementMonthlyData>> {
  return withMockFallback(
    () =>
      requestJson<SettlementMonthlyData>(
        `/stores/${encodeURIComponent(storeId)}/monthly-settlement`,
        { month, productType, publication_id },
      ),
    () => ({
      data: {
        store: { storeId, storeName: "上海浦东体验中心" },
        month,
        productScope: "all",
        productType,
        isFormalPeriod: month >= "2026-08",
        statement: null,
        metrics: {
          salesOrderCount: 36,
          salesAmountCent: 428600,
          verifiedOrderCount: 31,
          verifiedAmountCent: 368000,
          promotionBaseCent: 358000,
          promotionOriginalFeeCent: 28640,
          promotionAdjustmentFeeCent: -800,
          promotionNetFeeCent: 27840,
          managementBaseCent: 312000,
          managementOriginalFeeCent: 12480,
          managementAdjustmentFeeCent: 0,
          managementNetFeeCent: 12480,
          netSettlementReferenceCent: 15360,
        },
        lines: [
          { statementLineId: null, feeDirection: "PROMOTION", productScope: "all", productType, originalEntryCount: 28, adjustmentEntryCount: 1, originalBaseCent: 368000, adjustmentBaseCent: -10000, netBaseCent: 358000, originalFeeCent: 28640, adjustmentFeeCent: -800, netFeeCent: 27840, minFeeRate: "0.080000", maxFeeRate: "0.080000", ruleVersionCount: 1, feeRates: ["0.080000"], ruleVersions: ["V2026.08.1"] },
          { statementLineId: null, feeDirection: "MANAGEMENT", productScope: "all", productType, originalEntryCount: 24, adjustmentEntryCount: 0, originalBaseCent: 312000, adjustmentBaseCent: 0, netBaseCent: 312000, originalFeeCent: 12480, adjustmentFeeCent: 0, netFeeCent: 12480, minFeeRate: "0.040000", maxFeeRate: "0.040000", ruleVersionCount: 1, feeRates: ["0.040000"], ruleVersions: ["V2026.08.1"] },
        ],
      },
      meta: { generated_at: generatedAt(), source: "mock" },
    }),
    { fallbackOnError: false },
  );
}

export interface OrderFeeDetailsQuery {
  publication_id?: string;
  statementId?: string;
  statementLineId?: string;
  storeId?: string;
  month?: string;
  saleMonth?: string;
  verifyMonth?: string;
  feeDirection: FeeDirection;
  productType?: string;
  feeRates?: string[];
  ruleVersions?: string[];
  dataStatus?: string;
  q?: string;
  page: number;
  pageSize: number;
}

export function fetchOrderFeeDetails(
  query: OrderFeeDetailsQuery,
): Promise<ApiLoadResult<OrderFeeDetailsData>> {
  return withMockFallback(
    () => requestJson<OrderFeeDetailsData>("/order-fee-details", { ...query }),
    () => ({
      data: {
        context: {
          ...query,
          productScope: "all",
          productType: query.productType ?? "all",
          feeRates: query.feeRates ?? [],
          ruleVersions: query.ruleVersions ?? [],
        },
        list: [{
          feeResultId: "fee-demo-1",
          orderId: "ORDER-DEMO-001",
          couponId: "COUPON-DEMO-001",
          feeDirection: query.feeDirection,
          originalBusinessMonth: query.month ?? "2026-08",
          saleMonth: "2026-08",
          verifyMonth: "2026-08",
          saleTime: "2026-08-12T10:00:00+08:00",
          verifyTime: "2026-08-18T15:30:00+08:00",
          saleStoreId: query.storeId ?? "ST-SH-001",
          saleStoreName: "上海浦东体验中心",
          verifyStoreId: "ST-SH-002",
          verifyStoreName: "上海虹桥服务中心",
          skuId: "SKU-DEMO-001",
          productName: "精诚养车基础保养服务",
          productScope: "all",
          productType: query.productType ?? "all",
          saleChannel: "LIVE",
          sourceAmountCent: 12800,
          refundedAmountCent: 0,
          originalBaseCent: 12800,
          feeRate: query.feeDirection === "PROMOTION" ? "0.080000" : "0.040000",
          originalFeeCent: query.feeDirection === "PROMOTION" ? 1024 : 512,
          adjustmentBaseCent: 0,
          adjustmentFeeCent: 0,
          adjustedNetBaseCent: 12800,
          adjustedNetFeeCent: query.feeDirection === "PROMOTION" ? 1024 : 512,
          ruleVersion: "V2026.08.1",
          resultStatus: "VALID",
          dataStatus: "VALID",
          adjustments: [],
        }],
        total: 1,
        page: query.page,
        pageSize: query.pageSize,
      },
      meta: { generated_at: generatedAt(), source: "mock" },
    }),
    { fallbackOnError: false },
  );
}

export function exportOrderFeeDetails(query: OrderFeeDetailsQuery): Promise<void> {
  const { page: _page, pageSize: _pageSize, ...exportQuery } = query;
  return requestDownload("/order-fee-details/export", exportQuery);
}

export function fetchStoreRanking({
  month,
  productType,
  limit = 20,
}: {
  month: string;
  productType: string;
  limit?: number;
}): Promise<ApiLoadResult<StoreRankingData>> {
  return withMockFallback(
    () =>
      requestJson<StoreRankingData>("/dashboard/store-ranking", {
        month,
        product_type: productType,
        limit,
      }),
    () => mockStoreRankingResponse(month, productType, limit),
  );
}

export function fetchMonthlySettlement({
  storeId,
  month,
  productType,
}: {
  storeId: string;
  month: string;
  productType: string;
}): Promise<ApiLoadResult<MonthlySettlementData>> {
  return withMockFallback(
    () =>
      requestJson<MonthlySettlementData>(
        `/stores/${encodeURIComponent(storeId)}/monthly-settlement`,
        {
          month,
          product_type: productType,
        },
      ),
    () => mockSettlementResponse(storeId, month, productType),
  );
}

export function fetchOrderDetails(
  query: DetailQuery,
): Promise<ApiLoadResult<OrderDetailsData>> {
  return withMockFallback(
    () =>
      requestJson<OrderDetailsData>("/order-details", {
        ...query.filters,
        page: query.page,
        page_size: query.pageSize,
      }),
    () => mockOrderDetailsResponse(query),
  );
}

export function fetchSalesDashboard(
  query: SalesDashboardQuery,
): Promise<ApiLoadResult<SalesDashboardData>> {
  return withMockFallback(
    () => requestSalesDashboard(query),
    () => mockSalesDashboardResponse(query),
    { fallbackOnError: false },
  );
}

export function fetchClueFilters(
  includeAssignedStores = true,
): Promise<ApiLoadResult<ClueFilterMetadata>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => {
      const response = clueDemoRepository.getFilters();
      return includeAssignedStores
        ? response
        : {
            ...response,
            data: { ...response.data, assigned_stores: [] },
          };
    });
  }
  return withMockFallback(
    () =>
      requestJson<ClueFilterMetadata>("/clues/filters", {
        include_assigned_stores: includeAssignedStores,
      }),
    () => {
      const response = mockClueFiltersResponse();
      return includeAssignedStores
        ? response
        : {
            ...response,
            data: { ...response.data, assigned_stores: [] },
          };
    },
    { fallbackOnError: false },
  );
}

export function fetchPublishedClueFilters(publication_id?: string): Promise<ApiLoadResult<ClueFilterMetadata>> {
  if (isClueDemoRuntime()) return demoLoad(() => clueDemoRepository.getFilters());
  return withMockFallback(
    () => requestJson<ClueFilterMetadata>("/dashboard/publications/clue-overview/filters", { publication_id }),
    mockClueFiltersResponse,
    { fallbackOnError: false },
  );
}

export function fetchClueStoreOptions(
  query: ClueStoreOptionQuery,
): Promise<ApiLoadResult<ClueStoreOptionsData>> {
  const filterStores = (stores: ClueFilterMetadata["assigned_stores"]) => {
    const normalizedQuery = query.q?.trim().toLowerCase() ?? "";
    const selected = stores.find(
      (store) => store.store_id === query.selected_store_id,
    );
    const matching = stores.filter(
      (store) =>
        !normalizedQuery ||
        store.store_id.toLowerCase().includes(normalizedQuery) ||
        store.store_name.toLowerCase().includes(normalizedQuery),
    );
    return [selected, ...matching]
      .filter((store): store is NonNullable<typeof store> => Boolean(store))
      .filter(
        (store, index, rows) =>
          rows.findIndex((candidate) => candidate.store_id === store.store_id) ===
          index,
      )
      .slice(0, query.limit ?? 50);
  };
  if (isClueDemoRuntime()) {
    return demoLoad(() => {
      const filters = clueDemoRepository.getFilters();
      return {
        data: { stores: filterStores(filters.data.assigned_stores) },
        meta: filters.meta,
      };
    });
  }
  return withMockFallback(
    () =>
      requestJson<ClueStoreOptionsData>(
        "/clues/filter-options/stores",
        {
          publication_id: query.publication_id,
          city: query.city,
          limit: query.limit ?? 50,
          province: query.province,
          q: query.q,
          selected_store_id: query.selected_store_id,
        },
        {
          cacheKey: `clue-store-options:${query.cacheScope}`,
          maxAgeMs: 60_000,
        },
      ),
    () => {
      const filters = mockClueFiltersResponse();
      return {
        data: { stores: filterStores(filters.data.assigned_stores) },
        meta: filters.meta,
      };
    },
    { fallbackOnError: false },
  );
}

export function fetchClueOverview(
  filters: ClueOverviewFilters,
  publication_id?: string,
): Promise<ApiLoadResult<ClueOverviewMetrics>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getOverview(filters));
  }
  return withMockFallback(
    () => requestJson<ClueOverviewMetrics>("/clues/overview", { ...filters, publication_id }),
    () => mockClueOverviewResponse(filters),
    { fallbackOnError: false },
  );
}

export function exportOrderDetails(filters: DetailFilters): Promise<void> {
  return requestDownload("/order-details/export", { ...filters });
}

export function fetchClueAssignmentRounds(
  query: ClueRoundQuery,
): Promise<ApiLoadResult<ClueAssignmentRoundData>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getAssignmentRounds(query));
  }
  return withMockFallback(
    () =>
      query.filters.assigned_store_ids != null || Boolean(query.filters.phone)
        ? sendJson<ClueAssignmentRoundData>("/clues/assignment-rounds", { body: { filters: query.filters, page: query.page, page_size: query.pageSize } })
        : requestJson<ClueAssignmentRoundData>("/clues/assignment-rounds", {
        ...query.filters,
        page: query.page,
        page_size: query.pageSize,
      }),
    () => mockClueAssignmentRoundsResponse(query),
    { fallbackOnError: false },
  );
}

export function resolveClueStores(raw_input: string): Promise<ApiResponse<ClueStoreResolution>> {
  return sendJson<ClueStoreResolution>("/clues/filter-options/stores/resolve", { body: { raw_input } });
}

export function fetchClueOrderDetail(
  orderId: string,
): Promise<ApiLoadResult<ClueOrderDetail>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getOrderDetail(orderId));
  }
  return withMockFallback(
    () =>
      requestJson<ClueOrderDetail>(
        `/clues/orders/${encodeURIComponent(orderId)}`,
      ),
    () => mockClueOrderDetailResponse(orderId),
    { fallbackOnError: false },
  );
}

export function exportClueAssignmentRounds(
  filters: ClueListFilters,
): Promise<void> {
  if (isClueDemoRuntime()) {
    const file = clueDemoRepository.exportAssignmentRounds(filters);
    const blob = new Blob([file.content], { type: file.mimeType });
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = file.filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(objectUrl);
    return Promise.resolve();
  }
  return filters.assigned_store_ids != null || Boolean(filters.phone)
    ? requestDownload("/clues/assignment-rounds/export", undefined, { filters })
    : requestDownload("/clues/assignment-rounds/export", { ...filters });
}

export function fetchClueOrderPhone(
  orderId: string,
): Promise<ApiLoadResult<CluePhoneReveal>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getOrderPhone(orderId));
  }
  return withMockFallback(
    () =>
      requestJson<CluePhoneReveal>(
        `/clues/orders/${encodeURIComponent(orderId)}/phone`,
      ),
    () => mockClueOrderPhoneResponse(orderId),
    { fallbackOnError: false },
  );
}

export function saveClueFollowUp(
  orderId: string,
  payload: ClueFollowUpPayload,
): Promise<ApiLoadResult<ClueFollowUpRecord>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.saveFollowUp(orderId, payload));
  }
  return withMockFallback(
    () =>
      sendJson<ClueFollowUpRecord>(
        `/clues/orders/${encodeURIComponent(orderId)}/follow-up`,
        {
          body: payload,
          method: "POST",
        },
      ),
    () => mockClueFollowUpResponse(orderId, payload),
    { fallbackOnError: false },
  );
}

export function deleteClueFollowUpRecord(
  followUpRecordId: string,
): Promise<ApiLoadResult<ClueFollowUpRecord>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() =>
      clueDemoRepository.deleteFollowUpRecord(followUpRecordId),
    );
  }
  return withMockFallback(
    () =>
      sendJson<ClueFollowUpRecord>(
        `/clues/follow-up-records/${encodeURIComponent(followUpRecordId)}`,
        { method: "DELETE" },
      ),
    () => mockDeleteClueFollowUpRecordResponse(followUpRecordId),
    { fallbackOnError: false },
  );
}

export async function loginAdmin(
  usernameOrPassword: string,
  password?: string,
): Promise<ApiLoadResult<AdminUser>> {
  clearRequestJsonCache();
  const username = password === undefined ? "admin" : usernameOrPassword;
  const resolvedPassword = password === undefined ? usernameOrPassword : password;
  const result = {
    ...(await sendJson<AdminUser>("/auth/login", {
      body: { username, password: resolvedPassword },
    })),
    usingMock: false,
  };
  clearRequestJsonCache();
  return result;
}

export async function fetchAdminSession(
  options: { allowDemoIdentity?: boolean } = {},
): Promise<ApiLoadResult<AdminUser>> {
  if (CLUE_DEMO_MODE && options.allowDemoIdentity) {
    return demoLoad(() => ({
      data: CLUE_DEMO_ADMIN_USER,
      meta: { generated_at: generatedAt(), source: "demo" },
    }));
  }
  return { ...(await requestJson<AdminUser>("/auth/me")), usingMock: false };
}

export async function logoutAdmin(): Promise<ApiLoadResult<AdminUser>> {
  clearRequestJsonCache();
  try {
    return {
      ...(await sendJson<AdminUser>("/auth/logout", { method: "POST" })),
      usingMock: false,
    };
  } finally {
    clearRequestJsonCache();
  }
}

export function approveCliAuthorization(
  userCode: string,
): Promise<CliAuthorizationApproval> {
  return sendBareJson<CliAuthorizationApproval>("/auth/cli/device/approve", {
    body: { user_code: userCode },
  });
}

export async function fetchMcpAuthorizationRequest(
  requestId: string,
): Promise<ApiLoadResult<McpAuthorizationRequestDetails>> {
  return {
    ...(await requestJson<McpAuthorizationRequestDetails>("/auth/mcp/request", {
      request_id: requestId,
    })),
    usingMock: false,
  };
}

export function decideMcpAuthorization(
  requestId: string,
  decision: "approve" | "deny",
): Promise<McpAuthorizationDecisionResponse> {
  return sendBareJson<McpAuthorizationDecisionResponse>("/auth/mcp/approve", {
    body: { request_id: requestId, decision },
  });
}

export async function initializeAccount(
  payload: AccountActivationPayload,
): Promise<ApiLoadResult<AdminUser>> {
  return {
    ...(await sendJson<AdminUser>("/auth/initialize", { body: payload })),
    usingMock: false,
  };
}

export async function checkAccountActivationStatus(
  payload: AccountActivationCheckPayload,
): Promise<ApiLoadResult<AccountActivationCheckData>> {
  return {
    ...(await sendJson<AccountActivationCheckData>("/auth/activation-status", {
      body: payload,
    })),
    usingMock: false,
  };
}

export async function resetAccountPassword(
  payload: AccountPasswordResetPayload,
): Promise<ApiLoadResult<AdminUser>> {
  return {
    ...(await sendJson<AdminUser>("/auth/reset-password", { body: payload })),
    usingMock: false,
  };
}

export async function changeCurrentUserPassword(
  payload: AccountPasswordPayload,
): Promise<ApiLoadResult<AdminUser>> {
  return {
    ...(await sendJson<AdminUser>("/auth/change-password", { body: payload })),
    usingMock: false,
  };
}

export async function submitFeedback(
  payload: FeedbackSubmissionPayload,
): Promise<ApiLoadResult<FeedbackSubmissionReceipt>> {
  return {
    ...(await sendJson<FeedbackSubmissionReceipt>("/feedback", { body: payload })),
    usingMock: false,
  };
}

export async function fetchFeedback({
  category,
  page,
  pageSize,
  q,
  status,
}: {
  category?: FeedbackCategory | "";
  page: number;
  pageSize: number;
  q?: string;
  status?: FeedbackStatus | "";
}): Promise<ApiLoadResult<FeedbackListData>> {
  return {
    ...(await requestJson<FeedbackListData>("/admin/feedback", {
      category,
      page,
      page_size: pageSize,
      q,
      status,
    })),
    usingMock: false,
  };
}

export async function updateFeedbackStatus(
  feedbackId: string,
  status: FeedbackStatus,
): Promise<ApiLoadResult<FeedbackRow>> {
  return {
    ...(await sendJson<FeedbackRow>(
      `/admin/feedback/${encodeURIComponent(feedbackId)}/status`,
      {
        body: { status },
        method: "PUT",
      },
    )),
    usingMock: false,
  };
}

export async function fetchAccounts(): Promise<ApiLoadResult<AccountListData>> {
  return {
    ...(await requestJson<AccountListData>("/admin/accounts")),
    usingMock: false,
  };
}

export async function fetchUnactivatedAccountStores(
  q?: string,
): Promise<ApiLoadResult<UnactivatedStoreAccountListData>> {
  return {
    ...(await requestJson<UnactivatedStoreAccountListData>(
      "/admin/accounts/unactivated-stores",
      { q },
    )),
    usingMock: false,
  };
}

export async function createAccount(
  payload: AccountUpsertPayload,
): Promise<ApiLoadResult<AccountRow>> {
  return {
    ...(await sendJson<AccountRow>("/admin/accounts", { body: payload })),
    usingMock: false,
  };
}

export async function updateAccount(
  userId: string,
  payload: AccountUpsertPayload,
): Promise<ApiLoadResult<AccountRow>> {
  return {
    ...(await sendJson<AccountRow>(`/admin/accounts/${encodeURIComponent(userId)}`, {
      body: payload,
      method: "PUT",
    })),
    usingMock: false,
  };
}

export async function resetManagedAccountPassword(
  userId: string,
  payload: AccountPasswordPayload,
): Promise<ApiLoadResult<AccountRow>> {
  return {
    ...(await sendJson<AccountRow>(
      `/admin/accounts/${encodeURIComponent(userId)}/reset-password`,
      { body: payload },
    )),
    usingMock: false,
  };
}

export async function fetchAccessControl(): Promise<ApiLoadResult<AccessControlData>> {
  return {
    ...(await requestJson<AccessControlData>("/admin/access-control")),
    usingMock: false,
  };
}

export function createIdempotencyKey(prefix: string): string {
  const suffix = typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${suffix}`;
}

function createStableIdempotencyKey(prefix: string, source: string): string {
  let first = 0x811c9dc5;
  let second = 0x9e3779b9;
  for (let index = 0; index < source.length; index += 1) {
    const value = source.charCodeAt(index);
    first = Math.imul(first ^ value, 0x01000193) >>> 0;
    second = Math.imul(second ^ value, 0x85ebca6b) >>> 0;
  }
  return `${prefix}-${first.toString(16).padStart(8, "0")}${second
    .toString(16)
    .padStart(8, "0")}`;
}

export async function fetchSkuProducts(params: {
  page?: number;
  pageSize?: number;
  q?: string;
  productType?: string;
  productStatus?: string;
  configurationStatus?: "PENDING" | "CONFIGURED";
} = {}): Promise<ApiLoadResult<SkuProductListData>> {
  return {
    ...(await requestJson<SkuProductListData>("/admin/sku-products", params)),
    usingMock: false,
  };
}

export async function updateAccountPagePermissions(
  userId: string,
  payload: AccountPagePermissionPayload,
): Promise<ApiLoadResult<AccountRow>> {
  return {
    ...(await sendJson<AccountRow>(
      `/admin/accounts/${encodeURIComponent(userId)}/page-permissions`,
      { body: payload, method: "PUT" },
    )),
    usingMock: false,
  };
}

export async function updateSkuProduct(
  skuId: string,
  payload: SkuProductManualUpdate,
): Promise<ApiLoadResult<SkuProductItem>> {
  return {
    ...(await sendJson<SkuProductItem>(
      `/admin/sku-products/${encodeURIComponent(skuId)}`,
      { body: payload, method: "PUT" },
    )),
    usingMock: false,
  };
}

export async function bulkUpdateSkuProducts(
  payload: SkuProductBulkUpdate,
): Promise<ApiLoadResult<{ updatedCount: number; skuIds: string[] }>> {
  return {
    ...(await sendJson<{ updatedCount: number; skuIds: string[] }>(
      "/admin/sku-products/bulk",
      { body: payload, method: "PUT" },
    )),
    usingMock: false,
  };
}

export async function uploadSkuProductImport(
  file: File,
): Promise<ApiLoadResult<SkuProductImportUploadData>> {
  const form = new FormData();
  form.append("file", file);
  return {
    ...(await sendForm<SkuProductImportUploadData>("/admin/sku-product-imports", form)),
    usingMock: false,
  };
}

export async function commitSkuProductImport(
  batchId: string,
): Promise<ApiLoadResult<{ batch: SkuProductImportBatch }>> {
  return {
    ...(await sendJson<{ batch: SkuProductImportBatch }>(
      `/admin/sku-product-imports/${encodeURIComponent(batchId)}/commit`,
      { method: "POST" },
    )),
    usingMock: false,
  };
}

export function downloadSkuProductImportTemplate(): Promise<void> {
  return requestDownload("/admin/sku-product-imports/template");
}

export async function restoreAccountPagePermissions(
  userId: string,
): Promise<ApiLoadResult<AccountRow>> {
  return {
    ...(await sendJson<AccountRow>(
      `/admin/accounts/${encodeURIComponent(userId)}/page-permissions/restore`,
      { method: "POST" },
    )),
    usingMock: false,
  };
}

export async function fetchSkuFeeRules(params: {
  page?: number;
  pageSize?: number;
  q?: string;
  skuId?: string;
  ruleStatus?: string;
  asOfDate?: string;
} = {}): Promise<ApiLoadResult<SkuFeeRuleListData>> {
  return {
    ...(await requestJson<SkuFeeRuleListData>("/admin/sku-fee-rules", params)),
    usingMock: false,
  };
}

export async function publishSkuFeeRule(
  payload: SkuFeeRuleCreate,
  idempotencyKey: string,
): Promise<ApiLoadResult<SkuFeeRuleItem>> {
  return {
    ...(await sendJson<SkuFeeRuleItem>("/admin/sku-fee-rules", {
      body: payload,
      headers: { "Idempotency-Key": idempotencyKey },
    })),
    usingMock: false,
  };
}

export async function triggerSkuFeeRuleRebuild(
  updatedRuleCount: number,
  idempotencyKey: string,
): Promise<ApiLoadResult<SettlementRebuildResult>> {
  return {
    ...(await sendJson<SettlementRebuildResult>("/admin/sku-fee-rules/rebuild", {
      body: { updatedRuleCount },
      headers: { "Idempotency-Key": idempotencyKey },
    })),
    usingMock: false,
  };
}

export async function fetchSkuFeeRuleImports(params: {
  page?: number;
  pageSize?: number;
  batchStatus?: string;
} = {}): Promise<ApiLoadResult<ImportBatchListData>> {
  return {
    ...(await requestJson<ImportBatchListData>("/admin/sku-fee-rule-imports", params)),
    usingMock: false,
  };
}

export async function uploadSkuFeeRuleImport(
  file: File,
  effectiveDate: string,
): Promise<ApiLoadResult<ImportBatchUploadData>> {
  const form = new FormData();
  form.append("file", file);
  form.append("effectiveDate", effectiveDate);
  return {
    ...(await sendForm<ImportBatchUploadData>("/admin/sku-fee-rule-imports", form)),
    usingMock: false,
  };
}

export async function fetchSkuFeeRuleImportDetail(
  batchId: string,
): Promise<ApiLoadResult<ImportBatchDetailData>> {
  return {
    ...(await requestJson<ImportBatchDetailData>(
      `/admin/sku-fee-rule-imports/${encodeURIComponent(batchId)}`,
      { page: 1, pageSize: 200 },
    )),
    usingMock: false,
  };
}

export async function previewRolePagePermissions(
  role: "admin" | "store",
  pageKeys: string[],
): Promise<ApiLoadResult<RolePermissionImpactData>> {
  return {
    ...(await sendJson<RolePermissionImpactData>(
      `/admin/access-control/roles/${role}/preview`,
      { body: { page_keys: pageKeys, confirmed: false } },
    )),
    usingMock: false,
  };
}

export async function updateRolePagePermissions(
  role: "admin" | "store",
  pageKeys: string[],
): Promise<ApiLoadResult<RolePermissionImpactData>> {
  return {
    ...(await sendJson<RolePermissionImpactData>(
      `/admin/access-control/roles/${role}`,
      { body: { page_keys: pageKeys, confirmed: true }, method: "PUT" },
    )),
    usingMock: false,
  };
}

export async function fetchAccountPermissionAuditLogs(
  filters: {
    targetUserId?: string;
    action?: string;
    actorUsername?: string;
    createdFrom?: string;
    createdTo?: string;
  } = {},
): Promise<ApiLoadResult<AccountPermissionAuditListData>> {
  return {
    ...(await requestJson<AccountPermissionAuditListData>(
      "/admin/access-control/audit-logs",
      {
        target_user_id: filters.targetUserId,
        action: filters.action,
        actor_username: filters.actorUsername,
        created_from: filters.createdFrom,
        created_to: filters.createdTo,
      },
    )),
    usingMock: false,
  };
}

export async function commitSkuFeeRuleImport(
  batchId: string,
  changeReason: string,
  idempotencyKey: string,
): Promise<ApiLoadResult<ImportBatchCommitData>> {
  return {
    ...(await sendJson<ImportBatchCommitData>(
      `/admin/sku-fee-rule-imports/${encodeURIComponent(batchId)}/commit`,
      {
        body: { changeReason },
        headers: { "Idempotency-Key": idempotencyKey },
      },
    )),
    usingMock: false,
  };
}

export function downloadSkuFeeRuleImportTemplate(): Promise<void> {
  return requestDownload("/admin/sku-fee-rule-imports/template");
}

export function downloadSkuFeeRuleImportResult(batchId: string): Promise<void> {
  return requestDownload(
    `/admin/sku-fee-rule-imports/${encodeURIComponent(batchId)}/result-file`,
  );
}

export type MonthCloseReadinessAlert = {
  month: string;
  state: string;
  severity: string;
  message: string;
};

export async function fetchSettlementMonthReadiness(): Promise<
  ApiLoadResult<{ alerts: MonthCloseReadinessAlert[] }>
> {
  return {
    ...(await requestJson<{ alerts: MonthCloseReadinessAlert[] }>(
      "/admin/settlement-month-readiness",
    )),
    usingMock: false,
  };
}

export async function fetchProductSyncRuns(params: {
  page?: number;
  pageSize?: number;
  status?: string;
  mode?: ProductSyncMode | "";
} = {}): Promise<ApiLoadResult<ProductSyncRunListData>> {
  return {
    ...(await requestJson<ProductSyncRunListData>("/admin/product-sync-runs", params)),
    usingMock: false,
  };
}

export async function triggerProductSync(
  mode: ProductSyncMode,
  reason: string,
  idempotencyKey: string,
): Promise<ApiLoadResult<ProductSyncTriggerData>> {
  return {
    ...(await sendJson<ProductSyncTriggerData>("/admin/product-sync-runs", {
      body: { mode, reason },
      headers: { "Idempotency-Key": idempotencyKey },
    })),
    usingMock: false,
  };
}

export async function fetchProductSyncRunDetail(
  syncRunId: string,
): Promise<ApiLoadResult<ProductSyncRunDetailData>> {
  return {
    ...(await requestJson<ProductSyncRunDetailData>(
      `/admin/product-sync-runs/${encodeURIComponent(syncRunId)}`,
    )),
    usingMock: false,
  };
}

export async function fetchSkuSyncHistory(
  skuId: string,
): Promise<ApiLoadResult<SkuSyncHistoryListData>> {
  return {
    ...(await requestJson<SkuSyncHistoryListData>(
      `/admin/sku-products/${encodeURIComponent(skuId)}/sync-history`,
      { page: 1, pageSize: 50 },
    )),
    usingMock: false,
  };
}

export async function fetchSkuRules({
  page,
  pageSize,
  productType,
  q,
}: {
  page: number;
  pageSize: number;
  productType?: string;
  q?: string;
}): Promise<ApiLoadResult<SkuRuleListData>> {
  return {
    ...(await requestJson<SkuRuleListData>("/admin/sku-rules", {
      page,
      page_size: pageSize,
      product_type: productType,
      q,
    })),
    usingMock: false,
  };
}

export async function lookupSkuRules(
  skuIds: string[],
): Promise<ApiLoadResult<SkuRuleLookupData>> {
  return {
    ...(await sendJson<SkuRuleLookupData>("/admin/sku-rules/lookup", {
      body: { sku_ids: skuIds },
      method: "POST",
    })),
    usingMock: false,
  };
}

export async function saveSkuRules(
  rules: SkuProductCommissionRule[],
): Promise<ApiLoadResult<SkuRuleUpdateResult>> {
  return {
    ...(await sendJson<SkuRuleUpdateResult>("/admin/sku-rules", {
      body: { rules: rules.map(({ product_scope: _scope, ...rule }) => rule) },
      method: "PUT",
    })),
    usingMock: false,
  };
}

export async function fetchNonCommissionOwnerAccounts(): Promise<
  ApiLoadResult<NonCommissionOwnerAccountListData>
> {
  return {
    ...(await requestJson<NonCommissionOwnerAccountListData>(
      "/admin/non-commission-owner-accounts",
    )),
    usingMock: false,
  };
}

export async function saveNonCommissionOwnerAccounts(
  ownerAccountNames: string[],
): Promise<ApiLoadResult<NonCommissionOwnerAccountUpdateResult>> {
  return {
    ...(await sendJson<NonCommissionOwnerAccountUpdateResult>(
      "/admin/non-commission-owner-accounts",
      {
        body: {
          accounts: ownerAccountNames.map((owner_account_name) => ({
            owner_account_name,
          })),
        },
        method: "PUT",
      },
    )),
    usingMock: false,
  };
}

export async function fetchCommissionRulesSummary(): Promise<
  ApiLoadResult<CommissionRulesSummaryData>
> {
  return withMockFallback(
    () => requestJson<CommissionRulesSummaryData>("/commission-rules/summary"),
    mockCommissionRulesSummaryResponse,
  );
}

export async function fetchSyncAdmin(): Promise<ApiLoadResult<SyncAdminData>> {
  return {
    ...(await requestJson<SyncAdminData>("/admin/sync")),
    usingMock: false,
  };
}

export async function uploadDouyinRankingConfiguration(
  organizationFile: File | null, eligibilityFile: File | null,
): Promise<ApiLoadResult<DouyinRankingConfigurationImportData>> {
  const form = new FormData();
  if (organizationFile) form.append("organization_file", organizationFile);
  if (eligibilityFile) form.append("eligibility_file", eligibilityFile);
  return {
    ...(await sendForm<DouyinRankingConfigurationImportData>("/admin/sync/douyin-ranking-configuration", form)),
    usingMock: false,
  };
}

export async function uploadDouyinStoreOrgMapping(
  file: File,
): Promise<ApiLoadResult<DouyinStoreOrgImportData>> {
  const form = new FormData();
  form.append("file", file);
  return {
    ...(await sendForm<DouyinStoreOrgImportData>(
      "/admin/sync/douyin-store-org",
      form,
    )),
    usingMock: false,
  };
}

export async function fetchAdminOperationsOverview(
  signal?: AbortSignal,
): Promise<ApiLoadResult<AdminOperationsOverview>> {
  return {
    ...(await requestJson<AdminOperationsOverview>(
      "/admin/operations/overview",
      undefined,
      { signal },
    )),
    usingMock: false,
  };
}

export async function openMerchantDesktop() {
  const path = "/admin/operations/desktop";
  const url = new URL(apiUrl(path));
  if (url.origin !== window.location.origin || url.protocol !== "https:") {
    throw new ApiRequestError(403);
  }
  const { data } = await sendJson<{ duration_seconds: number }>(path);
  url.protocol = "wss:";
  url.pathname += "/connect";
  return { url: url.toString(), duration: data.duration_seconds };
}

export async function fetchAdminOperationJob(
  jobId: string,
  signal?: AbortSignal,
): Promise<ApiLoadResult<AdminOperationJobDetail>> {
  return {
    ...(await requestJson<AdminOperationJobDetail>(
      `/admin/operations/jobs/${encodeURIComponent(jobId)}`,
      undefined,
      { signal },
    )),
    usingMock: false,
  };
}

export async function fetchAdminOpsCommands(
  signal?: AbortSignal,
): Promise<ApiLoadResult<AdminOpsCommandListData>> {
  return {
    ...(await requestJson<AdminOpsCommandListData>(
      "/admin/operations/commands",
      { limit: 12 },
      { signal },
    )),
    usingMock: false,
  };
}

export async function submitAdminJobControl(
  jobId: string,
  action: AdminJobControlAction,
  reason: string,
  idempotencyKey: string,
): Promise<ApiLoadResult<AdminOperationJob & { replayed: boolean; intent: string }>> {
  return {
    ...(await sendJson<AdminOperationJob & { replayed: boolean; intent: string }>(
      `/admin/operations/jobs/${encodeURIComponent(jobId)}/${action}`,
      {
        body: { reason },
        headers: { "Idempotency-Key": idempotencyKey },
        method: "POST",
      },
    )),
    usingMock: false,
  };
}

export async function submitAdminOpsCommand(
  targetComponent: "worker" | "browser",
  reason: string,
  idempotencyKey: string,
  relatedJobId?: string | null,
): Promise<ApiLoadResult<AdminOpsCommand>> {
  return {
    ...(await sendJson<AdminOpsCommand>("/admin/operations/commands", {
      body: {
        command_type: "restart",
        target_component: targetComponent,
        reason,
        confirmed: true,
        related_job_id: relatedJobId ?? null,
      },
      headers: { "Idempotency-Key": idempotencyKey },
      method: "POST",
    })),
    usingMock: false,
  };
}

export async function saveSyncConfig(
  config: SyncConfigUpdate,
): Promise<ApiLoadResult<SyncAdminData>> {
  return {
    ...(await sendJson<SyncAdminData>("/admin/sync/config", {
      body: config,
      method: "PUT",
    })),
    usingMock: false,
  };
}

export async function runManualSync({
  target,
  days,
}: {
  target: ManualSyncTarget;
  days?: number;
}): Promise<ApiLoadResult<ManualSyncResult>> {
  return {
    ...(await sendJson<ManualSyncResult>("/admin/sync/run", {
      body: { target, days },
      method: "POST",
    })),
    usingMock: false,
  };
}

export async function fetchClueAllocationEligibleLeads(
  page = 1,
  pageSize = 50,
): Promise<
  ApiLoadResult<ClueAllocationEligibleLeadData>
> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getEligibleLeads(page, pageSize));
  }
  return {
    ...(await requestJson<ClueAllocationEligibleLeadData>(
      "/admin/clue-allocation/eligible-leads",
      { page, page_size: pageSize },
    )),
    usingMock: false,
  };
}

export interface ClueHeadquartersPoolFilters extends QueryParams {
  entry_status?: string;
  reason_code?: string;
  entered_date_start?: string;
  entered_date_end?: string;
  normalized_order_status?: string;
  city_code?: string;
  q?: string;
  page?: number;
  page_size?: number;
}

export async function fetchClueHeadquartersPool(
  filters: ClueHeadquartersPoolFilters = {},
): Promise<
  ApiLoadResult<ClueHeadquartersPoolData>
> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getHeadquartersPool(filters));
  }
  return {
    ...(await requestJson<ClueHeadquartersPoolData>(
      "/admin/clue-allocation/headquarters-pool",
      filters,
    )),
    usingMock: false,
  };
}

export async function fetchClueAllocationCycles(
  page = 1,
  pageSize = 50,
): Promise<
  ApiLoadResult<ClueAllocationCycleData>
> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getCycles(page, pageSize));
  }
  return {
    ...(await requestJson<ClueAllocationCycleData>(
      "/admin/clue-allocation/cycles",
      { page, page_size: pageSize },
    )),
    usingMock: false,
  };
}

export async function fetchClueAllocationCycle(
  cycleId: string,
  page = 1,
  pageSize = 50,
): Promise<ApiLoadResult<ClueAllocationCycleDetailData>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getCycle(cycleId, page, pageSize));
  }
  return {
    ...(await requestJson<ClueAllocationCycleDetailData>(
      `/admin/clue-allocation/cycles/${encodeURIComponent(cycleId)}`,
      { page, page_size: pageSize },
    )),
    usingMock: false,
  };
}

export async function fetchClueAllocationAuditLogs(
  page = 1,
  pageSize = 50,
): Promise<
  ApiLoadResult<ClueAllocationAuditLogData>
> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getAuditLogs(page, pageSize));
  }
  return {
    ...(await requestJson<ClueAllocationAuditLogData>(
      "/admin/clue-allocation/audit-logs",
      { page, page_size: pageSize },
    )),
    usingMock: false,
  };
}

export async function previewClueAllocationCycle(
  payload: ClueAllocationCyclePreviewRequest,
): Promise<ApiLoadResult<ClueAllocationCyclePreview>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.previewCycle(payload));
  }
  return {
    ...(await sendJson<ClueAllocationCyclePreview>(
      "/admin/clue-allocation/cycle-previews",
      { body: payload, method: "POST" },
    )),
    usingMock: false,
  };
}

export async function runClueAllocationTrial(
  payload: ClueAllocationCycleRequest,
): Promise<ApiLoadResult<ClueAllocationCycleExecution>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.runTrial(payload));
  }
  return {
    ...(await sendJson<ClueAllocationCycleExecution>(
      "/admin/clue-allocation/trial-cycles",
      {
        body: payload,
        headers: {
          "Idempotency-Key": createStableIdempotencyKey(
            "clue-trial",
            payload.preview_token ?? payload.lead_keys.join("|"),
          ),
        },
        method: "POST",
      },
    )),
    usingMock: false,
  };
}

export async function rebuildClueAllocationTrial(
  payload: ClueAllocationCycleRebuildRequest,
): Promise<ApiLoadResult<ClueAllocationCycleExecution>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.rebuildTrial(payload));
  }
  return {
    ...(await sendJson<ClueAllocationCycleExecution>(
      "/admin/clue-allocation/rebuild-cycles",
      {
        body: payload,
        headers: {
          "Idempotency-Key": createStableIdempotencyKey(
            "clue-trial-rebuild",
            payload.preview_token,
          ),
        },
        method: "POST",
      },
    )),
    usingMock: false,
  };
}

export async function fetchClueAllocationRules(
  page = 1,
  pageSize = 50,
): Promise<
  ApiLoadResult<ClueAllocationRuleListData>
> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getRules(page, pageSize));
  }
  return {
    ...(await requestJson<ClueAllocationRuleListData>(
      "/admin/clue-allocation/rules",
      { page, page_size: pageSize },
    )),
    usingMock: false,
  };
}

export async function fetchClueAllocationRuleDetail(
  ruleId: string,
): Promise<ApiLoadResult<ClueAllocationRuleDetailData>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getRuleDetail(ruleId));
  }
  return {
    ...(await requestJson<ClueAllocationRuleDetailData>(
      `/admin/clue-allocation/rules/${encodeURIComponent(ruleId)}`,
    )),
    usingMock: false,
  };
}

export async function fetchClueAllocationDecisions(
  page = 1,
  pageSize = 50,
): Promise<
  ApiLoadResult<ClueAllocationDecisionData>
> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getDecisions(page, pageSize));
  }
  return {
    ...(await requestJson<ClueAllocationDecisionData>(
      "/admin/clue-allocation/decisions",
      { page, page_size: pageSize },
    )),
    usingMock: false,
  };
}

export async function fetchClueAllocationStoreScores(
  page = 1,
  pageSize = 50,
): Promise<
  ApiLoadResult<StoreScoreSnapshotData>
> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.getStoreScores(page, pageSize));
  }
  return {
    ...(await requestJson<StoreScoreSnapshotData>(
      "/admin/clue-allocation/store-scores",
      { page, page_size: pageSize },
    )),
    usingMock: false,
  };
}

export async function createClueAllocationRule(
  payload: ClueAllocationRuleCreate,
): Promise<ApiLoadResult<ClueAllocationRule>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() => clueDemoRepository.createRule(payload));
  }
  return {
    ...(await sendJson<ClueAllocationRule>("/admin/clue-allocation/rules", {
      body: payload,
      method: "POST",
    })),
    usingMock: false,
  };
}

export async function createClueAllocationRuleVersion(
  ruleId: string,
  payload: ClueAllocationRuleVersionWrite,
): Promise<ApiLoadResult<ClueAllocationRuleVersion>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() =>
      clueDemoRepository.createRuleVersion(ruleId, payload),
    );
  }
  return {
    ...(await sendJson<ClueAllocationRuleVersion>(
      `/admin/clue-allocation/rules/${encodeURIComponent(ruleId)}/versions`,
      { body: payload, method: "POST" },
    )),
    usingMock: false,
  };
}

export async function publishClueAllocationRuleVersion(
  ruleVersionId: string,
): Promise<ApiLoadResult<ClueAllocationRuleVersion>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() =>
      clueDemoRepository.publishRuleVersion(ruleVersionId),
    );
  }
  return {
    ...(await sendJson<ClueAllocationRuleVersion>(
      `/admin/clue-allocation/rule-versions/${encodeURIComponent(ruleVersionId)}/publish`,
      { method: "POST" },
    )),
    usingMock: false,
  };
}

export async function retireClueAllocationRuleVersion(
  ruleVersionId: string,
): Promise<ApiLoadResult<ClueAllocationRuleVersion>> {
  if (isClueDemoRuntime()) {
    return demoLoad(() =>
      clueDemoRepository.retireRuleVersion(ruleVersionId),
    );
  }
  return {
    ...(await sendJson<ClueAllocationRuleVersion>(
      `/admin/clue-allocation/rule-versions/${encodeURIComponent(ruleVersionId)}/retire`,
      { method: "POST" },
    )),
    usingMock: false,
  };
}

export async function fetchProductTypeVisibility(): Promise<
  ApiLoadResult<ProductTypeVisibilityData>
> {
  return {
    ...(await requestJson<ProductTypeVisibilityData>("/admin/product-type-visibility")),
    usingMock: false,
  };
}

export async function saveProductTypeVisibility(
  payload: ProductTypeVisibilityUpdate,
): Promise<ApiLoadResult<ProductTypeVisibilityData>> {
  return {
    ...(await sendJson<ProductTypeVisibilityData>("/admin/product-type-visibility", {
      body: payload,
      method: "PUT",
    })),
    usingMock: false,
  };
}

export { defaultMonth, defaultStore, DEFAULT_DETAIL_PAGE_SIZE };

export interface StoreBillingQuery extends QueryParams {
  storeId: string;
  month: string;
  metricScope: BillingMetricScope;
  feeDirection?: FeeDirection;
  page?: number;
  pageSize?: number;
}

export function downloadStoreSettlementBalances(statementId: string): Promise<void> {
  return requestDownload(`/store-settlements/${encodeURIComponent(statementId)}/balances/export`);
}

export function fetchStoreBillingStatements(
  query: StoreBillingQuery,
): Promise<ApiLoadResult<StoreBillingStatementListData>> {
  return requestJson<StoreBillingStatementListData>("/store-settlements", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function fetchStoreBillingStatement(
  statementId: string,
): Promise<ApiLoadResult<StoreBillingStatement>> {
  return requestJson<StoreBillingStatement>(
    `/store-settlements/${encodeURIComponent(statementId)}`,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function confirmStoreBillingStatement(
  statementId: string,
  payload: StoreBillingConfirmationPayload,
  idempotencyKey: string,
): Promise<ApiLoadResult<StoreBillingConfirmationResult>> {
  return sendJson<StoreBillingConfirmationResult>(
    `/store-settlements/${encodeURIComponent(statementId)}/confirmations`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchStoreSettlementDisputes(
  statementId: string,
): Promise<ApiLoadResult<StoreSettlementDisputeListData>> {
  return requestJson<StoreSettlementDisputeListData>(
    `/store-settlements/${encodeURIComponent(statementId)}/disputes`,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchStoreBillingDisputes(
  statementId: string,
): Promise<ApiLoadResult<StoreBillingDisputeListData>> {
  return requestJson<StoreBillingDisputeListData>(
    `/store-settlements/${encodeURIComponent(statementId)}/disputes`,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function createStoreSettlementDispute(
  statementId: string,
  payload: StoreSettlementDisputePayload,
  idempotencyKey: string,
): Promise<ApiLoadResult<StoreSettlementDisputeListData["list"][number]>> {
  return sendJson<StoreSettlementDisputeListData["list"][number]>(
    `/store-settlements/${encodeURIComponent(statementId)}/disputes`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function submitStoreBillingDispute(
  statementId: string,
  payload: StoreBillingDisputePayload,
  idempotencyKey: string,
): Promise<ApiLoadResult<StoreBillingDispute>> {
  return sendJson<StoreBillingDispute>(
    `/store-settlements/${encodeURIComponent(statementId)}/disputes`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchPromotionInvoices(query: {
  storeId: string;
  month: string;
  invoiceNumber?: string;
  status?: string;
  page?: number;
  pageSize?: number;
}): Promise<ApiLoadResult<PromotionInvoiceListData>> {
  return requestJson<PromotionInvoiceListData>("/promotion-invoices", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function registerPromotionInvoice(
  payload: PromotionInvoiceRegistrationPayload,
  idempotencyKey: string,
): Promise<ApiLoadResult<PromotionInvoiceRegistrationResult>> {
  return sendJson<PromotionInvoiceRegistrationResult>("/promotion-invoices", {
    body: payload,
    headers: { "Idempotency-Key": idempotencyKey },
  }).then((response) => ({ ...response, usingMock: false }));
}

export function fetchPromotionInvoiceDetail(
  invoiceId: string,
): Promise<ApiLoadResult<PromotionInvoiceDetail>> {
  return requestJson<PromotionInvoiceDetail>(`/promotion-invoices/${invoiceId}`).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function fetchStoreInvoiceStatus(query: {
  storeId: string;
  month?: string;
  invoiceNumber?: string;
  status?: string;
  page?: number;
  pageSize?: number;
}): Promise<ApiLoadResult<StoreInvoiceStatusData>> {
  return requestJson<StoreInvoiceStatusData>("/store-invoice-status", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function createPromotionInvoiceLifecycleEvent(
  invoiceId: string,
  payload: {
    eventType: PromotionInvoiceLifecycleEventType;
    reason: string;
    readVersion: number;
  },
  idempotencyKey: string,
): Promise<ApiLoadResult<PromotionInvoiceLifecycleResult>> {
  return sendJson<PromotionInvoiceLifecycleResult>(
    `/promotion-invoices/${invoiceId}/lifecycle-events`,
    {
      body: payload,
      headers: { "Idempotency-Key": idempotencyKey },
    },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchPromotionInvoiceReplacementCandidates(
  storeId: string,
): Promise<ApiLoadResult<PromotionInvoiceReplacementCandidateListData>> {
  return requestJson<PromotionInvoiceReplacementCandidateListData>(
    "/promotion-invoices/replacement-candidates",
    { storeId },
  ).then((response) => ({ ...response, usingMock: false }));
}

export interface FinanceQuery extends QueryParams {
  publication_id?: string;
  month: string;
  feeDirection: FeeDirection;
  metricScope?: BillingMetricScope;
  storeId?: string;
  q?: string;
  invoiceStatus?: string;
  page?: number;
  pageSize?: number;
}

export function fetchFinanceSummary(
  query: Required<Pick<FinanceQuery, "month" | "feeDirection">> &
    Pick<FinanceQuery, "metricScope" | "storeId" | "q" | "invoiceStatus" | "publication_id">,
): Promise<ApiLoadResult<FinanceSummaryData>> {
  return requestJson<FinanceSummaryData>("/admin/finance/summary", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function fetchMonthlyTrial(
  query: MonthlyTrialQuery,
): Promise<ApiLoadResult<MonthlyTrialData>> {
  return requestJson<MonthlyTrialData>("/admin/finance/trial", { ...query }).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function downloadMonthlyTrial(
  query: Omit<MonthlyTrialQuery, "page" | "pageSize">,
): Promise<DownloadResult> {
  return requestDownloadResult("/admin/finance/trial/export", { ...query });
}

export function fetchMonthlyTrialStores(
  query: MonthlyTrialQuery,
): Promise<ApiLoadResult<MonthlyTrialStoreData>> {
  return requestJson<MonthlyTrialStoreData>("/admin/finance/trial/stores", { ...query }).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function downloadMonthlyTrialStores(
  query: Omit<MonthlyTrialQuery, "page" | "pageSize">,
): Promise<DownloadResult> {
  return requestDownloadResult("/admin/finance/trial/stores/export", { ...query });
}

export function fetchFinanceInvoices(
  query: FinanceQuery & { includeHistory?: boolean },
): Promise<ApiLoadResult<FinanceInvoiceListData>> {
  return requestJson<FinanceInvoiceListData>("/admin/finance/invoices", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function downloadFinanceInvoices(
  query: Omit<FinanceQuery, "page" | "pageSize">,
): Promise<DownloadResult> {
  return requestDownloadResult(
    "/admin/finance/invoices/export",
    query,
  );
}

interface SubmittedPromotionInvoiceQuery extends QueryParams {
  month?: string;
  q?: string;
  invoiceStatus?: string;
  page?: number;
  pageSize?: number;
}

export function fetchSubmittedPromotionInvoices(
  query: SubmittedPromotionInvoiceQuery,
): Promise<ApiLoadResult<SubmittedPromotionInvoiceListData>> {
  return requestJson<SubmittedPromotionInvoiceListData>("/admin/finance/promotion-invoices/submitted", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function downloadSubmittedPromotionInvoices(
  query: Omit<SubmittedPromotionInvoiceQuery, "page" | "pageSize">,
): Promise<DownloadResult> {
  return requestDownloadResult("/admin/finance/promotion-invoices/submitted/export", query);
}

export function downloadFinanceImportTemplate(importType: string): Promise<void> {
  return requestDownload(
    `/admin/finance-imports/templates/${encodeURIComponent(importType)}?format=xlsx`,
  );
}

export function fetchCurrentManagementInvoice(
  storeId: string,
  statementMonth: string,
): Promise<ApiLoadResult<FinanceInvoiceRow>> {
  return requestJson<FinanceInvoiceRow>(
    `/admin/finance/management-invoices/${encodeURIComponent(storeId)}/${encodeURIComponent(statementMonth)}/current`,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function correctManagementInvoice(
  storeId: string,
  statementMonth: string,
  payload: {
    invoiceNumber: string;
    invoiceDate: string;
    invoiceAmountCent: number;
    deductionDate: string;
    deductionAmountCent: number;
    changeReason: string;
    readVersion: number;
  },
  idempotencyKey: string,
): Promise<ApiLoadResult<FinanceInvoiceRow>> {
  return sendJson<FinanceInvoiceRow>(
    `/admin/finance/management-invoices/${encodeURIComponent(storeId)}/${encodeURIComponent(statementMonth)}/corrections`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchFinanceOrderDetails(
  query: FinanceOrderDetailsQuery,
): Promise<ApiLoadResult<FinanceOrderDetailListData>> {
  return requestJson<FinanceOrderDetailListData>(
    "/admin/finance/order-details",
    query as QueryParams,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function downloadFinanceOrderDetails(
  query: Omit<FinanceOrderDetailsQuery, "page" | "pageSize">,
): Promise<DownloadResult> {
  return requestDownloadResult(
    "/admin/finance/order-details/export",
    query as QueryParams,
  );
}

export function fetchFinanceStores(
  query: FinanceQuery & { q?: string },
): Promise<ApiLoadResult<FinanceStoreListData>> {
  return requestJson<FinanceStoreListData>("/admin/finance/stores", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function downloadFinanceStores(
  query: FinanceQuery & { q?: string },
): Promise<DownloadResult> {
  return requestDownloadResult("/admin/finance/stores/export", query);
}

export function downloadFinanceSapDiscrepancies(
  query: FinanceQuery & { q?: string },
): Promise<DownloadResult> {
  return requestDownloadResult(
    "/admin/finance/stores/sap-discrepancies/export",
    query,
  );
}

export function correctFinanceStoreSap(
  storeId: string,
  payload: {
    finalSapCode: string;
    changeReason: string;
    readVersion: number;
  },
  idempotencyKey: string,
): Promise<ApiLoadResult<FinanceStoreListData["list"][number]>> {
  return sendJson<FinanceStoreListData["list"][number]>(
    `/admin/finance/stores/${encodeURIComponent(storeId)}/sap-corrections`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchStoreSapSuggestions(
  storeId: string,
): Promise<ApiLoadResult<SapSuggestionListData>> {
  return requestJson<SapSuggestionListData>(
    `/stores/${encodeURIComponent(storeId)}/sap-suggestions`,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function submitSapSuggestion(
  storeId: string,
  payload: { suggestedSapCode: string; suggestionNote: string; readVersion: number },
  idempotencyKey: string,
): Promise<ApiLoadResult<SapSuggestionRow>> {
  return sendJson<SapSuggestionRow>(
    `/stores/${encodeURIComponent(storeId)}/sap-suggestions`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function decideSapSuggestion(
  suggestionId: string,
  payload: {
    action: "CONFIRM" | "CORRECT" | "REJECT";
    confirmedSapCode?: string;
    handlingReason: string;
    suggestionVersion: number;
    expectedConfirmedVersion: number;
  },
  idempotencyKey: string,
): Promise<ApiLoadResult<SapSuggestionRow>> {
  return sendJson<SapSuggestionRow>(
    `/admin/finance/sap-suggestions/${encodeURIComponent(suggestionId)}/decisions`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchFinanceDisputes(
  query: QueryParams = {},
): Promise<ApiLoadResult<FinanceDisputeListData>> {
  return requestJson<FinanceDisputeListData>("/admin/disputes", query).then(
    (response) => ({ ...response, usingMock: false }),
  );
}

export function downloadFinanceDisputes(
  query: QueryParams = {},
): Promise<DownloadResult> {
  return requestDownloadResult("/admin/disputes/export", query);
}

export function startFinanceDisputeDetection(
  disputeId: string,
  idempotencyKey: string,
): Promise<ApiLoadResult<FinanceDisputeDetection>> {
  return sendJson<FinanceDisputeDetection>(
    `/admin/disputes/${encodeURIComponent(disputeId)}/detections`,
    { body: {}, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchFinanceDisputeDetection(
  disputeId: string,
  detectionId: string,
): Promise<ApiLoadResult<FinanceDisputeDetection>> {
  return requestJson<FinanceDisputeDetection>(
    `/admin/disputes/${encodeURIComponent(disputeId)}/detections/${encodeURIComponent(detectionId)}`,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function transitionFinanceDispute(
  disputeId: string,
  payload: {
    targetStatus: string;
    resolutionNote: string;
    readVersion: number;
    adjustmentAmountCent?: number;
  },
  transitionKey: string,
): Promise<ApiLoadResult<FinanceDisputeRow>> {
  return sendJson<FinanceDisputeRow>(
    `/admin/disputes/${encodeURIComponent(disputeId)}/transitions`,
    {
      body: payload,
      headers: { "Idempotency-Key": transitionKey },
    },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchFinanceImports(
  query: QueryParams = {},
): Promise<ApiLoadResult<FinanceImportBatchListData>> {
  return requestJson<FinanceImportBatchListData>(
    "/admin/finance-imports",
    query,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchFinanceImportDetail(
  batchId: string,
  query: QueryParams = {},
): Promise<ApiLoadResult<FinanceImportBatchDetailData>> {
  return requestJson<FinanceImportBatchDetailData>(
    `/admin/finance-imports/${encodeURIComponent(batchId)}`,
    query,
  ).then((response) => ({ ...response, usingMock: false }));
}

export function fetchFinanceImportPreview(
  batchId: string,
  query: { page: number; pageSize: number },
): Promise<ApiLoadResult<FinanceImportPreviewData>> {
  return requestJson<FinanceImportPreviewData>(
    `/admin/finance-imports/${encodeURIComponent(batchId)}/rows`, query,
  ).then((response) => ({ ...response, usingMock: false }));
}

export async function uploadFinanceImport(args: {
  importType: string;
  statementMonth: string;
  file: File;
}): Promise<ApiLoadResult<FinanceImportBatchRow>> {
  const body = new FormData();
  body.append("importType", args.importType);
  body.append("statementMonth", args.statementMonth);
  body.append("file", args.file);
  const response = await sendForm<FinanceImportBatchRow>(
    "/admin/finance-imports",
    body,
    { "Idempotency-Key": crypto.randomUUID() },
  );
  return { ...response, usingMock: false };
}

export function commitFinanceImport(
  batchId: string,
  payload: { readVersion: number; changeReason?: string },
  idempotencyKey: string,
): Promise<ApiLoadResult<FinanceImportBatchRow>> {
  return sendJson<FinanceImportBatchRow>(
    `/admin/finance-imports/${encodeURIComponent(batchId)}/commits`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function correctFinanceImport(
  batchId: string,
  payload: { readVersion: number; changeReason: string },
  idempotencyKey: string,
): Promise<ApiLoadResult<FinanceImportBatchRow>> {
  return sendJson<FinanceImportBatchRow>(
    `/admin/finance-imports/${encodeURIComponent(batchId)}/corrections`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function reverseFinanceImport(
  batchId: string,
  payload: { readVersion: number; changeReason: string },
  idempotencyKey: string,
): Promise<ApiLoadResult<FinanceImportBatchRow>> {
  return sendJson<FinanceImportBatchRow>(
    `/admin/finance-imports/${encodeURIComponent(batchId)}/reversals`,
    { body: payload, headers: { "Idempotency-Key": idempotencyKey } },
  ).then((response) => ({ ...response, usingMock: false }));
}

export function downloadFinanceImportErrors(batchId: string): Promise<void> {
  return requestDownload(
    `/admin/finance-imports/${encodeURIComponent(batchId)}/error-file`,
  );
}

export async function fetchAccountStoreCatalog() {
  return requestJson<{ stores: import('../types/dashboard').AccountStoreOption[] }>("/admin/account-store-catalog");
}
export function downloadAccountStoreTemplate() { return requestDownload("/admin/account-store-import/template"); }
export function previewAccountStoreImport(file: File) {
  const form = new FormData(); form.append("file", file);
  return sendForm<import('../types/dashboard').AccountStorePreview>("/admin/account-store-import/preview", form);
}

export interface BulkAccountPreview {
  rows: { row: number; username: string; display_name: string; account_type: string; scope: string; store_count: number }[];
  errors: { row: number; reason: string }[]; digest: string;
}
export function downloadBulkAccountTemplate() { return requestDownload("/admin/account-bulk-import/template"); }
export function previewBulkAccounts(file: File) {
  const form = new FormData(); form.append("file", file);
  return sendForm<BulkAccountPreview>("/admin/account-bulk-import/preview", form);
}
export async function commitBulkAccounts(file: File, digest: string) {
  const body = new FormData(); body.append("file", file); body.append("digest", digest);
  const response = await fetch(apiUrl("/admin/account-bulk-import/commit"), { method: "POST", credentials: "include", body });
  if (!response.ok) throw await apiRequestError(response);
  clearRequestJsonCache();
  return response.blob();
}

export function fetchClueOrganizationOptions(query: { level: string; q: string; selected_key: string }): Promise<ApiLoadResult<{ options: Array<{ value: string; label: string }> }>> {
  return withMockFallback(
    () => requestJson<{ options: Array<{ value: string; label: string }> }>("/clues/filter-options/organizations", query),
    () => ({ data: { options: [] }, meta: { generatedAt: generatedAt(), source: "mock" } }),
    { fallbackOnError: false },
  );
}

export interface PushTarget {
  target: string; label: string; areas: string[]; group: string; version: number; enabled: boolean;
  jobs: { name: string; at: string; last: { day?: string; status?: string; parts?: number; total?: number;
    count?: number; skipped?: number; unresolved?: number } }[];
}
export function fetchCloudPush(signal: AbortSignal) {
  return requestJson<{ account: string; targets: PushTarget[] }>("/admin/clue-daily/cloud", {}, { signal, forceRefresh: true });
}
export function saveCloudPush(target: string, body: {version: number; group: string; webhook?: string; enabled: boolean}) {
  return sendJson<{saved: boolean}>("/admin/clue-daily/cloud/" + encodeURIComponent(target), {method: "PUT", body});
}

export interface PushPreview {
  account: string;
  status: "pending" | "ready" | "error";
  at: string;
  note: string;
  parts: { title: string; text: string; image: string | null }[];
}
export function startPushPreview(job: string) {
  return sendJson<{account: string; ticket: string}>("/admin/clue-daily/cloud/preview/" + encodeURIComponent(job), {method: "POST"});
}
export function fetchPushPreview(job: string, ticket: string, signal: AbortSignal) {
  return requestJson<PushPreview>("/admin/clue-daily/cloud/preview/" + encodeURIComponent(job) + "/" +
    encodeURIComponent(ticket), {}, { signal, forceRefresh: true });
}
