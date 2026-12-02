import { PublicationTime } from "../components/PublicationTime";
import { clueHeadquartersResumeError, clueRoutingFailureMessage, resumeClueHeadquartersEntry } from "../api/clueRouting";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  ApiRequestError,
  createClueAllocationRule,
  createClueAllocationRuleVersion,
  fetchClueAllocationCycle,
  fetchClueAllocationAuditLogs,
  fetchClueAllocationCycles,
  fetchClueAllocationDecisions,
  fetchClueAllocationEligibleLeads,
  fetchClueAllocationRuleDetail,
  fetchClueAllocationRules,
  fetchClueAllocationStoreScores,
  fetchClueHeadquartersPool,
  publishClueAllocationRuleVersion,
  previewClueAllocationCycle,
  rebuildClueAllocationTrial,
  retireClueAllocationRuleVersion,
  runClueAllocationTrial,
  type ApiLoadResult,
  type ClueHeadquartersPoolFilters,
} from "../api/client";
import { Button } from "../components/Button";
import { DataTable, type Column } from "../components/DataTable";
import { ConfirmDialog, Dialog } from "../components/Dialog";
import { FilterField } from "../components/Filters";
import { FieldInput, SelectField } from "../components/FormControls";
import { SolarIcon } from "../components/SolarIcon";
import { TablePagination } from "../components/TablePagination";
import { TertiaryNav } from "../components/TertiaryNav";
import { PageHeader } from "../components/layout";
import type {
  ClueAllocationAuditLog,
  ClueAllocationCycle,
  ClueAllocationCycleDetailData,
  ClueAllocationCycleItem,
  ClueAllocationCyclePreview,
  ClueAllocationDecision,
  ClueAllocationEligibleLead,
  ClueAllocationRuleDetailData,
  ClueAllocationRule,
  ClueAllocationRuleScope,
  ClueAllocationRuleVersion,
  ClueAllocationRuleVersionWrite,
  ClueHeadquartersPoolData,
  ClueHeadquartersPoolEntry,
  Pagination,
  StoreScoreSnapshot,
  StoreScoreSnapshotData,
} from "../types/dashboard";
import { formatDateTime } from "../utils/format";
import { userFacingError } from "../utils/userFacingError";
import {
  displayAllocationCycleStatus,
  displayAllocationCycleType,
  displayAllocationDecisionStatus,
  displayAllocationEventType,
  displayAllocationExecutionMode,
  displayAllocationStrategy,
  displayClueReason,
  displayOrderStatus,
} from "../utils/userFacingLabels";

const scopeLabels: Record<ClueAllocationRuleScope["scope_type"], string> = {
  global: "全局默认",
  city: "城市",
  store_group: "门店组",
  anchor_store: "锚点门店",
};

type ResumableHeadquartersEntry = ClueHeadquartersPoolEntry & {
  routing_product_id?: string | null;
  pending_round_no?: number | null;
  can_resume?: boolean;
};

export type AllocationSubview = "rules" | "trial" | "records" | "headquarters";

const allocationSubviewItems: Array<{
  href: string;
  id: AllocationSubview;
  label: string;
}> = [
  { href: "/admin/clue-allocation/rules", id: "rules", label: "分配规则" },
  { href: "/admin/clue-allocation/trial", id: "trial", label: "分配试运行" },
  { href: "/admin/clue-allocation/records", id: "records", label: "分配记录" },
  {
    href: "/admin/clue-allocation/headquarters",
    id: "headquarters",
    label: "总部线索池",
  },
];

interface RuleVersionDraft {
  sourceStoreOnly: boolean;
  auto_expiry_enabled: boolean;
  first_follow_up_sla_hours: number;
  protection_days: number;
  conversion_weight: number;
  follow_24h_weight: number;
  lookback_days: number;
  min_samples: number;
  salesStoreEnabled: boolean;
  salesStoreDistanceKm: number;
  nearbyCityEnabled: boolean;
  nearbyCityDistanceKm: number;
  cityFallbackEnabled: boolean;
}

const defaultRuleVersionDraft: RuleVersionDraft = {
  sourceStoreOnly: false,
  auto_expiry_enabled: false,
  first_follow_up_sla_hours: 24,
  protection_days: 7,
  conversion_weight: 0.7,
  follow_24h_weight: 0.3,
  lookback_days: 30,
  min_samples: 20,
  salesStoreEnabled: true,
  salesStoreDistanceKm: 10,
  nearbyCityEnabled: true,
  nearbyCityDistanceKm: 15,
  cityFallbackEnabled: true,
};

const allocationPageSizeOptions = [20, 50, 100];
const emptyAllocationPagination: Pagination = {
  page: 1,
  page_size: 50,
  total: 0,
  total_pages: 0,
};

const defaultHeadquartersFilters: ClueHeadquartersPoolFilters = {
  entry_status: "active",
  reason_code: "",
  entered_date_start: "",
  entered_date_end: "",
  normalized_order_status: "",
  city_code: "",
  q: "",
};

const emptyHeadquartersPoolData: ClueHeadquartersPoolData = {
  rows: [],
  pagination: { page: 1, page_size: 50, total: 0, total_pages: 0 },
  summary: { current_inventory: 0, filtered_total: 0 },
  filter_options: {
    entry_statuses: [],
    reason_codes: [],
    normalized_order_statuses: [],
    city_codes: [],
    pool_statuses: [],
    reasons: [],
    order_statuses: [],
  },
};

function uniqueNonEmptyValues(values: Array<string | null | undefined>): string[] {
  return Array.from(
    new Set(values.filter((value): value is string => Boolean(value && value.trim()))),
  ).sort();
}

function preferCanonicalOptions(
  canonical: string[] | undefined,
  legacy: string[] | undefined,
): string[] {
  return canonical?.length ? canonical : legacy ?? [];
}

function headquartersReasonCode(entry: ClueHeadquartersPoolEntry): string {
  return entry.reason_code || entry.reason;
}

function headquartersOrderStatus(entry: ClueHeadquartersPoolEntry): string {
  return entry.normalized_order_status || entry.order_status;
}

function displayHeadquartersPoolReason(entry: ClueHeadquartersPoolEntry): string {
  return entry.reason_label || displayClueReason(headquartersReasonCode(entry));
}

function normalizeHeadquartersPoolData(
  data: ClueHeadquartersPoolData,
): ClueHeadquartersPoolData {
  const rows = Array.isArray(data.rows) ? data.rows : [];
  const pagination = data.pagination ?? emptyHeadquartersPoolData.pagination;
  const filterOptions = data.filter_options ?? emptyHeadquartersPoolData.filter_options;
  const entryStatuses = preferCanonicalOptions(
    filterOptions.entry_statuses,
    filterOptions.pool_statuses,
  );
  const reasonCodes = preferCanonicalOptions(filterOptions.reason_codes, filterOptions.reasons);
  const normalizedOrderStatuses = preferCanonicalOptions(
    filterOptions.normalized_order_statuses,
    filterOptions.order_statuses,
  );
  return {
    rows,
    pagination,
    summary: data.summary ?? {
      current_inventory: rows.filter((row) => row.status === "active").length,
      filtered_total: pagination.total,
    },
    filter_options: {
      entry_statuses: entryStatuses.length
        ? entryStatuses
        : uniqueNonEmptyValues(rows.map((row) => row.status)),
      reason_codes: reasonCodes.length
        ? reasonCodes
        : uniqueNonEmptyValues(rows.map((row) => headquartersReasonCode(row))),
      normalized_order_statuses: normalizedOrderStatuses.length
        ? normalizedOrderStatuses
        : uniqueNonEmptyValues(rows.map((row) => headquartersOrderStatus(row))),
      city_codes: filterOptions.city_codes?.length
        ? filterOptions.city_codes
        : uniqueNonEmptyValues(rows.map((row) => row.anchor_city_code)),
      pool_statuses: filterOptions.pool_statuses ?? entryStatuses,
      reasons: filterOptions.reasons ?? reasonCodes,
      order_statuses: filterOptions.order_statuses ?? normalizedOrderStatuses,
    },
  };
}

function displayValue(value: string | null | undefined): string {
  return value || "-";
}

function displayHeadquartersPoolStatus(value: string): string {
  if (value === "active") return "在池";
  if (value === "closed") return "已离池";
  if (value === "superseded") return "已被新记录替代";
  return value;
}

function displayCycleItemStatus(value: string): string {
  if (value === "assigned" || value === "selected") return "已选中门店";
  if (value === "headquarters") return "进入总部池";
  if (value === "skipped") return "已跳过";
  if (value === "failed") return "执行失败";
  if (value === "running") return "执行中";
  if (value === "closed") return "已关闭";
  return "未知处理结果";
}

function summaryLabel(summary: Record<string, number> | undefined): string {
  if (!summary) {
    return "-";
  }
  return `分配 ${summary.assigned ?? 0}，总部池 ${summary.headquarters ?? 0}，关闭 ${summary.closed ?? 0}，跳过 ${summary.skipped ?? 0}，失败 ${summary.failed ?? 0}`;
}

function displayAuditSummary(row: ClueAllocationAuditLog): string {
  if (row.event_type.startsWith("product_routing_")) {
    if (row.result_status === "failed") return `未完成：${clueRoutingFailureMessage({ code: row.reason_code ?? "" })}`;
    const after = row.after_snapshot;
    if (row.event_type === "product_routing_grants") return `已授权 ${Array.isArray(after.user_ids) ? after.user_ids.length : 0} 个商品负责人账号`;
    if (row.event_type === "product_routing_shared_rule") return `共享基座版本：${typeof after.rule_version_id === "string" ? after.rule_version_id : "未发布"}`;
    const product = typeof after.product_id === "string" ? `商品 ${after.product_id}` : "商品配置";
    if (row.event_type === "product_routing_publish_list") return `${product}，名单版本：${typeof after.list_version === "string" || typeof after.list_version === "number" ? after.list_version : "未发布"}`;
    if (row.event_type === "product_routing_publish_rule") return `${product}，规则版本：${typeof after.rule_version_id === "string" ? after.rule_version_id : "未发布"}`;
    return `${product}，流转${after.routing_enabled === true ? "已开启" : "已关闭"}`;
  }
  const after = row.after_snapshot as Record<string, number>;
  return summaryLabel(after);
}

function describeRuleScope(scope: ClueAllocationRuleScope): string {
  if (scope.scope_type === "city") {
    return `${scopeLabels.city}：${displayValue(scope.city_code)}`;
  }
  if (scope.scope_type === "store_group") {
    return `${scopeLabels.store_group}：${displayValue(scope.store_group_id)}`;
  }
  if (scope.scope_type === "anchor_store") {
    return `${scopeLabels.anchor_store}：${displayValue(scope.anchor_store_id)}`;
  }
  return scopeLabels.global;
}

function distanceFromParams(params: Record<string, unknown>, fallback: number): number {
  const value = params.max_distance_km;
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function ruleVersionToDraft(version?: ClueAllocationRuleVersion): RuleVersionDraft {
  if (!version) {
    return defaultRuleVersionDraft;
  }
  const strategies = new Map(version.strategy_configs.map((config) => [config.strategy_type, config]));
  const salesStore = strategies.get("sales_store_priority");
  const nearbyCity = strategies.get("nearby_city_optimization");
  const cityFallback = strategies.get("city_fallback");
  return {
    sourceStoreOnly: nearbyCity?.params.selection_mode === "douyin_source_store",
    auto_expiry_enabled: version.auto_expiry_enabled ?? true,
    first_follow_up_sla_hours: version.first_follow_up_sla_hours ?? 24,
    protection_days: version.protection_days ?? 7,
    conversion_weight: version.conversion_weight ?? 0.7,
    follow_24h_weight: version.follow_24h_weight ?? 0.3,
    lookback_days: version.lookback_days ?? 30,
    min_samples: version.min_samples ?? 20,
    salesStoreEnabled: salesStore?.enabled ?? true,
    salesStoreDistanceKm: distanceFromParams(salesStore?.params ?? {}, 10),
    nearbyCityEnabled: nearbyCity?.enabled ?? true,
    nearbyCityDistanceKm: distanceFromParams(nearbyCity?.params ?? {}, 15),
    cityFallbackEnabled: cityFallback?.enabled ?? true,
  };
}

function buildRuleVersionPayload(draft: RuleVersionDraft): ClueAllocationRuleVersionWrite {
  return {
    auto_expiry_enabled: draft.auto_expiry_enabled,
    first_follow_up_sla_hours: draft.first_follow_up_sla_hours,
    protection_days: draft.protection_days,
    conversion_weight: draft.conversion_weight,
    follow_24h_weight: draft.follow_24h_weight,
    lookback_days: draft.lookback_days,
    min_samples: draft.min_samples,
    strategy_configs: [
      {
        strategy_type: "sales_store_priority",
        enabled: draft.salesStoreEnabled,
        execution_order: 1,
        params: { max_distance_km: draft.salesStoreDistanceKm },
      },
      {
        strategy_type: "nearby_city_optimization",
        enabled: draft.sourceStoreOnly || draft.nearbyCityEnabled,
        execution_order: 2,
        params: {
          max_distance_km: draft.nearbyCityDistanceKm,
          selection_mode: draft.sourceStoreOnly ? "douyin_source_store" : "score",
        },
      },
      {
        strategy_type: "city_fallback",
        enabled: !draft.sourceStoreOnly && draft.cityFallbackEnabled,
        execution_order: 3,
        params: {},
      },
    ],
  };
}

interface AdminClueAllocationPageProps {
  activeSubview?: AllocationSubview;
  canManageGlobalSettings: boolean;
}

export function AdminClueAllocationPage({
  activeSubview = "rules",
  canManageGlobalSettings,
}: AdminClueAllocationPageProps) {
  const [eligibleLeads, setEligibleLeads] = useState<ClueAllocationEligibleLead[]>([]);
  const [eligiblePagination, setEligiblePagination] = useState<Pagination>(
    emptyAllocationPagination,
  );
  const [eligibleLoading, setEligibleLoading] = useState(false);
  const [headquartersPool, setHeadquartersPool] = useState<ClueHeadquartersPoolData>(
    emptyHeadquartersPoolData,
  );
  const [headquartersFilterDraft, setHeadquartersFilterDraft] =
    useState<ClueHeadquartersPoolFilters>(defaultHeadquartersFilters);
  const [headquartersFilters, setHeadquartersFilters] =
    useState<ClueHeadquartersPoolFilters>(defaultHeadquartersFilters);
  const [headquartersLoading, setHeadquartersLoading] = useState(false);
  const [pendingHeadquartersResume, setPendingHeadquartersResume] = useState<ResumableHeadquartersEntry | null>(null);
  const [resumingHeadquarters, setResumingHeadquarters] = useState(false);
  const [headquartersResumeError, setHeadquartersResumeError] = useState("");
  const [cycles, setCycles] = useState<ClueAllocationCycle[]>([]);
  const [cyclesPagination, setCyclesPagination] = useState<Pagination>(
    emptyAllocationPagination,
  );
  const [cyclesLoading, setCyclesLoading] = useState(false);
  const [selectedCycleDetail, setSelectedCycleDetail] =
    useState<ClueAllocationCycleDetailData | null>(null);
  const [cycleDetailLoading, setCycleDetailLoading] = useState(false);
  const [auditLogs, setAuditLogs] = useState<ClueAllocationAuditLog[]>([]);
  const [auditPagination, setAuditPagination] = useState<Pagination>(
    emptyAllocationPagination,
  );
  const [auditLoading, setAuditLoading] = useState(false);
  const [rules, setRules] = useState<ClueAllocationRule[]>([]);
  const [rulesPagination, setRulesPagination] = useState<Pagination>(
    emptyAllocationPagination,
  );
  const [rulesLoading, setRulesLoading] = useState(false);
  const [selectedRuleId, setSelectedRuleId] = useState("");
  const [selectedRuleDetail, setSelectedRuleDetail] = useState<ClueAllocationRuleDetailData | null>(
    null,
  );
  const [decisions, setDecisions] = useState<ClueAllocationDecision[]>([]);
  const [decisionsPagination, setDecisionsPagination] = useState<Pagination>(
    emptyAllocationPagination,
  );
  const [decisionsLoading, setDecisionsLoading] = useState(false);
  const [scoreData, setScoreData] = useState<StoreScoreSnapshotData | null>(null);
  const [scoresLoading, setScoresLoading] = useState(false);
  const [selectedLeadKeys, setSelectedLeadKeys] = useState<Set<string>>(new Set());
  const [selectedRebuildCycleId, setSelectedRebuildCycleId] = useState("");
  const [preview, setPreview] = useState<ClueAllocationCyclePreview | null>(null);
  const [loading, setLoading] = useState(true);
  const [action, setAction] = useState<
    "preview" | "trial" | "rebuild" | "rule" | "publish" | "retire" | null
  >(null);
  const [confirmingTrial, setConfirmingTrial] = useState(false);
  const [confirmingRebuild, setConfirmingRebuild] = useState(false);
  const [pendingRuleVersionAction, setPendingRuleVersionAction] = useState<{
    kind: "publish" | "retire";
    version: ClueAllocationRuleVersion;
  } | null>(null);
  const [allowPrivilegedRebuild, setAllowPrivilegedRebuild] = useState(false);
  const [statusText, setStatusText] = useState("");
  const [isCompactViewport, setIsCompactViewport] = useState(false);
  const [ruleVersionDraft, setRuleVersionDraft] = useState<RuleVersionDraft>(
    defaultRuleVersionDraft,
  );
  const [newRuleName, setNewRuleName] = useState("");
  const [newRuleScopeType, setNewRuleScopeType] = useState<ClueAllocationRuleScope["scope_type"]>(
    "global",
  );
  const [newRuleScopeTarget, setNewRuleScopeTarget] = useState("");
  const isWritable = canManageGlobalSettings && !isCompactViewport;
  const resourceRequestIds = useRef<Record<string, number>>({});
  const loadRequestId = useRef(0);

  const selectedKeys = useMemo(
    () => Array.from(selectedLeadKeys).sort(),
    [selectedLeadKeys],
  );
  const rebuildSourceCycles = useMemo(
    () => cycles.filter((cycle) => cycle.execution_mode === "trial" && cycle.status === "completed"),
    [cycles],
  );

  const beginResourceRequest = (resource: string): number => {
    const requestId = (resourceRequestIds.current[resource] ?? 0) + 1;
    resourceRequestIds.current[resource] = requestId;
    return requestId;
  };

  const isCurrentResourceRequest = (resource: string, requestId: number): boolean =>
    resourceRequestIds.current[resource] === requestId;

  const allocationReadError = (error: unknown, fallback: string): string => {
    if (error instanceof ApiRequestError && error.status === 403) {
      return "当前账号没有线索分配读取权限。";
    }
    return userFacingError(error, fallback);
  };

  const refreshHeadquartersPool = async (
    filters: ClueHeadquartersPoolFilters,
    page = 1,
    pageSize = headquartersPool.pagination.page_size,
  ) => {
    const requestId = beginResourceRequest("headquarters");
    setHeadquartersLoading(true);
    try {
      const response = await fetchClueHeadquartersPool({
        ...filters,
        page,
        page_size: pageSize,
      });
      if (!isCurrentResourceRequest("headquarters", requestId)) {
        return false;
      }
      setHeadquartersPool(normalizeHeadquartersPoolData(response.data));
      return true;
    } catch (error) {
      if (isCurrentResourceRequest("headquarters", requestId)) {
        setStatusText(
          error instanceof ApiRequestError && error.status === 422
            ? "总部池筛选条件无效，请检查日期范围。"
            : "总部线索池暂时无法读取。",
        );
      }
      return false;
    } finally {
      if (isCurrentResourceRequest("headquarters", requestId)) {
        setHeadquartersLoading(false);
      }
    }
  };

  const loadPaginatedResource = async <TData extends {
    rows: unknown[];
    pagination: Pagination;
  }>(
    resource: string,
    page: number,
    pageSize: number,
    setResourceLoading: (loading: boolean) => void,
    fetchPage: (page: number, pageSize: number) => Promise<ApiLoadResult<TData>>,
    onSuccess: (data: TData) => void,
    fallback: string,
  ): Promise<boolean> => {
    const requestId = beginResourceRequest(resource);
    setResourceLoading(true);
    try {
      const response = await fetchPage(page, pageSize);
      if (!isCurrentResourceRequest(resource, requestId)) {
        return false;
      }
      onSuccess(response.data);
      return true;
    } catch (error) {
      if (isCurrentResourceRequest(resource, requestId)) {
        setStatusText(allocationReadError(error, fallback));
      }
      return false;
    } finally {
      if (isCurrentResourceRequest(resource, requestId)) {
        setResourceLoading(false);
      }
    }
  };

  const loadEligibleLeads = (
    page = eligiblePagination.page,
    pageSize = eligiblePagination.page_size,
  ): Promise<boolean> =>
    loadPaginatedResource(
      "eligible",
      page,
      pageSize,
      setEligibleLoading,
      fetchClueAllocationEligibleLeads,
      (data) => {
        setEligibleLeads(data.rows);
        setEligiblePagination(data.pagination);
        setSelectedLeadKeys((current) => {
          const visibleKeys = new Set(data.rows.map((row) => row.lead_key));
          return new Set(Array.from(current).filter((leadKey) => visibleKeys.has(leadKey)));
        });
      },
      "待试运行线索暂时无法读取。",
    );

  const loadCycles = (
    page = cyclesPagination.page,
    pageSize = cyclesPagination.page_size,
  ): Promise<boolean> =>
    loadPaginatedResource(
      "cycles",
      page,
      pageSize,
      setCyclesLoading,
      fetchClueAllocationCycles,
      (data) => {
        setCycles(data.rows);
        setCyclesPagination(data.pagination);
        setSelectedRebuildCycleId((current) =>
          data.rows.some((cycle) => cycle.allocation_cycle_id === current) ? current : "",
        );
      },
      "分配批次暂时无法读取。",
    );

  const loadDecisions = (
    page = decisionsPagination.page,
    pageSize = decisionsPagination.page_size,
  ): Promise<boolean> =>
    loadPaginatedResource(
      "decisions",
      page,
      pageSize,
      setDecisionsLoading,
      fetchClueAllocationDecisions,
      (data) => {
        setDecisions(data.rows);
        setDecisionsPagination(data.pagination);
      },
      "分配决策暂时无法读取。",
    );

  const loadScores = (
    page = scoreData?.pagination.page ?? 1,
    pageSize = scoreData?.pagination.page_size ?? emptyAllocationPagination.page_size,
  ): Promise<boolean> =>
    loadPaginatedResource(
      "scores",
      page,
      pageSize,
      setScoresLoading,
      fetchClueAllocationStoreScores,
      setScoreData,
      "门店评分快照暂时无法读取。",
    );

  const loadAuditLogs = (
    page = auditPagination.page,
    pageSize = auditPagination.page_size,
  ): Promise<boolean> =>
    loadPaginatedResource(
      "audit",
      page,
      pageSize,
      setAuditLoading,
      fetchClueAllocationAuditLogs,
      (data) => {
        setAuditLogs(data.rows);
        setAuditPagination(data.pagination);
      },
      "审计记录暂时无法读取。",
    );

  const loadRules = (
    page = rulesPagination.page,
    pageSize = rulesPagination.page_size,
  ): Promise<boolean> =>
    loadPaginatedResource(
      "rules",
      page,
      pageSize,
      setRulesLoading,
      fetchClueAllocationRules,
      (data) => {
        setRules(data.rows);
        setRulesPagination(data.pagination);
        setSelectedRuleId((current) =>
          data.rows.some((rule) => rule.rule_id === current)
            ? current
            : data.rows[0]?.rule_id ?? "",
        );
      },
      "线索分配规则暂时无法读取。",
    );

  const applyHeadquartersFilters = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const start = headquartersFilterDraft.entered_date_start;
    const end = headquartersFilterDraft.entered_date_end;
    if (start && end && end < start) {
      setStatusText("进入日期止不能早于进入日期起。");
      return;
    }
    const nextFilters = { ...headquartersFilterDraft };
    const loaded = await refreshHeadquartersPool(nextFilters, 1);
    if (loaded) {
      setHeadquartersFilters(nextFilters);
      setStatusText("");
    }
  };

  const clearHeadquartersFilters = async () => {
    const nextFilters = { ...defaultHeadquartersFilters };
    setHeadquartersFilterDraft(nextFilters);
    const loaded = await refreshHeadquartersPool(nextFilters, 1);
    if (loaded) {
      setHeadquartersFilters(nextFilters);
      setStatusText("");
    }
  };

  const load = async ({ clearStatus = true }: { clearStatus?: boolean } = {}) => {
    const requestId = ++loadRequestId.current;
    setLoading(true);
    let succeeded = true;
    try {
      if (activeSubview === "trial") {
        const results = await Promise.all([loadEligibleLeads(), loadCycles()]);
        succeeded = results.every(Boolean);
      } else if (activeSubview === "records") {
        const results = await Promise.all([
          loadCycles(),
          loadDecisions(),
          loadScores(),
        ]);
        succeeded = results.every(Boolean);
        if (canManageGlobalSettings) {
          succeeded = (await loadAuditLogs()) && succeeded;
        } else {
          setAuditLogs([]);
          setAuditPagination(emptyAllocationPagination);
        }
      } else if (activeSubview === "headquarters") {
        succeeded = await refreshHeadquartersPool(
          headquartersFilters,
          headquartersPool.pagination.page,
          headquartersPool.pagination.page_size,
        );
      } else {
        succeeded = await loadRules();
      }
      if (clearStatus && succeeded && loadRequestId.current === requestId) {
        setStatusText("");
      }
    } catch (error) {
      if (loadRequestId.current !== requestId) {
        return;
      }
      if (error instanceof ApiRequestError && error.status === 403) {
        setStatusText("当前账号没有线索分配试运行权限。");
      } else {
        setStatusText("线索分配控制数据暂时无法读取。");
      }
    } finally {
      if (loadRequestId.current === requestId) {
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    setSelectedCycleDetail(null);
    void load();
  }, [activeSubview]);

  useEffect(() => {
    const viewport = window.matchMedia("(max-width: 760px)");
    const syncViewport = () => setIsCompactViewport(viewport.matches);
    syncViewport();
    viewport.addEventListener("change", syncViewport);
    return () => viewport.removeEventListener("change", syncViewport);
  }, []);

  useEffect(() => {
    if (!selectedRuleId) {
      setSelectedRuleDetail(null);
      return;
    }
    let cancelled = false;
    void fetchClueAllocationRuleDetail(selectedRuleId)
      .then((response) => {
        if (cancelled) {
          return;
        }
        setSelectedRuleDetail(response.data);
        setRuleVersionDraft(ruleVersionToDraft(response.data.versions[0]));
      })
      .catch((error) => {
        if (!cancelled) {
          setSelectedRuleDetail(null);
          setStatusText(userFacingError(error, "规则版本暂时无法读取。"));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRuleId]);

  const refreshSelectedRuleDetail = async () => {
    if (!selectedRuleId) {
      setSelectedRuleDetail(null);
      return;
    }
    const detail = await fetchClueAllocationRuleDetail(selectedRuleId);
    setSelectedRuleDetail(detail.data);
    setRuleVersionDraft(ruleVersionToDraft(detail.data.versions[0]));
  };

  const toggleLead = (leadKey: string) => {
    if (!isWritable) {
      return;
    }
    setSelectedLeadKeys((current) => {
      const next = new Set(current);
      if (next.has(leadKey)) {
        next.delete(leadKey);
      } else {
        next.add(leadKey);
      }
      return next;
    });
    setPreview(null);
  };

  const selectAllEligible = () => {
    if (!isWritable) {
      return;
    }
    setSelectedLeadKeys(new Set(eligibleLeads.map((row) => row.lead_key)));
    setPreview(null);
  };

  const clearSelection = () => {
    if (!isWritable) {
      return;
    }
    setSelectedLeadKeys(new Set());
    setPreview(null);
  };

  const ensureTrialSelection = (): boolean => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端执行分配操作。");
      return false;
    }
    if (selectedKeys.length) {
      return true;
    }
    setStatusText("请先选择需要预览或试运行的线索。");
    return false;
  };

  const handlePreview = async (operation: "trial" | "trial_rebuild") => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端执行分配操作。");
      return;
    }
    if (operation === "trial" && !ensureTrialSelection()) {
      return;
    }
    if (operation === "trial_rebuild" && !selectedRebuildCycleId) {
      setStatusText("请先选择需要重建的来源试运行批次。");
      return;
    }
    setAction("preview");
    try {
      const response = await previewClueAllocationCycle(
        operation === "trial"
          ? { operation, lead_keys: selectedKeys }
          : {
              operation,
              source_cycle_id: selectedRebuildCycleId,
              privileged_confirmation: allowPrivilegedRebuild,
            },
      );
      setPreview(response.data);
      setStatusText("已生成预览，尚未写入任何分配结果。请确认影响后执行。");
    } catch (error) {
      setStatusText(userFacingError(error, "分配预览失败。"));
    } finally {
      setAction(null);
    }
  };

  const runTrial = async (confirmedByDialog = false) => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端执行分配操作。");
      return;
    }
    if (!ensureTrialSelection()) {
      return;
    }
    if (!preview || preview.operation !== "trial" || preview.lead_keys.join("|") !== selectedKeys.join("|")) {
      setStatusText("请先预览当前选择范围，再确认执行。");
      return;
    }
    if (!confirmedByDialog) {
      setConfirmingTrial(true);
      return;
    }
    setConfirmingTrial(false);
    setAction("trial");
    try {
      const response = await runClueAllocationTrial({
        lead_keys: selectedKeys,
        preview_token: preview.preview_token,
        confirmation_text: "确认试运行",
      });
      setPreview(null);
      setStatusText(`试运行已完成。${summaryLabel(response.data.summary)}`);
      await load({ clearStatus: false });
    } catch (error) {
      setStatusText(userFacingError(error, "试运行失败。"));
    } finally {
      setAction(null);
    }
  };

  const runRebuild = async (confirmedByDialog = false) => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端执行分配操作。");
      return;
    }
    if (!selectedRebuildCycleId) {
      setStatusText("请先选择需要重建的来源试运行批次。");
      return;
    }
    if (
      !preview ||
      preview.operation !== "trial_rebuild" ||
      preview.source_cycle_id !== selectedRebuildCycleId
    ) {
      setStatusText("请先预览该来源批次，再确认重建。");
      return;
    }
    if (!confirmedByDialog) {
      setConfirmingRebuild(true);
      return;
    }
    setConfirmingRebuild(false);
    setAction("rebuild");
    try {
      const response = await rebuildClueAllocationTrial({
        source_cycle_id: selectedRebuildCycleId,
        preview_token: preview.preview_token,
        confirmation_text: "确认重建试运行",
        privileged_confirmation: allowPrivilegedRebuild,
      });
      setPreview(null);
      setStatusText(`试运行重建已完成。${summaryLabel(response.data.summary)}`);
      await load({ clearStatus: false });
    } catch (error) {
      setStatusText(userFacingError(error, "试运行重建失败。"));
    } finally {
      setAction(null);
    }
  };

  const ruleScopePayload = (): ClueAllocationRuleScope | null => {
    const target = newRuleScopeTarget.trim();
    if (newRuleScopeType !== "global" && !target) {
      setStatusText("请填写规则范围对应的标识。");
      return null;
    }
    return {
      scope_type: newRuleScopeType,
      city_code: newRuleScopeType === "city" ? target : null,
      store_group_id: newRuleScopeType === "store_group" ? target : null,
      anchor_store_id: newRuleScopeType === "anchor_store" ? target : null,
    };
  };

  const validateRuleVersionDraft = (): boolean => {
    const values = [
      ruleVersionDraft.first_follow_up_sla_hours,
      ruleVersionDraft.protection_days,
      ruleVersionDraft.conversion_weight,
      ruleVersionDraft.follow_24h_weight,
      ruleVersionDraft.lookback_days,
      ruleVersionDraft.min_samples,
      ruleVersionDraft.salesStoreDistanceKm,
      ruleVersionDraft.nearbyCityDistanceKm,
    ];
    if (values.some((value) => !Number.isFinite(value))) {
      setStatusText("规则参数必须是有效数字。");
      return false;
    }
    if (
      !Number.isInteger(ruleVersionDraft.first_follow_up_sla_hours) ||
      ruleVersionDraft.first_follow_up_sla_hours < 1 ||
      ruleVersionDraft.first_follow_up_sla_hours > 168 ||
      !Number.isInteger(ruleVersionDraft.protection_days) ||
      ruleVersionDraft.protection_days < 1 ||
      ruleVersionDraft.protection_days > 365 ||
      !Number.isInteger(ruleVersionDraft.lookback_days) ||
      ruleVersionDraft.lookback_days < 1 ||
      ruleVersionDraft.lookback_days > 365 ||
      !Number.isInteger(ruleVersionDraft.min_samples) ||
      ruleVersionDraft.min_samples < 1 ||
      ruleVersionDraft.min_samples > 10000 ||
      ruleVersionDraft.salesStoreDistanceKm <= 0 ||
      ruleVersionDraft.nearbyCityDistanceKm <= 0
    ) {
      setStatusText("首次跟进时限、保护期、样本窗口、最小样本和距离参数不在允许范围内。");
      return false;
    }
    if (
      ruleVersionDraft.conversion_weight < 0 ||
      ruleVersionDraft.follow_24h_weight < 0 ||
      Math.abs(ruleVersionDraft.conversion_weight + ruleVersionDraft.follow_24h_weight - 1) > 0.000001
    ) {
      setStatusText("核销转化与 24 小时有效跟进率的权重之和必须为 1。");
      return false;
    }
    return true;
  };

  const handleCreateRule = async () => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端配置规则。");
      return;
    }
    const name = newRuleName.trim();
    const scope = ruleScopePayload();
    if (!name || !scope) {
      if (!name) {
        setStatusText("请填写规则名称。");
      }
      return;
    }
    setAction("rule");
    try {
      const response = await createClueAllocationRule({ name, scope });
      setNewRuleName("");
      setNewRuleScopeTarget("");
      setStatusText("规则已创建，请继续创建草案版本并发布后生效。");
      await load({ clearStatus: false });
      setSelectedRuleId(response.data.rule_id);
    } catch (error) {
      setStatusText(userFacingError(error, "创建规则失败。"));
    } finally {
      setAction(null);
    }
  };

  const handleCreateRuleVersion = async () => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端配置规则。");
      return;
    }
    if (!selectedRuleId) {
      setStatusText("请先选择一个规则。");
      return;
    }
    if (!validateRuleVersionDraft()) {
      return;
    }
    setAction("rule");
    try {
      const response = await createClueAllocationRuleVersion(
        selectedRuleId,
        buildRuleVersionPayload(ruleVersionDraft),
      );
      setStatusText(`已创建草案版本 V${response.data.version_no}，发布前仍可继续调整。`);
      await refreshSelectedRuleDetail();
    } catch (error) {
      setStatusText(userFacingError(error, "创建草案版本失败。"));
    } finally {
      setAction(null);
    }
  };

  const handlePublishRuleVersion = async (
    version: ClueAllocationRuleVersion,
    confirmedByDialog = false,
  ) => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端发布规则。");
      return;
    }
    if (!confirmedByDialog) {
      setPendingRuleVersionAction({ kind: "publish", version });
      return;
    }
    setPendingRuleVersionAction(null);
    setAction("publish");
    try {
      await publishClueAllocationRuleVersion(version.rule_version_id);
      setStatusText(`V${version.version_no} 已发布。`);
      await load({ clearStatus: false });
      await refreshSelectedRuleDetail();
    } catch (error) {
      setStatusText(userFacingError(error, "发布规则版本失败。"));
    } finally {
      setAction(null);
    }
  };

  const handleRetireRuleVersion = async (
    version: ClueAllocationRuleVersion,
    confirmedByDialog = false,
  ) => {
    if (!isWritable) {
      setStatusText("移动端仅可查看，请使用桌面端退役规则。");
      return;
    }
    if (!confirmedByDialog) {
      setPendingRuleVersionAction({ kind: "retire", version });
      return;
    }
    setPendingRuleVersionAction(null);
    setAction("retire");
    try {
      await retireClueAllocationRuleVersion(version.rule_version_id);
      setStatusText(`V${version.version_no} 已退役。`);
      await load({ clearStatus: false });
      await refreshSelectedRuleDetail();
    } catch (error) {
      setStatusText(userFacingError(error, "退役规则版本失败。"));
    } finally {
      setAction(null);
    }
  };

  const loadCycleDetail = async (
    cycleId: string,
    page = 1,
    pageSize = 50,
  ) => {
    const requestId = beginResourceRequest("cycle-detail");
    setCycleDetailLoading(true);
    try {
      const response = await fetchClueAllocationCycle(cycleId, page, pageSize);
      if (!isCurrentResourceRequest("cycle-detail", requestId)) {
        return;
      }
      setSelectedCycleDetail(response.data);
    } catch (error) {
      if (isCurrentResourceRequest("cycle-detail", requestId)) {
        setStatusText(userFacingError(error, "分配批次详情暂时无法读取。"));
      }
    } finally {
      if (isCurrentResourceRequest("cycle-detail", requestId)) {
        setCycleDetailLoading(false);
      }
    }
  };

  const eligibleColumns: Column<ClueAllocationEligibleLead>[] = [
    ...(isWritable
      ? [
          {
            key: "select",
            title: "选择",
            width: 72,
            render: (lead) => (
              <FieldInput
                aria-label={`选择线索 ${lead.canonical_clue_id ?? lead.lead_key}`}
                checked={selectedLeadKeys.has(lead.lead_key)}
                onChange={() => toggleLead(lead.lead_key)}
                type="checkbox"
              />
            ),
          } satisfies Column<ClueAllocationEligibleLead>,
        ]
      : []),
    {
      key: "clue",
      title: "线索标识",
      minWidth: 150,
      render: (lead) => displayValue(lead.canonical_clue_id),
    },
    {
      key: "order",
      title: "订单 ID",
      minWidth: 150,
      render: (lead) => displayValue(lead.order_id),
    },
    {
      key: "pool",
      title: "当前池",
      minWidth: 110,
      render: (lead) => (lead.pool_location === "headquarters_pool" ? "总部池" : "待分配"),
    },
    {
      key: "anchor-store",
      title: "锚点门店",
      minWidth: 150,
      render: (lead) => displayValue(lead.anchor_store_id),
    },
    {
      key: "anchor-city",
      title: "锚点城市",
      minWidth: 130,
      render: (lead) => displayValue(lead.anchor_city),
    },
    {
      key: "updated-at",
      title: "更新时间",
      minWidth: 160,
      render: (lead) => formatDateTime(lead.updated_at),
    },
  ];

  const headquartersColumns: Column<ClueHeadquartersPoolEntry>[] = [
    {
      key: "clue",
      title: "线索标识",
      minWidth: 150,
      render: (entry) => displayValue(entry.canonical_clue_id),
    },
    {
      key: "order",
      title: "订单 ID",
      minWidth: 150,
      render: (entry) => displayValue(entry.order_id),
    },
    {
      key: "routing-product",
      title: "流转商品 / 待处理轮次",
      minWidth: 180,
      render: (entry) => {
        const routing = entry as ResumableHeadquartersEntry;
        return routing.routing_product_id ? <div><span>{routing.routing_product_id}</span><p className="admin-muted">{routing.pending_round_no === null || routing.pending_round_no === undefined ? "待确认阶段" : `第 ${routing.pending_round_no} 轮待确认`}</p></div> : "原规则线索";
      },
    },
    {
      key: "pool-status",
      title: "总部池状态",
      minWidth: 120,
      render: (entry) => displayHeadquartersPoolStatus(entry.status),
    },
    {
      key: "order-status",
      title: "订单状态",
      minWidth: 110,
      render: (entry) => displayOrderStatus(headquartersOrderStatus(entry)),
    },
    {
      key: "reason",
      title: "入池原因",
      minWidth: 150,
      render: (entry) => displayHeadquartersPoolReason(entry),
    },
    {
      key: "anchor-store",
      title: "锚点门店",
      minWidth: 150,
      render: (entry) => displayValue(entry.anchor_store_id),
    },
    {
      key: "entered-at",
      title: "进入时间",
      minWidth: 160,
      render: (entry) => formatDateTime(entry.entered_at),
    },
    {
      key: "cycle",
      title: "来源批次",
      minWidth: 180,
      render: (entry) => displayValue(entry.allocation_cycle_id),
    },
    ...(canManageGlobalSettings ? [{
      key: "resume", title: "处理", minWidth: 130,
      render: (entry: ClueHeadquartersPoolEntry) => {
        const routing = entry as ResumableHeadquartersEntry;
        return routing.can_resume ? <Button disabled={!isWritable || headquartersLoading || resumingHeadquarters} onClick={() => { setHeadquartersResumeError(""); setPendingHeadquartersResume(routing); }} size="sm">确认资料并续派</Button> : <span className="admin-muted">暂无续派操作</span>;
      },
    }] : []),
  ];

  const decisionColumns: Column<ClueAllocationDecision>[] = [
    {
      key: "strategy",
      title: "策略",
      minWidth: 190,
      render: (decision) => displayAllocationStrategy(decision.strategy_type),
    },
    {
      key: "mode",
      title: "执行方式",
      minWidth: 100,
      render: (decision) => displayAllocationExecutionMode(decision.execution_mode),
    },
    {
      key: "store",
      title: "选择门店",
      minWidth: 170,
      render: (decision) => displayValue(decision.selected_store_name ?? decision.selected_store_id),
    },
    {
      key: "status",
      title: "结果",
      minWidth: 110,
      render: (decision) => displayAllocationDecisionStatus(decision.decision_status),
    },
    {
      key: "reason",
      title: "原因",
      minWidth: 170,
      render: (decision) => displayClueReason(decision.reason),
    },
    {
      key: "executed-at",
      title: "执行时间",
      minWidth: 160,
      render: (decision) => formatDateTime(decision.executed_at),
    },
  ];

  const scoreColumns: Column<StoreScoreSnapshot>[] = [
    { key: "store", title: "门店 ID", minWidth: 150, render: (score) => score.store_id },
    { key: "city", title: "城市", minWidth: 120, render: (score) => displayValue(score.city_code) },
    {
      key: "conversion",
      title: "核销转化率",
      minWidth: 130,
      render: (score) => `${(score.conversion_rate * 100).toFixed(1)}%`,
    },
    {
      key: "follow-rate",
      title: "24 小时有效跟进率",
      minWidth: 170,
      render: (score) => `${(score.follow_24h_rate * 100).toFixed(1)}%`,
    },
    {
      key: "weight",
      title: "门店权重",
      minWidth: 110,
      render: (score) => score.store_weight.toFixed(2),
    },
    {
      key: "composite",
      title: "综合评分",
      minWidth: 120,
      render: (score) => score.composite_score.toFixed(4),
    },
  ];

  const cycleItemColumns: Column<ClueAllocationCycleItem>[] = [
    {
      key: "sequence",
      title: "序号",
      width: 72,
      render: (item) => item.sequence_no,
    },
    {
      key: "lead",
      title: "主线索键",
      minWidth: 180,
      render: (item) => item.lead_key,
    },
    {
      key: "order",
      title: "订单编号",
      minWidth: 170,
      render: (item) => displayValue(item.order_id),
    },
    {
      key: "initial-pool",
      title: "执行前位置",
      minWidth: 130,
      render: (item) => displayClueReason(item.initial_pool_location),
    },
    {
      key: "status",
      title: "处理结果",
      minWidth: 130,
      render: (item) => displayCycleItemStatus(item.item_status),
    },
    {
      key: "reason",
      title: "结果原因",
      minWidth: 180,
      render: (item) => displayClueReason(item.outcome_reason),
    },
    {
      key: "attempts",
      title: "尝试次数",
      minWidth: 100,
      render: (item) => item.attempt_count,
    },
    {
      key: "rule-binding",
      title: "规则绑定",
      minWidth: 180,
      render: (item) => (
        <span title={item.rule_binding_id ?? undefined}>{displayValue(item.rule_binding_id)}</span>
      ),
    },
    {
      key: "decision",
      title: "决策记录",
      minWidth: 180,
      render: (item) => (
        <span title={item.decision_id ?? undefined}>{displayValue(item.decision_id)}</span>
      ),
    },
    {
      key: "assignment-round",
      title: "分配轮次",
      minWidth: 180,
      render: (item) => (
        <span title={item.assignment_round_id ?? undefined}>
          {displayValue(item.assignment_round_id)}
        </span>
      ),
    },
    {
      key: "headquarters-entry",
      title: "总部池记录",
      minWidth: 180,
      render: (item) => (
        <span title={item.headquarters_pool_entry_id ?? undefined}>
          {displayValue(item.headquarters_pool_entry_id)}
        </span>
      ),
    },
    {
      key: "started-at",
      title: "开始时间",
      minWidth: 160,
      render: (item) => formatDateTime(item.started_at),
    },
    {
      key: "completed-at",
      title: "完成时间",
      minWidth: 160,
      render: (item) => formatDateTime(item.completed_at),
    },
    {
      key: "error-code",
      title: "错误码",
      minWidth: 140,
      render: (item) => displayValue(item.error_code),
    },
  ];

  const cycleColumns: Column<ClueAllocationCycle>[] = [
    {
      key: "type",
      title: "批次类型",
      minWidth: 120,
      render: (cycle) => displayAllocationCycleType(cycle.cycle_type),
    },
    {
      key: "status",
      title: "状态",
      minWidth: 100,
      render: (cycle) => displayAllocationCycleStatus(cycle.status),
    },
    { key: "count", title: "线索数", minWidth: 90, render: (cycle) => cycle.active_lead_count },
    {
      key: "impact",
      title: "执行结果",
      minWidth: 220,
      render: (cycle) => summaryLabel(cycle.actual_impact as Record<string, number>),
    },
    { key: "actor", title: "操作人", minWidth: 120, render: (cycle) => displayValue(cycle.actor) },
    {
      key: "completed-at",
      title: "完成时间",
      minWidth: 160,
      render: (cycle) => formatDateTime(cycle.completed_at ?? cycle.executed_at),
    },
    {
      key: "detail",
      title: "操作",
      minWidth: 120,
      render: (cycle) => (
        <Button
          icon="eye"
          loading={
            cycleDetailLoading &&
            selectedCycleDetail?.cycle.allocation_cycle_id === cycle.allocation_cycle_id
          }
          onClick={() => void loadCycleDetail(cycle.allocation_cycle_id)}
          size="sm"
          type="button"
        >
          查看详情
        </Button>
      ),
    },
  ];

  const auditColumns: Column<ClueAllocationAuditLog>[] = [
    {
      key: "event",
      title: "事件",
      minWidth: 150,
      render: (row) => displayAllocationEventType(row.event_type),
    },
    {
      key: "cycle",
      title: "批次",
      minWidth: 190,
      render: (row) => displayValue(row.allocation_cycle_id),
    },
    {
      key: "confirmation",
      title: "确认",
      minWidth: 120,
      render: (row) => (row.privileged_confirmation ? "特权确认" : "常规确认"),
    },
    {
      key: "summary",
      title: "结果摘要",
      minWidth: 220,
      render: (row) => displayAuditSummary(row),
    },
    { key: "actor", title: "操作人", minWidth: 120, render: (row) => displayValue(row.actor) },
    {
      key: "created-at",
      title: "记录时间",
      minWidth: 160,
      render: (row) => formatDateTime(row.created_at),
    },
  ];

  return (
    <div className="admin-page clue-allocation-admin-page">
      <PageHeader
        actions={
          <div className="admin-header-actions">
            <a href="/admin/clue-routing/products">商品线索流转配置</a>
            <Button
              icon="sync"
              disabled={loading || action !== null}
              onClick={() => void load()}
              type="button"
            >
              刷新
            </Button>
          </div>
        }
        className="admin-header"
        description="统一管理规则版本、试运行、分配记录和总部池。"
        title="线索分配"
      />

      {!canManageGlobalSettings ? (
        <div aria-live="polite" className="resource-notice" role="status">
          当前账号为只读权限，可查看授权门店范围内的线索分配状态、总部池和试运行记录。
        </div>
      ) : null}

      {canManageGlobalSettings && isCompactViewport ? (
        <div aria-live="polite" className="resource-notice" role="status">
          移动端仅可查看。为避免误分配、误发布或误重建，请使用桌面端执行线索分配操作。
        </div>
      ) : null}

      {statusText ? (
        <div aria-live="polite" className="resource-notice" role="status">
          {statusText}
        </div>
      ) : null}

      <TertiaryNav
        items={allocationSubviewItems.map((item) => ({
          current: activeSubview === item.id,
          href: item.href,
          label: item.label,
        }))}
        label="线索分配功能"
      />

      {activeSubview === "trial" ? (
        <>
      <section className="content-section clue-allocation-control">
        <div className="section-title">
          <div>
            <h2>待试运行线索</h2>
            <p>仅展示没有当前分配轮次的有效线索；总部池线索保留在总部池，暂不通过本页再投放。</p>
          </div>
          <span className="source-pill">
            {isWritable
              ? `已选 ${selectedKeys.length} 条`
              : `共 ${eligiblePagination.total} 条`}
          </span>
        </div>
        {isWritable ? (
          <div className="clue-allocation-control__actions">
            <Button onClick={selectAllEligible} type="button">
              全选当前页
            </Button>
            <Button onClick={clearSelection} type="button">
              清空选择
            </Button>
            <Button
              icon="eye"
              disabled={action !== null || !selectedKeys.length}
              onClick={() => void handlePreview("trial")}
              type="button"
            >
              {action === "preview" ? "预览中" : "预览结果"}
            </Button>
            <Button
              icon="check"
              disabled={
                action !== null ||
                !selectedKeys.length ||
                preview?.operation !== "trial" ||
                preview.lead_keys.join("|") !== selectedKeys.join("|")
              }
              onClick={() => void runTrial()}
              type="button"
              variant="primary"
            >
              {action === "trial" ? "试运行中" : "启动试运行"}
            </Button>
          </div>
        ) : null}
        <DataTable
          columns={eligibleColumns}
          emptyText={loading || eligibleLoading ? "正在加载待试运行线索..." : "暂无可试运行线索"}
          rows={eligibleLeads}
          stickyHeader="container"
        />
        <TablePagination
          loading={eligibleLoading}
          onPageChange={(page) =>
            void loadEligibleLeads(page, eligiblePagination.page_size)
          }
          onPageSizeChange={(pageSize) => void loadEligibleLeads(1, pageSize)}
          page={eligiblePagination.page}
          pageSize={eligiblePagination.page_size}
          pageSizeOptions={allocationPageSizeOptions}
          rowsOnPage={eligibleLeads.length}
          total={eligiblePagination.total}
          totalPages={eligiblePagination.total_pages}
        />
      </section>

      {isWritable ? (
        <section className="content-section clue-allocation-preview">
          <div className="section-title">
            <div>
              <h2>预览与重建</h2>
              <p>预览不落库；重建只针对一个来源试运行批次，默认阻止覆盖已产生跟进记录的线索。</p>
            </div>
          </div>
          <div className="clue-allocation-preview__body">
            <div>
              <span>当前预览</span>
              <strong>{preview ? summaryLabel(preview.summary) : "尚未生成"}</strong>
              <small>
                {preview
                  ? `${preview.operation === "trial_rebuild" ? "重建" : "试运行"}有效线索 ${preview.active_lead_count} 条`
                  : "先选择线索或来源批次生成预览"}
              </small>
            </div>
            <SelectField
              label="来源试运行批次"
              onChange={(value) => {
                setSelectedRebuildCycleId(value);
                setPreview(null);
              }}
              options={rebuildSourceCycles.map((cycle) => ({
                value: cycle.allocation_cycle_id,
                label: `${displayAllocationCycleType(cycle.cycle_type)} · ${formatDateTime(cycle.completed_at ?? cycle.executed_at)}`,
              }))}
              placeholder="请选择批次"
              value={selectedRebuildCycleId}
            />
            <small>
              当前显示第 {cyclesPagination.page} 页批次，共 {cyclesPagination.total} 次；翻页后可选择其他批次。
            </small>
            <TablePagination
              loading={cyclesLoading}
              onPageChange={(page) => void loadCycles(page, cyclesPagination.page_size)}
              onPageSizeChange={(pageSize) => void loadCycles(1, pageSize)}
              page={cyclesPagination.page}
              pageSize={cyclesPagination.page_size}
              pageSizeOptions={allocationPageSizeOptions}
              rowsOnPage={cycles.length}
              total={cyclesPagination.total}
              totalPages={cyclesPagination.total_pages}
            />
            <label className="filter-field checkbox-field">
              <span>允许覆盖已有跟进记录</span>
              <FieldInput
                checked={allowPrivilegedRebuild}
                onChange={(event) => {
                  setAllowPrivilegedRebuild(event.target.checked);
                  setPreview(null);
                }}
                type="checkbox"
              />
            </label>
            <Button
              icon="eye"
              disabled={action !== null || !selectedRebuildCycleId}
              onClick={() => void handlePreview("trial_rebuild")}
              type="button"
            >
              {action === "preview" ? "预览中" : "预览重建"}
            </Button>
            <Button
              icon="sync"
              disabled={
                action !== null ||
                !selectedRebuildCycleId ||
                preview?.operation !== "trial_rebuild" ||
                preview.source_cycle_id !== selectedRebuildCycleId
              }
              onClick={() => void runRebuild()}
              type="button"
            >
              {action === "rebuild" ? "重建中" : "重建试运行"}
            </Button>
          </div>
        </section>
      ) : null}

        </>
      ) : null}

      {activeSubview === "rules" ? (
        <section className="content-section clue-allocation-rule-management">
        <div className="section-title">
          <div>
            <h2>规则范围与版本</h2>
            <p>新线索首次命中已发布版本后固定沿用；历史轮次与决策快照不会被后续配置改写。</p>
          </div>
          <span className="source-pill">{rulesPagination.total} 条规则</span>
        </div>
        <div className="clue-allocation-management-grid">
          <div className="clue-allocation-rule-readonly">
            <SelectField
              label="规则范围"
              onChange={setSelectedRuleId}
              options={rules.map((rule) => ({
                value: rule.rule_id,
                label: `${rule.name} · ${describeRuleScope(rule.scope)}`,
              }))}
              placeholder="请选择规则"
              value={selectedRuleId}
            />
            <TablePagination
              loading={rulesLoading}
              onPageChange={(page) => void loadRules(page, rulesPagination.page_size)}
              onPageSizeChange={(pageSize) => void loadRules(1, pageSize)}
              page={rulesPagination.page}
              pageSize={rulesPagination.page_size}
              pageSizeOptions={allocationPageSizeOptions}
              rowsOnPage={rules.length}
              total={rulesPagination.total}
              totalPages={rulesPagination.total_pages}
            />

            {selectedRuleDetail ? (
              <div className="clue-allocation-rule-versions">
                <div className="clue-allocation-rule-summary">
                  <strong>{selectedRuleDetail.rule.name}</strong>
                  <span>{describeRuleScope(selectedRuleDetail.rule.scope)}</span>
                </div>
                {selectedRuleDetail.versions.map((version) => (
                  <article className="clue-allocation-rule-version" key={version.rule_version_id}>
                    <div className="clue-allocation-rule-version__header">
                      <strong>{`V${version.version_no}`}</strong>
                      <span className={`clue-allocation-version-status is-${version.status}`}>
                        {version.status === "published"
                          ? "已发布"
                          : version.status === "draft"
                            ? "草案"
                            : "已退役"}
                      </span>
                    </div>
                    <dl className="clue-allocation-version-metrics">
                      <div>
                        <dt>自动超时</dt>
                        <dd>{version.auto_expiry_enabled ? `${version.first_follow_up_sla_hours} 小时` : "关闭"}</dd>
                      </div>
                      <div>
                        <dt>保护期</dt>
                        <dd>{`${version.protection_days ?? "-"} 天`}</dd>
                      </div>
                      <div>
                        <dt>评分</dt>
                        <dd>{`${version.conversion_weight ?? "-"} / ${version.follow_24h_weight ?? "-"}`}</dd>
                      </div>
                    </dl>
                    <div className="clue-allocation-strategy-list">
                      <h3>固定分配策略</h3>
                      {version.strategy_configs.map((config) => (
                        <p key={config.strategy_type}>
                          <span>{displayAllocationStrategy(config.strategy_type)}</span>
                          <strong>{config.enabled ? `第 ${config.execution_order} 顺位` : "已停用"}</strong>
                        </p>
                      ))}
                    </div>
                    {isWritable && version.status === "draft" ? (
                      <Button
                        icon="check"
                        disabled={action !== null}
                        onClick={() => void handlePublishRuleVersion(version)}
                        type="button"
                      >
                        发布版本
                      </Button>
                    ) : null}
                    {isWritable && version.status === "published" ? (
                      <Button
                        icon="close"
                        disabled={action !== null}
                        onClick={() => void handleRetireRuleVersion(version)}
                        type="button"
                      >
                        退役版本
                      </Button>
                    ) : null}
                  </article>
                ))}
                {!selectedRuleDetail.versions.length ? (
                  <p className="admin-muted">该规则尚未创建版本。</p>
                ) : null}
              </div>
            ) : (
              <p className="admin-muted">选择规则后可查看版本、策略和生效参数。</p>
            )}
          </div>

          {isWritable ? (
            <div className="clue-allocation-rule-editor">
              <div>
                <h3>新建规则</h3>
                <p>先定义作用范围，再为该范围创建并发布版本。</p>
              </div>
              <div className="clue-allocation-rule-editor__fields">
                <label className="filter-field">
                  <span>规则名称</span>
                  <FieldInput
                    onChange={(event) => setNewRuleName(event.target.value)}
                    placeholder="例如：上海城市规则"
                    value={newRuleName}
                  />
                </label>
                <SelectField
                  label="范围类型"
                  onChange={(value) => {
                    setNewRuleScopeType(value as ClueAllocationRuleScope["scope_type"]);
                    setNewRuleScopeTarget("");
                  }}
                  options={[
                    { value: "global", label: "全局默认" },
                    { value: "city", label: "城市" },
                    { value: "store_group", label: "门店组" },
                    { value: "anchor_store", label: "锚点门店" },
                  ]}
                  value={newRuleScopeType}
                />
                {newRuleScopeType !== "global" ? (
                  <label className="filter-field">
                    <span>
                      {newRuleScopeType === "city"
                        ? "城市代码"
                        : newRuleScopeType === "store_group"
                          ? "门店组 ID"
                          : "锚点门店 ID"}
                    </span>
                    <FieldInput
                      onChange={(event) => setNewRuleScopeTarget(event.target.value)}
                      value={newRuleScopeTarget}
                    />
                  </label>
                ) : null}
              </div>
              <Button
                icon="rules"
                disabled={action !== null}
                onClick={() => void handleCreateRule()}
                type="button"
              >
                创建规则
              </Button>

              <div className="clue-allocation-rule-editor__divider" />
              <div>
                <h3>新建草案版本</h3>
                <p>新建版本保留历史规则。原始门店模式按第0轮销售店优先、第1轮抖音原始门店分配，不使用评分或城市兜底。</p>
                <label className="filter-field checkbox-field">
                  <span>按抖音原始门店分配（不评分）</span>
                  <FieldInput
                    type="checkbox"
                    checked={ruleVersionDraft.sourceStoreOnly}
                    onChange={(event) => setRuleVersionDraft((current) => ({ ...current, sourceStoreOnly: event.target.checked }))}
                  />
                </label>
                {ruleVersionDraft.sourceStoreOnly && <p>下方评分权重与城市距离仅保留作旧规则参考，本模式不使用；销售店距离限制仍生效。</p>}
              </div>
              <div className="clue-allocation-rule-editor__fields clue-allocation-rule-editor__fields--dense">
                <label className="filter-field checkbox-field">
                  <span>启用自动超时</span>
                  <FieldInput
                    checked={ruleVersionDraft.auto_expiry_enabled}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        auto_expiry_enabled: event.target.checked,
                      }))
                    }
                    type="checkbox"
                  />
                </label>
                <label className="filter-field">
                  <span>首次跟进时限（小时）</span>
                  <FieldInput
                    min={1}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        first_follow_up_sla_hours: Number(event.target.value),
                      }))
                    }
                    type="number"
                    value={ruleVersionDraft.first_follow_up_sla_hours}
                  />
                </label>
                <label className="filter-field">
                  <span>核销保护期（天）</span>
                  <FieldInput
                    min={1}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        protection_days: Number(event.target.value),
                      }))
                    }
                    type="number"
                    value={ruleVersionDraft.protection_days}
                  />
                </label>
                <label className="filter-field">
                  <span>核销转化权重</span>
                  <FieldInput
                    max={1}
                    min={0}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        conversion_weight: Number(event.target.value),
                      }))
                    }
                    step={0.1}
                    type="number"
                    value={ruleVersionDraft.conversion_weight}
                  />
                </label>
                <label className="filter-field">
                  <span>24 小时有效跟进率权重</span>
                  <FieldInput
                    max={1}
                    min={0}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        follow_24h_weight: Number(event.target.value),
                      }))
                    }
                    step={0.1}
                    type="number"
                    value={ruleVersionDraft.follow_24h_weight}
                  />
                </label>
                <label className="filter-field">
                  <span>评分窗口（天）</span>
                  <FieldInput
                    min={1}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        lookback_days: Number(event.target.value),
                      }))
                    }
                    type="number"
                    value={ruleVersionDraft.lookback_days}
                  />
                </label>
                <label className="filter-field">
                  <span>最小样本数</span>
                  <FieldInput
                    min={1}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        min_samples: Number(event.target.value),
                      }))
                    }
                    type="number"
                    value={ruleVersionDraft.min_samples}
                  />
                </label>
                <label className="filter-field checkbox-field">
                  <span>销售店优先</span>
                  <FieldInput
                    checked={ruleVersionDraft.salesStoreEnabled}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        salesStoreEnabled: event.target.checked,
                      }))
                    }
                    type="checkbox"
                  />
                </label>
                <label className="filter-field">
                  <span>销售店距离（公里）</span>
                  <FieldInput
                    min={0.1}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        salesStoreDistanceKm: Number(event.target.value),
                      }))
                    }
                    step={0.1}
                    type="number"
                    value={ruleVersionDraft.salesStoreDistanceKm}
                  />
                </label>
                <label className="filter-field checkbox-field">
                  <span>城市优选</span>
                  <FieldInput
                    checked={ruleVersionDraft.nearbyCityEnabled}
                    disabled={ruleVersionDraft.sourceStoreOnly}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        nearbyCityEnabled: event.target.checked,
                      }))
                    }
                    type="checkbox"
                  />
                </label>
                <label className="filter-field">
                  <span>城市优选距离（公里）</span>
                  <FieldInput
                    min={0.1}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        nearbyCityDistanceKm: Number(event.target.value),
                      }))
                    }
                    step={0.1}
                    type="number"
                    value={ruleVersionDraft.nearbyCityDistanceKm}
                  />
                </label>
                <label className="filter-field checkbox-field">
                  <span>城市兜底</span>
                  <FieldInput
                    checked={ruleVersionDraft.cityFallbackEnabled}
                    disabled={ruleVersionDraft.sourceStoreOnly}
                    onChange={(event) =>
                      setRuleVersionDraft((current) => ({
                        ...current,
                        cityFallbackEnabled: event.target.checked,
                      }))
                    }
                    type="checkbox"
                  />
                </label>
              </div>
              <Button
                icon="rules"
                disabled={action !== null || !selectedRuleId}
                onClick={() => void handleCreateRuleVersion()}
                type="button"
                variant="primary"
              >
                新建草案版本
              </Button>
            </div>
          ) : null}
        </div>
        </section>
      ) : null}

      {activeSubview === "records" ? (
        <>
          <section className="content-section">
            <div className="section-title">
              <div>
                <h2>最近分配决策</h2>
                <p>保留策略、选择结果、失败原因和当时的执行批次，用于复核而不暴露联系方式。</p>
              </div>
              <span className="source-pill">{decisionsPagination.total} 条</span>
            </div>
            <DataTable
              columns={decisionColumns}
              emptyText={loading ? "正在加载分配决策..." : "暂无分配决策记录"}
              rows={decisions}
              stickyHeader="container"
            />
            <TablePagination
              loading={decisionsLoading}
              onPageChange={(page) =>
                void loadDecisions(page, decisionsPagination.page_size)
              }
              onPageSizeChange={(pageSize) => void loadDecisions(1, pageSize)}
              page={decisionsPagination.page}
              pageSize={decisionsPagination.page_size}
              pageSizeOptions={allocationPageSizeOptions}
              rowsOnPage={decisions.length}
              total={decisionsPagination.total}
              totalPages={decisionsPagination.total_pages}
            />
          </section>

          <section className="content-section">
            <div className="section-title">
              <div>
                <h2>门店评分快照</h2>
                <p>综合评分由已配置的核销转化能力、24 小时有效跟进率与门店权重计算，分配决策保留当时快照。</p>
              </div>
              {scoreData?.run ? (
                <PublicationTime publication={{ id: scoreData.run.snapshot_run_id, module: "allocation-score", dataAsOf: null, publishedAt: scoreData.run.computed_at, status: "available", nextRefreshAt: null }} />
              ) : null}
            </div>
            <DataTable
              columns={scoreColumns}
              emptyText={loading ? "正在加载门店评分快照..." : "暂无评分快照"}
              rows={scoreData?.rows ?? []}
              stickyHeader="container"
            />
            <TablePagination
              loading={scoresLoading}
              onPageChange={(page) =>
                void loadScores(page, scoreData?.pagination.page_size ?? 50)
              }
              onPageSizeChange={(pageSize) => void loadScores(1, pageSize)}
              page={scoreData?.pagination.page ?? 1}
              pageSize={scoreData?.pagination.page_size ?? 50}
              pageSizeOptions={allocationPageSizeOptions}
              rowsOnPage={scoreData?.rows.length ?? 0}
              total={scoreData?.pagination.total ?? 0}
              totalPages={scoreData?.pagination.total_pages ?? 0}
            />
          </section>

          <section className="content-section">
            <div className="section-title">
              <div>
                <h2>试运行记录</h2>
                <p>记录每次批次执行范围、结果和操作人。</p>
              </div>
              <span className="source-pill">{cyclesPagination.total} 次</span>
            </div>
            <DataTable
              columns={cycleColumns}
              emptyText={loading ? "正在加载试运行记录..." : "暂无试运行记录"}
              rows={cycles}
              stickyHeader="container"
            />
            <TablePagination
              loading={cyclesLoading}
              onPageChange={(page) => void loadCycles(page, cyclesPagination.page_size)}
              onPageSizeChange={(pageSize) => void loadCycles(1, pageSize)}
              page={cyclesPagination.page}
              pageSize={cyclesPagination.page_size}
              pageSizeOptions={allocationPageSizeOptions}
              rowsOnPage={cycles.length}
              total={cyclesPagination.total}
              totalPages={cyclesPagination.total_pages}
            />
          </section>

          {canManageGlobalSettings ? (
            <section className="content-section">
              <div className="section-title">
                <div>
                  <h2>审计记录</h2>
                  <p>保留试运行与重建的范围、确认状态和结果摘要。</p>
                </div>
              </div>
              <DataTable
                columns={auditColumns}
                emptyText={loading ? "正在加载审计记录..." : "暂无审计记录"}
                rows={auditLogs}
                stickyHeader="container"
              />
              <TablePagination
                loading={auditLoading}
                onPageChange={(page) => void loadAuditLogs(page, auditPagination.page_size)}
                onPageSizeChange={(pageSize) => void loadAuditLogs(1, pageSize)}
                page={auditPagination.page}
                pageSize={auditPagination.page_size}
                pageSizeOptions={allocationPageSizeOptions}
                rowsOnPage={auditLogs.length}
                total={auditPagination.total}
                totalPages={auditPagination.total_pages}
              />
            </section>
          ) : null}
        </>
      ) : null}

      {activeSubview === "headquarters" ? (
        <section className="content-section">
          <div className="section-title">
            <div>
              <h2>总部线索池</h2>
              <p>新流转线索缺有效名单或必要锚点资料时在此待确认，不计门店任务。资料齐全但无合格候选时按绑定规则关闭；原规则条目继续保留其历史处理方式。</p>
            </div>
            <div className="clue-headquarters-summary" aria-label="总部池库存摘要">
              <span className="source-pill">
                当前库存 {headquartersPool.summary.current_inventory} 条
              </span>
              <span className="source-pill">
                筛选结果 {headquartersPool.summary.filtered_total} 条
              </span>
            </div>
          </div>
          <form
            className="filter-bar filter-bar--compact clue-headquarters-filter-bar"
            onSubmit={applyHeadquartersFilters}
          >
            <SelectField
              label="总部池状态"
              onChange={(value) =>
                setHeadquartersFilterDraft((current) => ({ ...current, entry_status: value }))
              }
              options={[
                { value: "", label: "全部" },
                ...Array.from(
                  new Set(["active", "closed", ...headquartersPool.filter_options.entry_statuses]),
                ).map((value) => ({ value, label: displayHeadquartersPoolStatus(value) })),
              ]}
              value={headquartersFilterDraft.entry_status ?? ""}
            />
            <SelectField
              label="入池原因"
              onChange={(value) =>
                setHeadquartersFilterDraft((current) => ({ ...current, reason_code: value }))
              }
              options={[
                { value: "", label: "全部" },
                ...headquartersPool.filter_options.reason_codes.map((value) => ({
                  value,
                  label: displayClueReason(value),
                })),
              ]}
              value={headquartersFilterDraft.reason_code ?? ""}
            />
            <FilterField label="入池日期起">
              <FieldInput
                onChange={(event) =>
                  setHeadquartersFilterDraft((current) => ({
                    ...current,
                    entered_date_start: event.target.value,
                  }))
                }
                type="date"
                value={headquartersFilterDraft.entered_date_start ?? ""}
              />
            </FilterField>
            <FilterField label="入池日期止">
              <FieldInput
                onChange={(event) =>
                  setHeadquartersFilterDraft((current) => ({
                    ...current,
                    entered_date_end: event.target.value,
                  }))
                }
                type="date"
                value={headquartersFilterDraft.entered_date_end ?? ""}
              />
            </FilterField>
            <SelectField
              label="订单状态"
              onChange={(value) =>
                setHeadquartersFilterDraft((current) => ({
                  ...current,
                  normalized_order_status: value,
                }))
              }
              options={[
                { value: "", label: "全部" },
                ...headquartersPool.filter_options.normalized_order_statuses.map((value) => ({
                  value,
                  label: displayOrderStatus(value),
                })),
              ]}
              value={headquartersFilterDraft.normalized_order_status ?? ""}
            />
            <FilterField label="搜索">
              <FieldInput
                onChange={(event) =>
                  setHeadquartersFilterDraft((current) => ({
                    ...current,
                    q: event.target.value,
                  }))
                }
                placeholder="输入订单号或主线索键"
                type="search"
                value={headquartersFilterDraft.q ?? ""}
              />
            </FilterField>
            <SelectField
              label="锚点城市"
              onChange={(value) =>
                setHeadquartersFilterDraft((current) => ({ ...current, city_code: value }))
              }
              options={[
                { value: "", label: "全部" },
                ...headquartersPool.filter_options.city_codes.map((value) => ({
                  value,
                  label: value,
                })),
              ]}
              value={headquartersFilterDraft.city_code ?? ""}
            />
            <div className="clue-headquarters-filter-bar__actions">
              <Button icon="filter" loading={headquartersLoading} type="submit" variant="primary">
                筛选
              </Button>
              <Button
                disabled={headquartersLoading}
                onClick={() => void clearHeadquartersFilters()}
                type="button"
              >
                清空筛选
              </Button>
            </div>
          </form>
          <DataTable
            columns={headquartersColumns}
            emptyText={loading || headquartersLoading ? "正在加载总部线索池..." : "总部池暂无线索"}
            rows={headquartersPool.rows}
            stickyHeader="container"
          />
          <TablePagination
            loading={headquartersLoading}
            onPageChange={(page) =>
              void refreshHeadquartersPool(
                headquartersFilters,
                page,
                headquartersPool.pagination.page_size,
              )
            }
            onPageSizeChange={(pageSize) =>
              void refreshHeadquartersPool(headquartersFilters, 1, pageSize)
            }
            page={headquartersPool.pagination.page}
            pageSize={headquartersPool.pagination.page_size}
            pageSizeOptions={[20, 50, 100]}
            rowsOnPage={headquartersPool.rows.length}
            total={headquartersPool.pagination.total}
            totalPages={headquartersPool.pagination.total_pages}
          />
        </section>
      ) : null}

      <Dialog
        actions={<><Button disabled={resumingHeadquarters} onClick={() => setPendingHeadquartersResume(null)}>取消</Button><Button loading={resumingHeadquarters} onClick={() => {
          if (!pendingHeadquartersResume || resumingHeadquarters) return;
          setResumingHeadquarters(true); setHeadquartersResumeError("");
          void resumeClueHeadquartersEntry(pendingHeadquartersResume.headquarters_pool_entry_id).then(async (result) => {
            setStatusText(result.selected_store_id ? `已续派至门店 ${result.selected_store_id}。` : result.status === "closed" ? `线索已关闭。${result.reason ? displayClueReason(result.reason) : "订单状态或候选结果已重新核验。"}` : `续派复核已完成。${result.reason ? displayClueReason(result.reason) : "请查看总部池最新状态。"}`);
            setPendingHeadquartersResume(null);
            await refreshHeadquartersPool(headquartersFilters, headquartersPool.pagination.page, headquartersPool.pagination.page_size);
          }).catch((error) => setHeadquartersResumeError(clueHeadquartersResumeError(error)))
            .finally(() => setResumingHeadquarters(false));
        }} variant="primary">确认复核并续派</Button></>}
        closeDisabled={resumingHeadquarters}
        description="仅可续派新流转规则下待资料确认的条目。服务端将重新核验订单终态、有效名单、锚点和承接资格，资料未齐时继续保留待确认；无合格候选时按正常轮次规则关闭。"
        onClose={() => setPendingHeadquartersResume(null)} open={Boolean(pendingHeadquartersResume)} title="确认总部池资料并续派"
      >
        <p>订单：{pendingHeadquartersResume?.order_id ?? "未关联订单"}</p>
        <p>商品：{pendingHeadquartersResume?.routing_product_id ?? "未关联商品"}</p>
        <p>待处理阶段：第 {pendingHeadquartersResume?.pending_round_no ?? "待确认"} 轮</p>
        {headquartersResumeError ? <p className="admin-error" role="alert">{headquartersResumeError}</p> : null}
      </Dialog>

      <Dialog
        bodyClassName="clue-allocation-cycle-dialog__body"
        description={
          selectedCycleDetail
            ? `${displayAllocationCycleType(selectedCycleDetail.cycle.cycle_type)} · ${formatDateTime(selectedCycleDetail.cycle.completed_at ?? selectedCycleDetail.cycle.executed_at)}`
            : undefined
        }
        onClose={() => {
          beginResourceRequest("cycle-detail");
          setSelectedCycleDetail(null);
        }}
        open={Boolean(selectedCycleDetail)}
        panelClassName="clue-allocation-cycle-dialog"
        title="分配批次详情"
      >
        {selectedCycleDetail ? (
          <>
            <div className="clue-allocation-cycle-dialog__summary">
              <span className="source-pill">
                {displayAllocationCycleStatus(selectedCycleDetail.cycle.status)}
              </span>
              <span className="source-pill">
                请求 {selectedCycleDetail.cycle.requested_lead_count} 条
              </span>
              <span className="source-pill">
                分配 {selectedCycleDetail.cycle.assigned_lead_count} 条
              </span>
              <span className="source-pill">
                总部池 {selectedCycleDetail.cycle.headquarters_pool_count} 条
              </span>
              <span className="source-pill">
                关闭 {typeof selectedCycleDetail.cycle.actual_impact.closed === "number" ? selectedCycleDetail.cycle.actual_impact.closed : 0} 条
              </span>
              <span className="source-pill">
                失败 {selectedCycleDetail.cycle.failed_lead_count} 条
              </span>
            </div>
            <DataTable
              columns={cycleItemColumns}
              emptyText="该批次暂无逐条处理记录"
              loadingText="正在加载批次详情..."
              rows={selectedCycleDetail.items}
              state={cycleDetailLoading ? "loading" : "ready"}
              stickyHeader="container"
            />
            <TablePagination
              loading={cycleDetailLoading}
              onPageChange={(page) =>
                void loadCycleDetail(
                  selectedCycleDetail.cycle.allocation_cycle_id,
                  page,
                  selectedCycleDetail.pagination.page_size,
                )
              }
              onPageSizeChange={(pageSize) =>
                void loadCycleDetail(
                  selectedCycleDetail.cycle.allocation_cycle_id,
                  1,
                  pageSize,
                )
              }
              page={selectedCycleDetail.pagination.page}
              pageSize={selectedCycleDetail.pagination.page_size}
              pageSizeOptions={[20, 50, 100]}
              rowsOnPage={selectedCycleDetail.items.length}
              total={selectedCycleDetail.pagination.total}
              totalPages={selectedCycleDetail.pagination.total_pages}
            />
          </>
        ) : null}
      </Dialog>

      <ConfirmDialog
        confirmLabel="确认试运行"
        description="确认后将提交当前预览范围，并写入试运行结果。"
        message={`即将对当前选择的 ${selectedKeys.length} 条线索执行试运行。确认后将提交固定确认词“确认试运行”。`}
        onClose={() => setConfirmingTrial(false)}
        onConfirm={() => void runTrial(true)}
        open={confirmingTrial}
        title="确认启动试运行"
      />
      <ConfirmDialog
        confirmLabel="确认重建试运行"
        danger
        description="确认后将按当前预览重建来源试运行批次。"
        message={`即将重建来源试运行批次 ${selectedRebuildCycleId}。确认后将提交固定确认词“确认重建试运行”。`}
        onClose={() => setConfirmingRebuild(false)}
        onConfirm={() => void runRebuild(true)}
        open={confirmingRebuild}
        title="确认重建试运行"
      />
      {pendingRuleVersionAction ? (
        <ConfirmDialog
          confirmLabel={pendingRuleVersionAction.kind === "publish" ? "确认发布" : "确认退役"}
          danger={pendingRuleVersionAction.kind === "retire"}
          description={
            pendingRuleVersionAction.kind === "publish"
              ? "发布后，同一规则范围的旧发布版本将自动退役。"
              : "退役后，该范围的新线索将回退到更低优先级的已发布规则。"
          }
          message={`${pendingRuleVersionAction.kind === "publish" ? "确认发布" : "确认退役"} V${pendingRuleVersionAction.version.version_no}？`}
          onClose={() => setPendingRuleVersionAction(null)}
          onConfirm={() => {
            const pending = pendingRuleVersionAction;
            if (!pending) {
              return;
            }
            if (pending.kind === "publish") {
              void handlePublishRuleVersion(pending.version, true);
            } else {
              void handleRetireRuleVersion(pending.version, true);
            }
          }}
          open
          title={pendingRuleVersionAction.kind === "publish" ? "确认发布规则版本" : "确认退役规则版本"}
        />
      ) : null}

    </div>
  );
}
