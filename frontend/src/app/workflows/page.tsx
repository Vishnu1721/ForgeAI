"use client";

import { useState } from "react";
import { RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { PageHeader, StatCard } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { AgentTimeline } from "@/components/quote-parts";
import { ErrorState, LoadingState } from "@/components/states";
import { useCustomers, useQuote, useWorkflows } from "@/lib/queries";
import { shortId } from "@/lib/format";
import type { WorkflowRow } from "@/lib/types";

function RunSheet({ id, onClose }: { id: string | null; onClose: () => void }) {
  const quote = useQuote(id ?? undefined);
  return (
    <Sheet open={!!id} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>Workflow run {id && shortId(id)}</SheetTitle>
          <SheetDescription>Recorded agent steps for this run.</SheetDescription>
        </SheetHeader>
        <div className="px-4 pb-6">
          {quote.isPending ? (
            <LoadingState rows={4} />
          ) : quote.isError ? (
            <ErrorState error={quote.error} />
          ) : (
            <div className="space-y-4">
              <p className="text-sm">
                Quote status <StatusBadge status={quote.data.status} />
              </p>
              <AgentTimeline steps={quote.data.agent_trace} />
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

export default function WorkflowsPage() {
  const table = useTableState();
  const runs = useWorkflows(table.params);
  const all = useWorkflows({ page_size: 1000 });
  const customers = useCustomers({ page_size: 1000 });
  const name = (id?: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id ?? "—";
  const [open, setOpen] = useState<string | null>(null);
  const counts = (all.data?.items ?? []).reduce<Record<string, number>>((acc, r) => ({ ...acc, [r.status ?? "unknown"]: (acc[r.status ?? "unknown"] ?? 0) + 1 }), {});
  const retries = (all.data?.items ?? []).filter((r) => r.attempts > 1).length;

  const columns: Column<WorkflowRow>[] = [
    { key: "id", header: "Run", cell: (r) => <span className="font-mono text-xs">{shortId(r.id)}</span> },
    { key: "customer", header: "Customer", sortable: true, cell: (r) => name(r.customer) },
    { key: "mode", header: "Extraction", cell: (r) => r.mode ?? "—" },
    { key: "items", header: "Lines", align: "right", sortable: true, cell: (r) => r.items ?? 0 },
    { key: "attempts", header: "Attempts", align: "right", sortable: true, cell: (r) => r.attempts },
    { key: "status", header: "Status", sortable: true, cell: (r) => <StatusBadge status={r.status} /> },
  ];
  return (
    <>
      <PageHeader
        title="Workflow execution monitor"
        description="RFQ processing runs with checkpoint status, attempts and recorded agent traces."
        actions={
          <Button variant="outline" size="sm" onClick={() => { runs.refetch(); all.refetch(); }}>
            <RefreshCw /> Refresh
          </Button>
        }
      />
      <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard label="Total runs" value={all.data?.total ?? "—"} />
        <StatCard label="Completed" value={counts.completed ?? 0} tone="good" />
        <StatCard label="Running / retryable" value={(counts.running ?? 0) + (counts.retryable ?? 0)} tone={counts.retryable ? "warn" : undefined} />
        <StatCard label="Runs with retries" value={retries} />
      </div>
      <DataTable caption="Workflow runs" table={table} query={runs} columns={columns} statuses={["running", "extracted", "retryable", "completed", "failed"]} emptyTitle="No workflow runs" onRowClick={(r) => setOpen(r.id)} />
      <RunSheet id={open} onClose={() => setOpen(null)} />
    </>
  );
}
