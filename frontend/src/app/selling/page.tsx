"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { PackageCheck, PackageX, Search, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { PageHeader, Section } from "@/components/page";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { apiGet } from "@/lib/api";
import { useCustomers } from "@/lib/queries";
import { money, percent } from "@/lib/format";
import type { Recommendation, Rejection } from "@/lib/types";

type Result = {
  recommendations: Recommendation[];
  warning: string;
  decision?: string;
  reason?: string;
  rejected?: Rejection[];
  corrections?: Record<string, string>;
};

export default function GuidedSellingPage() {
  const customers = useCustomers({ page_size: 1000, sort: "name" });
  const [form, setForm] = useState({ description: "", unit: "kg", quantity: "100", customer_id: "" });
  const [submitted, setSubmitted] = useState<typeof form | null>(null);
  const customerId = form.customer_id || customers.data?.items[0]?.id || "";
  const qty = Number(form.quantity);
  const valid = form.description.trim().length > 1 && Number.isInteger(qty) && qty > 0 && qty <= 1_000_000 && !!customerId;

  const result = useQuery({
    queryKey: ["recommendations", submitted],
    queryFn: () => apiGet<Result>("/selling/recommendations", { ...submitted! }),
    enabled: !!submitted,
  });

  return (
    <>
      <PageHeader title="Guided selling" description="Find catalog products for a customer need, with availability and customer-specific price estimates." />
      <Section title="Customer need">
        <form
          className="grid gap-4 md:grid-cols-[2fr_1fr_1fr_1.5fr_auto] md:items-end"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) setSubmitted({ ...form, customer_id: customerId });
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor="desc">Product description</Label>
            <Input id="desc" placeholder="e.g. ethanol 99%" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} maxLength={200} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="unit">Unit</Label>
            <Select value={form.unit} onValueChange={(unit) => setForm({ ...form, unit })}>
              <SelectTrigger id="unit" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {["kg", "L", "m", "pcs"].map((u) => (
                  <SelectItem key={u} value={u}>
                    {u}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="qty">Quantity</Label>
            <Input id="qty" type="number" min={1} max={1000000} step={1} value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="cust">Customer</Label>
            <Select value={customerId} onValueChange={(customer_id) => setForm({ ...form, customer_id })}>
              <SelectTrigger id="cust" className="w-full">
                <SelectValue placeholder="Customer" />
              </SelectTrigger>
              <SelectContent>
                {customers.data?.items.map((c) => (
                  <SelectItem key={c.id} value={c.id}>
                    {c.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <Button type="submit" disabled={!valid}>
            <Search /> Find products
          </Button>
        </form>
      </Section>

      <div className="mt-6">
        {!submitted ? (
          <EmptyState title="Describe what the customer needs" description="Hybrid search ranks products by SKU, keyword, fuzzy and semantic similarity. Units and stated specifications must match." />
        ) : result.isPending ? (
          <LoadingState rows={3} />
        ) : result.isError ? (
          <ErrorState error={result.error} onRetry={() => result.refetch()} />
        ) : (
          <>
            <p className="mb-4 flex items-center gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
              <ShieldAlert className="size-4 shrink-0" aria-hidden /> {result.data.warning}
            </p>
            {Object.keys(result.data.corrections ?? {}).length > 0 && (
              <p className="mb-2 text-sm text-muted-foreground">
                Spelling normalized: {Object.entries(result.data.corrections!).map(([a, b]) => `${a} → ${b}`).join(", ")}
              </p>
            )}
            {result.data.reason && result.data.decision === "clarify" && (
              <p className="mb-4 text-sm">
                <strong>Needs clarification:</strong> {result.data.reason}
              </p>
            )}
            {!result.data.recommendations.length ? (
              <EmptyState title="No compatible products" description="No catalog product matches this description, unit and specification. Ask the customer for clarification." />
            ) : (
              <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                {result.data.recommendations.map((r) => (
                  <Card key={r.sku}>
                    <CardHeader>
                      <CardTitle className="text-base">{r.name}</CardTitle>
                      <p className="font-mono text-xs text-muted-foreground">{r.sku}</p>
                    </CardHeader>
                    <CardContent className="space-y-3 text-sm">
                      <div>
                        <div className="mb-1 flex justify-between text-xs text-muted-foreground">
                          <span>Match score</span>
                          <span>{percent(r.score * 100, 0)}</span>
                        </div>
                        <Progress value={r.score * 100} aria-label="Match score" />
                      </div>
                      <p className="flex items-center gap-2">
                        {r.available ? <PackageCheck className="size-4 text-emerald-600" aria-hidden /> : <PackageX className="size-4 text-destructive" aria-hidden />}
                        {r.available ? "In stock" : "Insufficient stock"} · {r.stock.toLocaleString()} {r.estimate.unit}
                      </p>
                      <p>
                        Estimate: <strong>{money(r.estimate.total)}</strong> for {r.estimate.quantity} {r.estimate.unit}
                        {r.estimate.pricing?.discount_percent ? ` (−${r.estimate.pricing.discount_percent}%)` : ""}
                      </p>
                      {!!r.explanation?.length && (
                        <ul className="list-disc pl-5 text-xs text-muted-foreground" aria-label="Why this product">
                          {r.explanation.map((e) => (
                            <li key={e}>{e}</li>
                          ))}
                        </ul>
                      )}
                      {r.requires_specification_review ? (
                        <p className="text-xs font-medium text-amber-800">Specifications not fully confirmed: review with the customer before quoting.</p>
                      ) : (
                        <p className="text-xs text-emerald-700">All stated specifications confirmed.</p>
                      )}
                    </CardContent>
                  </Card>
                ))}
              </div>
            )}
            {!!result.data.rejected?.length && (
              <details className="mt-4 text-sm">
                <summary className="cursor-pointer text-muted-foreground">{result.data.rejected.length} incompatible product(s) excluded</summary>
                <ul className="mt-2 space-y-1">
                  {result.data.rejected.map((r) => (
                    <li key={r.sku}>
                      <span className="font-mono text-xs">{r.sku}</span> {r.name}: {r.reason}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
      </div>
    </>
  );
}
