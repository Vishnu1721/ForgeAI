"use client";

import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Loader2, Lock, Play, Wrench } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { ErrorState, LoadingState } from "@/components/states";
import { apiGet, apiPost } from "@/lib/api";

type Tool = { name: string; description: string; read_only: boolean; idempotent: boolean; permitted: boolean; parameters: Record<string, { type?: string }>; required: string[] };
type Result = { tool: string; ok: boolean; data: unknown; error: string | null; attempts: number; duration_ms: number; trace_id: string | null };

const EXAMPLES: Record<string, Record<string, unknown>> = {
  search_catalog: { description: "ethyl alcohol 99%", unit: "L" },
  check_inventory: { sku: "SKU-001" },
  estimate_price: { sku: "SKU-001", customer_id: "C1", quantity: 100 },
  get_customer: { customer_id: "C1" },
  get_quote: { quote_id: "" },
  list_pending_approvals: {},
  extract_rfq: { text: "Please quote 500 kg of Sodium chloride industrial grade and 200 L of Ethanol 99%, delivery by 2027-03-01." },
  create_rfq_draft: { text: "20 L of Ethanol 99%", source_id: "console-1", customer_id: "C1" },
};

export function McpConsole() {
  const tools = useQuery({ queryKey: ["agent-tools"], queryFn: () => apiGet<Tool[]>("/agent/tools") });
  const [tool, setTool] = useState("search_catalog");
  const [args, setArgs] = useState(JSON.stringify(EXAMPLES.search_catalog, null, 2));
  const [parseError, setParseError] = useState("");
  const run = useMutation({ mutationFn: (body: { tool: string; arguments: unknown }) => apiPost<Result>("/agent/tools/call", body) });

  if (tools.isPending) return <LoadingState rows={3} />;
  if (tools.isError) return <ErrorState error={tools.error} onRetry={() => tools.refetch()} />;
  const selected = tools.data.find((t) => t.name === tool);

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <ul className="space-y-2 text-sm" aria-label="Discovered MCP tools">
        {tools.data.map((t) => (
          <li key={t.name} className="rounded-md border p-2">
            <div className="flex flex-wrap items-center gap-2">
              <Wrench className="size-3.5 text-muted-foreground" aria-hidden />
              <span className="font-mono">{t.name}</span>
              <Badge variant={t.read_only ? "secondary" : "outline"}>{t.read_only ? "read-only" : "writes draft"}</Badge>
              {!t.permitted && (
                <Badge variant="outline" className="gap-1">
                  <Lock className="size-3" aria-hidden /> not permitted
                </Badge>
              )}
            </div>
            <p className="mt-1 text-xs text-muted-foreground">{t.description}</p>
          </li>
        ))}
      </ul>
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          try {
            const parsed = JSON.parse(args || "{}");
            setParseError("");
            run.mutate({ tool, arguments: parsed });
          } catch {
            setParseError("Arguments must be valid JSON");
          }
        }}
      >
        <div className="space-y-1.5">
          <Label htmlFor="mcp-tool">Tool</Label>
          <Select
            value={tool}
            onValueChange={(v) => {
              setTool(v);
              setArgs(JSON.stringify(EXAMPLES[v] ?? {}, null, 2));
              run.reset();
            }}
          >
            <SelectTrigger id="mcp-tool" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {tools.data.map((t) => (
                <SelectItem key={t.name} value={t.name}>
                  {t.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {selected && <p className="text-xs text-muted-foreground">Required: {selected.required.length ? selected.required.join(", ") : "none"}</p>}
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="mcp-args">Arguments (JSON)</Label>
          <Textarea id="mcp-args" rows={6} className="font-mono text-xs" value={args} onChange={(e) => setArgs(e.target.value)} aria-invalid={!!parseError} />
          {parseError && <p className="text-sm text-destructive">{parseError}</p>}
        </div>
        <Button type="submit" disabled={run.isPending}>
          {run.isPending ? <Loader2 className="animate-spin" /> : <Play />} Call over MCP
        </Button>
        {run.isError && <ErrorState error={run.error} />}
        {run.data && (
          <div className="space-y-1 text-sm" aria-live="polite">
            <p className={run.data.ok ? "text-emerald-700" : "text-destructive"}>
              {run.data.ok ? "Success" : `Error: ${run.data.error}`} · {run.data.duration_ms} ms · {run.data.attempts} attempt(s)
              {run.data.trace_id ? ` · trace ${run.data.trace_id}` : ""}
            </p>
            {run.data.ok && <pre className="max-h-80 overflow-auto rounded-md bg-muted p-3 text-xs">{JSON.stringify(run.data.data, null, 2)}</pre>}
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          Calls run with your role and tenant, are time-limited and audited. No tool can approve, send or order. External MCP clients can connect over stdio
          (<code>python mcp_server.py</code>) or HTTP at <code>/mcp</code> with a bearer token.
        </p>
      </form>
    </div>
  );
}
