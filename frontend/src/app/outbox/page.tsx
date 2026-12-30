"use client";

import { useState } from "react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { dateTime, money } from "@/lib/format";
import { useApiMutation, useCustomers, useMe, useOutbox } from "@/lib/queries";
import { apiPost } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { FileText, RotateCcw } from "lucide-react";
import { HtmlPreview, openPdf } from "@/components/document-parts";
import type { OutboxMessage } from "@/lib/types";

export default function OutboxPage() {
  const table = useTableState({ sort: "-created_at" });
  const outbox = useOutbox(table.params);
  const customers = useCustomers({ page_size: 1000 });
  const name = (id: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id;
  const [open, setOpen] = useState<OutboxMessage | null>(null);
  const me = useMe();
  const canOperate = !!me.data?.permissions?.includes("workflow:operate");
  const retry = useApiMutation((id: string) => apiPost<{ status: string; error?: string }>(`/outbox/${id}/retry`), {
    invalidate: ["outbox"],
    success: (r) => `Delivery ${r.status}`,
  });
  const columns: Column<OutboxMessage>[] = [
    { key: "created_at", header: "Queued", sortable: true, cell: (m) => <span className="whitespace-nowrap">{dateTime(m.created_at)}</span> },
    { key: "customer", header: "Recipient", sortable: true, cell: (m) => m.message.to ?? name(m.customer) },
    { key: "subject", header: "Subject", cell: (m) => m.message.subject },
    { key: "total", header: "Quote total", align: "right", cell: (m) => money(m.quote?.total) },
    { key: "kind", header: "Type", cell: (m) => (m.kind ?? "quotation").replace("_", " ") },
    { key: "delivery", header: "Delivery", cell: (m) => <StatusBadge status={m.status ?? m.delivery} /> },
    { key: "attempts", header: "Attempts", align: "right", cell: (m) => m.attempts ?? 0 },
  ];
  return (
    <>
      <PageHeader title="Email outbox" description="Messages for approved quotations and orders. Simulated by default; with FORGE_EMAIL_MODE=smtp they go to a local capture server (Mailpit) only, never to real recipients." />
      <DataTable caption="Email outbox" table={table} query={outbox} columns={columns} emptyTitle="Outbox is empty" emptyDescription="Messages are queued when an approved quotation is sent." onRowClick={setOpen} />
      <Dialog open={!!open} onOpenChange={(o) => !o && setOpen(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{open?.message.subject}</DialogTitle>
            <DialogDescription>
              To {open?.message.to ?? name(open?.customer ?? "")} · {open?.status} via {open?.delivery}
              {open?.sent_at ? ` · delivered ${dateTime(open.sent_at)}` : ""}
            </DialogDescription>
          </DialogHeader>
          {open?.last_error && (
            <p role="alert" className="rounded-md bg-destructive/10 p-2 text-sm text-destructive">
              {open.last_error}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            {open?.document_id && (
              <Button variant="outline" size="sm" onClick={() => openPdf(`/documents/${open.document_id}`)}>
                <FileText /> Attachment
              </Button>
            )}
            {open && canOperate && ["failed", "dead"].includes(open.status ?? "") && (
              <Button size="sm" disabled={retry.isPending} onClick={async () => setOpen({ ...open, ...(await retry.mutateAsync(open.id)) })}>
                <RotateCcw /> Retry delivery
              </Button>
            )}
          </div>
          {open?.message.body_html ? (
            <HtmlPreview html={open.message.body_html} title="Email HTML" />
          ) : (
            <pre className="max-h-[60vh] overflow-auto rounded-md bg-muted p-3 text-sm whitespace-pre-wrap">{open?.message.body}</pre>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
