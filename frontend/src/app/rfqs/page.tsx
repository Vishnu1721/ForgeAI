"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { useCustomers, useInbox } from "@/lib/queries";
import { dateTime, shortId } from "@/lib/format";
import type { InboxEntry } from "@/lib/types";

export default function RfqInboxPage() {
  const router = useRouter();
  const table = useTableState({ sort: "-created_at" });
  const inbox = useInbox(table.params);
  const customers = useCustomers({ page_size: 1000 });
  const name = (id: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id;

  const columns: Column<InboxEntry>[] = [
    { key: "created_at", header: "Received", sortable: true, cell: (r) => <span className="whitespace-nowrap text-sm">{dateTime(r.created_at)}</span> },
    { key: "customer", header: "Customer", sortable: true, cell: (r) => name(r.customer) },
    { key: "text", header: "Request", cell: (r) => <span className="line-clamp-2 max-w-xl text-sm text-muted-foreground">{r.text}</span> },
    { key: "source_id", header: "Source", cell: (r) => <span className="font-mono text-xs">{shortId(r.source_id)}</span> },
    { key: "status", header: "Initial routing", sortable: true, cell: (r) => <StatusBadge status={r.status} /> },
  ];

  return (
    <>
      <PageHeader
        title="RFQ inbox"
        description="Every request for quotation received by the tenant, with its initial routing outcome."
        actions={
          <Button asChild>
            <Link href="/workspace">
              <Plus /> New RFQ
            </Link>
          </Button>
        }
      />
      <DataTable
        caption="RFQ inbox"
        table={table}
        query={inbox}
        columns={columns}
        statuses={["clarification", "review", "approval"]}
        searchPlaceholder="Search requests…"
        emptyTitle="No RFQs received"
        emptyDescription="Paste or upload a request in the processing workspace."
        onRowClick={(r) => router.push(`/quotes/${r.id}`)}
      />
    </>
  );
}
