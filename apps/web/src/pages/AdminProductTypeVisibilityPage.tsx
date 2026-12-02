import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiRequestError,
  bulkUpdateSkuProducts,
  commitSkuProductImport,
  downloadSkuProductImportTemplate,
  fetchFilterMeta,
  fetchSkuProducts,
  updateSkuProduct,
  uploadSkuProductImport,
} from "../api/client";
import { Button } from "../components/Button";
import { DataTable, type Column } from "../components/DataTable";
import { Dialog } from "../components/Dialog";
import { FieldInput, SelectField, TextField } from "../components/FormControls";
import { TablePagination } from "../components/TablePagination";
import { FileDropzone, PageHeader } from "../components/layout";
import type {
  SkuProductConfigurationStatus,
  SkuProductImportUploadData,
  SkuProductItem,
  SkuProductManualFieldsUpdate,
} from "../types/dashboard";
import { formatDateTime } from "../utils/format";
import { userFacingError } from "../utils/userFacingError";
import { useDownloadFeedback } from "../hooks/useDownloadFeedback";

type ViewMode = "pending" | "configured";
type EditorMode = "single" | "bulk" | null;

const PAGE_SIZE = 50;

const statusLabels: Record<SkuProductConfigurationStatus, string> = {
  UNCONFIGURED: "未配置",
  PARTIAL: "部分配置",
  CONFIGURED: "已配置",
};

function modeFromUrl(): ViewMode {
  return new URLSearchParams(window.location.search).get("view") === "configured"
    ? "configured"
    : "pending";
}

function urlValue(key: string): string {
  return new URLSearchParams(window.location.search).get(key) ?? "";
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiRequestError) {
    if (error.status === 401) return "登录已过期，请重新登录。";
    if (error.status === 404) return "部分 SKU 已不存在，请刷新列表后重试。";
  }
  return userFacingError(error, "操作未完成，请稍后重试。");
}

export function AdminProductTypeVisibilityPage({ canManageGlobalSettings }: { canManageGlobalSettings: boolean }) {
  const download = useDownloadFeedback();
  const [viewMode, setViewMode] = useState<ViewMode>(modeFromUrl);
  const [rows, setRows] = useState<SkuProductItem[]>([]);
  const [page, setPage] = useState(() => Math.max(1, Number(urlValue("page")) || 1));
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState({ unconfigured: 0, partial: 0, configured: 0 });
  const [query, setQuery] = useState(() => urlValue("q"));
  const [productType, setProductType] = useState(() => urlValue("productType"));
  const [productTypes, setProductTypes] = useState<string[]>([]);
  const [metadataError, setMetadataError] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [editorMode, setEditorMode] = useState<EditorMode>(null);
  const [editingRow, setEditingRow] = useState<SkuProductItem | null>(null);
  const [typeValue, setTypeValue] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importPreview, setImportPreview] = useState<SkuProductImportUploadData | null>(null);

  const loadRows = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetchSkuProducts({
        page,
        pageSize: PAGE_SIZE,
        q: query.trim() || undefined,
        productType: productType || undefined,
        configurationStatus: viewMode === "pending" ? "PENDING" : "CONFIGURED",
      });
      setRows(response.data.list);
      setTotal(response.data.total);
      setCounts(response.data.statusCounts);
      setNotice("");
    } catch (error) {
      setRows([]);
      setNotice(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }, [page, productType, query, viewMode]);

  useEffect(() => {
    void loadRows();
  }, [loadRows]);

  useEffect(() => {
    void fetchFilterMeta().then((response) => {
      setProductTypes(response.data.product_types.filter((value) => value !== "all"));
      setMetadataError("");
    }).catch((error) => setMetadataError(errorMessage(error)));
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    params.set("view", viewMode);
    params.set("page", String(page));
    if (query) params.set("q", query); else params.delete("q");
    params.delete("productScope");
    params.delete("product_scope");
    if (productType) params.set("productType", productType); else params.delete("productType");
    window.history.replaceState(null, "", `${window.location.pathname}?${params}`);
  }, [page, productType, query, viewMode]);

  const filteredProductTypes = useMemo(() => Array.from(new Set(productTypes)).sort((left, right) => left.localeCompare(right, "zh-Hans-CN")), [productTypes]);

  const switchView = (next: ViewMode) => {
    setViewMode(next);
    setPage(1);
  };

  const toggleSelected = (skuId: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(skuId)) next.delete(skuId); else next.add(skuId);
      return next;
    });
  };

  const openEditor = (mode: Exclude<EditorMode, null>, row?: SkuProductItem) => {
    if (!canManageGlobalSettings) return;
    setEditorMode(mode);
    setEditingRow(row ?? null);
    setTypeValue(row?.productType ?? "");
  };

  const buildUpdate = (): SkuProductManualFieldsUpdate | null => {
    return typeValue.trim() ? { productType: typeValue.trim() } : null;
  };

  const saveEditor = async () => {
    if (!canManageGlobalSettings) return;
    const payload = buildUpdate();
    if (!payload) {
      setNotice("请填写商品类型。");
      return;
    }
    setSaving(true);
    try {
      if (editorMode === "single" && editingRow) {
        await updateSkuProduct(editingRow.skuId, {
          ...payload,
          expectedManualModifiedAt: editingRow.manualModifiedAt,
        });
        setNotice(`SKU ${editingRow.skuId} 已更新。`);
      } else {
        await bulkUpdateSkuProducts({ skuIds: Array.from(selected), ...payload });
        setNotice(`已批量更新 ${selected.size} 个 SKU。`);
        setSelected(new Set());
      }
      setEditorMode(null);
      await loadRows();
    } catch (error) {
      setNotice(errorMessage(error));
    } finally {
      setSaving(false);
    }
  };

  const uploadImport = async () => {
    if (!canManageGlobalSettings) return;
    if (!importFile) return;
    setSaving(true);
    try {
      const response = await uploadSkuProductImport(importFile);
      setImportPreview(response.data);
      setNotice(response.data.batch.failedCount ? "文件存在错误，请修正后重新导入。" : "预校验通过，请确认后写入。 ");
    } catch (error) {
      setNotice(errorMessage(error));
    } finally {
      setSaving(false);
    }
  };

  const commitImport = async () => {
    if (!canManageGlobalSettings) return;
    if (!importPreview || importPreview.batch.batchStatus !== "PENDING_COMMIT") return;
    setSaving(true);
    try {
      await commitSkuProductImport(importPreview.batch.batchId);
      setNotice(`已导入并更新 ${importPreview.batch.validCount} 个 SKU。`);
      setImportOpen(false);
      setImportPreview(null);
      setImportFile(null);
      await loadRows();
    } catch (error) {
      setNotice(errorMessage(error));
    } finally {
      setSaving(false);
    }
  };

  const columns = useMemo<Column<SkuProductItem>[]>(() => [
    {
      key: "select",
      title: "选择",
      width: 64,
      nowrap: true,
      render: (row) => <FieldInput aria-label={`选择 ${row.skuId}`} checked={selected.has(row.skuId)} onChange={() => toggleSelected(row.skuId)} type="checkbox" />,
    },
    { key: "sku", title: "SKU 编码", minWidth: 150, align: "left", mono: true, nowrap: true, render: (row) => <code>{row.skuId}</code> },
    { key: "name", title: "商品名称", minWidth: 200, align: "left", render: (row) => row.skuName || row.productName || "-" },
    { key: "type", title: "商品类型", minWidth: 150, nowrap: true, render: (row) => row.productType || "未设置" },
    { key: "status", title: "配置状态", width: 110, nowrap: true, render: (row) => <span className={`product-types-status is-${row.configurationStatus.toLowerCase()}`}>{statusLabels[row.configurationStatus]}</span> },
    { key: "modified", title: "最后修改", minWidth: 170, nowrap: true, render: (row) => row.manualModifiedAt ? <>{formatDateTime(row.manualModifiedAt)}<small>{row.manualModifiedBy || "-"}</small></> : "-" },
    { key: "action", title: "操作", width: 100, nowrap: true, render: (row) => <Button disabled={!canManageGlobalSettings} onClick={() => openEditor("single", row)} size="sm" variant="secondary">设置</Button> },
  ], [selected, canManageGlobalSettings]);

  return (
    <div className="admin-page product-types-workbench">
      <PageHeader
        actions={<Button disabled={!canManageGlobalSettings} onClick={() => setImportOpen(true)} variant="secondary">批量导入</Button>}
        className="admin-header product-types-header"
        description="商品类型用于线索中心、核销表现和订单分佣；历史账期保留生成时的分类。所有商品都可展示；订单分佣还要求商品存在有效分佣规则。"
        eyebrow={<span className="source-pill">SKU 人工分类</span>}
        title="商品口径"
      />

      {!canManageGlobalSettings ? <p className="resource-notice" role="status">商品口径影响全部门店，仅全国范围管理员可以设置或导入；当前可查看商品列表。</p> : null}
      <nav aria-label="商品口径配置状态" className="product-types-tabs">
        <Button onClick={() => switchView("pending")} variant={viewMode === "pending" ? "primary" : "secondary"}>待完善 <span>{counts.unconfigured + counts.partial}</span></Button>
        <Button onClick={() => switchView("configured")} variant={viewMode === "configured" ? "primary" : "secondary"}>已配置 <span>{counts.configured}</span></Button>
      </nav>

      {metadataError ? <div role="alert" className="resource-notice">商品类型选项暂不可用：{metadataError}</div> : null}
      {notice ? <div aria-live="polite" className="resource-notice" role="status">{notice}</div> : null}

      <section className="content-section product-types-panel">
        <div className="product-types-toolbar">
          <div className="product-types-filters">
            <TextField label="查询 SKU / 商品名称" onChange={(event) => { setQuery(event.target.value); setPage(1); }} placeholder="输入关键词" value={query} />
            <SelectField label="商品类型" onChange={(value) => { setProductType(value); setPage(1); }} options={[{ label: "全部商品类型", value: "" }, ...filteredProductTypes.map((value) => ({ label: value, value }))]} value={productType} />
          </div>
          <div className="product-types-selection">
            <span>已跨页选择 <strong>{selected.size}</strong> 个 SKU</span>
            <Button disabled={!selected.size} onClick={() => setSelected(new Set())} variant="text">清空</Button>
            <Button disabled={!canManageGlobalSettings || !selected.size} onClick={() => openEditor("bulk")} variant="primary">批量设置</Button>
          </div>
        </div>
        <p className="product-types-hint">待完善默认按“未配置 → 部分配置”排列；默认每页 50 条。筛选和翻页不会清除已勾选 SKU。</p>
        <DataTable columns={columns} emptyText={viewMode === "pending" ? "当前筛选下没有待完善 SKU。" : "当前筛选下没有已配置 SKU。"} loadingText="正在加载商品口径…" mobileCard={false} rows={rows} state={loading ? "loading" : notice && !rows.length ? "error" : "ready"} />
        <TablePagination loading={loading} onPageChange={setPage} page={page} pageSize={PAGE_SIZE} rowsOnPage={rows.length} total={total} totalPages={Math.max(1, Math.ceil(total / PAGE_SIZE))} />
      </section>

      <Dialog actions={<><Button disabled={saving} onClick={() => setEditorMode(null)} variant="secondary">取消</Button><Button disabled={!canManageGlobalSettings || saving} onClick={() => void saveEditor()} variant="primary">确认设置</Button></>} description={editorMode === "bulk" ? `将修改已跨页选择的 ${selected.size} 个 SKU；精诚养车商品统一归类为精诚养车。` : `SKU ${editingRow?.skuId ?? ""}；精诚养车商品统一归类为精诚养车。`} onClose={() => setEditorMode(null)} open={editorMode !== null} panelClassName="product-types-drawer" title={editorMode === "bulk" ? "批量设置商品口径" : "设置商品口径"}>
        <div className="product-types-editor-field">
          <TextField helperText="可输入新值，也可选择已有建议。精诚养车商品统一归类为精诚养车。" label="商品类型" list="product-type-suggestions" onChange={(event) => setTypeValue(event.target.value)} placeholder="输入或选择商品类型" value={typeValue} />
          <datalist id="product-type-suggestions">{filteredProductTypes.map((value) => <option key={value} value={value} />)}</datalist>
        </div>
      </Dialog>

      <Dialog actions={<><Button disabled={saving} onClick={() => setImportOpen(false)} variant="secondary">取消</Button>{importPreview?.batch.batchStatus === "PENDING_COMMIT" ? <Button disabled={!canManageGlobalSettings || saving} onClick={() => void commitImport()} variant="primary">确认写入 {importPreview.batch.validCount} 条</Button> : <Button disabled={!canManageGlobalSettings || saving || !importFile} onClick={() => void uploadImport()} variant="primary">上传并预校验</Button>}</>} description="支持 UTF-8 CSV 或 XLSX。字段为 skuId、productType；商品类型不能为空。精诚养车商品统一归类为精诚养车，请核对预校验结果后写入。" onClose={() => setImportOpen(false)} open={importOpen} panelClassName="product-types-drawer" title="批量导入商品口径">
        <div className="product-types-import-actions"><Button loading={download.busy} onClick={() => void download.run(downloadSkuProductImportTemplate, "模板已下载。")} variant="secondary">下载模板</Button><FileDropzone accept=".csv,.xlsx" ariaLabel="选择商品口径导入文件" disabled={!canManageGlobalSettings || saving} fileName={importFile?.name ?? null} hint="支持 UTF-8 CSV 或 XLSX，字段为 skuId、productType" label="商品口径导入文件" onFileChange={(next) => { setImportFile(next); setImportPreview(null); }} /></div>
        {download.message ? <p className="resource-notice" role={download.isError ? "alert" : "status"}>{download.message}</p> : null}
        {importPreview ? <div className="product-types-import-summary"><strong>{importPreview.batch.batchStatus === "PENDING_COMMIT" ? "预校验通过" : "预校验未通过"}</strong><span>总计 {importPreview.batch.totalCount} / 有效 {importPreview.batch.validCount} / 错误 {importPreview.batch.failedCount}</span>{importPreview.normalizedTypeCount > 0 ? <div aria-label="商品类型归一影响" className="resource-notice" role="status"><strong>已归一商品类型：{importPreview.normalizedTypeCount} 条</strong>{importPreview.normalizationNotice ? <p>{importPreview.normalizationNotice}</p> : null}</div> : null}{importPreview.errorPreview.slice(0, 10).map((row) => <p key={row.rowNumber}>第 {row.rowNumber} 行：{row.errors.map(({ message }) => message).join("；")}</p>)}</div> : null}
      </Dialog>
    </div>
  );
}
