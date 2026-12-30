"use client";

import { AlertOctagon, CalendarClock, Copy, Gauge, HelpCircle, MapPin, Truck, UserCheck } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { percent, titleCase } from "@/lib/format";
import type { Intelligence } from "@/lib/types";
import { cn } from "@/lib/utils";

export function ConfidenceBadge({ value }: { value?: number }) {
  if (value === undefined || value === null) return null;
  const pct = value * 100;
  const tone = pct >= 85 ? "bg-emerald-100 text-emerald-900" : pct >= 60 ? "bg-amber-100 text-amber-900" : "bg-red-100 text-red-900";
  return <span className={cn("inline-flex h-5 items-center rounded-full px-2 text-xs font-medium", tone)}>{percent(pct, 0)} confidence</span>;
}

export function IntelligencePanel({ intel }: { intel?: Intelligence }) {
  if (!intel) return <p className="text-sm text-muted-foreground">No extraction intelligence recorded.</p>;
  const questions = intel.questions ?? [];
  return (
    <div className="space-y-4 text-sm">
      {!!intel.injection_flags?.length && (
        <div role="alert" className="flex gap-2 rounded-md border border-red-300 bg-red-50 p-3 text-red-900">
          <AlertOctagon className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span>Instruction-like content detected in the request. It was treated as data only and routed to human review.</span>
        </div>
      )}
      {intel.duplicate_of && (
        <div role="alert" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-amber-900">
          Possible duplicate of {intel.duplicate_of.quote_number ?? intel.duplicate_of.rfq_id} received {intel.duplicate_of.received_at.slice(0, 10)}.
        </div>
      )}
      <div className="space-y-1">
        <div className="flex items-center justify-between">
          <span className="flex items-center gap-1.5 font-medium">
            <Gauge className="size-4 text-muted-foreground" aria-hidden /> Extraction confidence
          </span>
          <span className="tabular-nums">{percent((intel.confidence ?? 0) * 100, 0)}</span>
        </div>
        <Progress value={(intel.confidence ?? 0) * 100} aria-label="Extraction confidence" />
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-2">
        <dt className="flex items-center gap-1.5 text-muted-foreground"><UserCheck className="size-4" aria-hidden /> Customer</dt>
        <dd>
          {intel.customer_identification?.name
            ? `${intel.customer_identification.name} (${titleCase(intel.customer_identification.method ?? "")}, ${percent((intel.customer_identification.confidence ?? 0) * 100, 0)})`
            : "Selected manually"}
        </dd>
        <dt className="flex items-center gap-1.5 text-muted-foreground"><CalendarClock className="size-4" aria-hidden /> Delivery date</dt>
        <dd>{intel.delivery?.date ?? "Not stated"}{intel.delivery?.urgent ? " · urgent" : ""}</dd>
        <dt className="flex items-center gap-1.5 text-muted-foreground"><MapPin className="size-4" aria-hidden /> Location</dt>
        <dd>{intel.delivery?.location ?? "Not stated"}</dd>
        <dt className="flex items-center gap-1.5 text-muted-foreground"><Truck className="size-4" aria-hidden /> Incoterm</dt>
        <dd>{intel.delivery?.incoterm ?? "Not stated"}</dd>
      </dl>
      {!!intel.warnings?.length && (
        <ul className="list-disc space-y-0.5 pl-5 text-amber-800">
          {intel.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
      {!!questions.length && (
        <div className="rounded-md border p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="flex items-center gap-1.5 font-medium">
              <HelpCircle className="size-4 text-muted-foreground" aria-hidden /> Clarification questions for the customer
            </span>
            <Button variant="ghost" size="xs" onClick={() => navigator.clipboard.writeText(questions.map((q, i) => `${i + 1}. ${q}`).join("\n")).then(() => toast.success("Questions copied"))}>
              <Copy /> Copy
            </Button>
          </div>
          <ol className="list-decimal space-y-1 pl-5">
            {questions.map((q) => (
              <li key={q}>{q}</li>
            ))}
          </ol>
        </div>
      )}
      {intel.llm && (
        <p className="text-xs text-muted-foreground">
          Model {intel.llm.model} · {intel.llm.latency_ms} ms · {intel.llm.prompt_tokens ?? "?"} + {intel.llm.completion_tokens ?? "?"} tokens
        </p>
      )}
    </div>
  );
}
