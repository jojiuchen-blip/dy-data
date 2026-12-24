import { useState } from "react";
import {
  ApiRequestError,
  downloadFinanceImportErrors,
  fetchFinanceImportDetail,
  fetchFinanceImports,
  registerHistoricalFees,
  reverseFinanceImport,
} from "../api/client";
import { Button } from "../components/Button";
import { FileDropzone, SectionCard } from "../components/layout";
import { DataTable, type Column } from "../components/DataTable";
import { FieldInput } from "../components/FormControls";
import { ResourceNotice } from "../components/ResourceState";
import { SearchableStoreSelect } from "../components/SearchableStoreSelect";
import { TablePagination } from "../components/TablePagination";
import { FinanceImportPreviewTable } from "../components/FinanceImportPreviewTable";
import { displayFinanceImportField } from "../utils/financeImportLabels";
import { useApiResource } from "../hooks/useApiResource";
import type {
  FinanceImportBatchRow,
  FinanceImportErrorRow,
  FinanceImportReversalRow,
} from "../types/dashboard";
import { formatDateTime, formatInteger } from "../utils/format";
import { userFacingError } from "../utils/userFacingError";
import {
  displayFinanceImportScenario,
  displayFinanceImportType,
  displayFinanceImportReversalEffect,
} from "../utils/userFacingLabels";

const importTypes = [
  ["", "全部类型"],
  ["BASIC_INFO", "门店基础信息"],
  ["PROMOTION_FACTORY_RESULT", "推广服务费厂家结果"],
  ["MANAGEMENT_FACTORY_RESULT", "管理服务费厂家结果"],
  ["SAP_CONFIRMATION", "SAP 确认"],
] as const;

function FinanceRegistrationPanel() {
  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState("");
  const [error, setError] = useState("");
  async function upload() {
    if (!file || busy) return;
    setBusy(true);
    setError("");
    try {
      const { data } = await registerHistoricalFees(file);
      setReceipt(`${data.alreadyRegistered ? "已核对已有登记，未重复写入" : "登记成功"}，共 ${data.rowCount} 行。可在推广服务费和管理服务费中按月查看。`);
      setFile(null);
    } catch (reason) {
      setError(userFacingError(reason, "登记失败，请核对财务原表文件。"));
    } finally {
      setBusy(false);
    }
  }
  return open ? (
    <SectionCard title="2026 年 8 至 10 月财务登记">
      <p>仅接收核准文件。按月登记推广费和管理费全额，保留原账单和开票状态。</p>
      <FileDropzone accept=".json" label="财务核准文件" fileName={file?.name}
        disabled={busy} inputKey={receipt} onFileChange={(value) => {
          setFile(value); setError(""); setReceipt("");
        }} />
      <div className="finance-heading__actions">
        <Button disabled={!file} loading={busy} onClick={upload} variant="primary">确认登记</Button>
        <Button disabled={busy} onClick={() => { setOpen(false); setFile(null); setError(""); }} variant="text">收起</Button>
      </div>
      {error && <p role="alert">{error}</p>}
      {receipt && <p role="status">{receipt}</p>}
    </SectionCard>
  ) : <div><Button onClick={() => setOpen(true)} variant="secondary">登记历史财务金额</Button></div>;
}

export function FinanceImportsPage({ searchParams, canRegister }: { searchParams: URLSearchParams; canRegister: boolean }) {
  const [importType, setImportType] = useState(searchParams.get("importType") ?? "");
  const [month, setMonth] = useState(searchParams.get("month") ?? "");
  const [selectedBatchId, setSelectedBatchId] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [errorPage, setErrorPage] = useState(1);
  const [errorPageSize, setErrorPageSize] = useState(50);
  const [reversalPage, setReversalPage] = useState(1);
  const [reversalPageSize, setReversalPageSize] = useState(50);
  const [changeReason, setChangeReason] = useState("");
  const [reversalKey, setReversalKey] = useState(() => crypto.randomUUID());
  const [reversalState, setReversalState] = useState<"idle" | "loading" | "success" | "error" | "conflict">("idle");
  const [reversalMessage, setReversalMessage] = useState("");
  const [errorDownloadState, setErrorDownloadState] = useState<"idle" | "loading" | "success" | "error">("idle");
  const [errorDownloadMessage, setErrorDownloadMessage] = useState("");
  const listResource = useApiResource(
    () => fetchFinanceImports({ importType: importType || undefined, statementMonth: month || undefined, page, pageSize }),
    [importType, month, page, pageSize],
  );
  const detailResource = useApiResource(
    () => fetchFinanceImportDetail(selectedBatchId, { errorPage, errorPageSize, reversalPage, reversalPageSize }),
    [selectedBatchId, errorPage, errorPageSize, reversalPage, reversalPageSize],
    { enabled: Boolean(selectedBatchId) },
  );
  const listBusy = listResource.loading || listResource.refreshing;

  const clearSelectedBatch = () => {
    setSelectedBatchId("");
    setErrorPage(1);
    setReversalPage(1);
    setChangeReason("");
    setReversalState("idle");
    setReversalMessage("");
    setErrorDownloadState("idle");
    setErrorDownloadMessage("");
  };

  const columns: Column<FinanceImportBatchRow>[] = [
    { key: "id", title: "导入编号", minWidth: 190, sticky: true, render: (row) => <Button onClick={() => {
      setSelectedBatchId(row.batchId);
      setErrorPage(1);
      setReversalPage(1);
      setChangeReason("");
      setReversalKey(crypto.randomUUID());
      setReversalState("idle");
      setReversalMessage("");
      setErrorDownloadState("idle");
      setErrorDownloadMessage("");
    }} size="sm" variant="text">{row.batchId}</Button> },
    { key: "type", title: "导入类型", minWidth: 180, render: (row) => displayFinanceImportType(row.importType) },
    { key: "file", title: "源文件名称（仅日志）", minWidth: 230, render: (row) => row.fileName },
    { key: "rows", title: "记录数", align: "right", render: (row) => formatInteger(row.totalRows) },
    { key: "status", title: "状态", minWidth: 180, render: (row) => displayFinanceImportScenario(row.scenario) },
    { key: "operator", title: "操作人", minWidth: 140, render: (row) => row.committedBy ?? row.submittedBy },
    { key: "submitted", title: "导入时间", minWidth: 170, render: (row) => formatDateTime(row.submittedAt) },
    { key: "summary", title: "结果摘要", minWidth: 260, render: (row) => row.resultSummary },
  ];
  const errorColumns: Column<FinanceImportErrorRow>[] = [
    { key: "row", title: "原文件行号", render: (row) => row.rowNumber },
    { key: "business", title: "业务唯一键", minWidth: 180, render: (row) => row.businessKey },
    { key: "field", title: "字段", render: (row) => displayFinanceImportField(row.field) },
    { key: "value", title: "原始值", minWidth: 160, render: (row) => row.originalValue ?? "-" },
    { key: "reason", title: "错误原因", minWidth: 220, render: (row) => row.reason },
    { key: "suggestion", title: "建议修正方式", minWidth: 220, render: (row) => row.suggestion },
  ];
  const reversalColumns: Column<FinanceImportReversalRow>[] = [
    { key: "business", title: "业务唯一键", minWidth: 180, render: (row) => row.businessKey },
    { key: "original", title: "原目标", minWidth: 180, render: (row) => row.originalTargetRecordId ?? "-" },
    { key: "previous", title: "上一目标", minWidth: 180, render: (row) => row.previousTargetRecordId ?? "-" },
    { key: "reversal", title: "反向目标", minWidth: 180, render: (row) => row.reversalTargetRecordId ?? "-" },
    { key: "effect", title: "覆盖效果", render: (row) => displayFinanceImportReversalEffect(row.effectType) },
    { key: "current", title: "当前有效", render: (row) => row.isCurrent ? "是" : "否" },
  ];
  const detail = detailResource.data?.data?.batchId === selectedBatchId
    ? detailResource.data.data
    : undefined;
  const submitReversal = async () => {
    if (!detail || !changeReason.trim()) return;
    setReversalState("loading");
    setReversalMessage("");
    try {
      const result = await reverseFinanceImport(
        detail.batchId,
        { readVersion: detail.currentVersion, changeReason: changeReason.trim() },
        reversalKey,
      );
      setReversalState("success");
      setReversalMessage(`撤销批次 ${result.data.batchId} 已生成，原批次和业务历史均保留。`);
      listResource.reload();
      detailResource.reload();
    } catch (error) {
      const message = userFacingError(error, "撤销失败，请重试。");
      const conflict = error instanceof ApiRequestError && error.status === 409;
      setReversalState(conflict ? "conflict" : "error");
      setReversalMessage(conflict ? "批次或逐行业务版本已变化，请刷新后检查。" : message);
    }
  };

  const downloadErrorFile = async () => {
    if (!detail || errorDownloadState === "loading") return;
    setErrorDownloadState("loading");
    setErrorDownloadMessage("");
    try {
      await downloadFinanceImportErrors(detail.batchId);
      setErrorDownloadState("success");
      setErrorDownloadMessage("错误文件已下载，请按建议修正方式处理后重新导入。");
    } catch (error) {
      setErrorDownloadState("error");
      setErrorDownloadMessage(`下载失败：${userFacingError(error, "错误文件下载失败，请稍后重试。")}`);
    }
  };

  return (
    <div className="page-stack finance-page">
      <section className="page-heading finance-heading">
        <div><p className="eyebrow">财务管理员</p><h1>导入记录</h1><p>四类数据均从对应业务页面发起导入；本页用于查询批次、错误、覆盖关系和操作审计，并可对符合条件的批次发起撤销。</p></div>
        <span className="finance-scope-note">整批成功或整批失败</span>
      </section>
      {canRegister && <FinanceRegistrationPanel />}
      <div className="finance-policy-banner finance-import-policy" role="note">
        <strong>仅保存导入日志，不保存原始上传文件。</strong>
        <span>日志记录导入类型、源文件名称、数据行数、校验结果、操作人、导入时间和覆盖摘要。</span>
      </div>

      <section className="records-section">
        <div className="section-title"><div><p className="eyebrow">操作追溯</p><h2>历史导入日志</h2><p>最新导入生效，覆盖前必须确认；当前有效版本和历史更正永久保留。</p></div></div>
        <div className="finance-filter-bar" aria-label="导入记录筛选条件">
          <label>
            <span>导入类型</span>
            <SearchableStoreSelect
              allowEmpty
              emptyLabel="全部类型"
              emptyMessage="未找到导入类型"
              onChange={(value) => { setImportType(value); setPage(1); clearSelectedBatch(); }}
              options={importTypes
                .filter(([value]) => Boolean(value))
                .map(([value, label]) => ({ value, label }))}
              placeholder="选择导入类型"
              value={importType}
            />
          </label>
          <label><span>业务账期</span><FieldInput type="month" value={month} onChange={(event) => { setMonth(event.target.value); setPage(1); clearSelectedBatch(); }} /></label>
        </div>
        <ResourceNotice loading={listResource.loading} error={listResource.error} />
        <DataTable columns={columns} emptyText="当前筛选下暂无导入记录" rows={listResource.data?.data.list ?? []} state={listBusy ? "loading" : listResource.error ? "error" : "ready"} tableClassName="finance-import-log-table" />
        <TablePagination
          loading={listBusy}
          onPageChange={(nextPage) => { setPage(nextPage); clearSelectedBatch(); }}
          onPageSizeChange={(nextPageSize) => { setPageSize(nextPageSize); setPage(1); clearSelectedBatch(); }}
          page={listResource.data?.data.page ?? page}
          pageSize={listResource.data?.data.pageSize ?? pageSize}
          pageSizeOptions={[20, 50]}
          rowsOnPage={listResource.data?.data.list.length ?? 0}
          total={listResource.data?.data.total ?? 0}
          totalPages={Math.max(1, Math.ceil((listResource.data?.data.total ?? 0) / (listResource.data?.data.pageSize ?? pageSize)))}
        />
      </section>
      {selectedBatchId ? (
        <section className="content-section finance-import-detail">
          <div className="section-title"><div><h2>批次详情</h2><p>{detail?.fileName ?? selectedBatchId}</p></div><Button onClick={clearSelectedBatch} variant="text">关闭</Button></div>
          <ResourceNotice loading={detailResource.loading} error={detailResource.error} />
          {detail ? <>
            <div className="finance-import-summary"><span>场景<strong>{displayFinanceImportScenario(detail.scenario)}</strong></span><span>校验通过<strong>{detail.successRows}</strong></span><span>错误<strong>{detail.errorRows}</strong></span><span>版本<strong>V{detail.readVersion} / V{detail.currentVersion}</strong></span></div>
            <FinanceImportPreviewTable key={detail.batchId} batchId={detail.batchId} />
            {detail.reversesBatchId ? <p>本批次用于撤销：<strong>{detail.reversesBatchId}</strong></p> : null}
            {detail.reversedByBatchId ? <p>本批次已由以下批次撤销：<strong>{detail.reversedByBatchId}</strong></p> : null}
            <p>覆盖链：{detail.reversalChain.join(" → ")}</p>
            {!detail.canReverse && detail.reverseNotAllowedReason ? <p role="status">不可撤销：{detail.reverseNotAllowedReason}</p> : null}
            <div className="section-title"><div><h3>逐业务键撤销覆盖链</h3><p>展示原目标、上一目标、反向目标、覆盖效果和当前有效性。</p></div></div>
            <DataTable columns={reversalColumns} rows={detail.reversalRows.list} emptyText="本批次没有可展示的业务键" />
            <DataTable columns={errorColumns} rows={detail.errors.list} emptyText="本批次没有校验错误" />
            {detail.reversalRows.total > 0 ? <TablePagination loading={detailResource.loading} onPageChange={setReversalPage} onPageSizeChange={(nextPageSize) => { setReversalPageSize(nextPageSize); setReversalPage(1); }} page={detail.reversalRows.page} pageSize={detail.reversalRows.pageSize} pageSizeOptions={[20, 50]} rowsOnPage={detail.reversalRows.list.length} total={detail.reversalRows.total} totalPages={Math.max(1, Math.ceil(detail.reversalRows.total / detail.reversalRows.pageSize))} /> : null}
            {detail.errors.total > 0 ? <TablePagination loading={detailResource.loading} onPageChange={setErrorPage} onPageSizeChange={(nextPageSize) => { setErrorPageSize(nextPageSize); setErrorPage(1); }} page={detail.errors.page} pageSize={detail.errors.pageSize} pageSizeOptions={[20, 50]} rowsOnPage={detail.errors.list.length} total={detail.errors.total} totalPages={Math.max(1, Math.ceil(detail.errors.total / detail.errors.pageSize))} /> : null}
            {detail.errorRows > 0 ? <>
              <Button disabled={errorDownloadState === "loading"} loading={errorDownloadState === "loading"} onClick={downloadErrorFile} variant="secondary">下载全部错误</Button>
              {errorDownloadMessage ? <p role={errorDownloadState === "error" ? "alert" : "status"}>{errorDownloadMessage}</p> : null}
            </> : null}
            {detail.canReverse ? <div className="finance-reversal-panel">
              <label><span>撤销原因</span><FieldInput value={changeReason} onChange={(event) => setChangeReason(event.target.value)} placeholder="说明为何需要生成更正覆盖版本" /></label>
              <p>撤销批次会逐业务键校验当前版本；任一行已被覆盖时整批不会写入。</p>
              {reversalMessage ? <p role={reversalState === "error" || reversalState === "conflict" ? "alert" : "status"}>{reversalMessage}</p> : null}
              <Button disabled={reversalState === "loading" || !changeReason.trim()} onClick={submitReversal} variant="secondary">{reversalState === "loading" ? "撤销中…" : "撤销批次"}</Button>
            </div> : null}
          </> : null}
        </section>
      ) : null}
    </div>
  );
}
