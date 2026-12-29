"use client";

import { useState } from "react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { dateTime, money } from "@/lib/format";
import { useCustomers, useOutbox } from "@/lib/queries";
import type { OutboxMessage } from "@/lib/types";

export default function OutboxPage() {
  const table = useTableState({ sort: "-created_at" });
  const outbox = useOutbox(table.params);
  const customers = useCustomers({ page_size: 1000 });
  const name = (id: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id;
  const [open, setOpen] = useState<OutboxMessage | null>(null);
  const columns: Column<OutboxMessage>[] = [
    { key: "created_at", header: "Queued", sortable: true, cell: (m) => <span className="whitespace-nowrap">{dateTime(m.created_at)}</span> },
    { key: "customer", header: "Recipient", sortable: true, cell: (m) => m.message.to ?? name(m.customer) },
    { key: "subject", header: "Subject", cell: (m) => m.message.subject },
    { key: "total", header: "Quote total", align: "right", cell: (m) => money(m.quote?.total) },
    { key: "delivery", header: "Delivery", cell: (m) => <StatusBadge status={m.status ?? m.delivery} /> },
  ];
  return (
    <>
      <PageHeader title="Email outbox" description="Approved quotations queued for the customer. Development mode never sends real external email." />
      <DataTable caption="Email outbox" table={table} query={outbox} columns={columns} emptyTitle="Outbox is empty" emptyDescription="Messages are queued when an approved quotation is sent." onRowClick={setOpen} />
      <Dialog open={!!open} onOpenChange={(o) => !o && setOpen(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{open?.message.subject}</DialogTitle>
            <DialogDescription>
              To {open?.message.to ?? name(open?.customer ?? "")} · {open?.delivery}
            </DialogDescription>
          </DialogHeader>
          <pre className="max-h-[60vh] overflow-auto rounded-md bg-muted p-3 text-sm whitespace-pre-wrap">{open?.message.body}</pre>
        </DialogContent>
      </Dialog>
    </>
  );
}
