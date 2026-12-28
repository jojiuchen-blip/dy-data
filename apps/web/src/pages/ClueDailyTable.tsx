import { useState } from "react";
import { DataTable, type Column } from "../components/DataTable";
import { TablePagination } from "../components/TablePagination";

const PAGE_SIZE = 8;

export function ClueDailyTable<T>({ rows, columns }: { rows: T[]; columns: Column<T>[] }) {
  const [selected, setSelected] = useState(1);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const page = Math.min(selected, pages);
  const start = (page - 1) * PAGE_SIZE;
  const visible = rows.slice(start, start + PAGE_SIZE);
  return <>
    <DataTable rows={visible} columns={columns} stickyHeader="container" />
    {pages > 1 && <TablePagination total={rows.length} rowsOnPage={visible.length} page={page}
      totalPages={pages} pageSize={PAGE_SIZE} onPageChange={setSelected} />}
  </>;
}
