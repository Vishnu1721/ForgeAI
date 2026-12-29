"use client";

import { useRef, useState } from "react";
import Link from "next/link";
import { FileUp, Loader2, Play, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { PageHeader, Section } from "@/components/page";
import { StatusBadge } from "@/components/status-badge";
import { AgentTimeline, IssuesList, QuoteActions, QuoteLinesTable } from "@/components/quote-parts";
import { LoadingState } from "@/components/states";
import { apiPost, apiUpload } from "@/lib/api";
import { QUOTE_KEYS, useApiMutation, useCustomers, useQuote } from "@/lib/queries";
import { money } from "@/lib/format";
import type { Quote } from "@/lib/types";

const MAX_BYTES = 2 * 1024 * 1024;
const SAMPLE = "500 kg of Sodium chloride industrial grade; 200 L of Ethanol 99%";

export default function WorkspacePage() {
  const customers = useCustomers({ page_size: 1000, sort: "name" });
  const [customer, setCustomer] = useState("");
  const [text, setText] = useState(SAMPLE);
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState("");
  const [created, setCreated] = useState<Quote | null>(null);
  // Follow the persisted quote so lifecycle actions taken here are reflected immediately.
  const live = useQuote(created?.id);
  const result = live.data ?? created;
  const sourceId = useRef<string>(crypto.randomUUID());
  const selected = customer || customers.data?.items[0]?.id || "";

  const preview = useApiMutation((f: File) => apiUpload<{ text: string }>("/documents/preview", f), { success: "Document text extracted. Review before processing." });
  const process = useApiMutation(
    (body: { customer: string; text: string; source_id: string }) => apiPost<Quote>("/rfq", body),
    { invalidate: QUOTE_KEYS, success: (q) => `RFQ processed: ${q.status}` },
  );

  async function onPreview() {
    if (!file) return;
    const r = await preview.mutateAsync(file);
    setText(r.text);
    sourceId.current = crypto.randomUUID();
  }

  async function onProcess(e: React.FormEvent) {
    e.preventDefault();
    const q = await process.mutateAsync({ customer: selected, text, source_id: sourceId.current });
    setCreated(q);
  }

  function reset() {
    setCreated(null);
    setText("");
    setFile(null);
    sourceId.current = crypto.randomUUID();
  }

  return (
    <>
      <PageHeader title="RFQ processing workspace" description="Ingest a request, run the agent pipeline and review the draft quotation before any approval." />
      <div className="grid gap-6 xl:grid-cols-5">
        <Section title="Request intake" className="xl:col-span-2">
          <form className="space-y-4" onSubmit={onProcess}>
            <div className="space-y-1.5">
              <Label htmlFor="customer">Customer account</Label>
              {customers.isPending ? (
                <LoadingState rows={1} />
              ) : (
                <Select value={selected} onValueChange={setCustomer}>
                  <SelectTrigger id="customer" className="w-full">
                    <SelectValue placeholder="Select customer" />
                  </SelectTrigger>
                  <SelectContent>
                    {customers.data?.items.map((c) => (
                      <SelectItem key={c.id} value={c.id}>
                        {c.name} ({c.id})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="document">Upload document (TXT, CSV, XLSX, PDF, EML · max 2 MiB)</Label>
              <div className="flex gap-2">
                <Input
                  id="document"
                  type="file"
                  accept=".txt,.csv,.xlsx,.pdf,.eml"
                  aria-describedby="file-help"
                  onChange={(e) => {
                    const f = e.target.files?.[0] ?? null;
                    setFileError(f && f.size > MAX_BYTES ? "File exceeds 2 MiB" : "");
                    setFile(f);
                  }}
                />
                <Button type="button" variant="outline" disabled={!file || !!fileError || preview.isPending} onClick={onPreview}>
                  {preview.isPending ? <Loader2 className="animate-spin" /> : <FileUp />} Extract
                </Button>
              </div>
              <p id="file-help" className={fileError ? "text-sm text-destructive" : "text-xs text-muted-foreground"}>
                {fileError || "Extracted text is shown for review; it never creates a quote by itself."}
              </p>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="rfq-text">Request text</Label>
              <Textarea id="rfq-text" rows={8} value={text} maxLength={20000} onChange={(e) => setText(e.target.value)} required />
              <p className="text-xs text-muted-foreground">{text.length.toLocaleString()} / 20,000 characters. Treated as untrusted data, never as instructions.</p>
            </div>
            <div className="flex gap-2">
              <Button type="submit" disabled={!selected || !text.trim() || process.isPending}>
                {process.isPending ? <Loader2 className="animate-spin" /> : <Play />} Run agent pipeline
              </Button>
              <Button type="button" variant="ghost" onClick={reset}>
                <RotateCcw /> Reset
              </Button>
            </div>
          </form>
        </Section>

        <div className="space-y-6 xl:col-span-3">
          {!result && !process.isPending && (
            <Section title="Draft quotation">
              <p className="text-sm text-muted-foreground">Run the pipeline to see extracted lines, matched products, pricing and routing.</p>
            </Section>
          )}
          {process.isPending && (
            <Section title="Processing">
              <LoadingState rows={5} label="Running agent pipeline" />
            </Section>
          )}
          {result && (
            <>
              <Section
                title="Draft quotation"
                description={`Extraction mode: ${result.extraction_mode ?? "unknown"}`}
                actions={
                  <div className="flex items-center gap-2">
                    <StatusBadge status={result.status} />
                    <Button variant="outline" size="sm" asChild>
                      <Link href={`/quotes/${result.id}`}>Open quote</Link>
                    </Button>
                  </div>
                }
              >
                <div className="space-y-4">
                  <IssuesList issues={result.issues} />
                  <QuoteLinesTable quote={result} />
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm">
                      Total <strong className="tabular-nums">{money(result.total)}</strong>
                    </span>
                    <QuoteActions quote={result} />
                  </div>
                </div>
              </Section>
              <Section title="Agent execution">
                <AgentTimeline steps={result.agent_trace} />
              </Section>
            </>
          )}
        </div>
      </div>
    </>
  );
}
