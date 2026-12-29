"use client";

import { useState } from "react";
import { Plug, RefreshCw, Scale } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { StatusBadge } from "@/components/status-badge";
import { apiPost } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { useApiMutation } from "@/lib/queries";
import type { IntegrationRun, IntegrationStatus } from "@/lib/types";

const CIRCUIT_TONE: Record<string, string> = { closed: "completed", half_open: "retryable", open: "failed" };

function summarize(run: IntegrationRun) {
  const s = run.stats ?? {};
  if (run.error) return run.error;
  if (run.job === "reconcile") return `drift ${String(s.drift ?? 0)}`;
  return Object.entries(s)
    .filter(([k, v]) => typeof v === "number" && v && k !== "duration_ms")
    .map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`)
    .join(" · ") || "no changes";
}

type Report = Record<string, { count: number; sample: unknown[] }>;

function ReconciliationReport({ run }: { run: IntegrationRun }) {
  const sections = (["erp", "crm"] as const).flatMap((sys) =>
    Object.entries((run.stats?.[sys] as Report | undefined) ?? {}).map(([name, v]) => ({ sys, name, ...v })),
  );
  return (
    <div className="space-y-2 text-sm" aria-live="polite">
      <p className="font-medium">Reconciliation: {String(run.stats?.drift ?? 0)} differences</p>
      <ul className="grid gap-1 md:grid-cols-2">
        {sections.map((x) => (
          <li key={`${x.sys}-${x.name}`} className={x.count ? "text-amber-800 dark:text-amber-300" : "text-muted-foreground"}>
            {x.sys.toUpperCase()} · {x.name.replaceAll("_", " ")}: {x.count}
            {x.count > 0 && (
              <span className="block truncate font-mono text-xs" title={JSON.stringify(x.sample)}>
                {x.sample.slice(0, 3).map((v) => (typeof v === "string" ? v : JSON.stringify(v))).join(", ")}
                {x.count > 3 ? " …" : ""}
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function IntegrationsPanel({ data, canSync }: { data: IntegrationStatus; canSync: boolean }) {
  const [report, setReport] = useState<IntegrationRun | null>(null);
  const syncAll = useApiMutation((full: boolean) => apiPost<{ runs: IntegrationRun[] }>("/integrations/sync", { system: "all", full }), {
    invalidate: ["integrations", "products", "customers", "orders", "audit"],
    success: (r) => `Sync finished: ${r.runs.map((x) => `${x.system}/${x.job} ${x.status}`).join(", ")}`,
  });
  const reconcile = useApiMutation(() => apiPost<IntegrationRun>("/integrations/reconcile"), {
    invalidate: ["integrations"],
    success: (r) => `Reconciliation ${r.status}`,
  });
  const live = Object.values(data).some((s) => s.configured);
  return (
    <div className="space-y-4">
      <ul className="divide-y rounded-md border">
        {Object.entries(data).map(([name, s]) => (
          <li key={name} className="space-y-2 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="flex items-center gap-2 font-medium">
                <Plug className="size-4 text-muted-foreground" aria-hidden /> {name.toUpperCase()}
                {s.label ? <span className="text-xs font-normal text-muted-foreground">{String(s.label)}</span> : null}
              </span>
              <span className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
                Provider: {s.provider}
                <StatusBadge status={s.mode} />
                {"healthy" in s && <StatusBadge status={s.healthy ? "completed" : "failed"} />}
                {s.circuit ? <span>circuit <StatusBadge status={CIRCUIT_TONE[s.circuit.state] ?? s.circuit.state} /></span> : null}
                {s.latency_ms !== undefined ? <span className="tabular-nums">{String(s.latency_ms)} ms</span> : null}
              </span>
            </div>
            {s.note ? <p className="text-xs text-muted-foreground">{String(s.note)}</p> : null}
            {s.endpoint ? (
              <p className="text-xs text-muted-foreground">
                Endpoint {String(s.endpoint)} · tenant {String(s.tenant)}
                {s.circuit?.state === "open" ? ` · retry in ${s.circuit.retry_in_seconds}s` : ""}
              </p>
            ) : null}
          </li>
        ))}
      </ul>
      {live && canSync && (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => syncAll.mutate(false)} disabled={syncAll.isPending}>
            <RefreshCw /> Sync now
          </Button>
          <Button size="sm" variant="outline" onClick={() => syncAll.mutate(true)} disabled={syncAll.isPending}>
            <RefreshCw /> Full resync
          </Button>
          <Button size="sm" variant="outline" disabled={reconcile.isPending} onClick={async () => setReport(await reconcile.mutateAsync())}>
            <Scale /> Reconcile
          </Button>
        </div>
      )}
      {report && <ReconciliationReport run={report} />}
      {live && (
        <Table>
          <caption className="sr-only">Recent integration runs</caption>
          <TableHeader>
            <TableRow>
              <TableHead>Job</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>Result</TableHead>
              <TableHead>Started</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {Object.values(data)
              .flatMap((s) => s.recent_runs ?? [])
              .sort((a, b) => String(b.started_at).localeCompare(String(a.started_at)))
              .slice(0, 8)
              .map((r) => (
                <TableRow key={r.id}>
                  <TableCell className="font-mono text-xs">{r.system}/{r.job}</TableCell>
                  <TableCell><StatusBadge status={r.status === "succeeded" ? "completed" : r.status} /></TableCell>
                  <TableCell className="max-w-md truncate text-xs" title={summarize(r)}>{summarize(r)}</TableCell>
                  <TableCell className="text-xs">{dateTime(r.started_at)}</TableCell>
                </TableRow>
              ))}
          </TableBody>
        </Table>
      )}
    </div>
  );
}
