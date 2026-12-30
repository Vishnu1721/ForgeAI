"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Calculator, GitBranch, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ConfirmAction } from "@/components/confirm-action";
import { StatusBadge } from "@/components/status-badge";
import { ErrorState, Spinner } from "@/components/states";
import { apiGet, apiPost } from "@/lib/api";
import { dateTime, money, waterfallLabel } from "@/lib/format";
import { QUOTE_KEYS, useApiMutation, useCustomers } from "@/lib/queries";
import type { Quote, QuoteLine, WaterfallStep } from "@/lib/types";

const REVISABLE = ["review", "approval", "approved", "expired"];

type PriceCheck = {
  current: boolean;
  expired: boolean;
  policy_version_quoted?: number | null;
  policy_version_current: number;
  lines: { sku: string; quoted_unit_price: number; current_unit_price: number; delta_cents: number; changed: boolean }[];
  alert?: { sku: string; action: string; at: string; by?: string } | null;
};

export function Waterfall({ steps, qty }: { steps?: WaterfallStep[]; qty?: number }) {
  if (!steps?.length) return <p className="text-sm text-muted-foreground">No waterfall recorded (priced before the pricing engine).</p>;
  return (
    <Table>
      <caption className="sr-only">Price waterfall per unit</caption>
      <TableHeader>
        <TableRow>
          <TableHead>Step</TableHead>
          <TableHead className="text-right">Change</TableHead>
          <TableHead className="text-right">Unit price</TableHead>
          {qty ? <TableHead className="text-right">Line</TableHead> : null}
        </TableRow>
      </TableHeader>
      <TableBody>
        {steps.map((s, i) => (
          <TableRow key={i}>
            <TableCell>
              {waterfallLabel(s.label)}
              {s.detail ? <span className="block text-xs text-muted-foreground">{s.detail}</span> : null}
            </TableCell>
            <TableCell className="text-right tabular-nums">{i === 0 ? "" : `${s.delta_cents > 0 ? "+" : ""}${money(s.delta_cents)}`}</TableCell>
            <TableCell className="text-right tabular-nums">{money(s.unit_cents)}</TableCell>
            {qty ? <TableCell className="text-right tabular-nums">{money(s.unit_cents * qty)}</TableCell> : null}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export function QuoteWaterfalls({ items }: { items: QuoteLine[] }) {
  return (
    <div className="space-y-4">
      {items.map((l) => (
        <details key={l.sku} className="rounded-lg border p-3" open={items.length === 1}>
          <summary className="cursor-pointer text-sm font-medium">
            {l.sku} · {l.name} · {l.quantity} {l.unit} · {money(l.unit_price)} / {l.unit}
            <span className="ml-2 text-xs text-muted-foreground">({String(l.pricing?.method ?? "")})</span>
          </summary>
          <div className="mt-2">
            <Waterfall steps={l.pricing?.waterfall} qty={l.quantity} />
          </div>
        </details>
      ))}
    </div>
  );
}

/** Stale-price detection and revision (new version → reapproval). */
export function PriceCheckBanner({ quote }: { quote: Quote }) {
  const router = useRouter();
  const enabled = REVISABLE.includes(quote.status) || quote.status === "sent";
  const check = useQuery({ queryKey: ["quote", quote.id, "price-check"], queryFn: () => apiGet<PriceCheck>(`/quotes/${quote.id}/price-check`), enabled });
  const revise = useApiMutation((note: string) => apiPost<Quote>(`/quotes/${quote.id}/revise`, { note }), {
    invalidate: QUOTE_KEYS,
    success: (q) => `Version ${q.version} created (${q.status})`,
  });
  if (!enabled || !check.data || (check.data.current && !check.data.alert)) return null;
  const c = check.data;
  const changed = c.lines.filter((l) => l.changed);
  return (
    <div role="status" className="mb-6 flex flex-wrap items-start gap-3 rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
      <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="font-medium">
          {c.expired ? "Quotation validity has ended." : changed.length ? "Prices have changed since this quotation was priced." : "A cost change affected this quotation."}
        </p>
        {changed.map((l) => (
          <p key={l.sku}>
            {l.sku}: quoted {money(l.quoted_unit_price)} → current {money(l.current_unit_price)} per unit ({l.delta_cents > 0 ? "+" : ""}
            {money(l.delta_cents)})
          </p>
        ))}
        <p className="text-xs">
          Policy version quoted {c.policy_version_quoted ?? "n/a"}, current {c.policy_version_current}.{" "}
          {quote.status === "sent" ? "The sent price stays binding until the quotation expires." : "Sending is blocked until the quotation is revised and approved again."}
        </p>
      </div>
      {REVISABLE.includes(quote.status) && (
        <ConfirmAction
          label="Revise quotation"
          icon={<RefreshCw />}
          title="Create a revised version?"
          description="The quotation is re-priced with current costs, policy and contracts. This version is superseded and the new version needs review or manager approval again."
          onConfirm={async () => {
            const q = await revise.mutateAsync(c.expired ? "validity expired" : "price change");
            router.push(`/quotes/${q.id}`);
          }}
        />
      )}
    </div>
  );
}

type Version = { id: string; number?: string; version: number; status: string; total: number; created_at?: string; created_by?: string; policy_version?: number };

export function VersionHistory({ quote }: { quote: Quote }) {
  const versions = useQuery({ queryKey: ["quote", quote.id, "versions"], queryFn: () => apiGet<Version[]>(`/quotes/${quote.id}/versions`) });
  if (versions.isPending) return <Spinner />;
  if (versions.isError) return <ErrorState error={versions.error} />;
  return (
    <ol className="space-y-2 text-sm">
      {versions.data.map((v) => (
        <li key={v.id} className="flex flex-wrap items-center gap-2">
          <GitBranch className="size-3.5 text-muted-foreground" aria-hidden />
          {v.id === quote.id ? <span className="font-medium">v{v.version} · {v.number}</span> : <Link className="text-primary underline-offset-4 hover:underline" href={`/quotes/${v.id}`}>v{v.version} · {v.number}</Link>}
          <StatusBadge status={v.status} />
          <span className="tabular-nums">{money(v.total)}</span>
          <span className="text-xs text-muted-foreground">{dateTime(v.created_at)} · policy v{v.policy_version ?? "?"}</span>
        </li>
      ))}
    </ol>
  );
}

type Simulation = QuoteLine & { waterfall: WaterfallStep[]; requires_approval: boolean; approval_reasons?: string[]; policy_version: number };

export function PriceSimulator() {
  const customers = useCustomers({ page_size: 1000 });
  const [customer, setCustomer] = useState("");
  const [sku, setSku] = useState("");
  const [qty, setQty] = useState("100");
  const sim = useApiMutation((body: { customer: string; sku: string; quantity: number }) => apiPost<Simulation>("/pricing/simulate", body));
  const valid = customer && sku.trim() && Number.isInteger(Number(qty)) && Number(qty) > 0;
  return (
    <div className="space-y-4">
      <form
        className="grid items-end gap-3 md:grid-cols-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) sim.mutate({ customer, sku: sku.trim(), quantity: Number(qty) });
        }}
      >
        <div className="space-y-1.5">
          <Label htmlFor="sim-customer">Customer</Label>
          <Select value={customer} onValueChange={setCustomer}>
            <SelectTrigger id="sim-customer" aria-label="Simulation customer" className="w-full">
              <SelectValue placeholder="Choose account" />
            </SelectTrigger>
            <SelectContent>
              {(customers.data?.items ?? []).map((c) => (
                <SelectItem key={c.id} value={c.id}>
                  {c.name} ({c.id})
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="sim-sku">SKU</Label>
          <Input id="sim-sku" value={sku} onChange={(e) => setSku(e.target.value)} placeholder="SKU-001" />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="sim-qty">Quantity</Label>
          <Input id="sim-qty" type="number" min={1} value={qty} onChange={(e) => setQty(e.target.value)} />
        </div>
        <Button type="submit" disabled={!valid || sim.isPending}>
          <Calculator /> Simulate price
        </Button>
      </form>
      {sim.data && (
        <div className="space-y-2 rounded-lg border p-3" aria-live="polite">
          <p className="text-sm">
            <span className="font-medium">{sim.data.name}</span>: {money(sim.data.unit_price)} / {sim.data.unit}, line {money(sim.data.total)}
            {sim.data.margin !== undefined ? ` · margin ${sim.data.margin}%` : ""} · policy v{sim.data.policy_version}
            {sim.data.requires_approval ? <span className="ml-2 font-medium text-amber-700">Requires manager approval</span> : null}
          </p>
          {sim.data.approval_reasons?.map((r) => (
            <p key={r} className="text-xs text-amber-800">{r}</p>
          ))}
          <Waterfall steps={sim.data.waterfall} qty={sim.data.quantity} />
        </div>
      )}
    </div>
  );
}

type PolicyVersion = { version: number; policy: Record<string, unknown>; created_by?: string; created_at?: string; note?: string | null };

export function PolicyVersions() {
  const versions = useQuery({ queryKey: ["policy", "versions"], queryFn: () => apiGet<PolicyVersion[]>("/pricing/policy/versions") });
  if (versions.isPending) return <Spinner />;
  if (versions.isError) return <ErrorState error={versions.error} />;
  return (
    <Table>
      <caption className="sr-only">Pricing policy versions</caption>
      <TableHeader>
        <TableRow>
          <TableHead>Version</TableHead>
          <TableHead>Saved</TableHead>
          <TableHead>By</TableHead>
          <TableHead>Volume tiers</TableHead>
          <TableHead>Note</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {versions.data.map((v) => {
          const tiers = (v.policy.volume_tiers as { min_quantity: number; discount_percent: string }[] | undefined) ?? [];
          return (
            <TableRow key={v.version}>
              <TableCell className="font-medium">v{v.version}</TableCell>
              <TableCell>{dateTime(v.created_at)}</TableCell>
              <TableCell>{v.created_by}</TableCell>
              <TableCell className="text-xs">
                {tiers.length ? tiers.map((t) => `≥${t.min_quantity}: ${Number(t.discount_percent)}%`).join(", ") : `≥${String(v.policy.volume_threshold)}: ${String(v.policy.volume_discount)}%`}
              </TableCell>
              <TableCell className="text-xs text-muted-foreground">{v.note}</TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
