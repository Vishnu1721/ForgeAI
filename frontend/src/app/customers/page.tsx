"use client";

import { useState } from "react";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { LoadingState } from "@/components/states";
import { useCustomers, useQuotes } from "@/lib/queries";
import { money } from "@/lib/format";
import type { Customer } from "@/lib/types";
import Link from "next/link";

function CustomerSheet({ customer, onClose }: { customer: Customer | null; onClose: () => void }) {
  const quotes = useQuotes({ q: customer?.id ?? "", page_size: 50, sort: "-created_at" });
  const own = quotes.data?.items.filter((q) => q.customer === customer?.id) ?? [];
  const booked = own.filter((q) => q.status === "ordered").reduce((s, q) => s + q.total, 0);
  return (
    <Sheet open={!!customer} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>{customer?.name}</SheetTitle>
          <SheetDescription>Account {customer?.id}</SheetDescription>
        </SheetHeader>
        <div className="space-y-4 px-4 pb-6 text-sm">
          <dl className="grid grid-cols-2 gap-2">
            <dt className="text-muted-foreground">Account discount</dt>
            <dd>{customer?.discount}%</dd>
            <dt className="text-muted-foreground">Contract prices</dt>
            <dd>{Object.keys(customer?.contract ?? {}).length}</dd>
            <dt className="text-muted-foreground">Booked order value</dt>
            <dd>{money(booked)}</dd>
          </dl>
          {!!Object.keys(customer?.contract ?? {}).length && (
            <ul className="divide-y rounded-md border">
              {Object.entries(customer!.contract!).map(([sku, cents]) => (
                <li key={sku} className="flex justify-between p-2">
                  <span className="font-mono text-xs">{sku}</span>
                  <span>{money(cents)} / unit</span>
                </li>
              ))}
            </ul>
          )}
          <h3 className="font-medium">Recent quotations</h3>
          {quotes.isPending ? (
            <LoadingState rows={3} />
          ) : own.length ? (
            <ul className="divide-y rounded-md border">
              {own.map((q) => (
                <li key={q.id}>
                  <Link href={`/quotes/${q.id}`} className="flex items-center justify-between p-2 hover:bg-muted/50">
                    <span>{money(q.total)}</span>
                    <StatusBadge status={q.status} />
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-muted-foreground">No quotations for this account.</p>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

export default function CustomersPage() {
  const table = useTableState({ sort: "name" });
  const customers = useCustomers(table.params);
  const [selected, setSelected] = useState<Customer | null>(null);
  const columns: Column<Customer>[] = [
    { key: "id", header: "Account", sortable: true, cell: (c) => <span className="font-mono text-xs">{c.id}</span> },
    { key: "name", header: "Customer", sortable: true, cell: (c) => <span className="font-medium">{c.name}</span> },
    ...(customers.data?.items.some((c) => c.segment) ? [{ key: "segment", header: "Segment", sortable: true, cell: (c: Customer) => c.segment ?? "—" }] : []),
    { key: "discount", header: "Discount", sortable: true, align: "right", cell: (c) => `${c.discount}%` },
    { key: "contract", header: "Contract prices", align: "right", cell: (c) => Object.keys(c.contract ?? {}).length },
  ];
  return (
    <>
      <PageHeader title="Customer accounts" description="CRM accounts, discount levels and contract pricing." />
      <DataTable caption="Customer accounts" table={table} query={customers} columns={columns} searchPlaceholder="Search customers…" emptyTitle="No customers" onRowClick={setSelected} />
      <CustomerSheet customer={selected} onClose={() => setSelected(null)} />
    </>
  );
}
