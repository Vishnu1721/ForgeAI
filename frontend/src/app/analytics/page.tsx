"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Download, Info } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { PageHeader, Section, StatCard } from "@/components/page";
import { EmptyState, QueryState } from "@/components/states";
import { MoneyBarChart, TrendLineChart } from "@/components/charts";
import { apiDownload, apiGet } from "@/lib/api";
import { useCustomers } from "@/lib/queries";
import { money, percent } from "@/lib/format";
import type { AnalyticsOverview } from "@/lib/types";

function isoDaysAgo(days: number) {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - days);
  return d.toISOString().slice(0, 10);
}

function hours(h: number | null) {
  if (h == null) return "—";
  return h >= 48 ? `${(h / 24).toFixed(1)} d` : `${h.toFixed(1)} h`;
}

const CYCLE_LABELS: Record<string, string> = {
  draft_to_approval: "Draft → approval",
  approval_to_sent: "Approval → sent",
  sent_to_order: "Sent → order",
  order_to_delivery: "Order → delivery",
};

export default function AnalyticsPage() {
  const [from, setFrom] = useState(isoDaysAgo(179));
  const [to, setTo] = useState(isoDaysAgo(0));
  const [granularity, setGranularity] = useState("month");
  const [customer, setCustomer] = useState("all");
  const [segment, setSegment] = useState("all");
  const customers = useCustomers({ page_size: 1000, sort: "name" });
  const params = { from, to, granularity, ...(customer !== "all" && { customer }), ...(segment !== "all" && { segment }) };
  const overview = useQuery({
    queryKey: ["analytics-overview", params],
    queryFn: () => apiGet<AnalyticsOverview>("/analytics/overview", params),
    enabled: !!from && !!to,
  });
  const segments = [...new Set((customers.data?.items ?? []).map((c) => c.segment).filter(Boolean) as string[])].sort();

  async function exportCsv() {
    const blob = await apiDownload(`/analytics/revenue.csv?${new URLSearchParams(params)}`);
    const url = URL.createObjectURL(blob);
    const a = Object.assign(document.createElement("a"), { href: url, download: `revenue-${from}-${to}-${granularity}.csv` });
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <>
      <PageHeader
        title="Analytics"
        description="Bookings (orders taken) versus recognized revenue (orders delivered), backlog, funnel conversion and cycle times."
        actions={
          <Button variant="outline" size="sm" onClick={exportCsv} disabled={!overview.data}>
            <Download /> Export CSV
          </Button>
        }
      />
      <Section title="Filters">
        <div className="grid gap-4 md:grid-cols-5 md:items-end">
          <div className="space-y-1.5">
            <Label htmlFor="from">From</Label>
            <Input id="from" type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="to">To</Label>
            <Input id="to" type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="granularity">Period</Label>
            <Select value={granularity} onValueChange={setGranularity}>
              <SelectTrigger id="granularity" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="day">Day</SelectItem>
                <SelectItem value="week">Week</SelectItem>
                <SelectItem value="month">Month</SelectItem>
              </SelectContent>
            </Select>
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
            <Label htmlFor="f-segment">Segment</Label>
            <Select value={segment} onValueChange={setSegment}>
              <SelectTrigger id="f-segment" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All segments</SelectItem>
                {segments.map((s) => (
                  <SelectItem key={s} value={s}>
                    {s}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      </Section>

      <QueryState query={overview} rows={6}>
        {(d) => {
          const t = d.revenue.totals;
          return (
            <>
              <div className="my-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
                <StatCard label="Booked" value={money(t.booked)} hint={`${t.booked_count} orders · net of cancellations ${money(t.net_booked)}`} />
                <StatCard label="Recognized revenue" value={money(t.recognized)} hint={`${t.recognized_count} orders delivered`} tone="good" />
                <StatCard label="Backlog (end of range)" value={money(t.backlog_end)} hint={`Start ${money(t.backlog_start)}`} />
                <StatCard label="Win rate" value={percent(d.win_rate_percent, 1)} hint={`${d.decided.ordered ?? 0} won of ${Object.values(d.decided).reduce((a, b) => a + b, 0)} decided`} />
                <StatCard label="Weighted pipeline" value={money(d.pipeline.weighted_value)} hint={`${d.pipeline.open_count} open quotes · ${money(d.pipeline.open_value)} unweighted`} />
              </div>
              {t.recognized_gross_profit !== undefined && (
                <p className="mb-4 text-sm text-muted-foreground">
                  Recognized gross profit {money(t.recognized_gross_profit)} (margin {percent(t.recognized_gross_margin_percent ?? null, 2)}). Visible to managers only.
                </p>
              )}
              {!t.booked_count && !t.recognized_count && !d.funnel[0].count ? (
                <EmptyState title="No activity in this range" description="Widen the date range or clear filters." />
              ) : (
                <div className="grid gap-6 lg:grid-cols-2">
                  <Section title="Booked vs recognized" description="Revenue is recognized when an order is delivered.">
                    <MoneyBarChart data={d.revenue.series} xKey="period" bars={[{ key: "booked", name: "Booked" }, { key: "recognized", name: "Recognized" }, { key: "cancelled", name: "Cancelled" }]} />
                  </Section>
                  <Section title="Backlog" description="Booked, not yet delivered or cancelled, at period end.">
                    <TrendLineChart data={d.revenue.series} xKey="period" lines={[{ key: "backlog_end", name: "Backlog" }]} />
                  </Section>
                  <Section title="Quote funnel" description="Quotes created in the range and how far they progressed.">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>Stage</TableHead>
                          <TableHead className="text-right">Quotes</TableHead>
                          <TableHead className="text-right">Step conversion</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {d.funnel.map((f) => (
                          <TableRow key={f.stage}>
                            <TableCell>{f.stage}</TableCell>
                            <TableCell className="text-right">{f.count}</TableCell>
                            <TableCell className="text-right">{percent(f.conversion_percent, 1)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </Section>
                  <Section title="Cycle times" description="Median and 90th percentile.">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>Step</TableHead>
                          <TableHead className="text-right">n</TableHead>
                          <TableHead className="text-right">Median</TableHead>
                          <TableHead className="text-right">P90</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {Object.entries(d.cycle_times).map(([k, v]) => (
                          <TableRow key={k}>
                            <TableCell>{CYCLE_LABELS[k] ?? k}</TableCell>
                            <TableCell className="text-right">{v.n}</TableCell>
                            <TableCell className="text-right">{hours(v.median_hours)}</TableCell>
                            <TableCell className="text-right">{hours(v.p90_hours)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </Section>
                  <Section title="Top customers">
                    {d.top_customers.length ? (
                      <MoneyBarChart data={d.top_customers.map((c) => ({ ...c, label: c.name }))} xKey="label" bars={[{ key: "booked", name: "Booked" }, { key: "recognized", name: "Recognized" }]} />
                    ) : (
                      <EmptyState title="No orders in range" />
                    )}
                  </Section>
                  <Section title="Top products (booked)">
                    {d.top_products.length ? (
                      <MoneyBarChart data={d.top_products.map((p) => ({ ...p, label: p.sku }))} xKey="label" bars={[{ key: "booked", name: "Booked" }]} />
                    ) : (
                      <EmptyState title="No orders in range" />
                    )}
                  </Section>
                </div>
              )}
              <details className="mt-6 text-sm">
                <summary className="flex cursor-pointer items-center gap-2 text-muted-foreground">
                  <Info className="size-4" aria-hidden /> Metric definitions
                </summary>
                <dl className="mt-2 grid gap-2 sm:grid-cols-[max-content_1fr]">
                  {Object.entries(d.definitions).map(([k, v]) => (
                    <div key={k} className="contents">
                      <dt className="font-medium">{k.replace("_", " ")}</dt>
                      <dd className="text-muted-foreground">{v}</dd>
                    </div>
                  ))}
                </dl>
              </details>
            </>
          );
        }}
      </QueryState>
    </>
  );
}
