"use client";

import { useState } from "react";
import { Save } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PageHeader, Section, StatCard } from "@/components/page";
import { ConfirmAction } from "@/components/confirm-action";
import { QueryState } from "@/components/states";
import { apiPost } from "@/lib/api";
import { useApiMutation, useMe, usePolicy, useQuotes } from "@/lib/queries";
import { money, percent } from "@/lib/format";
import type { PricingPolicy } from "@/lib/types";

type Field = { key: keyof PricingPolicy; label: string; help: string; min: number; max: number; suffix?: string; money?: boolean };
const FIELDS: Field[] = [
  { key: "target_margin", label: "Target margin", help: "Cost-plus price is set to achieve this gross margin before discounts.", min: 1, max: 90, suffix: "%" },
  { key: "minimum_margin", label: "Minimum margin", help: "Lines below this margin require manager approval.", min: 0, max: 90, suffix: "%" },
  { key: "volume_threshold", label: "Volume discount threshold", help: "Line quantity at which the volume discount applies.", min: 1, max: 1_000_000 },
  { key: "volume_discount", label: "Volume discount", help: "Additional discount for lines at or above the threshold.", min: 0, max: 50, suffix: "%" },
  { key: "approval_total", label: "Approval threshold", help: "Quotations above this total require manager approval.", min: 1, max: 1_000_000_000, money: true },
];

function validate(p: Record<string, string>) {
  const errors: Record<string, string> = {};
  for (const f of FIELDS) {
    const v = Number(p[f.key as string]);
    const n = f.money ? Math.round(v * 100) : v;
    if (p[f.key as string] === "" || !Number.isFinite(v)) errors[f.key as string] = "Required";
    else if (!f.money && !Number.isInteger(v)) errors[f.key as string] = "Whole numbers only";
    else if (n < f.min || n > f.max) errors[f.key as string] = `Must be between ${f.money ? money(f.min) : f.min} and ${f.money ? money(f.max) : f.max}`;
  }
  if (!errors.minimum_margin && Number(p.minimum_margin) > Number(p.target_margin)) errors.minimum_margin = "Cannot exceed target margin";
  return errors;
}

function PolicyForm({ policy, canEdit }: { policy: PricingPolicy; canEdit: boolean }) {
  const toForm = (p: PricingPolicy) =>
    Object.fromEntries(FIELDS.map((f) => [f.key, f.money ? String(Number(p[f.key]) / 100) : String(p[f.key])])) as Record<string, string>;
  const [form, setForm] = useState(() => toForm(policy));
  const errors = validate(form);
  const dirty = JSON.stringify(form) !== JSON.stringify(toForm(policy));
  const save = useApiMutation((p: PricingPolicy) => apiPost<PricingPolicy>("/pricing/policy", p), { invalidate: ["policy", "audit"], success: "Pricing policy saved" });
  const payload = () =>
    ({ ...policy, ...Object.fromEntries(FIELDS.map((f) => [f.key, f.money ? Math.round(Number(form[f.key as string]) * 100) : Number(form[f.key as string])])) }) as PricingPolicy;

  return (
    <form className="space-y-5" onSubmit={(e) => e.preventDefault()} aria-describedby={!canEdit ? "readonly-note" : undefined}>
      {!canEdit && (
        <p id="readonly-note" className="rounded-md bg-muted p-2 text-sm text-muted-foreground">
          Read only. Only managers can change the pricing policy.
        </p>
      )}
      <div className="grid gap-5 md:grid-cols-2">
        {FIELDS.map((f) => {
          const id = `policy-${String(f.key)}`;
          const err = errors[f.key as string];
          return (
            <div key={String(f.key)} className="space-y-1.5">
              <Label htmlFor={id}>
                {f.label} {f.suffix && <span className="text-muted-foreground">({f.suffix})</span>} {f.money && <span className="text-muted-foreground">(USD)</span>}
              </Label>
              <Input
                id={id}
                type="number"
                step={f.money ? "0.01" : "1"}
                disabled={!canEdit}
                value={form[f.key as string]}
                aria-invalid={!!err}
                aria-describedby={`${id}-help`}
                onChange={(e) => setForm({ ...form, [f.key]: e.target.value })}
              />
              <p id={`${id}-help`} className={err ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
                {err || f.help}
              </p>
            </div>
          );
        })}
      </div>
      {canEdit && (
        <ConfirmAction
          label="Save policy"
          icon={<Save />}
          disabled={!dirty || Object.keys(errors).length > 0}
          title="Apply new pricing policy?"
          description="New quotations will use these rules. Existing approved quotations are re-validated before dispatch and may need to be re-quoted."
          onConfirm={() => save.mutateAsync(payload())}
        />
      )}
    </form>
  );
}

export default function PricingPage() {
  const me = useMe();
  const policy = usePolicy();
  const quotes = useQuotes({ page_size: 1000 });
  const canEdit = me.data?.role === "manager" || me.data?.role === "admin";
  const items = quotes.data?.items ?? [];
  const priced = items.filter((q) => q.items.length && q.cost !== undefined);
  const lines = priced.flatMap((q) => q.items);
  const avgMargin = lines.length ? lines.reduce((s, l) => s + (l.margin ?? 0), 0) / lines.length : null;
  const belowMin = lines.filter((l) => l.pricing && l.margin !== undefined && l.margin < l.pricing.minimum_margin).length;
  const contractLines = lines.filter((l) => l.pricing?.method === "contract").length;

  return (
    <>
      <PageHeader title="Pricing intelligence" description="Tenant pricing policy and margin health across quoted lines." />
      <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard label="Quoted lines" value={lines.length} />
        <StatCard label="Average line margin" value={percent(avgMargin, 2)} />
        <StatCard label="Below minimum margin" value={belowMin} tone={belowMin ? "warn" : undefined} />
        <StatCard label="Contract-priced lines" value={contractLines} />
      </div>
      <Section title="Pricing policy" description="Applies to cost-plus pricing for new quotations. Monetary values are stored as integer cents.">
        <QueryState query={policy}>{(p) => <PolicyForm key={JSON.stringify(p)} policy={p} canEdit={canEdit} />}</QueryState>
      </Section>
    </>
  );
}
