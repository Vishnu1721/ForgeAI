"use client";

import { useSearchParams, useRouter } from "next/navigation";
import { AlertTriangle } from "lucide-react";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { useCustomers, useQuotes } from "@/lib/queries";
import { dateTime, money, percent, shortId } from "@/lib/format";
import { QUOTE_STATUSES, type Quote } from "@/lib/types";

export default function QuotesPage() {
  const router = useRouter();
  const params = useSearchParams();
  const table = useTableState({ status: params.get("status") ?? "", sort: "-created_at" });
  const quotes = useQuotes(table.params);
  const customers = useCustomers({ page_size: 1000 });
  const name = (id: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id;

  const columns: Column<Quote>[] = [
    { key: "id", header: "Quote", cell: (q) => <span className="font-mono text-xs">{q.number ?? shortId(q.id)}</span> },
    { key: "customer", header: "Customer", sortable: true, cell: (q) => name(q.customer) },
    { key: "created_at", header: "Created", sortable: true, cell: (q) => <span className="whitespace-nowrap text-sm">{dateTime(q.created_at)}</span> },
    { key: "items", header: "Lines", cell: (q) => q.items.length, align: "right" },
    { key: "total", header: "Total", sortable: true, align: "right", cell: (q) => <span className="font-medium">{money(q.total)}</span> },
    {
      key: "margin",
      header: "Margin",
      align: "right",
      cell: (q) => (q.cost !== undefined && q.total ? percent(((q.total - q.cost) / q.total) * 100, 1) : "—"),
    },
    {
      key: "status",
      header: "Status",
      sortable: true,
      cell: (q) => (
        <span className="flex items-center gap-1.5">
          <StatusBadge status={q.status} />
          {q.issues.length > 0 && <AlertTriangle className="size-3.5 text-amber-600" aria-label={`${q.issues.length} issues`} />}
        </span>
      ),
    },
  ];

  return (
    <>
      <PageHeader title="Quotations" description="All draft, pending, sent and closed quotations." />
      <DataTable
        caption="Quotations"
        table={table}
        query={quotes}
        columns={columns}
        statuses={QUOTE_STATUSES}
        searchPlaceholder="Search quotes, SKUs, customers…"
        emptyTitle="No quotations match"
        onRowClick={(q) => router.push(`/quotes/${q.id}`)}
      />
    </>
  );
}
