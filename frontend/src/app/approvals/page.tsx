"use client";

import { cn } from "@/lib/utils";
import Link from "next/link";
import { useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/page";
import { StatusBadge } from "@/components/status-badge";
import { EmptyState, QueryState } from "@/components/states";
import { QuoteActions } from "@/components/quote-parts";
import { useCustomers, useMe, useQuotes } from "@/lib/queries";
import { dateTime, money, percent } from "@/lib/format";
import type { Quote } from "@/lib/types";

function reasons(q: Quote) {
  const r: string[] = [];
  q.items.forEach((i) => {
    if (i.pricing && i.margin !== undefined && i.margin < i.pricing.minimum_margin) r.push(`${i.sku} margin ${percent(i.margin, 2)} below minimum ${i.pricing.minimum_margin}%`);
  });
  if (q.status === "approval" && !r.length) r.push("Total exceeds the approval threshold");
  return r;
}

export default function ApprovalsPage() {
  const me = useMe();
  const [tab, setTab] = useState<"approval" | "review">("approval");
  const quotes = useQuotes({ status: tab, sort: "-total", page_size: 100 });
  const customers = useCustomers({ page_size: 1000 });
  const name = (id: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id;

  return (
    <>
      <PageHeader title="Approval center" description="Quotations awaiting human decision. Agents never approve their own quotations." />
      {/* A filter, not tabs: there are no separate tab panels, so plain toggle buttons carry the right semantics. */}
      <div role="group" aria-label="Queue" className="mb-4 inline-flex rounded-lg bg-muted p-1">
        {(
          [
            ["approval", "Manager approval"],
            ["review", "Sales review"],
          ] as const
        ).map(([value, label]) => (
          <button
            key={value}
            type="button"
            aria-pressed={tab === value}
            onClick={() => setTab(value)}
            className={cn(
              "rounded-md px-3 py-1 text-sm font-medium transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
              tab === value ? "bg-background text-foreground shadow-sm" : "text-foreground/80 hover:text-foreground",
            )}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === "approval" && me.data?.role === "sales" && (
        <p className="mb-4 text-sm text-muted-foreground">You can view and reject these quotations; approval requires a manager.</p>
      )}
      <QueryState query={quotes} isEmpty={(d) => !d.items.length} empty={<EmptyState title="Nothing awaiting a decision" />}>
        {(d) => (
          <div className="grid gap-4 lg:grid-cols-2">
            {d.items.map((q) => (
              <Card key={q.id}>
                <CardHeader className="flex flex-row items-start justify-between gap-2">
                  <div>
                    <CardTitle className="text-base">
                      <Link href={`/quotes/${q.id}`} className="hover:underline">
                        {name(q.customer)}
                      </Link>
                    </CardTitle>
                    <p className="text-xs text-muted-foreground">
                      {q.number ?? q.id.slice(0, 10)} · {dateTime(q.created_at)}
                    </p>
                  </div>
                  <StatusBadge status={q.status} />
                </CardHeader>
                <CardContent className="space-y-3 text-sm">
                  <div className="flex gap-6">
                    <div>
                      <p className="text-xs text-muted-foreground">Total</p>
                      <p className="text-lg font-semibold tabular-nums">{money(q.total)}</p>
                    </div>
                    {q.cost !== undefined && (
                      <div>
                        <p className="text-xs text-muted-foreground">Gross margin</p>
                        <p className="text-lg font-semibold tabular-nums">{q.total ? percent(((q.total - q.cost) / q.total) * 100, 2) : "—"}</p>
                      </div>
                    )}
                    <div>
                      <p className="text-xs text-muted-foreground">Lines</p>
                      <p className="text-lg font-semibold">{q.items.length}</p>
                    </div>
                  </div>
                  {tab === "approval" && (
                    <ul className="list-disc pl-5 text-amber-800 dark:text-amber-200">
                      {reasons(q).map((r) => (
                        <li key={r}>{r}</li>
                      ))}
                    </ul>
                  )}
                  <QuoteActions quote={q} />
                </CardContent>
              </Card>
            ))}
          </div>
        )}
      </QueryState>
    </>
  );
}
