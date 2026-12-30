"use client";

import { AlertTriangle, CheckCircle2, Circle, CircleX, Send, ShoppingCart, ThumbsUp, Wrench, XCircle } from "lucide-react";
import { Table, TableBody, TableCell, TableFooter, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ConfirmAction } from "@/components/confirm-action";
import { money, percent, titleCase } from "@/lib/format";
import { useMe, useQuoteAction } from "@/lib/queries";
import type { Quote, TraceStep } from "@/lib/types";
import { cn } from "@/lib/utils";

export function QuoteLinesTable({ quote }: { quote: Quote }) {
  const showCost = quote.items.some((i) => i.cost !== undefined);
  const totalCost = quote.cost ?? quote.items.reduce((s, i) => s + (i.cost ?? 0), 0);
  const gp = quote.total - totalCost;
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <caption className="sr-only">Quotation line items</caption>
        <TableHeader>
          <TableRow>
            <TableHead className="w-10">#</TableHead>
            <TableHead>SKU</TableHead>
            <TableHead>Product</TableHead>
            <TableHead className="text-right">Quantity</TableHead>
            <TableHead className="text-right">Unit price</TableHead>
            <TableHead>Pricing</TableHead>
            {showCost && <TableHead className="text-right">Cost</TableHead>}
            <TableHead className="text-right">Line total</TableHead>
            {showCost && <TableHead className="text-right">Margin</TableHead>}
          </TableRow>
        </TableHeader>
        <TableBody>
          {quote.items.map((i, idx) => {
            const unitPrice = i.unit_price ?? Math.round(i.total / Math.max(i.quantity, 1));
            const below = i.pricing && i.margin !== undefined && i.margin < i.pricing.minimum_margin;
            return (
              <TableRow key={`${i.sku}-${idx}`}>
                <TableCell className="text-muted-foreground">{idx + 1}</TableCell>
                <TableCell className="font-mono text-xs">{i.sku}</TableCell>
                <TableCell>{i.name}</TableCell>
                <TableCell className="text-right tabular-nums">
                  {i.quantity.toLocaleString()} {i.unit}
                </TableCell>
                <TableCell className="text-right tabular-nums">{money(unitPrice)}</TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {i.pricing ? (
                    <>
                      {titleCase(i.pricing.method)}
                      {i.pricing.discount_percent ? ` · −${i.pricing.discount_percent}%` : ""}
                    </>
                  ) : (
                    "—"
                  )}
                </TableCell>
                {showCost && <TableCell className="text-right tabular-nums text-muted-foreground">{money(i.cost)}</TableCell>}
                <TableCell className="text-right font-medium tabular-nums">{money(i.total)}</TableCell>
                {showCost && (
                  <TableCell className={cn("text-right tabular-nums", below && "font-medium text-destructive")}>
                    {percent(i.margin, 2)}
                    {below && <span className="sr-only"> (below minimum margin)</span>}
                  </TableCell>
                )}
              </TableRow>
            );
          })}
          {!quote.items.length && (
            <TableRow>
              <TableCell colSpan={showCost ? 9 : 7} className="py-6 text-center text-muted-foreground">
                No priced lines. Resolve the clarification issues below.
              </TableCell>
            </TableRow>
          )}
        </TableBody>
        <TableFooter>
          <TableRow>
            <TableCell colSpan={showCost ? 7 : 6} className="text-right">
              Quotation total
            </TableCell>
            <TableCell className="text-right font-semibold tabular-nums">{money(quote.total)}</TableCell>
            {showCost && <TableCell />}
          </TableRow>
          {showCost && (
            <TableRow>
              <TableCell colSpan={7} className="text-right text-muted-foreground">
                Gross profit · margin
              </TableCell>
              <TableCell className="text-right tabular-nums">{money(gp)}</TableCell>
              <TableCell className="text-right tabular-nums">{quote.total ? percent((gp / quote.total) * 100, 2) : "—"}</TableCell>
            </TableRow>
          )}
        </TableFooter>
      </Table>
    </div>
  );
}

export function IssuesList({ issues }: { issues: string[] }) {
  if (!issues.length) return null;
  return (
    <div role="alert" className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:bg-amber-950/30 dark:text-amber-100">
      <p className="mb-1 flex items-center gap-2 font-medium">
        <AlertTriangle className="size-4" aria-hidden /> Clarification required ({issues.length})
      </p>
      <ul className="ml-6 list-disc space-y-0.5">
        {issues.map((i, idx) => (
          <li key={idx}>{i}</li>
        ))}
      </ul>
    </div>
  );
}

function normalizeStep(step: TraceStep) {
  return typeof step === "string" ? { node: step, status: "recorded" } : step;
}

/** Timeline of the agent steps the backend recorded for this quote. */
export function AgentTimeline({ steps }: { steps: TraceStep[] | undefined }) {
  if (!steps?.length) return <p className="text-sm text-muted-foreground">No execution trace recorded.</p>;
  return (
    <ol className="relative space-y-4 border-l pl-6" aria-label="Agent execution timeline">
      {steps.map(normalizeStep).map((s, i) => {
        const failed = s.status === "failed" || s.status === "error";
        const Icon = failed ? CircleX : s.status === "skipped" ? Circle : CheckCircle2;
        return (
          <li key={`${s.node}-${i}`} className="relative">
            <Icon
              className={cn("absolute top-0.5 -left-[33px] size-4 rounded-full bg-background", failed ? "text-destructive" : s.status === "skipped" ? "text-muted-foreground" : "text-emerald-600")}
              aria-hidden
            />
            <div className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-medium">{titleCase(s.node)}</span>
              <span className="text-xs text-muted-foreground">
                {s.status ? titleCase(s.status) : ""}
                {s.duration_ms !== undefined ? ` · ${s.duration_ms.toFixed(1)} ms` : ""}
              </span>
            </div>
            {s.summary && <p className="text-sm text-muted-foreground">{s.summary}</p>}
            {!!s.tool_calls?.length && (
              <ul className="mt-1 flex flex-wrap gap-1">
                {s.tool_calls.map((t, j) => (
                  <li key={j} className="flex items-center gap-1 rounded bg-muted px-1.5 py-0.5 font-mono text-xs">
                    <Wrench className="size-3" aria-hidden />
                    {t.tool}
                    {t.duration_ms !== undefined ? ` ${t.duration_ms.toFixed(0)}ms` : ""}
                    {t.status && t.status !== "ok" ? ` (${t.status})` : ""}
                  </li>
                ))}
              </ul>
            )}
          </li>
        );
      })}
    </ol>
  );
}

const ACTIONS: Record<string, { action: string; label: string; icon: React.ReactNode; variant?: "default" | "outline" | "destructive"; describe: string }[]> = {
  review: [
    { action: "approve", label: "Approve", icon: <ThumbsUp />, describe: "Approve this quotation for dispatch to the customer." },
    { action: "reject", label: "Reject", icon: <XCircle />, variant: "destructive", describe: "Reject this quotation. This cannot be undone." },
  ],
  approval: [
    { action: "approve", label: "Approve as manager", icon: <ThumbsUp />, describe: "This quotation exceeds an approval threshold or is below minimum margin. Approving authorizes the commercial terms." },
    { action: "reject", label: "Reject", icon: <XCircle />, variant: "destructive", describe: "Reject this quotation. This cannot be undone." },
  ],
  approved: [
    { action: "send", label: "Send to customer", icon: <Send />, describe: "Prices are re-validated against current costs, then the quotation is placed in the email outbox." },
    { action: "reject", label: "Reject", icon: <XCircle />, variant: "destructive", describe: "Reject this quotation. This cannot be undone." },
  ],
  sent: [
    { action: "accept", label: "Record acceptance", icon: <ShoppingCart />, describe: "Signals the fulfillment workflow: inventory is reserved, exactly one order is created and a confirmation is queued." },
    { action: "reject", label: "Customer declined", icon: <XCircle />, variant: "outline", describe: "Record that the customer declined this quotation. The fulfillment workflow ends without an order." },
  ],
};

export function QuoteActions({ quote }: { quote: Quote }) {
  const me = useMe();
  const action = useQuoteAction();
  const role = me.data?.role;
  const available = (ACTIONS[quote.status] ?? []).filter(
    (a) => !(quote.status === "approval" && a.action === "approve" && role !== "manager" && role !== "admin"),
  );
  if (!available.length) {
    return quote.status === "approval" && role === "sales" ? (
      <p className="text-sm text-muted-foreground">Awaiting manager approval.</p>
    ) : null;
  }
  return (
    <div className="flex flex-wrap gap-2">
      {available.map((a) => (
        <ConfirmAction
          key={a.action}
          label={a.label}
          icon={a.icon}
          variant={a.variant ?? (a.action === "approve" || a.action === "send" || a.action === "accept" ? "default" : "outline")}
          title={`${a.label}?`}
          description={
            <>
              <p>{a.describe}</p>
              <p className="mt-2">
                Quote total: <strong>{money(quote.total)}</strong>
              </p>
            </>
          }
          onConfirm={() => action.mutateAsync({ id: quote.id, action: a.action })}
        />
      ))}
    </div>
  );
}
