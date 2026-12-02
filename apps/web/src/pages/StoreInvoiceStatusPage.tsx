import { useState } from "react";
import {
  createPromotionInvoiceLifecycleEvent,
  fetchPromotionInvoiceDetail,
  fetchPromotionInvoiceReplacementCandidates,
  fetchSettlementFilterMeta,
  fetchStoreInvoiceStatus,
} from "../api/client";
import { Button } from "../components/Button";
import { StatusChip, type ChipTone } from "../components/Chips";
import { DataTable, type Column } from "../components/DataTable";
import { FieldInput } from "../components/FormControls";
import { MetricCard } from "../components/MetricCard";
import { ResourceNotice, ResourcePanel } from "../components/ResourceState";
import { TablePagination } from "../components/TablePagination";
import { MetricStrip, PageHeader, SectionCard } from "../components/layout";
import { useApiResource } from "../hooks/useApiResource";
import { initialStatementMonth } from "../utils/statementMonth";
import type {
  AdminUser,
  PromotionInvoiceDetail,
  PromotionInvoiceLifecycleEventType,
  PromotionInvoiceReplacementCandidate,
  StoreInvoiceDifferenceRow,
  StoreInvoiceStatusMetricData,
  StoreManagementInvoiceStatusRow,
  StorePromotionInvoiceStatusRow,
} from "../types/dashboard";
import { formatCurrency, formatDateTime } from "../utils/format";
import { apiErrorText } from "../utils/apiErrors";
import { displayFinanceInvoiceStatus } from "../utils/userFacingLabels";

interface StoreInvoiceStatusPageProps {
  currentUser: AdminUser;
  searchParams: URLSearchParams;
}

const INVOICE_PAGE_SIZE = 20;
const REPLACEMENT_CONTEXT_STORAGE_PREFIX = "dydata19-promotion-replacement";

interface ReplacementContext {
  storeId: string;
  invoiceId: string;
  invoiceNumber: string;
  eventType: PromotionInvoiceLifecycleEventType;
  reason: string;
  releasedStatementMonths: string[];
}

const displayAmount = (metrics: StoreInvoiceStatusMetricData | null | undefined, key: keyof StoreInvoiceStatusMetricData) =>
  metrics?.hasData ? formatCurrency(metrics[key] as number) : "暂无数据";

function displayPromotionInvoiceRecordStatus(status: string): string {
  switch (status) {
    case "SUBMITTED_PENDING_FACTORY_REVIEW":
      return "已登记";
    case "APPROVED_SETTLED":
      return "已结算";
    case "REJECTED_REUPLOAD":
      return "已退回";
    default:
      return "暂无数据";
  }
}

export function StoreInvoiceStatusPage({ currentUser, searchParams }: StoreInvoiceStatusPageProps) {
  const initialInvoiceNumber = searchParams.get("invoiceNumber") ?? "";
  const [invoiceNumberInput, setInvoiceNumberInput] = useState(initialInvoiceNumber);
  const [invoiceNumberQuery, setInvoiceNumberQuery] = useState(initialInvoiceNumber);
  const [invoiceSearchMessage, setInvoiceSearchMessage] = useState("");
  const [selectedInvoiceId, setSelectedInvoiceId] = useState<string | null>(null);
  const [invoicePage, setInvoicePage] = useState(1);
  const [lifecycleInvoiceId, setLifecycleInvoiceId] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState("");

  const metaResource = useApiResource(fetchSettlementFilterMeta, []);
  const meta = metaResource.data?.data;
  const requestedStoreId = searchParams.get("storeId") ?? searchParams.get("store_id") ?? "";
  const activeStoreId = currentUser.role === "store"
    ? (currentUser.store_ids.includes(requestedStoreId) ? requestedStoreId : currentUser.store_ids[0] || "")
    : requestedStoreId || currentUser.store_ids[0] || meta?.stores[0]?.storeId || "";
  const activeMonth = initialStatementMonth(searchParams);
  const normalizedInvoiceNumber = invoiceNumberQuery.trim();
  // An exact invoice-number query must search every authorized period; the
  // month filter is only sent for ordinary period browsing.
  const invoiceSearchMonth = normalizedInvoiceNumber ? undefined : activeMonth;
  const invoiceResource = useApiResource(
    () => fetchStoreInvoiceStatus({
      storeId: activeStoreId,
      month: invoiceSearchMonth,
      invoiceNumber: normalizedInvoiceNumber || undefined,
      page: invoicePage,
      pageSize: INVOICE_PAGE_SIZE,
    }),
    [activeStoreId, invoiceSearchMonth, normalizedInvoiceNumber, invoicePage],
    { enabled: Boolean(meta && activeStoreId) },
  );
  const detailResource = useApiResource(
    () => fetchPromotionInvoiceDetail(selectedInvoiceId ?? ""),
    [selectedInvoiceId],
    { enabled: Boolean(selectedInvoiceId) },
  );
  const replacementCandidateResource = useApiResource(
    () => fetchPromotionInvoiceReplacementCandidates(activeStoreId),
    [activeStoreId],
    { enabled: Boolean(meta && activeStoreId), clearOnReload: true },
  );
  const data = invoiceResource.data?.data;
  const metrics = data?.metrics;
  const promotionInvoices = data?.promotionInvoices ?? [];
  const managementInvoices = data?.managementInvoices ?? [];
  const differenceLedger = data?.differenceLedger ?? [];
  const replacementCandidates = (replacementCandidateResource.data?.data.list ?? []).filter(
    (candidate) => !normalizedInvoiceNumber || candidate.invoice.invoiceNumber === normalizedInvoiceNumber,
  );
  const replacementCandidateError = replacementCandidateResource.rawError
    ? apiErrorText(replacementCandidateResource.rawError, "待重新开票记录加载失败，请刷新后重试。")
    : replacementCandidateResource.error;
  const replacementCandidatesLoading = replacementCandidateResource.loading || replacementCandidateResource.refreshing;
  const metaError = metaResource.rawError ? apiErrorText(metaResource.rawError, "筛选条件暂不可用，请稍后重试。") : metaResource.error;
  const invoiceError = invoiceResource.rawError ? apiErrorText(invoiceResource.rawError, "发票状态暂不可用，请稍后重试。", { 403: "当前账号没有查看该门店发票的权限。", 422: "发票状态筛选条件不合法，请重新选择。" }) : invoiceResource.error;

  const applyInvoiceSearch = () => {
    const normalized = invoiceNumberInput.trim();
    if (normalized && !/^\d{20}$/.test(normalized)) {
      setInvoiceSearchMessage("请输入完整的 20 位数电专票号码。");
      return;
    }
    setInvoiceSearchMessage("");
    setInvoiceNumberQuery(normalized);
    setInvoicePage(1);
    setSelectedInvoiceId(null);
  };

  const replacementContextStorageKey = `${REPLACEMENT_CONTEXT_STORAGE_PREFIX}:${
    currentUser.user_id ?? currentUser.username
  }`;

  const openReplacement = (context: ReplacementContext) => {
    window.sessionStorage.setItem(
      replacementContextStorageKey,
      JSON.stringify(context),
    );
    window.location.assign(
      `/settlement/invoice?storeId=${encodeURIComponent(context.storeId)}`,
    );
  };

  const resumeReplacementCandidate = (
    candidate: PromotionInvoiceReplacementCandidate,
  ) => {
    openReplacement({
      storeId: candidate.invoice.storeId,
      invoiceId: candidate.invoice.invoiceId,
      invoiceNumber: candidate.invoice.invoiceNumber,
      eventType: candidate.lifecycleEvent.eventType,
      reason: candidate.lifecycleEvent.reason,
      releasedStatementMonths: candidate.releasedStatementMonths,
    });
  };

  const handleLifecycleEvent = async (
    invoice: StorePromotionInvoiceStatusRow,
    eventType: PromotionInvoiceLifecycleEventType,
  ) => {
    const actionLabel = eventType === "RED_FLUSHED" ? "红冲" : "作废";
    const reason = window.prompt(`请输入系统外${actionLabel}原因`);
    if (!reason?.trim()) return;
    if (!window.confirm(`确认该发票已在系统外完成${actionLabel}？系统只登记事实并释放全部账期。`)) {
      return;
    }
    setLifecycleInvoiceId(invoice.invoiceId);
    setActionMessage("");
    try {
      const result = await createPromotionInvoiceLifecycleEvent(
        invoice.invoiceId,
        {
          eventType,
          reason: reason.trim(),
          readVersion: invoice.versionNo,
        },
        crypto.randomUUID(),
      );
      const context: ReplacementContext = {
        storeId: invoice.storeId,
        invoiceId: invoice.invoiceId,
        invoiceNumber: invoice.invoiceNumber,
        eventType,
        reason: reason.trim(),
        releasedStatementMonths: result.data.releasedStatementMonths,
      };
      setActionMessage(`已登记系统外${actionLabel}事实；必须使用新发票号码覆盖账期后重新开票。`);
      openReplacement(context);
    } catch (error) {
      setActionMessage(apiErrorText(error, `${actionLabel}登记失败，请刷新后重试。`));
    } finally {
      setLifecycleInvoiceId(null);
    }
  };

  const invoiceStatusTone = (status: string): ChipTone => {
    if (status === "APPROVED_SETTLED") return "success";
    if (status === "REJECTED_REUPLOAD") return "danger";
    return "info";
  };

  const promotionColumns: Column<StorePromotionInvoiceStatusRow>[] = [
    { key: "month", title: "账期", nowrap: true, render: (row) => row.statementMonth },
    { key: "number", title: "发票号码", align: "left", mono: true, nowrap: true, minWidth: 210, render: (row) => row.invoiceNumber },
    { key: "invoiceStatus", title: "发票状态", nowrap: true, render: (row) => <StatusChip tone={invoiceStatusTone(row.status)}>{displayPromotionInvoiceRecordStatus(row.status)}</StatusChip> },
    { key: "review", title: "审核结果", nowrap: true, minWidth: 180, render: (row) => <StatusChip tone={invoiceStatusTone(row.status)}>{displayFinanceInvoiceStatus(row.status)}</StatusChip> },
    { key: "reason", title: "原因", align: "left", minWidth: 180, render: (row) => row.rejectionReason ?? "暂无数据" },
    { key: "settlement", title: "结算归属", nowrap: true, render: (row) => row.settlementBatchMonth || "暂无数据" },
    { key: "action", title: "操作", nowrap: true, render: (row) => <Button onClick={() => setSelectedInvoiceId(row.invoiceId)} size="sm" variant={selectedInvoiceId === row.invoiceId ? "soft" : "secondary"}>查看详情</Button> },
  ];
  const replacementColumns: Column<PromotionInvoiceReplacementCandidate>[] = [
    { key: "number", title: "原发票号码", align: "left", mono: true, nowrap: true, minWidth: 210, render: (row) => row.invoice.invoiceNumber },
    { key: "event", title: "已登记事实", nowrap: true, render: (row) => <StatusChip tone="warning">{row.lifecycleEvent.eventType === "RED_FLUSHED" ? "红冲" : "作废"}</StatusChip> },
    { key: "months", title: "释放账期", nowrap: true, render: (row) => row.releasedStatementMonths.join("、") },
    { key: "action", title: "操作", nowrap: true, render: (row) => <Button aria-label={`重新开票 ${row.invoice.invoiceNumber}`} onClick={() => resumeReplacementCandidate(row)} size="sm" variant="primary">重新开票</Button> },
  ];
  const managementColumns: Column<StoreManagementInvoiceStatusRow>[] = [
    { key: "service", title: "服务名称", align: "left", nowrap: true, render: () => "管理服务费" },
    { key: "month", title: "账期", nowrap: true, render: (row) => row.statementMonth },
    { key: "number", title: "发票号码", align: "left", mono: true, nowrap: true, minWidth: 210, render: (row) => row.invoiceNumber },
    { key: "date", title: "开票日期", nowrap: true, render: (row) => row.invoiceDate || "暂无数据" },
    { key: "status", title: "发票状态", nowrap: true, minWidth: 150, render: (row) => <StatusChip tone={invoiceStatusTone(row.status)}>{displayFinanceInvoiceStatus(row.status)}</StatusChip> },
  ];
  const differenceColumns: Column<StoreInvoiceDifferenceRow>[] = [
    { key: "source", title: "来源账期", nowrap: true, render: (row) => row.sourceStatementMonth },
    { key: "reason", title: "差额原因", align: "left", render: (row) => row.reason },
    { key: "amount", title: "差额金额", align: "right", numeric: true, render: (row) => formatCurrency(row.differenceAmountCent) },
    { key: "target", title: "目标账期", nowrap: true, render: (row) => row.targetStatementMonth },
  ];
  const detail = detailResource.data?.data as PromotionInvoiceDetail | undefined;
  const latestStatus = detail?.statusEvents[detail.statusEvents.length - 1];
  const selectedRow = selectedInvoiceId
    ? promotionInvoices.find((row) => row.invoiceId === selectedInvoiceId)
    : undefined;

  return (
    <div className="page-stack finance-page">
      <PageHeader className="finance-heading" eyebrow="门店结算" title="发票状态查看" />
      <form className="store-finance-invoice-search" onSubmit={(event) => { event.preventDefault(); applyInvoiceSearch(); }}>
        <label className="ui-field">
          <span className="ui-field__label">发票号码</span>
          <FieldInput inputMode="numeric" maxLength={20} onChange={(event) => setInvoiceNumberInput(event.target.value.replace(/\D/g, ""))} placeholder="输入完整发票号码" value={invoiceNumberInput} />
        </label>
        <Button type="submit" variant="secondary">服务端精确查询</Button>
      </form>
      {invoiceSearchMessage ? <p className="store-finance-action-message" role="alert">{invoiceSearchMessage}</p> : null}
      <ResourceNotice error={metaError ?? invoiceError} loading={metaResource.loading || invoiceResource.loading} />

      <MetricStrip ariaLabel="发票汇总" className="store-summary-metrics" columns={5}>
        <MetricCard label="账单总额" value={displayAmount(metrics, "statementTotalCent")} />
        <MetricCard label="已确认金额" value={displayAmount(metrics, "confirmedAmountCent")} />
        <MetricCard label="已开票金额" value={displayAmount(metrics, "issuedAmountCent")} />
        <MetricCard label="审核通过/已结算金额" value={displayAmount(metrics, "approvedAmountCent")} />
        <MetricCard label="待开票金额" value={displayAmount(metrics, "pendingInvoiceAmountCent")} />
      </MetricStrip>

      <SectionCard className="content-section" description="发票号码在服务端跨授权账期精确查询后分页。" title="推广发票记录">
        <DataTable columns={promotionColumns} emptyText="暂无数据" rows={promotionInvoices} state={invoiceResource.loading ? "loading" : invoiceError ? "error" : "ready"} />
        {data ? <TablePagination loading={invoiceResource.loading} onPageChange={(nextPage) => { setInvoicePage(nextPage); setSelectedInvoiceId(null); }} page={data.page} pageSize={data.pageSize} rowsOnPage={promotionInvoices.length} total={data.promotionTotal} totalPages={Math.max(1, Math.ceil(data.promotionTotal / data.pageSize))} /> : null}
      </SectionCard>
      {replacementCandidates.length > 0 || replacementCandidateError || replacementCandidatesLoading ? <SectionCard ariaLabel="待重新开票" className="content-section" description="此门店已登记红冲或作废、尚未完成替换的发票。重新开票将恢复原发票释放的全部账期。" title="待重新开票">
        <ResourceNotice error={replacementCandidateError} loading={replacementCandidatesLoading} />
        <DataTable columns={replacementColumns} emptyText="暂无待重新开票记录" rows={replacementCandidates} state={replacementCandidatesLoading ? "loading" : replacementCandidateError ? "error" : "ready"} />
      </SectionCard> : null}
      <SectionCard className="content-section" description="无正式记录时显示暂无数据。" title="管理服务费发票信息">
        <DataTable columns={managementColumns} emptyText="暂无数据" rows={managementInvoices} state={invoiceResource.loading ? "loading" : invoiceError ? "error" : "ready"} />
      </SectionCard>
      <SectionCard className="content-section" description="仅展示正式接口返回的管理服务费结转抵扣记录。" title="差额台账">
        <DataTable columns={differenceColumns} emptyText="暂无数据" rows={differenceLedger} state={invoiceResource.loading ? "loading" : invoiceError ? "error" : "ready"} />
      </SectionCard>
      {selectedInvoiceId ? <section className="content-section store-finance-status-detail" aria-label="发票审核详情">
        <div className="section-title"><div><h2>审核详情</h2><p>发票状态事件和账期分配来自真实接口。</p></div></div>
        {detailResource.loading ? <ResourcePanel>正在加载发票详情…</ResourcePanel> : !detail ? <ResourcePanel>暂无数据</ResourcePanel> : <>
          <div className="store-finance-status-detail__grid"><dl><div><dt>发票号码</dt><dd>{detail.invoiceNumber}</dd></div><div><dt>审核状态</dt><dd>{displayFinanceInvoiceStatus(detail.status)}</dd></div><div><dt>发票金额</dt><dd>{formatCurrency(detail.invoiceAmountCent)}</dd></div><div><dt>登记时间</dt><dd>{formatDateTime(detail.registeredAt)}</dd></div><div><dt>最近回传</dt><dd>{latestStatus ? formatDateTime(latestStatus.occurredAt) : "暂无数据"}</dd></div><div><dt>审核原因</dt><dd>{detail.status === "REJECTED_REUPLOAD" ? (latestStatus?.resultReason ?? selectedRow?.rejectionReason ?? "暂无数据") : "当前状态无需补充审核原因"}</dd></div></dl><div><h3>结算账期分配</h3>{detail.allocations.length ? <ul>{detail.allocations.map((allocation) => <li key={allocation.allocationId}>{allocation.statementMonth} · {formatCurrency(allocation.allocatedAmountCent)} · 结算归属月 {allocation.settlementBatchMonth}</li>)}</ul> : <p>暂无数据</p>}</div></div>
          {detail.status === "REJECTED_REUPLOAD" ? <div className="store-finance-status-detail__actions">
            <Button disabled={lifecycleInvoiceId === detail.invoiceId} loading={lifecycleInvoiceId === detail.invoiceId} onClick={() => selectedRow && void handleLifecycleEvent(selectedRow, "RED_FLUSHED")} size="sm" variant="secondary">登记红冲</Button>
            <Button disabled={lifecycleInvoiceId === detail.invoiceId} loading={lifecycleInvoiceId === detail.invoiceId} onClick={() => selectedRow && void handleLifecycleEvent(selectedRow, "VOIDED")} size="sm" variant="secondary">登记作废</Button>
          </div> : null}
        </>}
      </section> : null}
      {actionMessage ? <p role="status">{actionMessage}</p> : null}
    </div>
  );
}
