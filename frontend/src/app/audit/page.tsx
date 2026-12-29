"use client";

import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { dateTime, shortId, titleCase } from "@/lib/format";
import { useAudit } from "@/lib/queries";
import type { AuditEntry } from "@/lib/types";

export default function AuditPage() {
  const table = useTableState({ sort: "-created_at" });
  const audit = useAudit(table.params);
  const columns: Column<AuditEntry>[] = [
    { key: "created_at", header: "Time", sortable: true, cell: (e) => <span className="whitespace-nowrap">{dateTime(e.created_at)}</span> },
    { key: "action", header: "Action", sortable: true, cell: (e) => <span className="font-medium">{titleCase(e.action)}</span> },
    { key: "record", header: "Record", cell: (e) => <span className="font-mono text-xs">{shortId(e.record)}</span> },
    { key: "actor", header: "Actor", sortable: true, cell: (e) => e.actor ?? "—" },
    { key: "details", header: "Details", cell: (e) => (e.details ? <code className="text-xs">{JSON.stringify(e.details).slice(0, 120)}</code> : "—") },
  ];
  return (
    <>
      <PageHeader title="Audit logs" description="Immutable record of quote lifecycle, pricing and cost changes for this tenant." />
      <DataTable caption="Audit log" table={table} query={audit} columns={columns} searchPlaceholder="Search actions or records…" emptyTitle="No audit events" />
    </>
  );
}
