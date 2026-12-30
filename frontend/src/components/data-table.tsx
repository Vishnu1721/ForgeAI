"use client";

import { useEffect, useState } from "react";
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { cn } from "@/lib/utils";
import type { ListParams, Page } from "@/lib/api";
import { titleCase } from "@/lib/format";

export type Column<T> = {
  key: string;
  header: string;
  cell: (row: T) => React.ReactNode;
  sortable?: boolean;
  className?: string;
  align?: "left" | "right";
};

export type TableState = { q: string; status: string; sort: string; page: number; page_size: number };

export function useTableState(initial: Partial<TableState> = {}) {
  const [state, setState] = useState<TableState>({ q: "", status: "", sort: "", page: 1, page_size: 20, ...initial });
  const [search, setSearch] = useState(state.q);
  // Debounce free-text search so the server isn't queried on every keystroke.
  useEffect(() => {
    const t = setTimeout(() => setState((s) => (s.q === search ? s : { ...s, q: search, page: 1 })), 300);
    return () => clearTimeout(t);
  }, [search]);
  const params: ListParams = { q: state.q, status: state.status, sort: state.sort, page: state.page, page_size: state.page_size };
  return {
    state,
    params,
    search,
    setSearch,
    setStatus: (status: string) => setState((s) => ({ ...s, status, page: 1 })),
    setPage: (page: number) => setState((s) => ({ ...s, page })),
    setPageSize: (page_size: number) => setState((s) => ({ ...s, page_size, page: 1 })),
    toggleSort: (key: string) =>
      setState((s) => ({ ...s, sort: s.sort === key ? `-${key}` : s.sort === `-${key}` ? "" : key, page: 1 })),
  };
}

export function DataTable<T extends { id?: string }>({
  table,
  query,
  columns,
  statuses,
  searchPlaceholder = "Search…",
  emptyTitle = "No records found",
  emptyDescription,
  rowKey,
  onRowClick,
  toolbar,
  caption,
}: {
  table: ReturnType<typeof useTableState>;
  query: { isPending: boolean; isError: boolean; error: unknown; data: Page<T> | undefined; refetch: () => unknown; isFetching?: boolean };
  columns: Column<T>[];
  statuses?: string[];
  searchPlaceholder?: string;
  emptyTitle?: string;
  emptyDescription?: string;
  rowKey?: (row: T, index: number) => string;
  onRowClick?: (row: T) => void;
  toolbar?: React.ReactNode;
  caption: string;
}) {
  const { state } = table;
  const total = query.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / state.page_size));
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-full max-w-xs">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input
            aria-label={searchPlaceholder}
            placeholder={searchPlaceholder}
            value={table.search}
            onChange={(e) => table.setSearch(e.target.value)}
            className="pl-8"
          />
        </div>
        {statuses && (
          <Select value={state.status || "all"} onValueChange={(v) => table.setStatus(v === "all" ? "" : v)}>
            <SelectTrigger className="w-44" aria-label="Filter by status">
              <SelectValue placeholder="All statuses" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All statuses</SelectItem>
              {statuses.map((s) => (
                <SelectItem key={s} value={s}>
                  {titleCase(s)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        <div className="ml-auto flex items-center gap-2">{toolbar}</div>
      </div>

      {query.isPending ? (
        <LoadingState rows={6} />
      ) : query.isError ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} />
      ) : !query.data?.items.length ? (
        <EmptyState title={emptyTitle} description={emptyDescription} />
      ) : (
        <div className={cn("overflow-x-auto rounded-lg border bg-card", query.isFetching && "opacity-70 transition-opacity")}>
          <Table>
            <caption className="sr-only">{caption}</caption>
            <TableHeader>
              <TableRow>
                {columns.map((c) => {
                  const active = state.sort.replace("-", "") === c.key;
                  const Icon = !active ? ArrowUpDown : state.sort.startsWith("-") ? ArrowDown : ArrowUp;
                  return (
                    <TableHead
                      key={c.key}
                      className={cn(c.align === "right" && "text-right", c.className)}
                      aria-sort={active ? (state.sort.startsWith("-") ? "descending" : "ascending") : undefined}
                    >
                      {c.sortable ? (
                        <button
                          type="button"
                          className={cn("inline-flex items-center gap-1 hover:text-foreground", c.align === "right" && "flex-row-reverse")}
                          onClick={() => table.toggleSort(c.key)}
                        >
                          {c.header}
                          <Icon className={cn("size-3.5", !active && "opacity-40")} aria-hidden />
                        </button>
                      ) : (
                        c.header
                      )}
                    </TableHead>
                  );
                })}
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data.items.map((row, i) => (
                <TableRow
                  key={rowKey ? rowKey(row, i) : (row.id ?? String(i))}
                  className={cn(onRowClick && "cursor-pointer")}
                  onClick={onRowClick ? () => onRowClick(row) : undefined}
                  onKeyDown={onRowClick ? (e) => e.key === "Enter" && onRowClick(row) : undefined}
                  tabIndex={onRowClick ? 0 : undefined}
                >
                  {columns.map((c) => (
                    <TableCell key={c.key} className={cn("tabular-nums", c.align === "right" && "text-right", c.className)}>
                      {c.cell(row)}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
        <span aria-live="polite">
          {total ? `${(state.page - 1) * state.page_size + 1}–${Math.min(state.page * state.page_size, total)} of ${total}` : "0 records"}
        </span>
        <div className="flex items-center gap-2">
          <Select value={String(state.page_size)} onValueChange={(v) => table.setPageSize(Number(v))}>
            <SelectTrigger className="h-8 w-28" aria-label="Rows per page">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[10, 20, 50, 100].map((n) => (
                <SelectItem key={n} value={String(n)}>
                  {n} / page
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button variant="outline" size="icon-sm" aria-label="Previous page" disabled={state.page <= 1} onClick={() => table.setPage(state.page - 1)}>
            <ChevronLeft />
          </Button>
          <span>
            Page {state.page} / {pages}
          </span>
          <Button variant="outline" size="icon-sm" aria-label="Next page" disabled={state.page >= pages} onClick={() => table.setPage(state.page + 1)}>
            <ChevronRight />
          </Button>
        </div>
      </div>
    </div>
  );
}
