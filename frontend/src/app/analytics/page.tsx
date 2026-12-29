"use client";

import { useMemo, useState } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { PageHeader, Section, StatCard } from "@/components/page";
import { EmptyState, QueryState } from "@/components/states";
import { MoneyBarChart, ShareDonut, StatusBarChart, TrendLineChart } from "@/components/charts";
import { useAnalytics, useCustomers, useProducts, useQuotes } from "@/lib/queries";
import { money, percent, toDate } from "@/lib/format";
import type { Quote } from "@/lib/types";

const OPEN = new Set(["review", "approval", "approved", "sent"]);

function dayKey(d: Date) {
  return d.toISOString().slice(0, 10);
}

export default function AnalyticsPage() {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [customer, setCustomer] = useState("all");
  const [sku, setSku] = useState("all");
  const summary = useAnalytics();
  const quotes = useQuotes({ page_size: 1000, sort: "created_at" });
  const customers = useCustomers({ page_size: 1000, sort: "name" });
  const products = useProducts({ page_size: 1000, sort: "id" });
  const cname = (id: string) => customers.data?.items.find((c) => c.id === id)?.name ?? id;

  const filtered = useMemo(() => {
    return (quotes.data?.items ?? []).filter((q: Quote) => {
      const d = toDate(q.created_at);
      if (from && d && dayKey(d) < from) return false;
      if (to && d && dayKey(d) > to) return false;
      if (customer !== "all" && q.customer !== customer) return false;
      if (sku !== "all" && !q.items.some((i) => i.sku === sku)) return false;
      return true;
    });
  }, [quotes.data, from, to, customer, sku]);

  const m = useMemo(() => {
    const ordered = filtered.filter((q) => q.status === "ordered");
    const booked = ordered.reduce((s, q) => s + q.total, 0);
    const bookedCost = ordered.reduce((s, q) => s + (q.cost ?? 0), 0);
    const closed = filtered.filter((q) => q.status === "ordered" || q.status === "rejected").length;
    const status: Record<string, number> = {};
    filtered.forEach((q) => (status[q.status] = (status[q.status] ?? 0) + 1));
    const byCustomer = new Map<string, { customer: string; pipeline: number; booked: number }>();
    filtered.forEach((q) => {
      const row = byCustomer.get(q.customer) ?? { customer: cname(q.customer), pipeline: 0, booked: 0 };
      if (OPEN.has(q.status)) row.pipeline += q.total;
      if (q.status === "ordered") row.booked += q.total;
      byCustomer.set(q.customer, row);
    });
    const byDay = new Map<string, { day: string; quoted: number; booked: number; profit: number }>();
    filtered.forEach((q) => {
      const d = toDate(q.created_at);
      const k = d ? dayKey(d) : "unknown";
      const row = byDay.get(k) ?? { day: k, quoted: 0, booked: 0, profit: 0 };
      row.quoted += q.total;
      if (q.status === "ordered") {
        row.booked += q.total;
        row.profit += q.total - (q.cost ?? 0);
      }
      byDay.set(k, row);
    });
    const byProduct = new Map<string, { name: string; value: number }>();
    filtered
      .filter((q) => q.status === "ordered")
      .flatMap((q) => q.items)
      .forEach((i) => {
        const row = byProduct.get(i.sku) ?? { name: i.name, value: 0 };
        row.value += i.total;
        byProduct.set(i.sku, row);
      });
    return {
      booked,
      gp: booked - bookedCost,
      margin: booked ? ((booked - bookedCost) / booked) * 100 : null,
      conversion: closed ? (ordered.length / closed) * 100 : null,
      pipeline: filtered.filter((q) => OPEN.has(q.status)).reduce((s, q) => s + q.total, 0),
      status,
      byCustomer: [...byCustomer.values()].sort((a, b) => b.pipeline + b.booked - (a.pipeline + a.booked)).slice(0, 12),
      byDay: [...byDay.values()].sort((a, b) => a.day.localeCompare(b.day)),
      byProduct: [...byProduct.values()].sort((a, b) => b.value - a.value).slice(0, 8),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtered, customers.data]);

  const filtersActive = from || to || customer !== "all" || sku !== "all";

  return (
    <>
      <PageHeader title="Analytics" description="Sales pipeline and margin analytics computed from the tenant's quotation ledger. Booked order value is not recognized revenue." />
      <Section title="Filters">
        <div className="grid gap-4 md:grid-cols-[1fr_1fr_1.5fr_1.5fr_auto] md:items-end">
          <div className="space-y-1.5">
            <Label htmlFor="from">From</Label>
            <Input id="from" type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="to">To</Label>
            <Input id="to" type="date" value={to} onChange={(e) => setTo(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="f-customer">Customer</Label>
            <Select value={customer} onValueChange={setCustomer}>
              <SelectTrigger id="f-customer" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All customers</SelectItem>
                {customers.data?.items.map((c) => (
                  <SelectItem key={c.id} value={c.id}>
                    {c.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="f-product">Product</Label>
            <Select value={sku} onValueChange={setSku}>
              <SelectTrigger id="f-product" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All products</SelectItem>
                {products.data?.items.map((p) => (
                  <SelectItem key={p.id} value={p.id}>
                    {p.id} · {p.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <Button variant="ghost" disabled={!filtersActive} onClick={() => { setFrom(""); setTo(""); setCustomer("all"); setSku("all"); }}>
            Clear
          </Button>
        </div>
      </Section>

      <QueryState query={quotes} rows={6}>
        {() => (
          <>
            <div className="my-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
              <StatCard label="Quotes in scope" value={filtered.length} hint={summary.data ? `${summary.data.quotes} total in tenant` : undefined} />
              <StatCard label="Open pipeline" value={money(m.pipeline)} />
              <StatCard label="Booked order value" value={money(m.booked)} />
              <StatCard label="Gross profit (booked)" value={money(m.gp)} hint={`Margin ${percent(m.margin, 2)}`} />
              <StatCard label="Closed conversion" value={percent(m.conversion, 1)} />
            </div>
            {!filtered.length ? (
              <EmptyState title="No quotations in scope" description="Adjust the filters or process RFQs to populate analytics." />
            ) : (
              <div className="grid gap-6 lg:grid-cols-2">
                <Section title="Quoted vs booked value over time">
                  <TrendLineChart data={m.byDay} xKey="day" lines={[{ key: "quoted", name: "Quoted" }, { key: "booked", name: "Booked" }, { key: "profit", name: "Gross profit" }]} />
                </Section>
                <Section title="Quotes by status">
                  <StatusBarChart data={m.status} />
                </Section>
                <Section title="Pipeline and bookings by customer">
                  <MoneyBarChart data={m.byCustomer} xKey="customer" bars={[{ key: "pipeline", name: "Open pipeline" }, { key: "booked", name: "Booked" }]} />
                </Section>
                <Section title="Booked value by product">
                  {m.byProduct.length ? <ShareDonut data={m.byProduct} /> : <EmptyState title="No booked orders in scope" />}
                </Section>
              </div>
            )}
          </>
        )}
      </QueryState>
    </>
  );
}
