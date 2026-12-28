import { currentEstimateMonth } from "../utils/statementMonth";
import { DailyCommissionPanel } from "../components/DailyCommissionPanel";
import { replaceBusinessFiltersInUrl } from "../utils/businessFilters";
import { usePublishedView } from "../hooks/usePublishedView";
import { useEffect, useRef, useState } from "react";
import {
  ApiRequestError,
  confirmStoreBillingStatement,
  downloadStoreSettlementBalances,
  fetchOrderFeeDetails,
  fetchSettlementFilterMeta,
  fetchSettlementMonthly,
  fetchStoreBillingDisputes,
  fetchStoreBillingStatements,
  submitStoreBillingDispute,
} from "../api/client";
import { Button } from "../components/Button";
import { DataTable, type Column } from "../components/DataTable";
import { Dialog } from "../components/Dialog";
import { FilterBar, FilterField } from "../components/Filters";
import { FieldInput, FieldTextarea, SelectField } from "../components/FormControls";
import { MetricCard } from "../components/MetricCard";
import { ResourceNotice, ResourcePanel } from "../components/ResourceState";
import { SearchableStoreSelect } from "../components/SearchableStoreSelect";
import { MetricStrip, PageHeader } from "../components/layout";
import { useApiResource } from "../hooks/useApiResource";
import { useDownloadFeedback } from "../hooks/useDownloadFeedback";
import type {
  AdminUser,
  BillingConfirmationSummary,
  FeeDirection,
  OrderFeeDetailRow,
  StoreDisputeType,
} from "../types/dashboard";
import { formatCurrency, formatDateTime, formatInteger } from "../utils/format";
import { apiErrorText, isPublicationPeriodNotReady, PUBLICATION_PERIOD_NOT_READY_TEXT } from "../utils/apiErrors";
import { userFacingError } from "../utils/userFacingError";
import { displayFinanceSaleChannel } from "../utils/userFacingLabels";
import { parseYuanToCent } from "../utils/money";
import { createPendingRequestKey } from "../utils/pendingRequestKey";
import { initialStatementMonth } from "../utils/statementMonth";

interface StoreSettlementPageProps {
  currentUser: AdminUser;
  searchParams: URLSearchParams;
}

const FEE_DIRECTIONS: readonly FeeDirection[] = ["PROMOTION", "MANAGEMENT"];
const DISPUTE_TYPES: Array<{ value: StoreDisputeType; label: string }> = [
  { value: "RATE_ERROR", label: "费率错误" },
  { value: "DATA_MISSING", label: "订单/数据遗漏" },
  { value: "AMOUNT_ERROR", label: "金额错误" },
  { value: "OTHER", label: "其他" },
];

const displayMetricCurrency = (value: number | undefined) =>
  value === undefined ? "暂无数据" : formatCurrency(value);
const displayMetricCount = (value: number | undefined, unit: string) =>
  value === undefined ? "暂无数据" : `${formatInteger(value)} ${unit}`;
// A cumulative total is only a real amount inside the formal window. Outside it
// the pinned read legitimately returns zeros, which must not be shown as ¥0.00.
const displayCumulativeCurrency = (value: number | null | undefined, inFormalWindow: boolean) => {
  if (value === undefined) return "暂无数据";
  if (value === null) return "暂不可用";
  return inFormalWindow ? formatCurrency(value) : "不适用";
};

function feeDirectionLabel(direction: FeeDirection): string {
  return direction === "PROMOTION" ? "推广服务费" : "管理服务费";
}

function confirmationLabel(confirmation: BillingConfirmationSummary | null): string {
  if (!confirmation) return "待确认";
  return confirmation.confirmedAt
    ? `已确认 · ${formatDateTime(confirmation.confirmedAt)}`
    : "已确认";
}

export function StoreSettlementPage({ currentUser, searchParams }: StoreSettlementPageProps) {
  const balanceDownload = useDownloadFeedback();
  const [month, setMonth] = useState(() => initialStatementMonth(searchParams));
  const requestedStoreId = searchParams.get("storeId") ?? searchParams.get("store_id") ?? "";
  const [storeId, setStoreId] = useState(requestedStoreId);
  const [activeFeeDirection, setActiveFeeDirection] = useState<FeeDirection>("PROMOTION");
  const [confirmationDirection, setConfirmationDirection] = useState<FeeDirection | null>(null);
  const [pendingDirection, setPendingDirection] = useState<FeeDirection | null>(null);
  const [confirmationMessage, setConfirmationMessage] = useState("");
  const [confirmationState, setConfirmationState] = useState<"idle" | "success" | "error">("idle");
  const [invalidatedStatementKey, setInvalidatedStatementKey] = useState<string | null>(null);
  const [disputeConfirmationOpen, setDisputeConfirmationOpen] = useState(false);
  const [disputeOpen, setDisputeOpen] = useState(false);
  const [disputeType, setDisputeType] = useState<StoreDisputeType>("RATE_ERROR");
  const [disputeAmount, setDisputeAmount] = useState("");
  const [disputeOrders, setDisputeOrders] = useState("");
  const [disputeContactName, setDisputeContactName] = useState("");
  const [disputeContactPhone, setDisputeContactPhone] = useState("");
  const [disputeDescription, setDisputeDescription] = useState("");
  const [disputeSubmitting, setDisputeSubmitting] = useState(false);
  const [disputeMessage, setDisputeMessage] = useState("");
  const disputeInFlight = useRef(false);
  const confirmationInFlight = useRef(false);
  const confirmationRequest = useRef(createPendingRequestKey());
  const disputeRequest = useRef(createPendingRequestKey());

  const [requestedProductType, setProductType] = useState(searchParams.get("productType") ?? searchParams.get("product_type") ?? "");
  const settlementResource = usePublishedView(
    (id) => fetchSettlementFilterMeta("settlement", id),
    (filters, publication_id) => {
      const accountStoreIds = new Set(currentUser.store_ids);
      const selectedStoreId = currentUser.role === "store"
        ? (accountStoreIds.has(storeId) ? storeId : currentUser.store_ids[0] ?? "")
        : storeId || filters.stores[0]?.storeId || "";
      return fetchSettlementMonthly({
        publication_id,
        storeId: selectedStoreId,
        month,
        productType: requestedProductType || filters.defaultProductType || "all",
      });
    },
    [storeId, month, requestedProductType],
  );
  const metaResource = { ...settlementResource, data: settlementResource.filters };
  const meta = metaResource.data?.data;
  const activeMonth = month;
  const accountStoreIds = new Set(currentUser.store_ids);
  const storeOptions = (meta?.stores ?? []).filter(
    (store) => currentUser.role !== "store" || accountStoreIds.has(store.storeId),
  );
  const activeStoreId = currentUser.role === "store"
    ? (accountStoreIds.has(storeId) ? storeId : currentUser.store_ids[0] ?? "")
    : storeId || storeOptions[0]?.storeId || "";
  const activeProductType = requestedProductType || meta?.defaultProductType || "all";
  useEffect(() => replaceBusinessFiltersInUrl({ month, periodKey: undefined, productType: requestedProductType || undefined, product_type: undefined }), [month, requestedProductType]);
  const settlementPublicationId = settlementResource.data?.meta.publication?.id;
  const monthlyClose = meta?.periodReadiness?.months[activeMonth]?.monthlyClose
    ?? settlementResource.data?.data.periodAvailability?.monthlyClose;
  const periodBlocked = isPublicationPeriodNotReady(settlementResource.rawError);
  const unavailableAmount = periodBlocked ? "—" : undefined;
  const feePublicationId = monthlyClose ? settlementPublicationId : undefined;
  const billingResource = useApiResource(
    () => fetchStoreBillingStatements({
      storeId: activeStoreId,
      month: activeMonth,
      metricScope: "MONTH",
      page: 1,
      pageSize: 1,
    }),
    [activeStoreId, activeMonth, settlementPublicationId],
    { enabled: Boolean(meta && activeStoreId && activeMonth), clearOnReload: true },
  );
  const orderDetailsEnabled = Boolean(meta && activeStoreId && activeMonth && (!monthlyClose || feePublicationId));
  const promotionOrderResource = useApiResource(
    () => fetchOrderFeeDetails({
      storeId: activeStoreId,
      month: activeMonth,
      feeDirection: "PROMOTION",
      productType: activeProductType,
      publication_id: feePublicationId,
      page: 1,
      pageSize: 50,
    }),
    [activeStoreId, activeMonth, activeProductType, feePublicationId],
    { enabled: orderDetailsEnabled, clearOnReload: true },
  );
  const managementOrderResource = useApiResource(
    () => fetchOrderFeeDetails({
      storeId: activeStoreId,
      month: activeMonth,
      feeDirection: "MANAGEMENT",
      productType: activeProductType,
      publication_id: feePublicationId,
      page: 1,
      pageSize: 50,
    }),
    [activeStoreId, activeMonth, activeProductType, feePublicationId],
    { enabled: orderDetailsEnabled, clearOnReload: true },
  );

  const view = settlementResource.data?.data;
  const metrics = view?.metrics;
  const cumulativeMetrics = view?.computedCumulative;
  const availability = view?.periodAvailability;
  const incompleteMonths = availability?.incompleteMonths.join("、");
  // Both boundaries come from the formal API: single month = the selected
  // month, cumulative = the configured formal start month through it.
  const cumulativeStartMonth = meta?.formalPeriodStartMonth ?? "";
  const cumulativeApplies = Boolean(
    cumulativeStartMonth && activeMonth && activeMonth >= cumulativeStartMonth,
  );
  const metaError = metaResource.rawError
    ? apiErrorText(metaResource.rawError, "筛选条件暂不可用，请稍后重试。")
    : metaResource.error;
  const settlementError = settlementResource.rawError
    ? apiErrorText(settlementResource.rawError, "门店分账暂不可用，请稍后重试。", {
      403: "当前账号没有查看该门店分账的权限。",
      404: "未找到该门店或账期。",
      422: "门店分账筛选条件不合法，请重新选择。",
    })
    : settlementResource.error;
  const billingError = billingResource.rawError
    ? apiErrorText(billingResource.rawError, "当前账单暂不可用，请稍后重试。", {
      403: "当前账号没有查看该门店账单的权限。",
      404: "未找到该门店或账期。",
      422: "账单筛选条件不合法，请重新选择。",
    })
    : billingResource.error;
  const statementCandidate = billingResource.data?.data.list[0];
  const statementCandidateKey = statementCandidate
    ? `${statementCandidate.statementId}:${statementCandidate.versionNo}`
    : null;
  const statement = statementCandidate
    && statementCandidate.storeId === activeStoreId
    && statementCandidate.month === activeMonth
    && statementCandidateKey !== invalidatedStatementKey
    && !billingResource.loading
    && !billingResource.refreshing
    && !billingError
    ? statementCandidate
    : undefined;
  const disputeResource = useApiResource(
    () => fetchStoreBillingDisputes(statement?.statementId ?? ""),
    [statement?.statementId],
    { enabled: Boolean(statement?.statementId) },
  );

  const submitConfirmation = async () => {
    const direction = confirmationDirection;
    if (confirmationInFlight.current || !direction || !statement?.isCurrent) return;
    const amount = direction === "PROMOTION"
      ? statement.promotionConfirmableAmountCent
      : statement.managementConfirmableAmountCent;
    setPendingDirection(direction);
    setConfirmationMessage("");
    setConfirmationState("idle");
    confirmationInFlight.current = true;
    const payload = { feeDirection: direction, confirmedAmountCent: amount, readVersion: statement.versionNo };
    try {
      await confirmStoreBillingStatement(
        statement.statementId,
        payload,
        confirmationRequest.current.forRequest(statement.statementId, payload),
      );
      confirmationRequest.current.clear();
      setConfirmationMessage(`${feeDirectionLabel(direction)}已确认，正在读取最新账单。`);
      setConfirmationState("success");
      setConfirmationDirection(null);
      await billingResource.reload();
    } catch (error) {
      if (error instanceof ApiRequestError && error.status === 409) {
        setInvalidatedStatementKey(`${statement.statementId}:${statement.versionNo}`);
        setConfirmationDirection(null);
        void billingResource.reload();
      }
      setConfirmationMessage(userFacingError(error, "确认失败，请刷新当前账单后重试。"));
      setConfirmationState("error");
    } finally {
      confirmationInFlight.current = false;
      setPendingDirection(null);
    }
  };

  const submitDispute = async () => {
    if (disputeInFlight.current || !statement?.isCurrent) return;
    const disputedAmountCent = parseYuanToCent(disputeAmount.trim());
    const lines = disputeOrders.trim().split(/\n+/).filter(Boolean);
    const orders = lines.map((line) => {
      const [orderId, amount] = line.split(/[,，]/).map((value) => value.trim());
      return { orderId, disputedAmountCent: amount ? parseYuanToCent(amount) : lines.length === 1 ? disputedAmountCent : null };
    });
    if (!disputedAmountCent || disputedAmountCent <= 0 || !disputeDescription.trim()
      || !disputeContactName.trim() || !/^\d{11}$/.test(disputeContactPhone)
      || !orders.length || orders.some((order) => !order.orderId || !order.disputedAmountCent || order.disputedAmountCent <= 0)) {
      setDisputeMessage("请填写理由、联系人、11 位手机号和正数争议金额；多条订单请逐行填写订单号及金额（最多两位小数）。");
      return;
    }
    disputeInFlight.current = true;
    setDisputeSubmitting(true);
    setDisputeMessage("");
    try {
      const payload = {
        feeDirection: activeFeeDirection, disputeType, description: disputeDescription.trim(),
        contactName: disputeContactName.trim(), contactPhone: disputeContactPhone,
        disputedAmountCent,
        orders: orders.map((order) => ({ orderId: order.orderId, disputedAmountCent: order.disputedAmountCent! })),
        evidence: [], readVersion: statement.versionNo,
      };
      await submitStoreBillingDispute(statement.statementId, payload,
        disputeRequest.current.forRequest(statement.statementId, payload));
      disputeRequest.current.clear();
      setDisputeOpen(false);
      setDisputeDescription("");
      setDisputeOrders("");
      setDisputeAmount("");
      disputeResource.reload();
      billingResource.reload();
      setDisputeMessage("异议已提交。");
    } catch (error) {
      if (error instanceof ApiRequestError && error.status === 409) {
        setInvalidatedStatementKey(`${statement.statementId}:${statement.versionNo}`);
        billingResource.reload();
      }
      setDisputeMessage(userFacingError(error, "异议提交失败，请核对当前账单及订单金额后重试。"));
    } finally {
      disputeInFlight.current = false;
      setDisputeSubmitting(false);
    }
  };

  const orderColumns: Column<OrderFeeDetailRow>[] = [
    { key: "order", title: "订单号", align: "left", mono: true, nowrap: true, minWidth: 170, render: (row) => row.orderId },
    { key: "product", title: "商品", align: "left", minWidth: 180, render: (row) => row.productName || row.skuName || row.skuId },
    { key: "channel", title: "销售渠道", nowrap: true, render: (row) => displayFinanceSaleChannel(row.saleChannel) },
    { key: "verifiedAt", title: "核销时间", nowrap: true, minWidth: 170, render: (row) => row.verifyTime ? formatDateTime(row.verifyTime) : "尚未核销" },
    { key: "sourceAmount", title: "实收金额", align: "right", numeric: true, render: (row) => formatCurrency(row.sourceAmountCent) },
    { key: "rate", title: "实际费率", align: "right", numeric: true, render: (row) => `${(Number(row.feeRate) * 100).toFixed(2).replace(/\.00$/, "")}%` },
    { key: "fee", title: "服务费", align: "right", numeric: true, render: (row) => formatCurrency(row.adjustedNetFeeCent) },
  ];
  const activeOrderResource = activeFeeDirection === "PROMOTION"
    ? promotionOrderResource
    : managementOrderResource;
  const activeOrderPublicationId = activeOrderResource.data?.meta.publication?.id;
  const activeOrders = activeOrderPublicationId && activeOrderPublicationId !== settlementPublicationId
    ? [] : activeOrderResource.data?.data.list ?? [];
  const unavailableNotice = statement ? "本账期分账汇总暂不可用，可查看已有账单。" : PUBLICATION_PERIOD_NOT_READY_TEXT;

  return (
    <div className="page-stack finance-page">
      <PageHeader className="finance-heading" title="单店分账" />
      <FilterBar>
        <SelectField
          disabled={!meta}
          label="账期"
          value={activeMonth}
          placeholder={activeMonth || undefined}
          onChange={(value) => { setMonth(value); setInvalidatedStatementKey(null); }}
          options={Array.from(new Set([activeMonth, currentEstimateMonth(), ...(meta?.statementMonths ?? [])])).map((value) => ({ value, label: value }))}
        />
        <FilterField label="门店">
          <SearchableStoreSelect
            disabled={!meta || (currentUser.role === "store" && storeOptions.length < 2)}
            value={activeStoreId}
            onChange={(value) => { setStoreId(value); setInvalidatedStatementKey(null); }}
            options={storeOptions.map((store) => ({ value: store.storeId, label: store.storeName }))}
          />
        </FilterField>
        <SelectField disabled={!meta} label="商品类型" value={activeProductType} onChange={(value) => setProductType(value)} options={Array.from(new Set(["all", ...(meta?.productTypes ?? []), activeProductType])).map((value) => ({ value, label: value === "all" ? "全部商品" : value }))} />
      </FilterBar>
      {activeMonth !== currentEstimateMonth() && <div><Button variant="secondary" size="sm" onClick={() => {
        setMonth(currentEstimateMonth()); setProductType("all"); setInvalidatedStatementKey(null);
      }}>查看本月分佣预估</Button></div>}
      <DailyCommissionPanel view="store" month={activeMonth} storeId={activeStoreId} productType={activeProductType}>
      <ResourceNotice analysis
        loading={metaResource.loading || settlementResource.loading || settlementResource.refreshing || billingResource.loading}
        fallbackReason={periodBlocked ? unavailableNotice : monthlyClose?.status === "partial" && view ? "本账期部分账单已发布，累计金额暂不可用。" : undefined}
        error={(periodBlocked ? undefined : settlementError ?? metaError) ?? billingError}
      />
      {monthlyClose?.status !== "partial" && availability?.monthlyReady && availability.cumulativeReady === false ? <ResourcePanel>本月数据已完整；累计数据{incompleteMonths ? `因 ${incompleteMonths} 尚未完成` : "尚未完成"}，暂不可用。</ResourcePanel> : null}

      <MetricStrip ariaLabel="分账指标" className="store-summary-metrics" columns={6}>
            <MetricCard label="销售金额" value={unavailableAmount ?? displayMetricCurrency(metrics?.salesAmountCent)} meta={periodBlocked ? undefined : displayMetricCount(metrics?.salesOrderCount, "笔订单")} />
            <MetricCard label="核销金额" value={unavailableAmount ?? displayMetricCurrency(metrics?.verifiedAmountCent)} meta={periodBlocked ? undefined : displayMetricCount(metrics?.verifiedOrderCount, "笔核销")} />
            <MetricCard label="当期推广服务费" value={unavailableAmount ?? displayMetricCurrency(metrics?.promotionNetFeeCent)} meta={metrics ? `${activeMonth} 单月 · 原始 ${formatCurrency(metrics.promotionOriginalFeeCent)} · 调整 ${formatCurrency(metrics.promotionAdjustmentFeeCent)}` : undefined} />
            <MetricCard label="累计推广服务费" value={unavailableAmount ?? displayCumulativeCurrency(cumulativeMetrics?.promotionNetFeeCent, cumulativeApplies)} meta={periodBlocked ? undefined : cumulativeApplies ? `${cumulativeStartMonth} 至 ${activeMonth} 正式账期累计` : `正式累计自 ${cumulativeStartMonth || "正式账期"} 起，所选月不参与累计`} />
            <MetricCard label="当期管理服务费" value={unavailableAmount ?? displayMetricCurrency(metrics?.managementNetFeeCent)} meta={metrics ? `${activeMonth} 单月 · 原始 ${formatCurrency(metrics.managementOriginalFeeCent)} · 调整 ${formatCurrency(metrics.managementAdjustmentFeeCent)}` : undefined} />
            <MetricCard label="累计管理服务费" value={unavailableAmount ?? displayCumulativeCurrency(cumulativeMetrics?.managementNetFeeCent, cumulativeApplies)} meta={periodBlocked ? undefined : cumulativeApplies ? `${cumulativeStartMonth} 至 ${activeMonth} 正式账期累计` : `正式累计自 ${cumulativeStartMonth || "正式账期"} 起，所选月不参与累计`} />
      </MetricStrip>

      <section className="content-section" aria-label="账单确认与异议">
            <div className="section-title">
              <div>
                <h2>当前账单确认</h2>
                {statement ? <p>账期 {statement.month} · 生成时间 {statement.createdAt ? formatDateTime(statement.createdAt) : "未知"}</p> : null}
                {statement?.firstVisibleAt && statement.confirmationDueAt ? (
                  <p>
                    版本 {statement.versionNo} · {formatDateTime(statement.firstVisibleAt)} 起可核对 · 最早 {formatDateTime(statement.confirmationDueAt)} 自动确认
                  </p>
                ) : null}
              </div>
              {statement?.promotionMonthlyBalance && statement.managementMonthlyBalance ? (
                <Button
                  loading={balanceDownload.busy}
                  onClick={() => balanceDownload.run(() => downloadStoreSettlementBalances(statement.statementId), "抵扣明细已下载。")}
                  variant="secondary"
                  size="sm"
                >下载抵扣明细</Button>
              ) : null}
            </div>
            <div className="store-finance-confirmation-grid">
              {FEE_DIRECTIONS.map((direction) => {
                const confirmation = direction === "PROMOTION" ? statement?.promotionConfirmation : statement?.managementConfirmation;
                const amount = direction === "PROMOTION" ? statement?.promotionConfirmableAmountCent : statement?.managementConfirmableAmountCent;
                const balance = direction === "PROMOTION" ? statement?.promotionMonthlyBalance : statement?.managementMonthlyBalance;
                const canConfirm = Boolean(statement?.isCurrent && amount !== undefined && !confirmation);
                return (
                  <article className="store-finance-direction-card" key={direction}>
                    <div>
                      <h3>{feeDirectionLabel(direction)}确认</h3>
                      <p className="store-finance-direction-card__status">{statement ? confirmationLabel(confirmation ?? null) : "尚未生成"}</p>
                      <strong>{amount === undefined ? "尚未生成" : formatCurrency(amount)}</strong>
                      {balance ? (
                        <p>
                          上期结转 {formatCurrency(balance.openingBalanceCent)} ·
                          抵扣后净额 {formatCurrency(balance.netDueCent)} ·
                          转下期余额 {formatCurrency(balance.closingBalanceCent)}
                        </p>
                      ) : null}
                    </div>
                    <div className="store-finance-direction-card__actions">
                      {confirmation ? <span className="status-badge status-badge--success">已确认</span> : (
                        <Button
                          disabled={!canConfirm || pendingDirection !== null}
                          loading={pendingDirection === direction}
                          onClick={() => { setConfirmationMessage(""); setConfirmationState("idle"); setConfirmationDirection(direction); }}
                          size="sm"
                          variant="primary"
                        >
                          {statement ? `确认${feeDirectionLabel(direction)}` : "尚未生成"}
                        </Button>
                      )}
                      {direction === "PROMOTION" && confirmation && statement ? (
                        <a className="ui-button ui-button--secondary ui-button--sm" href={`/settlement/invoice?storeId=${encodeURIComponent(activeStoreId)}&month=${encodeURIComponent(activeMonth)}`}>
                          进入推广费开票
                        </a>
                      ) : null}
                    </div>
                  </article>
                );
              })}
            </div>
            {balanceDownload.message ? <p role={balanceDownload.isError ? "alert" : "status"}>{balanceDownload.message}</p> : null}
            {confirmationMessage ? <p className="store-finance-action-message" role={confirmationState === "error" ? "alert" : "status"}>{confirmationMessage}</p> : null}
      </section>

      <section className="content-section store-finance-fee-details" aria-label="费用明细">
            <div className="section-title">
              <h2>费用明细</h2>
            </div>
            <div className="store-finance-fee-tabs" role="tablist" aria-label="费用明细类型">
              {FEE_DIRECTIONS.map((direction) => (
                <Button
                  aria-selected={activeFeeDirection === direction}
                  className={activeFeeDirection === direction ? "is-active" : ""}
                  key={direction}
                  onClick={() => setActiveFeeDirection(direction)}
                  role="tab"
                  size="sm"
                  type="button"
                  variant={activeFeeDirection === direction ? "primary" : "secondary"}
                >
                  {direction === "PROMOTION" ? "推广费明细" : "管理费明细"}
                </Button>
              ))}
            </div>
            <div className="store-finance-fee-tabpanel" role="tabpanel">
              <ResourceNotice loading={activeOrderResource.loading} error={activeOrderResource.error} />
              {activeOrderResource.loading ? <ResourcePanel>正在加载订单明细…</ResourcePanel> : activeOrderResource.error ? <ResourcePanel tone="error">订单明细读取失败，请稍后重试。</ResourcePanel> : monthlyClose && !feePublicationId ? <ResourcePanel>本账期费用明细尚未就绪。</ResourcePanel> : activeOrders.length ? <DataTable columns={orderColumns} rows={activeOrders} /> : <ResourcePanel>当前筛选下暂无订单明细。</ResourcePanel>}
            </div>
      </section>

      <section className="store-finance-dispute-entry" aria-label="账单异议">
            <span className="store-finance-dispute-entry__label">账单异议</span>
            <span className="store-finance-dispute-entry__empty">
              {statement?.isCurrent ? "如需核对账单，可发起异议" : "暂无可发起的账单异议"}
            </span>
            <Button disabled={!statement?.isCurrent} className="store-finance-dispute-entry__trigger" onClick={() => setDisputeConfirmationOpen(true)} size="sm" variant="text">
              发起账单异议
            </Button>
      </section>

      {!disputeOpen && disputeMessage ? <p role="status">{disputeMessage}</p> : null}

          {disputeResource.data?.data.list.length ? (
            <section className="content-section store-finance-dispute-list" aria-label="已提交账单异议">
              <div className="section-title"><h2>已提交账单异议</h2></div>
              <ul>
                {disputeResource.data.data.list.map((item) => <li key={item.disputeId}>{item.statementMonth} · {feeDirectionLabel(item.feeDirection)} · {item.status} · {formatCurrency(item.disputedAmountCent)}</li>)}
              </ul>
            </section>
          ) : null}

      <Dialog
            actions={<><Button disabled={pendingDirection !== null} onClick={() => setConfirmationDirection(null)} variant="secondary">返回查看</Button><Button loading={pendingDirection === confirmationDirection} onClick={() => void submitConfirmation()} variant="primary">确认提交</Button></>}
            closeDisabled={pendingDirection !== null}
            description="提交后将按当前账单版本确认对应费用方向，并立即刷新账单状态。"
            onClose={() => setConfirmationDirection(null)}
            open={confirmationDirection !== null}
            title={`确认${confirmationDirection ? feeDirectionLabel(confirmationDirection) : "账单"}`}
          >
            <p>请确认当前账单金额与费用方向无误后再提交。</p>
          </Dialog>

      <Dialog
            actions={<><Button onClick={() => setDisputeConfirmationOpen(false)} variant="secondary">取消</Button><Button onClick={() => { setDisputeConfirmationOpen(false); setDisputeOpen(true); }} variant="primary">确认发起</Button></>}
            description="异议入口默认收起，确认后再填写异议资料。"
            onClose={() => setDisputeConfirmationOpen(false)}
            open={disputeConfirmationOpen}
            title="确认发起账单异议"
          >
            <p>发起异议前请准备充分资料，是否发起？</p>
          </Dialog>

      <Dialog
            actions={<><Button disabled={disputeSubmitting} onClick={() => setDisputeOpen(false)} variant="secondary">取消</Button><Button disabled={!statement?.isCurrent || disputeSubmitting} loading={disputeSubmitting} onClick={() => void submitDispute()} variant="primary">提交异议并开始检测</Button></>}
            closeDisabled={disputeSubmitting}
            description="填写异议理由即可，无需附件；金额和订单将按当前账单版本校验。"
            onClose={() => setDisputeOpen(false)}
            open={disputeOpen}
            panelClassName="store-finance-dispute-dialog"
            title="发起账单异议"
          >
            <div className="store-finance-dispute-form">
              <SelectField label="异议类型" onChange={(value) => setDisputeType(value as StoreDisputeType)} options={DISPUTE_TYPES} value={disputeType} />
              <div className="finance-form-grid">
                <SelectField
                  label="费用方向"
                  onChange={(value) => setActiveFeeDirection(value as FeeDirection)}
                  options={FEE_DIRECTIONS.map((value) => ({
                    label: feeDirectionLabel(value),
                    value,
                  }))}
                  value={activeFeeDirection}
                />
                <label className="ui-field"><span className="ui-field__label">争议金额（元）</span><FieldInput inputMode="decimal" value={disputeAmount} onChange={(event) => setDisputeAmount(event.target.value)} placeholder="最多两位小数" /></label>
                <label className="ui-field"><span className="ui-field__label">联系人</span><FieldInput value={disputeContactName} onChange={(event) => setDisputeContactName(event.target.value)} /></label>
                <label className="ui-field"><span className="ui-field__label">手机号</span><FieldInput inputMode="numeric" maxLength={11} value={disputeContactPhone} onChange={(event) => setDisputeContactPhone(event.target.value.replace(/\D/g, ""))} /></label>
              </div>
              <label className="ui-field"><span className="ui-field__label">争议订单</span><FieldTextarea value={disputeOrders} onChange={(event) => setDisputeOrders(event.target.value)} placeholder="每行填写：订单号,争议金额(元)；仅一条时可只填订单号" /></label>
              <label className="ui-field"><span className="ui-field__label">问题说明</span><FieldTextarea value={disputeDescription} onChange={(event) => setDisputeDescription(event.target.value)} /></label>
              {disputeMessage ? <p className="store-finance-action-message" role="alert">{disputeMessage}</p> : null}
            </div>
          </Dialog>
      </DailyCommissionPanel>
    </div>
  );
}
