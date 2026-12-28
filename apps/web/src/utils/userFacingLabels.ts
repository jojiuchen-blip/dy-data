type LabelMap = Readonly<Record<string, string>>;

function displayEnumLabel(
  value: string | null | undefined,
  labels: LabelMap,
  fallback: string,
  context: string,
): string {
  const normalized = value?.trim();
  if (!normalized) {
    return "-";
  }
  const label = labels[normalized];
  if (label) {
    return label;
  }
  if (import.meta.env.DEV) {
    console.warn(`[user-facing-label] Unknown ${context}`, normalized);
  }
  return fallback;
}

const orderStatusLabels: LabelMap = {
  active: "履约中",
  fulfilling: "履约中",
  paid: "履约中",
  converted: "已核销",
  fulfilled: "已核销",
  verified: "已核销",
  refunded: "已退款",
  refund: "已退款",
  cancelled: "已关闭",
  canceled: "已关闭",
  closed: "已关闭",
  unknown: "待核实",
};

const followUpTimingStateLabels: LabelMap = {
  active: "跟进有效期内",
  protected: "跟进保护期内",
  expired: "跟进已超时",
  inactive: "当前轮次不可用",
};

const clueReasonLabels: LabelMap = {
  timeout: "超期失效",
  follow_failed: "线索战败",
  follow_lost: "线索战败",
  request_store_change: "客户要求换门店",
  manual: "人工调整",
  order_closed: "订单已关闭",
  order_verified: "订单已核销",
  order_refunded: "订单已退款",
  allocated_to_store: "已分配至门店",
  sla_expired: "首次跟进超时",
  first_sla_expired: "首次跟进超时",
  product_reentry: "未跟进线索按新规则重新分配",
  protection_expired: "跟进保护期已结束",
  terminal_closed: "线索已关闭",
  reassigned: "已重新分配",
  correction: "管理员修正",
  headquarters_pool_retained: "保留在总部线索池",
  sale_store_unmapped: "销售门店未匹配",
  rule_version_unavailable: "暂无可用分配规则",
  order_id_missing: "缺少订单编号",
  strategy_disabled: "分配策略未启用",
  lead_not_active: "线索当前不可分配",
  current_self_owned_round_exists: "已存在当前门店跟进轮次",
  selected: "已选中门店",
  missing_follow_poi: "缺少位置锚点",
  anchor_store_unmapped: "锚点门店无法匹配",
  anchor_geo_invalid: "锚点城市或经纬度不可用",
  no_published_rule: "未匹配可用分配规则",
  all_strategies_disabled: "当前规则未启用分配策略",
  no_eligible_candidate: "所有启用策略均无可用门店",
  all_strategies_exhausted: "所有启用策略均已结束",
  data_inconsistency: "关键事实不一致，待总部治理",
  follow_poi_missing: "缺少位置锚点",
  follow_poi_unmapped: "锚点门店无法匹配",
  follow_poi_store_missing: "锚点门店无法匹配",
  anchor_coordinates_invalid: "锚点城市或经纬度不可用",
  anchor_province_missing: "锚点城市或经纬度不可用",
  anchor_city_missing: "锚点城市或经纬度不可用",
  anchor_city_code_missing: "锚点城市或经纬度不可用",
  no_candidate: "所有启用策略均无可用门店",
  strategies_exhausted: "所有启用策略均已结束",
  product_store_list_missing: "商品尚无有效适用门店名单，待总部确认",
  product_routing_no_candidate: "商品适用范围内无合格门店，线索关闭",
  source_store_ineligible: "原始就近门店暂不具备承接资格",
  direct_task_already_completed: "原始门店任务已结束",
  order_already_terminal: "订单已进入终态",
  "核销保护期内": "核销保护期内",
  "线索战败": "线索战败",
};

const syncJobNameLabels: LabelMap = {
  orders: "订单数据同步",
  verify_records: "核销数据同步",
  shop_pois: "门店信息同步",
  aweme_bindings: "子机构号绑定同步",
  clues: "线索数据同步",
  douyin_collection: "抖音数据采集",
  collect_and_settle: "数据采集与结算重建",
  settlement: "结算结果重建",
  settlement_rebuild: "结算结果重建",
  backend_aweme_export: "子机构号浏览器导出",
  manual_backend_aweme_export: "手动子机构号浏览器导出",
};

const syncPhaseNameLabels: LabelMap = {
  orders: "订单数据",
  verify_records: "核销数据",
  shop_pois: "门店信息",
  aweme_bindings: "子机构号绑定",
  clues: "线索数据",
  clue_master_rebuild: "线索主表重建",
  clue_center_rebuild: "线索中心重建",
  clue_master_refresh: "线索主表刷新",
  clue_center_refresh: "线索中心刷新",
  clue_follow_up_due: "跟进时效处理",
  store_score_snapshot: "门店评分快照",
  backend_aweme_export: "子机构号浏览器导出",
  settlement: "结算结果",
};

const syncFailureReasonLabels: LabelMap = {
  worker_resource_pause: "资源保护暂停，恢复后自动续跑",
  douyin_backend_login_required: "抖音后台登录已失效，请在受保护的浏览器中重新登录后重试",
  "douyin backend login required. log in through the protected novnc browser first.":
    "抖音后台登录已失效，请在受保护的浏览器中重新登录后重试",
  "open api returned 0 rows": "开放接口未返回数据",
  "cdp endpoint unavailable": "浏览器导出服务暂不可用",
  "temporary douyin api error": "抖音开放接口暂时不可用",
  "[redacted sensitive error]": "任务执行失败，错误详情已隐藏",
};

const workerModeLabels: LabelMap = {
  priority_daily: "昨日优先，余量补历史",
  collect_and_settle: "接口采集并重建结算",
  settlement_only: "只重建结算",
  backfill: "历史数据回填",
  browser_export_only: "只执行浏览器导出",
};

const allocationStrategyLabels: LabelMap = {
  sales_store_priority: "销售店优先（10 公里）",
  nearby_city_optimization: "同城附近优选",
  city_fallback: "城市兜底",
  original_store_direct: "原始就近门店直派",
  product_routing_finalization: "商品流转结束",
};

const allocationDecisionStatusLabels: LabelMap = {
  assigned: "已分配",
  selected: "已分配",
  skipped: "已跳过",
  headquarters: "进入总部线索池",
  closed: "已关闭",
};

const allocationCycleStatusLabels: LabelMap = {
  queued: "待执行",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  canceled: "已取消",
};

const allocationEventTypeLabels: LabelMap = {
  trial_executed: "已执行试运行",
  trial_rebuilt: "已重建试运行",
  rule_created: "已创建分配规则",
  rule_version_created: "已创建规则版本",
  rule_version_published: "已发布规则版本",
  rule_version_retired: "已停用规则版本",
  product_routing_publish_list: "已处理商品名单发布",
  product_routing_publish_rule: "已处理商品规则发布",
  product_routing_enable: "已处理商品流转开启",
  product_routing_disable: "已处理商品流转关闭",
  product_routing_grants: "已变更商品负责人授权",
  product_routing_shared_rule: "已发布精诚养车共享基座",
};

const allocationExecutionModeLabels: LabelMap = {
  trial: "试运行",
  formal: "正式运行",
  production: "正式运行",
  live: "正式运行",
};

const allocationCycleTypeLabels: LabelMap = {
  trial: "试运行",
  rebuild: "试运行重建",
};

const userRoleLabels: LabelMap = {
  admin: "管理员",
  highest_admin: "管理员",
  super_admin: "管理员",
  store: "门店账号",
  viewer: "只读账号",
};

const productStatusLabels: LabelMap = {
  ACTIVE: "在线",
  INACTIVE: "下线",
  BANNED: "封禁",
  DELETED: "已删除",
  UNKNOWN: "状态待确认",
};

const productRecordSyncStatusLabels: LabelMap = {
  SUCCESS: "同步成功",
  MASKED: "字段未完整返回",
  NOT_FOUND: "商品未返回",
  ERROR: "同步失败",
};

const feeRuleStatusLabels: LabelMap = {
  ACTIVE: "启用",
  INACTIVE: "停用",
};

const importBatchStatusLabels: LabelMap = {
  UPLOADED: "已上传",
  VALIDATION_FAILED: "校验未通过",
  PENDING_COMMIT: "待原子提交",
  COMMITTING: "提交中",
  COMPLETED: "已完成",
  FAILED: "提交失败",
};

const importRowStatusLabels: LabelMap = {
  PENDING: "待校验",
  VALID: "校验通过",
  INVALID: "校验失败",
  COMMITTED: "已写入",
  COMMIT_FAILED: "写入失败",
};

const productSyncStatusLabels: LabelMap = {
  QUEUED: "已排队",
  RUNNING: "运行中",
  SUCCESS: "成功",
  FAILED: "失败",
  PARTIAL: "部分成功",
};

const productSyncModeLabels: LabelMap = {
  INCREMENTAL: "增量同步",
  FULL: "全量同步",
};

const feeDirectionLabels: LabelMap = {
  PROMOTION: "推广服务费",
  MANAGEMENT: "管理服务费",
};

const financeInvoiceStatusLabels: LabelMap = {
  PENDING_INVOICE: "待开票",
  SUBMITTED_PENDING_FACTORY_REVIEW: "提交成功，待厂端审核",
  APPROVED_SETTLED: "审核通过，已结算",
  REJECTED_REUPLOAD: "审核不通过，请重新上传",
};

const financeImportTypeLabels: LabelMap = {
  BASIC_INFO: "门店基础信息",
  PROMOTION_FACTORY_RESULT: "推广服务费厂家结果",
  MANAGEMENT_FACTORY_RESULT: "管理服务费厂家结果",
  SAP_CONFIRMATION: "SAP 确认",
};

const financeImportScenarioLabels: LabelMap = {
  VALIDATING: "校验中",
  NO_CHANGE: "无变化",
  DIFF_CONFIRMATION_REQUIRED: "有差异，待确认",
  FIRST_IMPORT_READY: "首次导入，待确认",
  COMMITTED: "已生效",
  BATCH_VALIDATION_FAILED: "整批校验失败",
  VERSION_CONFLICT: "版本冲突",
  CORRECTED: "已更正",
};

const financeDisputeStatusLabels: LabelMap = {
  PENDING: "待处理",
  IN_REVIEW: "审核中",
  PENDING_ADMIN_APPROVAL: "待管理员审批",
  ACCEPTED_WITH_ADJUSTMENT: "成立并调整",
  REJECTED: "不成立",
  WITHDRAWN: "已撤回",
};

const financeDisputeTypeLabels: LabelMap = {
  RATE_ERROR: "费率错误",
  DATA_MISSING: "订单 / 数据遗漏",
  AMOUNT_ERROR: "金额错误",
  OTHER: "其他",
};

const financeDisputeDetectionStatusLabels: LabelMap = {
  QUEUED: "等待系统检测",
  RUNNING: "系统检测中",
  SUCCEEDED: "系统检测完成",
  FAILED: "系统检测失败",
};

const financeSapStatusLabels: LabelMap = {
  PENDING_STORE_CONFIRMATION: "待门店确认",
  FINANCE_ACTION_REQUIRED: "待财务处理",
  CONFIRMED: "已确认",
};

const financeOrderStatusLabels: LabelMap = {
  PENDING: "待处理",
  PAID: "已支付",
  VERIFIED: "已核销",
  USED: "已核销",
  COMPLETED: "已完成",
  REFUNDED: "已退款",
  CANCELLED: "已取消",
  CANCELED: "已取消",
  CLOSED: "已关闭",
  active: "履约中",
  fulfilling: "履约中",
  paid: "履约中",
  converted: "已核销",
  fulfilled: "已核销",
  verified: "已核销",
  refunded: "已退款",
  refund: "已退款",
  cancelled: "已关闭",
  canceled: "已关闭",
  closed: "已关闭",
};

const financeOrderRowTypeLabels: LabelMap = {
  ORIGINAL: "原费用",
  ADJUSTMENT: "退款/取消调整",
};

const financeAdjustmentTypeLabels: LabelMap = {
  REFUND: "退款调整",
  VERIFY_CANCEL: "核销取消调整",
  DISPUTE: "异议调整",
  OTHER: "其他调整",
};

const financeSaleChannelLabels: LabelMap = {
  LIVE: "直播",
  live: "直播",
  SHORT_VIDEO: "短视频",
  short_video: "短视频",
  AFFILIATE: "分销",
  affiliate: "分销",
};

const financeSettlementStatusLabels: LabelMap = {
  SETTLED: "已结算",
  UNSETTLED: "未结算",
};

const sapSuggestionStatusLabels: LabelMap = {
  PENDING: "待处理",
  CONFIRMED: "已确认",
  CORRECTED: "修正后确认",
  REJECTED: "已驳回",
};

const financeImportReversalEffectLabels: LabelMap = {
  VALUE: "覆盖为上一有效值",
  TOMBSTONE: "撤销并失效",
};

export function displayOrderStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, orderStatusLabels, "未知订单状态", "order status");
}

export function displayFollowUpTimingState(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    followUpTimingStateLabels,
    "未知时效状态",
    "follow-up timing state",
  );
}

export function displayClueReason(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    clueReasonLabels,
    "原因待核实",
    "clue reason",
  );
}

export function displaySyncJobName(value: string | null | undefined): string {
  return displayEnumLabel(value, syncJobNameLabels, "未知任务类型", "sync job name");
}

export function displaySyncPhaseName(value: string | null | undefined): string {
  return displayEnumLabel(value, syncPhaseNameLabels, "未知处理阶段", "sync phase name");
}

export function displaySyncFailureReason(value: string | null | undefined): string {
  const normalized = value?.trim();
  if (!normalized) {
    return "-";
  }
  const normalizedLower = normalized.toLowerCase();
  if (normalizedLower.startsWith("worker_resource_pause")) {
    return syncFailureReasonLabels.worker_resource_pause;
  }
  const label = syncFailureReasonLabels[normalizedLower];
  if (label) {
    return label;
  }
  if (import.meta.env.DEV) {
    console.warn("[user-facing-label] Unknown sync failure reason", normalized);
  }
  return "任务执行失败，请查看服务日志";
}

export function displayWorkerMode(value: string | null | undefined): string {
  return displayEnumLabel(value, workerModeLabels, "未知运行模式", "worker mode");
}

export function displayAllocationStrategy(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    allocationStrategyLabels,
    "未知分配策略",
    "allocation strategy",
  );
}

export function displayAllocationDecisionStatus(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    allocationDecisionStatusLabels,
    "未知分配结果",
    "allocation decision status",
  );
}

export function displayAllocationCycleStatus(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    allocationCycleStatusLabels,
    "未知批次状态",
    "allocation cycle status",
  );
}

export function displayAllocationEventType(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    allocationEventTypeLabels,
    "未知事件类型",
    "allocation event type",
  );
}

export function displayAllocationExecutionMode(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    allocationExecutionModeLabels,
    "未知执行方式",
    "allocation execution mode",
  );
}

export function displayAllocationCycleType(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    allocationCycleTypeLabels,
    "未知批次类型",
    "allocation cycle type",
  );
}

export function displayUserRole(value: string | null | undefined): string {
  return displayEnumLabel(value, userRoleLabels, "未知角色", "user role");
}

export function displayProductStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, productStatusLabels, "未知商品状态", "product status");
}

export function displayProductRecordSyncStatus(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    productRecordSyncStatusLabels,
    "尚未同步",
    "product record sync status",
  );
}

export function displayFeeRuleStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, feeRuleStatusLabels, "未知规则状态", "fee rule status");
}

export function displayImportBatchStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, importBatchStatusLabels, "未知导入状态", "import batch status");
}

export function displayImportRowStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, importRowStatusLabels, "未知行状态", "import row status");
}

export function displayProductSyncStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, productSyncStatusLabels, "未知同步状态", "product sync status");
}

export function displayProductSyncMode(value: string | null | undefined): string {
  return displayEnumLabel(value, productSyncModeLabels, "未知同步方式", "product sync mode");
}

export function displayFeeDirection(value: string | null | undefined): string {
  return displayEnumLabel(value, feeDirectionLabels, "未知费用方向", "fee direction");
}

export function displayFinanceInvoiceStatus(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    financeInvoiceStatusLabels,
    "未知发票状态",
    "finance invoice status",
  );
}

export function displayFinanceProcessingStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, {
    PENDING_STATEMENT: "待生成账单",
    PENDING_CONFIRMATION: "待确认",
    PENDING_SUBMISSION: "待提交",
    SUBMITTED: "已提交",
  }, "未知办理状态", "finance processing status");
}

export function displayFinanceImportType(value: string | null | undefined): string {
  return displayEnumLabel(
    value,
    financeImportTypeLabels,
    "未知导入类型",
    "finance import type",
  );
}

export function displayFinanceImportScenario(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    financeImportScenarioLabels,
    "未知导入结果",
    "finance import scenario",
  );
}

export function displayFinanceDisputeStatus(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    financeDisputeStatusLabels,
    "未知异议状态",
    "finance dispute status",
  );
}

export function displayFinanceDisputeType(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    financeDisputeTypeLabels,
    "未知异议类型",
    "finance dispute type",
  );
}

export function displayFinanceDisputeDetectionStatus(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    financeDisputeDetectionStatusLabels,
    "未知检测状态",
    "finance dispute detection status",
  );
}

export function displayFinanceSapStatus(
  value: string | null | undefined,
): string {
  return displayEnumLabel(
    value,
    financeSapStatusLabels,
    "未知 SAP 状态",
    "finance SAP status",
  );
}

export function displayFinanceOrderStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, financeOrderStatusLabels, "未知订单状态", "finance order status");
}

export function displayFinanceOrderRowType(value: string | null | undefined): string {
  return displayEnumLabel(value, financeOrderRowTypeLabels, "未知费用行类型", "finance order row type");
}

export function displayFinanceAdjustmentType(value: string | null | undefined): string {
  return displayEnumLabel(value, financeAdjustmentTypeLabels, "未知调整类型", "finance adjustment type");
}

export function displayFinanceSaleChannel(value: string | null | undefined): string {
  return displayEnumLabel(value, financeSaleChannelLabels, "未知销售渠道", "finance sale channel");
}

export function displayFinanceSettlementStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, financeSettlementStatusLabels, "未知结算状态", "finance settlement status");
}

export function displaySapSuggestionStatus(value: string | null | undefined): string {
  return displayEnumLabel(value, sapSuggestionStatusLabels, "未知建议状态", "SAP suggestion status");
}

export function displayFinanceImportReversalEffect(value: string | null | undefined): string {
  return displayEnumLabel(value, financeImportReversalEffectLabels, "未知撤销效果", "finance import reversal effect");
}
