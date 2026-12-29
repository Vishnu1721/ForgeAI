"use client";

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import { ArrowLeft, Mail } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { PageHeader, Section, StatCard } from "@/components/page";
import { StatusBadge } from "@/components/status-badge";
import { AgentTimeline, IssuesList, QuoteActions, QuoteLinesTable } from "@/components/quote-parts";
import { ConfidenceBadge, IntelligencePanel } from "@/components/intelligence-panel";
import { MatchingPanel } from "@/components/matching-panel";
import { PriceCheckBanner, QuoteWaterfalls, VersionHistory } from "@/components/pricing-parts";
import { ErrorState, LoadingState, Spinner } from "@/components/states";
import { useCustomers, useQuote } from "@/lib/queries";
import { apiGet } from "@/lib/api";
import { dateTime, money, percent } from "@/lib/format";
import { useQuery } from "@tanstack/react-query";

function EmailPreview({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const email = useQuery({ queryKey: ["email", id], queryFn: () => apiGet<{ subject: string; body: string }>(`/quotes/${id}/email`), enabled: open });
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <Mail /> Email preview
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{email.data?.subject ?? "Email preview"}</DialogTitle>
          <DialogDescription>Rendered customer message. Dispatch is gated on approval.</DialogDescription>
        </DialogHeader>
        {email.isPending ? <Spinner /> : email.isError ? <ErrorState error={email.error} /> : <pre className="max-h-[60vh] overflow-auto rounded-md bg-muted p-3 text-sm whitespace-pre-wrap">{email.data?.body}</pre>}
      </DialogContent>
    </Dialog>
  );
}

export default function QuoteDetailPage() {
  const { id } = useParams<{ id: string }>();
  const quote = useQuote(id);
  const customers = useCustomers({ page_size: 1000 });

  if (quote.isPending) return <LoadingState rows={8} />;
  if (quote.isError) return <ErrorState error={quote.error} onRetry={() => quote.refetch()} />;
  const q = quote.data;
  const customer = customers.data?.items.find((c) => c.id === q.customer);
  const margin = q.cost !== undefined && q.total ? ((q.total - q.cost) / q.total) * 100 : null;

  return (
    <>
      <Button variant="ghost" size="sm" asChild className="mb-2">
        <Link href="/quotes">
          <ArrowLeft /> Quotations
        </Link>
      </Button>
      <PageHeader
        title={`Quotation ${q.number ?? q.id.slice(0, 10)}${q.version && q.version > 1 ? ` (v${q.version})` : ""}`}
        description={`${customer?.name ?? q.customer} · created ${dateTime(q.created_at)}`}
        actions={
          <>
            <StatusBadge status={q.status} className="h-6 px-3 text-sm" />
            {["approved", "sent", "ordered"].includes(q.status) && <EmailPreview id={q.id} />}
          </>
        }
      />
      <PriceCheckBanner quote={q} />
      <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard label="Quote total" value={money(q.total)} />
        <StatCard label="Lines" value={q.items.length} hint={`${q.extracted_lines?.length ?? 0} extracted`} />
        <StatCard label="Gross margin" value={percent(margin, 2)} hint={q.cost !== undefined ? `Cost ${money(q.cost)}` : "Cost hidden for your role"} />
        <StatCard label="Workflow" value={<StatusBadge status={q.workflow?.status ?? "n/a"} />} hint={`Attempts: ${q.workflow?.attempts ?? 0}`} />
      </div>

      <div className="grid gap-6 xl:grid-cols-3">
        <div className="space-y-6 xl:col-span-2">
          <Section title="Itemized quotation" actions={<QuoteActions quote={q} />}>
            <div className="space-y-4">
              <IssuesList issues={q.issues} />
              <QuoteLinesTable quote={q} />
            </div>
          </Section>
          <Section title="Price waterfall" description={`Per-unit build-up from list price to net price. Priced with policy version ${q.pricing_policy_version ?? "n/a"}; valid until ${q.valid_until ? dateTime(q.valid_until) : "n/a"}.`}>
            <QuoteWaterfalls items={q.items} />
          </Section>
          <Section title="Product matching" description="Hybrid search: exact SKU, keyword, fuzzy and semantic signals. Units and stated specifications must match.">
            <MatchingPanel matching={q.intelligence?.matching} alternatives={q.intelligence?.alternatives} />
          </Section>
          <Section title="Extraction evidence" description={`Mode: ${q.extraction_mode ?? "unknown"}. Each line must be backed by verbatim text from the request.`}>
            {q.extracted_lines?.length ? (
              <div className="overflow-x-auto rounded-lg border">
                <Table>
                  <caption className="sr-only">Extracted request lines with evidence</caption>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Description</TableHead>
                      <TableHead className="text-right">Qty</TableHead>
                      <TableHead>Unit</TableHead>
                      <TableHead>Specifications</TableHead>
                      <TableHead>Evidence</TableHead>
                      <TableHead>Confidence</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {q.extracted_lines.map((l, i) => (
                      <TableRow key={i}>
                        <TableCell>{l.description}</TableCell>
                        <TableCell className="text-right tabular-nums">{l.quantity}</TableCell>
                        <TableCell>
                          {l.unit}
                          {l.original_unit && l.original_unit.toLowerCase() !== l.unit ? <span className="text-xs text-muted-foreground"> (from {l.original_quantity} {l.original_unit})</span> : null}
                        </TableCell>
                        <TableCell className="text-xs">
                          {Object.entries(l.specifications ?? {}).map(([k, v]) => (
                            <span key={k} className="mr-1 inline-block rounded bg-muted px-1.5 py-0.5 font-mono">
                              {k}={v}
                            </span>
                          ))}
                        </TableCell>
                        <TableCell className="max-w-sm font-mono text-xs text-muted-foreground">“{l.evidence}”</TableCell>
                        <TableCell><ConfidenceBadge value={l.confidence} /></TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">No lines were extracted.</p>
            )}
            <details className="mt-4 text-sm">
              <summary className="cursor-pointer text-muted-foreground">Original request text</summary>
              <pre className="mt-2 rounded-md bg-muted p-3 whitespace-pre-wrap">{q.text}</pre>
            </details>
          </Section>
        </div>
        <div className="space-y-6">
          <Section title="Versions" description="Revisions re-price the quotation and require approval again.">
            <VersionHistory quote={q} />
          </Section>
          <Section title="Request intelligence" description="Customer identification, delivery terms and clarification questions.">
            <IntelligencePanel intel={q.intelligence} />
          </Section>
          <Section title="Agent execution timeline">
            <AgentTimeline steps={q.agent_trace} />
          </Section>
        </div>
      </div>
    </>
  );
}
