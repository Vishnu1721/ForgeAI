"use client";

import { Ban, CheckCircle2, CircleHelp, Replace, SpellCheck } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { percent } from "@/lib/format";
import type { Alternative, LineMatch, MatchSignals } from "@/lib/types";
import { cn } from "@/lib/utils";

const SIGNALS: [keyof MatchSignals, string][] = [
  ["keyword", "Keyword"],
  ["fuzzy", "Fuzzy"],
  ["semantic", "Semantic"],
];

export function SignalBars({ signals }: { signals: MatchSignals }) {
  if (signals.sku || signals.exact_name) {
    return <span className="text-xs text-muted-foreground">{signals.sku ? "Exact SKU" : "Exact name"}</span>;
  }
  return (
    <div className="grid w-40 gap-0.5" aria-label="Match signals">
      {SIGNALS.map(([key, label]) => {
        const value = Math.max(0, Number(signals[key] ?? 0));
        return (
          <div key={key} className="grid grid-cols-[4.5rem_1fr_2rem] items-center gap-1 text-[11px] text-muted-foreground">
            <span>{label}</span>
            <span className="h-1.5 rounded-full bg-muted">
              <span className="block h-1.5 rounded-full bg-primary/70" style={{ width: `${Math.min(100, value * 100)}%` }} />
            </span>
            <span className="text-right tabular-nums">{value.toFixed(2)}</span>
          </div>
        );
      })}
    </div>
  );
}

export function MatchingPanel({ matching, alternatives }: { matching?: LineMatch[]; alternatives?: Record<string, Alternative[]> }) {
  if (!matching?.length) return <p className="text-sm text-muted-foreground">No product matching recorded for this quote.</p>;
  return (
    <div className="space-y-4">
      {matching.map((m, i) => (
        <div key={i} className="rounded-lg border p-3 text-sm">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <p className="font-medium">
                “{m.description}” <span className="text-muted-foreground">· {m.unit}</span>
              </p>
              <p className={cn("mt-0.5 flex items-center gap-1.5", m.selected ? "text-emerald-700" : "text-amber-800")}>
                {m.selected ? <CheckCircle2 className="size-4" aria-hidden /> : <CircleHelp className="size-4" aria-hidden />}
                {m.selected ? `Matched ${m.selected} (${percent(m.confidence * 100, 0)} confidence)` : m.reason}
              </p>
            </div>
            <Badge variant="outline" title="Semantic retrieval status">
              semantic: {m.semantic}
            </Badge>
          </div>
          {Object.keys(m.corrections ?? {}).length > 0 && (
            <p className="mt-2 flex items-center gap-1.5 text-xs text-muted-foreground">
              <SpellCheck className="size-3.5" aria-hidden /> Spelling normalized:{" "}
              {Object.entries(m.corrections).map(([a, b]) => `${a} → ${b}`).join(", ")}
            </p>
          )}
          {m.candidates.length > 0 && (
            <ul className="mt-3 divide-y rounded-md border" aria-label={`Candidates for ${m.description}`}>
              {m.candidates.map((c) => (
                <li key={c.sku} className="grid gap-2 p-2 md:grid-cols-[1fr_auto]">
                  <div>
                    <p>
                      <span className="font-mono text-xs">{c.sku}</span> {c.name}{" "}
                      <span className="text-xs text-muted-foreground">
                        · score {c.score.toFixed(2)} · {c.method}
                        {c.signals.semantic_rank ? ` · semantic rank ${c.signals.semantic_rank}` : ""}
                      </span>
                      {c.verified ? (
                        <Badge variant="secondary" className="ml-2">specs verified</Badge>
                      ) : (
                        <Badge variant="outline" className="ml-2">needs confirmation</Badge>
                      )}
                    </p>
                    <ul className="mt-1 list-disc pl-5 text-xs text-muted-foreground">
                      {c.explanation.map((e) => (
                        <li key={e}>{e}</li>
                      ))}
                    </ul>
                  </div>
                  <SignalBars signals={c.signals} />
                </li>
              ))}
            </ul>
          )}
          {m.rejected.length > 0 && (
            <details className="mt-2 text-xs">
              <summary className="cursor-pointer text-muted-foreground">{m.rejected.length} incompatible product(s) excluded</summary>
              <ul className="mt-1 space-y-0.5">
                {m.rejected.map((r) => (
                  <li key={r.sku} className="flex gap-1.5">
                    <Ban className="mt-0.5 size-3 shrink-0 text-destructive" aria-hidden />
                    <span>
                      <span className="font-mono">{r.sku}</span> {r.name}: {r.reason}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      ))}
      {alternatives &&
        Object.entries(alternatives).map(([sku, alts]) => (
          <div key={sku} className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950">
            <p className="flex items-center gap-1.5 font-medium">
              <Replace className="size-4" aria-hidden /> Insufficient stock for {sku}: compatible alternatives (never substituted automatically)
            </p>
            {alts.length ? (
              <ul className="mt-1 list-disc pl-5">
                {alts.map((a) => (
                  <li key={a.sku}>
                    <span className="font-mono text-xs">{a.sku}</span> {a.name} · {a.stock.toLocaleString()} available
                    {a.differences.length ? ` · differs in ${a.differences.join(", ")}` : ""} · requires customer confirmation and approval
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-1">No in-stock product meets every stated requirement.</p>
            )}
          </div>
        ))}
    </div>
  );
}
