import { DailyCommissionPanel } from "../components/DailyCommissionPanel";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  ApiRequestError,
  correctManagementInvoice,
  downloadFinanceImportTemplate,
  downloadFinanceInvoices,
  exportRegisteredFees,
  fetchRegisteredFees,
  type RegisteredFeeRow,
  fetchFinanceInvoices,
  fetchCurrentManagementInvoice,
  fetchFinanceSummary,
} from "../api/client";
import { Button } from "../components/Button";
import { StatusChip, type ChipTone } from "../components/Chips";
import { DataTable, type Column } from "../components/DataTable";
import { FinanceImportActionPanel } from "../components/FinanceImportActionPanel";
import { SelectField, TextField } from "../components/FormControls";
import { InternalMonthlyTrialPanel } from "../components/InternalMonthlyTrialPanel";
import { MetricCard } from "../components/MetricCard";
import { MetricStrip, PageHeader, SectionCard } from "../components/layout";
import { ResourceNotice } from "../components/ResourceState";
import { Tabs } from "../components/SelectionControls";
import { TablePagination } from "../components/TablePagination";
import { usePublishedResource } from "../hooks/usePublishedResource";
import { useApiResource } from "../hooks/useApiResource";
import type {
  BillingMetricScope,
  AdminUser,
  FeeDirection,
  FinanceInvoiceRow,
} from "../types/dashboard";
import { formatCurrency, formatDateTime } from "../utils/format";
import { userFacingError } from "../utils/userFacingError";
import { isPublicationPeriodNotReady, PUBLICATION_PERIOD_NOT_READY_TEXT } from "../utils/apiErrors";
import { displayFinanceInvoiceStatus, displayFinanceProcessingStatus } from "../utils/userFacingLabels";
import {
  initialStatementMonth,
  previousShanghaiStatementMonth,
  replaceStatementMonthInUrl,
} from "../utils/statementMonth";
import { FinanceSubmittedPromotionInvoices, promotionInvoiceStatusOptions } from "./FinanceSubmittedPromotionInvoices";

interface FinanceFeePageProps {
  currentUser: AdminUser;
  feeDirection: FeeDirection;
  searchParams: URLSearchParams;
}

type CorrectionDraft = {
  row: FinanceInvoiceRow;
  readVersion: number;
  invoiceNumber: string;
  invoiceDate: string;
  invoiceAmountCent: string;
  deductionDate: string;
  deductionAmountCent: string;
  changeReason: string;
  idempotencyKey: string;
};

function currencyMetric(value: number | undefined): string {
  return typeof value === "number" ? formatCurrency(value) : "—";
}

function financeInvoiceStatusLabel(status: string, direction: FeeDirection): string {
  if (direction === "MANAGEMENT") {
    return ({
      PENDING_INVOICE: "待开票",
      APPROVED_SETTLED: "已开票 / 已扣款",
      REJECTED_REUPLOAD: "待重新导入",
    } as Record<string, string>)[status] ?? "未知发票 / 扣款状态";
  }
  return displayFinanceInvoiceStatus(status);
}

function processingStatusLabel(row: FinanceInvoiceRow): string {
  return displayFinanceProcessingStatus(row.processingStatus);
}

function processingStatusTone(status: string | undefined): ChipTone {
  if (status === "SUBMITTED" || status === "COMPLETED") return "info";
  if (status === "REJECTED" || status === "ACTION_REQUIRED") return "danger";
  return "neutral";
}

function invoiceStatusTone(status: string): ChipTone {
  if (status === "APPROVED_SETTLED") return "success";
  if (status === "REJECTED_REUPLOAD") return "danger";
  if (status === "PENDING_INVOICE") return "warning";
  return "info";
}

function managementCorrectionValidationError(correction: CorrectionDraft): string {
  if (!/^\d{20}$/.test(correction.invoiceNumber.trim())) {
    return "发票号码必须为 20 位数字。";
  }
  if (
    !/^\d{4}-\d{2}-\d{2}$/.test(correction.invoiceDate)
    || !/^\d{4}-\d{2}-\d{2}$/.test(correction.deductionDate)
  ) {
    return "发票日期和厂家扣款日期必须完整填写。";
  }
  const invoiceAmountCent = Number(correction.invoiceAmountCent);
  const deductionAmountCent = Number(correction.deductionAmountCent);
  if (
    !Number.isInteger(invoiceAmountCent)
    || invoiceAmountCent <= 0
    || !Number.isInteger(deductionAmountCent)
    || deductionAmountCent <= 0
    || invoiceAmountCent !== deductionAmountCent
  ) {
    return "发票金额与厂家扣款金额必须为相同的正整数分。";
  }
  const reason = correction.changeReason.trim();
  if (!reason) return "更正原因必填。";
  if (reason.length > 1000) return "更正原因不得超过 1000 字。";
  return "";
}

function navigateTo(href: string) {
  window.history.pushState(null, "", href);
  window.dispatchEvent(new PopStateEvent("popstate"));
  window.scrollTo({ top: 0, behavior: "smooth" });
}

export function FinanceFeePage({ currentUser, feeDirection, searchParams }: FinanceFeePageProps) {
  const [view, setView] = useState<"submitted" | "billing">(
    searchParams.get("view") === "submitted" ? "submitted" : "billing",
  );
  const [openFactoryImport, setOpenFactoryImport] = useState(false);
  if (feeDirection === "MANAGEMENT") {
    return <FinanceBillingWorkspace currentUser={currentUser} feeDirection={feeDirection} searchParams={searchParams} />;
  }
  const changeView = (next: typeof view, showImport = false) => {
    const url = new URL(window.location.href);
    url.searchParams.set("view", next);
    window.history.replaceState(window.history.state, "", url);
    setOpenFactoryImport(showImport);
    setView(next);
  };
  const viewSwitcher = <Tabs ariaLabel="推广服务费视图" value={view} onChange={changeView} options={[
    { value: "billing", label: "正式账单" },
    { value: "submitted", label: "门店提交发票" },
  ]} />;
  if (view === "billing") {
    return <FinanceBillingWorkspace currentUser={currentUser} feeDirection={feeDirection}
      searchParams={new URLSearchParams(window.location.search)} viewSwitcher={viewSwitcher} initiallyShowImport={openFactoryImport} />;
  }
  return (
    <div className="page-stack finance-page">
      <section className="page-heading finance-heading">
        <div><h1>推广服务费</h1></div>
        <div className="finance-heading__actions">
          <Button onClick={() => changeView("billing", true)} variant="primary">导入推广服务费厂家信息</Button>
        </div>
      </section>
      {viewSwitcher}
      <FinanceSubmittedPromotionInvoices />
    </div>
  );
}

function FinanceBillingWorkspace({
  currentUser, feeDirection, searchParams, viewSwitcher, initiallyShowImport = false,
}: FinanceFeePageProps & { viewSwitcher?: ReactNode; initiallyShowImport?: boolean }) {
  const [month, setMonth] = useState(() => initialStatementMonth(searchParams));
  const [search, setSearch] = useState(searchParams.get("q") ?? "");
  const [invoiceStatus, setInvoiceStatus] = useState(searchParams.get("invoiceStatus") ?? "");
  const [metricScope, setMetricScope] = useState<BillingMetricScope>("MONTH");
  const [showImport, setShowImport] = useState(initiallyShowImport);
  const [showHistory, setShowHistory] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [notice, setNotice] = useState("");
  const [noticeIsError, setNoticeIsError] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);
  const correctionRead = useRef(0);
  const [correctionReady, setCorrectionReady] = useState(false);
  const [correctionTarget, setCorrectionTarget] = useState<Pick<FinanceInvoiceRow, "storeId" | "statementMonth"> | null>(null);
  const [correction, setCorrection] = useState<CorrectionDraft | null>(null);
  const [correctionState, setCorrectionState] = useState<"idle" | "reading" | "loading" | "success" | "error" | "conflict">("idle");
  const [correctionMessage, setCorrectionMessage] = useState("");
  const correctionValidationError = correction
    ? managementCorrectionValidationError(correction)
    : "";
  const canSubmitCorrection = Boolean(
    correctionReady && correction && !correctionValidationError && !["loading", "reading", "conflict"].includes(correctionState),
  );
  const title = feeDirection === "PROMOTION" ? "推广服务费" : "管理服务费";
  const importType = feeDirection === "PROMOTION"
    ? "PROMOTION_FACTORY_RESULT"
    : "MANAGEMENT_FACTORY_RESULT";

  const commonQuery = {
    month,
    feeDirection,
    metricScope,
    q: search.trim() || undefined,
    invoiceStatus: invoiceStatus || undefined,
  };
  // 列表与导出必须共用同一个完整筛选对象，保证导出行集与页面所见一致；
  // 推广方向没有历史版本开关，includeHistory 恒为 false。
  const invoiceQuery = {
    ...commonQuery,
    includeHistory: feeDirection === "MANAGEMENT" && showHistory,
  };
  const [originalMonth, setOriginalMonth] = useState(initiallyShowImport || invoiceStatus ? month : "");
  const historical = ["2026-08", "2026-09", "2026-10", "2026-11"].includes(month);
  const preferRegister = historical && originalMonth !== month;
  const registerQuery = { month, feeDirection, metricScope, q: search.trim() || undefined };
  const registerResource = useApiResource(
    () => fetchRegisteredFees({ ...registerQuery, page, pageSize }),
    [month, feeDirection, metricScope, search, page, pageSize],
    { enabled: preferRegister, clearOnReload: true },
  );
  const result = registerResource.data?.data;
  const useRegister = preferRegister && result?.available !== false;
  const registered = result?.available && result.month === month && result.feeDirection === feeDirection
    && result.metricScope === metricScope && result.page === page && result.pageSize === pageSize
    && (result.source !== "STORE_HISTORY" || result.q === search.trim()) ? result : undefined;
  const financeResource = usePublishedResource(async (publication_id) => {
    const summary = await fetchFinanceSummary({ ...commonQuery, publication_id });
    const id = summary.meta.publication?.id;
    const invoices = await fetchFinanceInvoices({ ...invoiceQuery, page, pageSize, publication_id: id });
    if (id && invoices.meta.publication?.id !== id) throw new Error("财务汇总与列表版本不一致，请刷新后重试。");
    return { ...summary, data: { summary: summary.data, invoices: invoices.data } };
  }, [month, feeDirection, metricScope, search, invoiceStatus, showHistory, page, pageSize], { enabled: !useRegister });
  const summaryResource = { ...financeResource, data: financeResource.data ? { ...financeResource.data, data: financeResource.data.data.summary } : undefined };
  const invoiceResource = { ...financeResource, data: financeResource.data ? { ...financeResource.data, data: financeResource.data.data.invoices } : undefined };
  const metrics = summaryResource.data?.data.metrics;
  const rows = invoiceResource.data?.data.list ?? [];
  const resourceBusy = summaryResource.loading
    || summaryResource.refreshing
    || invoiceResource.loading
    || invoiceResource.refreshing;
  const invoices = invoiceResource.data?.data;
  const pageCount = Math.max(1, Math.ceil((invoices?.total ?? 0) / pageSize));
  const periodBlocked = isPublicationPeriodNotReady(financeResource.rawError);
  const periodUnavailableText = metricScope === "CUMULATIVE"
    ? "累计金额暂不可用，可切换为单月查看。"
    : PUBLICATION_PERIOD_NOT_READY_TEXT;

  useEffect(() => {
    setPage(1);
    closeCorrection();
  }, [month, feeDirection, metricScope, search, invoiceStatus, showHistory, pageSize]);

  useEffect(() => {
    if (invoices && !resourceBusy && !financeResource.error && page > pageCount) setPage(pageCount);
  }, [invoices, resourceBusy, financeResource.error, page, pageCount]);

  const clearCorrectionAuthorization = useCallback((status: number) => {
    correctionRead.current += 1;
    setCorrectionReady(false);
    setCorrection(null);
    setCorrectionState("error");
    setCorrectionMessage(status === 401
      ? "登录状态已失效，旧表单已清除，请重新登录。"
      : "当前账号没有更正此记录的权限，旧表单已清除。请关闭面板或重新读取当前记录。");
  }, []);

  useEffect(() => {
    const error = financeResource.rawError;
    if (error instanceof ApiRequestError && [401, 403].includes(error.status)) {
      clearCorrectionAuthorization(error.status);
    }
  }, [financeResource.rawError, clearCorrectionAuthorization]);

  const openCorrection = async (target: Pick<FinanceInvoiceRow, "storeId" | "statementMonth">, preserveDraft = false) => {
    if (feeDirection !== "MANAGEMENT" || !target.storeId || !target.statementMonth) return;
    const request = ++correctionRead.current;
    if (!preserveDraft) setCorrection(null);
    setCorrectionReady(false);
    setCorrectionTarget({ storeId: target.storeId, statementMonth: target.statementMonth });
    setCorrectionState("reading");
    setCorrectionMessage("正在读取当前记录；重新读取会用当前值替换表单内容。");
    try {
      const { data: row } = await fetchCurrentManagementInvoice(target.storeId, target.statementMonth);
      if (request !== correctionRead.current) return;
      if (!row.invoiceId || !row.isCurrent || !row.invoiceNumber || !row.invoiceDate
        || row.invoiceAmountCent == null || row.versionNo == null) {
        throw new Error("当前记录不完整，暂不能更正。");
      }
      setCorrection({ row, readVersion: row.versionNo, invoiceNumber: row.invoiceNumber,
        invoiceDate: row.invoiceDate, invoiceAmountCent: String(row.invoiceAmountCent),
        deductionDate: row.factoryDeductionDate ?? row.invoiceDate,
        deductionAmountCent: String(row.factoryDeductionAmountCent ?? row.invoiceAmountCent),
        changeReason: "", idempotencyKey: crypto.randomUUID() });
      setCorrectionReady(true);
      setCorrectionState("idle");
      setCorrectionMessage("已读取实时当前记录。提交时校验版本；分析汇总和列表仍展示已发布版本。");
    } catch (error) {
      if (request !== correctionRead.current) return;
      if (error instanceof ApiRequestError && [401, 403].includes(error.status)) {
        clearCorrectionAuthorization(error.status);
        return;
      }
      setCorrectionState("error");
      setCorrectionMessage(userFacingError(error, "当前记录读取失败，请重试或关闭。"));
    }
  };

  const closeCorrection = () => {
    correctionRead.current += 1;
    setCorrectionReady(false);
    setCorrectionTarget(null);
    setCorrection(null);
  };

  const updateCorrection = (updates: Partial<Omit<CorrectionDraft, "row" | "readVersion" | "idempotencyKey">>) => {
    setCorrection((current) => current ? {
      ...current,
      ...updates,
      idempotencyKey: crypto.randomUUID(),
    } : current);
  };

  const promotionColumns: Column<FinanceInvoiceRow>[] = [
    { key: "processing", title: "办理状态", nowrap: true, render: (row) => <StatusChip tone={processingStatusTone(row.processingStatus)}>{processingStatusLabel(row)}</StatusChip> },
    { key: "store", title: "门店", align: "left", minWidth: 210, sticky: true, render: (row) => <span><strong>{row.storeName ?? row.storeId}</strong><br /><small>{row.storeId}</small></span> },
    { key: "sap", title: "有效 SAP", align: "left", mono: true, nowrap: true, minWidth: 130, render: (row) => row.effectiveSapCode ?? "—" },
    { key: "month", title: "账期", nowrap: true, render: (row) => row.statementMonth },
    { key: "total", title: "推广费总额", align: "right", numeric: true, render: (row) => formatCurrency(row.statementAmountCent) },
    { key: "number", title: "数电专票号码", align: "left", mono: true, nowrap: true, minWidth: 210, render: (row) => row.invoiceNumber ?? "—" },
    { key: "submitted", title: "提交成功时间", nowrap: true, minWidth: 170, render: (row) => row.registeredAt ? formatDateTime(row.registeredAt) : "—" },
    { key: "settlementMonth", title: "结算办理月", nowrap: true, render: (row) => row.settlementProcessingMonth ?? "—" },
    { key: "status", title: "发票审核状态", nowrap: true, minWidth: 170, render: (row) => row.processingStatus === "NOT_INVOICEABLE" ? "—" : <StatusChip tone={invoiceStatusTone(row.status)}>{financeInvoiceStatusLabel(row.status, feeDirection)}</StatusChip> },
    { key: "reason", title: "审核原因", align: "left", minWidth: 220, render: (row) => row.rejectionReason ?? "—" },
  ];
  const managementColumns: Column<FinanceInvoiceRow>[] = [
    { key: "processing", title: "办理状态", nowrap: true, render: (row) => <StatusChip tone={processingStatusTone(row.processingStatus)}>{processingStatusLabel(row)}</StatusChip> },
    { key: "store", title: "门店", align: "left", minWidth: 210, sticky: true, render: (row) => <span><strong>{row.storeName ?? row.storeId}</strong><br /><small>{row.storeId}</small></span> },
    { key: "sap", title: "有效 SAP", align: "left", mono: true, nowrap: true, minWidth: 130, render: (row) => row.effectiveSapCode ?? "—" },
    { key: "month", title: "账期", nowrap: true, render: (row) => row.statementMonth },
    { key: "total", title: "管理费总额", align: "right", numeric: true, render: (row) => formatCurrency(row.statementAmountCent) },
    { key: "number", title: "发票号码", align: "left", mono: true, nowrap: true, minWidth: 210, render: (row) => row.invoiceNumber ?? "—" },
    { key: "amount", title: "发票金额", align: "right", numeric: true, render: (row) => typeof row.invoiceAmountCent === "number" ? formatCurrency(row.invoiceAmountCent) : "—" },
    { key: "date", title: "开票时间", nowrap: true, minWidth: 160, render: (row) => row.invoiceDate ?? "—" },
    { key: "status", title: "状态", nowrap: true, minWidth: 160, render: (row) => row.processingStatus === "NOT_INVOICEABLE" ? "—" : <StatusChip tone={invoiceStatusTone(row.status)}>{financeInvoiceStatusLabel(row.status, feeDirection)}</StatusChip> },
  ];

  const handleTemplateDownload = async () => {
    setDownloadBusy(true);
    setNotice("");
    setNoticeIsError(false);
    try {
      await downloadFinanceImportTemplate(importType);
      setNotice("中文模板已下载；请在“数据导入”表填写，“填写示例”和说明表不参与导入。");
    } catch (error) {
      setNoticeIsError(true);
      setNotice(userFacingError(error, "模板下载失败，请稍后重试。"));
    } finally {
      setDownloadBusy(false);
    }
  };

  // The month control is the one filter the operator expects to survive a
  // refresh or a shared link, so it also updates the address bar. Local state
  // stays authoritative for the summary, list and export requests below.
  const changeSource = (original: boolean) => {
    setOriginalMonth(original ? month : "");
    setSearch("");
    setInvoiceStatus("");
    setMetricScope("MONTH");
    setNotice("");
    setPage(1);
    setShowImport(false);
    closeCorrection();
  };
  const updateMonth = (value: string) => {
    setOriginalMonth("");
    setMetricScope("MONTH");
    setInvoiceStatus("");
    setShowHistory(false);
    setShowImport(false);
    setNotice("");
    setMonth(value);
    replaceStatementMonthInUrl(value);
  };

  const handleExport = async () => {
    setExportBusy(true);
    setNotice("");
    setNoticeIsError(false);
    try {
      if (useRegister && !registered) return;
      const result = useRegister && registered
        ? await exportRegisteredFees({ ...registerQuery, version: registered.version })
        : await downloadFinanceInvoices({ ...invoiceQuery, publication_id: financeResource.data?.meta.publication?.id });
      setNotice(result.result === "EMPTY" ? "当前筛选无记录，已下载仅含表头的文件。" : `已导出当前筛选结果：${result.fileName}`);
    } catch (error) {
      setNoticeIsError(true);
      setNotice(userFacingError(error, "导出失败，请稍后重试。"));
    } finally {
      setExportBusy(false);
    }
  };

  const resetFilters = () => {
    updateMonth(previousShanghaiStatementMonth());
    setSearch("");
    setInvoiceStatus("");
    setMetricScope("MONTH");
    setShowHistory(false);
    setPage(1);
  };

  const submitCorrection = async () => {
    if (!canSubmitCorrection || !correction || managementCorrectionValidationError(correction)) return;
    const request = correctionRead.current;
    setCorrectionState("loading");
    setCorrectionMessage("");
    try {
      const response = await correctManagementInvoice(
        correction.row.storeId,
        correction.row.statementMonth,
        {
          invoiceNumber: correction.invoiceNumber,
          invoiceDate: correction.invoiceDate,
          invoiceAmountCent: Number(correction.invoiceAmountCent),
          deductionDate: correction.deductionDate,
          deductionAmountCent: Number(correction.deductionAmountCent),
          changeReason: correction.changeReason.trim(),
          readVersion: correction.readVersion,
        },
        correction.idempotencyKey,
      );
      if (request !== correctionRead.current) return;
      setCorrection((current) => current ? {
        ...current,
        row: response.data,
        readVersion: response.data.versionNo ?? current.readVersion,
        idempotencyKey: crypto.randomUUID(),
      } : current);
      setCorrectionState("success");
      setCorrectionMessage("更正已保存并保留历史版本，经营结果随后台发布更新。");
    } catch (error) {
      if (request !== correctionRead.current) return;
      if (error instanceof ApiRequestError && [401, 403].includes(error.status)) {
        clearCorrectionAuthorization(error.status);
        return;
      }
      const conflict = error instanceof ApiRequestError && error.status === 409;
      if (conflict) setCorrectionReady(false);
      setCorrectionState(conflict ? "conflict" : "error");
      setCorrectionMessage(conflict ? "版本已变化，输入已保留。请点击“读取当前记录”重新加载当前值，再核对并提交。" : userFacingError(error, "更正失败，请重试。"));
    }
  };

  const statusOptions = feeDirection === "PROMOTION"
    ? [...promotionInvoiceStatusOptions, { value: "PENDING_INVOICE", label: "待开票" }]
    : [
        { value: "", label: "全部状态" },
        { value: "PENDING_INVOICE", label: "待开票" },
        { value: "APPROVED_SETTLED", label: "已开票" },
      ];

  if (useRegister) {
    const items = registered?.list ?? [];
    const busy = registerResource.loading || registerResource.refreshing;
    const fee = feeDirection === "PROMOTION" ? "推广费" : "管理费";
    const byStore = registered?.source === "STORE_HISTORY";
    const withInvoices = byStore && feeDirection === "PROMOTION" && registered?.invoiceCount !== undefined;
    const columns: Column<RegisteredFeeRow>[] = [
      ...(byStore ? [{
        key: "store", title: "门店", sticky: true, minWidth: 200,
        render: (row: RegisteredFeeRow) => <span><strong>{row.storeName}</strong><br /><small>{row.storeId}</small></span>,
      }] : []),
      { key: "subject", title: "财务主体", align: "left", sticky: !byStore, minWidth: 210, render: (row) => row.subject },
      ...(!byStore ? [{ key: "sap", title: "SAP 编码", mono: true, nowrap: true, render: (row: RegisteredFeeRow) => row.sapCode }] : []),
      { key: "month", title: "账期", nowrap: true, render: (row) => row.statementMonth },
      { key: "amount", title: fee, align: "right", numeric: true, render: (row) => row.amountCent === null ? "—" : formatCurrency(row.amountCent) },
    ];
    if (withInvoices) {
      columns.push(
        { key: "invoice", title: "推广服务费发票号码", mono: true, nowrap: true, render: (row) => row.invoiceNumber ?? "—" },
        { key: "invoiced", title: "发票金额", align: "right", numeric: true, render: (row) => currencyMetric(row.invoiceAmountCent) },
        { key: "issued", title: "开票日期", nowrap: true, render: (row) => row.invoiceDate ?? "—" },
      );
    }
    columns.push({ key: "source", title: "原表行号", align: "right", numeric: true, render: (row) => row.sourceRows ?? row.sourceRow });
    return (
      <div className="page-stack finance-page">
        <PageHeader title={title} className="finance-heading" actions={
          <Button variant="secondary" onClick={() => changeSource(true)}>查看原账单与发票</Button>
        } />
        {viewSwitcher}
        <MetricStrip columns={withInvoices ? 4 : 3}>
          <MetricCard label={`财务原表${fee}总额`} value={currencyMetric(registered?.amountCent)} />
          {withInvoices && <MetricCard label={`原表推广费发票（${registered.invoiceCount} 张）`} value={currencyMetric(registered.invoiceAmountCent)} />}
          <MetricCard label={byStore ? (metricScope === "MONTH" ? "门店数" : "门店月度记录数") : "原表行数"} value={registered?.total ?? "—"} />
          <MetricCard label="登记账期" value={metricScope === "MONTH" ? month : `2026-08 至 ${month}`} />
        </MetricStrip>
        <section className="finance-workbench" aria-label="财务登记筛选与操作">
          <div className="finance-workbench__filters">
            <TextField label="搜索" type="search" value={search} placeholder={withInvoices ? "搜索门店、门店 ID、财务主体或票号" : byStore ? "搜索门店、门店 ID 或财务主体" : "搜索财务主体或 SAP 编码"}
              onChange={(event) => setSearch(event.target.value)} />
            <TextField label="筛选账期" type="month" value={month} onChange={(event) => updateMonth(event.target.value)} />
            <SelectField label="指标口径" value={metricScope} onChange={(value) => setMetricScope(value as BillingMetricScope)}
              options={[{ value: "MONTH", label: "单月" }, { value: "CUMULATIVE", label: "累计" }]} />
          </div>
          <div className="finance-workbench__actions">
            <Button disabled={!registered?.total || busy} loading={exportBusy} onClick={handleExport} variant="secondary">导出当前筛选结果</Button>
            <Button onClick={() => { setMetricScope("MONTH"); setSearch(""); setPage(1); setNotice(""); }} variant="text">重置筛选</Button>
          </div>
        </section>
        <ResourceNotice loading={busy} error={registerResource.error} />
        {registerResource.error && <Button onClick={registerResource.reload} variant="secondary">重新读取财务原表</Button>}
        {notice ? <p role={noticeIsError ? "alert" : "status"}>{notice}</p> : null}
        <SectionCard title={`财务原表 · ${fee}明细`} className="content-section">
          <p>{byStore ? "同店同月的金额已合并，原表空栏显示为“—”。" : "同一编码的多行分别保留。"}{withInvoices ? "历史发票按费用所属月列示，空栏不代表未开票。线上审核与结算状态请查原账单与发票。" : "开票状态请查原账单与发票。"}</p>
          <DataTable columns={columns} rows={items} stickyHeader="container" emptyText="当前筛选下暂无记录"
            state={busy ? "loading" : registerResource.error ? "error" : "ready"} />
          <TablePagination loading={busy} onPageChange={setPage} onPageSizeChange={setPageSize}
            page={page} pageSize={pageSize} pageSizeOptions={[20, 50]} rowsOnPage={items.length}
            total={registered?.total ?? 0} totalPages={Math.max(1, Math.ceil((registered?.total ?? 0) / pageSize))} />
        </SectionCard>
      </div>
    );
  }

  return (
    <div className="page-stack finance-page">
      <PageHeader
        actions={
          <div className="finance-heading__actions">
            {historical && !preferRegister && <Button onClick={() => changeSource(false)} variant="secondary">返回财务登记</Button>}
            <Button loading={downloadBusy} onClick={handleTemplateDownload} variant="secondary">
              {feeDirection === "PROMOTION" ? "下载推广服务费厂家导入模板" : "下载管理服务费厂家导入模板"}
            </Button>
            <Button onClick={() => setShowImport((current) => !current)} variant="primary">
              {feeDirection === "PROMOTION" ? "导入推广服务费厂家信息" : "导入管理服务费厂家信息"}
            </Button>
          </div>
        }
        className="finance-heading"
        title={title}
      />

      <DailyCommissionPanel view={feeDirection === "PROMOTION" ? "promotion" : "management"} month={month} />
      <ResourceNotice analysis loading={resourceBusy} error={periodBlocked ? undefined : financeResource.error} />
      <MetricStrip columns={feeDirection === "MANAGEMENT" ? 3 : 4}>
        <MetricCard label={feeDirection === "PROMOTION" ? "正式账单推广费总额" : "正式账单管理费总额"} value={currencyMetric(metrics?.statementTotalCent)} />
        <MetricCard label="待开票金额" value={currencyMetric(metrics?.pendingInvoiceAmountCent)} />
        <MetricCard label="已开票金额" value={currencyMetric(metrics?.issuedAmountCent)} />
        {feeDirection === "PROMOTION" ? <MetricCard label="审核通过已结算金额" value={currencyMetric(metrics?.settledOrDeductedAmountCent)} /> : null}
      </MetricStrip>

      {showImport ? (
        <FinanceImportActionPanel
          fixedImportType={importType}
          month={month}
          onCommitted={() => {
            financeResource.reload();
          }}
          scope={feeDirection}
        />
      ) : null}

      {viewSwitcher}
      <section className="finance-workbench" aria-label={`${title}筛选与操作`}>
        <div className="finance-workbench__filters">
          <TextField label="搜索" onChange={(event) => setSearch(event.target.value)} placeholder="搜索门店、SAP 或发票号码" type="search" value={search} />
          <TextField label="筛选账期" onChange={(event) => updateMonth(event.target.value)} type="month" value={month} />
          <SelectField label={feeDirection === "PROMOTION" ? "发票审核状态" : "开票状态"} onChange={setInvoiceStatus} options={statusOptions} value={invoiceStatus} />
          <SelectField label="指标口径" onChange={(value) => setMetricScope(value as BillingMetricScope)} options={[{ value: "MONTH", label: "单月" }, { value: "CUMULATIVE", label: "累计" }]} value={metricScope} />
        </div>
        <div className="finance-workbench__actions">
          <Button onClick={() => navigateTo(`${feeDirection === "PROMOTION" ? "/finance/orders/promotion" : "/finance/orders/management"}?month=${encodeURIComponent(month)}`)} variant="secondary">查看{title}订单明细</Button>
          <Button disabled={!financeResource.data} loading={exportBusy} onClick={handleExport} variant="secondary">导出当前筛选结果</Button>
          <Button onClick={resetFilters} variant="text">重置筛选</Button>
          {feeDirection === "MANAGEMENT" ? <Button onClick={() => setShowHistory((value) => !value)} variant="text">{showHistory ? "仅看当前版本" : "查看历史版本"}</Button> : null}
        </div>
      </section>
      {notice ? <p role={noticeIsError ? "alert" : "status"}>{notice}</p> : null}
      <InternalMonthlyTrialPanel currentUser={currentUser} month={month}
        feeDirection={feeDirection} q={search} defaultOpen={resourceBusy ? undefined : periodBlocked} />

      <SectionCard
        className="content-section"
        title={feeDirection === "PROMOTION" ? "推广费发票明细" : "管理服务费发票与扣款明细"}
      >
        <DataTable
          columns={feeDirection === "PROMOTION" ? promotionColumns : managementColumns}
          emptyText={periodBlocked ? periodUnavailableText : "当前筛选下暂无记录"}
          onRowAction={feeDirection === "MANAGEMENT" ? openCorrection : undefined}
          onRowDoubleClick={feeDirection === "MANAGEMENT" ? (row) => { void openCorrection(row); } : undefined}
          rowActionLabel={(row) => feeDirection === "MANAGEMENT" && row.storeId && row.statementMonth ? "更正" : undefined}
          rows={rows}
          state={invoiceResource.data || periodBlocked ? "ready" : invoiceResource.loading ? "loading" : invoiceResource.error ? "error" : "ready"}
          tableClassName="finance-fee-table"
        />
        {!periodBlocked ? (
          <TablePagination loading={resourceBusy} onPageChange={(nextPage) => { closeCorrection(); setPage(nextPage); }} onPageSizeChange={(nextSize) => { setPageSize(nextSize); setPage(1); }} page={invoices?.page ?? page} pageSize={invoices?.pageSize ?? pageSize} pageSizeOptions={[20, 50]} rowsOnPage={rows.length} total={invoices?.total ?? 0} totalPages={pageCount} />
        ) : null}
      </SectionCard>

      {feeDirection === "MANAGEMENT" && correctionTarget ? (
        <section className="content-section finance-correction-panel">
          <div className="section-title">
            <div><h2>更正管理服务费记录</h2><p>{correctionTarget.storeId} · {correctionTarget.statementMonth} · 当前 V{correction?.row.versionNo ?? "—"}；金额可编辑，提交时校验版本并保留历史。</p></div>
            <Button onClick={closeCorrection} variant="text">关闭</Button>
          </div>
          {correction ? <div className="finance-form-grid">
            <TextField label="发票号码" onChange={(event) => updateCorrection({ invoiceNumber: event.target.value })} value={correction.invoiceNumber} />
            <TextField label="发票日期" onChange={(event) => updateCorrection({ invoiceDate: event.target.value })} type="date" value={correction.invoiceDate} />
            <TextField label="厂家扣款日期" onChange={(event) => updateCorrection({ deductionDate: event.target.value })} type="date" value={correction.deductionDate} />
            <TextField label="发票金额（分）" min="1" onChange={(event) => updateCorrection({ invoiceAmountCent: event.target.value })} step="1" type="number" value={correction.invoiceAmountCent} />
            <TextField label="厂家扣款金额（分）" min="1" onChange={(event) => updateCorrection({ deductionAmountCent: event.target.value })} step="1" type="number" value={correction.deductionAmountCent} />
            <TextField label="更正原因" onChange={(event) => updateCorrection({ changeReason: event.target.value })} value={correction.changeReason} />
          </div> : null}
          {correctionValidationError ? <p role="alert">{correctionValidationError}</p> : null}
          {correctionMessage ? <p role={correctionState === "error" || correctionState === "conflict" ? "alert" : "status"}>{correctionMessage}</p> : null}
          <p>读取当前记录会重新加载当前值，并替换尚未提交的表单内容。</p>
          <Button disabled={correctionState === "loading"} loading={correctionState === "reading"} onClick={() => openCorrection(correctionTarget, true)} variant="secondary">读取当前记录</Button>
          <Button disabled={!canSubmitCorrection} loading={correctionState === "loading"} onClick={submitCorrection} variant="primary">确认更正</Button>
        </section>
      ) : null}
    </div>
  );
}
