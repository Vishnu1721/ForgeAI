"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertTriangle, BadgeDollarSign, CheckSquare, FileText, Plus, ShoppingCart, TrendingUp } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHeader, Section, StatCard } from "@/components/page";
import { QueryState, EmptyState } from "@/components/states";
import { StatusBarChart } from "@/components/charts";
import { StatusBadge } from "@/components/status-badge";
import { useAnalytics, useCustomers, useQuotes } from "@/lib/queries";
import { dateTime, money, percent } from "@/lib/format";

export default function OverviewPage() {
  const router = useRouter();
  const analytics = useAnalytics();
  const recent = useQuotes({ sort: "-created_at", page_size: 6 });
  const approvals = useQuotes({ status: "approval", page_size: 5, sort: "-total" });
  const customers = useCustomers({ page_size: 1000 });
  const name = (id: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id;

  return (
    <>
      <PageHeader
        title="Overview"
        description="Live metrics from the quotation ledger for your tenant."
        actions={
          <Button asChild>
            <Link href="/workspace">
              <Plus /> New RFQ
            </Link>
          </Button>
        }
      />
      <QueryState query={analytics} rows={2}>
        {(a) => (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard label="Open pipeline" value={money(a.open_pipeline)} hint="Review, approval, approved and sent quotes" icon={TrendingUp} />
            <StatCard label="Booked order value" value={money(a.booked_order_value)} hint="Accepted quotes (not recognized revenue)" icon={ShoppingCart} />
            <StatCard label="Gross margin" value={percent(a.gross_margin_percent, 2)} hint={`Gross profit ${money(a.gross_profit)}`} icon={BadgeDollarSign} />
            <StatCard
              label="Closed conversion"
              value={percent(a.closed_quote_conversion_percent, 1)}
              hint={`${a.quotes} quotes · ${a.clarification_count} need clarification`}
              icon={FileText}
              tone={a.clarification_count ? "warn" : undefined}
            />
          </div>
        )}
      </QueryState>

      <div className="mt-6 grid gap-6 lg:grid-cols-5">
        <Section title="Quotes by status" description="Click a bar to open the filtered quotation list." className="lg:col-span-3">
          <QueryState query={analytics} isEmpty={(a) => !a.quotes} empty={<EmptyState title="No quotes yet" description="Process an RFQ to populate the pipeline." />}>
            {(a) => <StatusBarChart data={a.status_counts} onSelect={(s) => router.push(`/quotes?status=${encodeURIComponent(s)}`)} />}
          </QueryState>
        </Section>
        <Section
          title="Awaiting manager approval"
          className="lg:col-span-2"
          actions={
            <Button variant="ghost" size="sm" asChild>
              <Link href="/approvals">
                <CheckSquare /> Approval center
              </Link>
            </Button>
          }
        >
          <QueryState query={approvals} isEmpty={(d) => !d.items.length} empty={<EmptyState title="No pending approvals" />}>
            {(d) => (
              <ul className="divide-y">
                {d.items.map((q) => (
                  <li key={q.id}>
                    <Link href={`/quotes/${q.id}`} className="flex items-center justify-between gap-2 py-2 hover:underline">
                      <span className="truncate">{name(q.customer)}</span>
                      <span className="tabular-nums font-medium">{money(q.total)}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </QueryState>
        </Section>
      </div>

      <Section title="Recent quotations" className="mt-6">
        <QueryState query={recent} isEmpty={(d) => !d.items.length} empty={<EmptyState title="No quotations yet" action={<Button asChild size="sm"><Link href="/workspace">Process an RFQ</Link></Button>} />}>
          {(d) => (
            <ul className="divide-y">
              {d.items.map((q) => (
                <li key={q.id}>
                  <Link href={`/quotes/${q.id}`} className="grid grid-cols-[1fr_auto] items-center gap-2 py-3 hover:bg-muted/40 sm:grid-cols-[2fr_1fr_1fr_auto]">
                    <span className="truncate font-medium">{name(q.customer)}</span>
                    <span className="hidden text-sm text-muted-foreground sm:block">{dateTime(q.created_at)}</span>
                    <span className="hidden text-right tabular-nums sm:block">{money(q.total)}</span>
                    <span className="flex items-center gap-2">
                      {q.issues.length > 0 && <AlertTriangle className="size-4 text-amber-600" aria-label="Has issues" />}
                      <StatusBadge status={q.status} />
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </QueryState>
      </Section>
    </>
  );
}
