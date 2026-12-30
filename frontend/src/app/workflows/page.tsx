"use client";

import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Hourglass, RefreshCw } from "lucide-react";
import { apiGet } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { PageHeader, StatCard } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { AgentTimeline } from "@/components/quote-parts";
import { ErrorState, LoadingState } from "@/components/states";
import { useCustomers, useWorkflows } from "@/lib/queries";
import { dateTime, shortId, titleCase } from "@/lib/format";
import type { WorkflowDetail, WorkflowRow } from "@/lib/types";

function RunSheet({ id, onClose }: { id: string | null; onClose: () => void }) {
  const run = useQuery({ queryKey: ["workflow", id], queryFn: () => apiGet<WorkflowDetail>(`/workflows/${id}`), enabled: !!id });
  const attempts = [...new Set((run.data?.steps ?? []).map((s) => s.attempt))];
  return (
    <Sheet open={!!id} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-xl">
        <SheetHeader>
          <SheetTitle>Workflow run {id && shortId(id)}</SheetTitle>
          <SheetDescription>Recorded node executions and LangGraph checkpoints for this run.</SheetDescription>
        </SheetHeader>
        <div className="px-4 pb-6">
          {run.isPending ? (
            <LoadingState rows={4} />
          ) : run.isError ? (
            <ErrorState error={run.error} />
          ) : (
            <div className="space-y-5 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge status={run.data.status} />
                <span className="text-muted-foreground">
                  engine {run.data.engine ?? "inline"} · {run.data.attempts} attempt(s)
                </span>
                <Link className="ml-auto text-primary underline-offset-4 hover:underline" href={`/quotes/${run.data.kind === "quote_fulfillment" ? run.data.id.slice(2) : run.data.id}`}>
                  Open quote
                </Link>
              </div>
              {run.data.last_error && <p className="rounded-md bg-destructive/10 p-2 text-destructive">Last error: {run.data.last_error}</p>}
              {run.data.pending && (
                <div className="flex gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-amber-950" role="status">
                  <Hourglass className="mt-0.5 size-4 shrink-0" aria-hidden />
                  <div>
                    <p className="font-medium">Paused at human approval · requires {run.data.pending.required_role}</p>
                    {run.data.pending.reasons.length > 0 && (
                      <ul className="mt-1 list-disc pl-5">
                        {run.data.pending.reasons.map((r) => (
                          <li key={r}>{r}</li>
                        ))}
                      </ul>
                    )}
                    <p className="mt-1 text-xs">The run resumes only through an authorized approve/reject action. Agents cannot approve.</p>
                  </div>
                </div>
              )}
              {attempts.length === 0 && <p className="text-muted-foreground">No node executions recorded (seeded or legacy run).</p>}
              {attempts.map((a) => (
                <section key={a} aria-label={`Attempt ${a}`}>
                  <h3 className="mb-2 font-medium">Attempt {a}</h3>
                  <AgentTimeline steps={(run.data.steps ?? []).filter((s) => s.attempt === a)} />
                </section>
              ))}
              {!!run.data.checkpoints?.length && (
                <details>
                  <summary className="cursor-pointer text-muted-foreground">{run.data.checkpoints.length} checkpoints</summary>
                  <ol className="mt-2 space-y-1 font-mono text-xs">
                    {run.data.checkpoints.map((c) => (
                      <li key={c.checkpoint_id}>
                        step {c.step} · {c.source} · next: {c.next.length ? c.next.map(titleCase).join(", ") : "end"} · {dateTime(c.created_at)}
                      </li>
                    ))}
                  </ol>
                </details>
              )}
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
    { key: "kind", header: "Workflow", cell: (r) => (r.kind === "quote_fulfillment" ? `Fulfillment · ${r.engine ?? "inline"}` : `RFQ · ${r.engine ?? "inline"}`) },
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
        description="LangGraph RFQ runs: checkpoints, attempts, human-approval pauses and recorded node executions."
        actions={
          <Button variant="outline" size="sm" onClick={() => { runs.refetch(); all.refetch(); }}>
            <RefreshCw /> Refresh
          </Button>
        }
      />
      <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <StatCard label="Total runs" value={all.data?.total ?? "—"} />
        <StatCard label="Completed" value={counts.completed ?? 0} tone="good" />
        <StatCard label="Awaiting approval" value={counts.awaiting_approval ?? 0} />
        <StatCard label="Running / retryable" value={(counts.running ?? 0) + (counts.retryable ?? 0)} tone={counts.retryable ? "warn" : undefined} />
        <StatCard label="Runs with retries" value={retries} />
      </div>
      <DataTable caption="Workflow runs" table={table} query={runs} columns={columns} statuses={["running", "awaiting_approval", "awaiting_customer", "retryable", "needs_customer", "completed", "failed", "expired"]} emptyTitle="No workflow runs" onRowClick={(r) => setOpen(r.id)} />
      <RunSheet id={open} onClose={() => setOpen(null)} />
    </>
  );
}
