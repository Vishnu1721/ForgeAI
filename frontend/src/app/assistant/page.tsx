"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Check, MessageSquarePlus, Send, Trash2, User, Wrench } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { PageHeader } from "@/components/page";
import { ErrorState, Spinner } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { apiDelete, apiGet, apiPost } from "@/lib/api";
import { useApiMutation } from "@/lib/queries";
import { dateTime, money } from "@/lib/format";
import type { AssistantCard, AssistantReply, ConversationMessage } from "@/lib/types";

type ConversationSummary = { id: string; title: string; updated_at: string; customer?: string | null };
type Conversation = { id: string; title: string; context: { customer?: string | null; sku?: string | null }; proposals: Record<string, { status: string; result?: { id: string; number?: string } }>; messages: ConversationMessage[] };

const STARTERS = ["Find 316 stainless wire", "Price 500 kg of sodium chloride for Acme Manufacturing", "Is SKU-002 in stock?", "Draft a quote for Acme Manufacturing: 25 kg of sodium chloride, 10 L of ethanol 99%"];

function Bold({ text }: { text: string }) {
  return (
    <>
      {text.split(/(\*\*[^*]+\*\*)/).map((part, i) => (part.startsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong> : <span key={i}>{part}</span>))}
    </>
  );
}

function CardView({ card, proposalStatus, onConfirm, confirming }: { card: AssistantCard; proposalStatus?: { status: string; result?: { id: string; number?: string } }; onConfirm: (id: string) => void; confirming: boolean }) {
  const c = card as unknown as Record<string, never>;
  const box = "rounded-md border bg-background p-3 text-sm";
  switch (card.type) {
    case "product":
      return (
        <div className={box} data-testid="product-card">
          <div className="flex justify-between gap-2">
            <span className="font-medium">{c.name}</span>
            <span className="font-mono text-xs text-muted-foreground">{c.sku}</span>
          </div>
          <p className="text-xs text-muted-foreground">
            {Number(c.stock).toLocaleString()} {c.unit} in stock · match {Math.round(Number(c.score) * 100)}% · {c.specs_verified ? "specs verified" : "specs not all verified"}
          </p>
        </div>
      );
    case "price":
      return (
        <div className={box} data-testid="price-card">
          <div className="flex justify-between gap-2">
            <span className="font-medium">{c.name}</span>
            <span className="font-semibold">{money(c.total)}</span>
          </div>
          <p className="text-xs text-muted-foreground">
            {Number(c.quantity).toLocaleString()} {c.unit} × {money(c.unit_price)} · {String(c.method).replace("_", "-")} · {c.customer}
            {c.approval_required ? " · needs manager approval" : ""}
          </p>
          {Array.isArray(c.waterfall) && (
            <ol className="mt-2 space-y-0.5 text-xs">
              {(c.waterfall as { label: string; unit_cents: number }[]).map((w) => (
                <li key={w.label} className="flex justify-between">
                  <span>{w.label}</span>
                  <span>{money(w.unit_cents)}</span>
                </li>
              ))}
            </ol>
          )}
        </div>
      );
    case "stock":
      return (
        <div className={box}>
          <span className="font-medium">{c.name}</span> <span className="font-mono text-xs">{c.sku}</span>
          <p className="text-xs text-muted-foreground">
            {Number(c.available).toLocaleString()} {c.unit} available · {Number(c.on_hand).toLocaleString()} on hand
          </p>
        </div>
      );
    case "customer":
      return (
        <div className={box}>
          <span className="font-medium">{c.name}</span> <span className="font-mono text-xs">{c.code}</span>
          <p className="text-xs text-muted-foreground">
            {c.tier ?? "No"} tier ({c.discount}%) · {c.segment ?? "—"} · {c.region ?? "—"} · {c.contracts} contract price(s)
          </p>
        </div>
      );
    case "quote":
      return (
        <div className={`${box} flex items-center justify-between gap-2`}>
          <Link className="font-mono text-xs underline" href={`/quotes/${c.id}`}>
            {c.number ?? c.id}
          </Link>
          <StatusBadge status={c.status} />
          <span>{money(c.total)}</span>
        </div>
      );
    case "approvals":
      return (
        <ul className={`${box} space-y-1`}>
          {(c.items as { id: string; number?: string; customer: string; total: number }[]).map((q) => (
            <li key={q.id} className="flex justify-between">
              <Link className="font-mono text-xs underline" href={`/quotes/${q.id}`}>
                {q.number ?? q.id}
              </Link>
              <span>{q.customer}</span>
              <span>{money(q.total)}</span>
            </li>
          ))}
        </ul>
      );
    case "proposal": {
      const done = proposalStatus?.status === "created";
      return (
        <div className={`${box} border-primary/40`} data-testid="proposal-card">
          <p className="font-medium">Proposed draft quotation for {c.customer}</p>
          <ul className="my-2 list-disc pl-5 text-xs">
            {(c.lines as { quantity: number; unit: string; description: string }[]).map((l, i) => (
              <li key={i}>
                {l.quantity.toLocaleString()} {l.unit} of {l.description}
              </li>
            ))}
          </ul>
          {done ? (
            <p className="flex items-center gap-1 text-xs text-emerald-700">
              <Check className="size-3" aria-hidden /> Created{" "}
              {proposalStatus?.result && (
                <Link className="underline" href={`/quotes/${proposalStatus.result.id}`}>
                  {proposalStatus.result.number}
                </Link>
              )}
            </p>
          ) : (
            <Button size="sm" disabled={confirming} onClick={() => onConfirm(String(c.id))}>
              <Check /> Create draft
            </Button>
          )}
        </div>
      );
    }
    default:
      return null;
  }
}

export default function AssistantPage() {
  const qc = useQueryClient();
  const [active, setActive] = useState<string | null>(null);
  const [text, setText] = useState("");
  const end = useRef<HTMLDivElement>(null);
  const list = useQuery({ queryKey: ["conversations"], queryFn: () => apiGet<ConversationSummary[]>("/assistant/conversations") });
  const convo = useQuery({ queryKey: ["conversation", active], queryFn: () => apiGet<Conversation>(`/assistant/conversations/${active}`), enabled: !!active });
  const send = useApiMutation((message: string) => apiPost<AssistantReply>("/assistant/messages", { message, conversation_id: active }), {});
  const confirm = useApiMutation((proposal_id: string) => apiPost<{ quote: { number?: string } }>(`/assistant/conversations/${active}/confirm`, { proposal_id }), {
    invalidate: ["quotes"],
    success: (r) => `Draft ${r.quote.number ?? ""} created for review`,
  });
  const remove = useApiMutation((id: string) => apiDelete(`/assistant/conversations/${id}`), { invalidate: ["conversations"], success: "Conversation deleted" });

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [convo.data?.messages.length, send.isPending]);

  async function submit(message: string) {
    if (!message.trim() || send.isPending) return;
    setText("");
    const r = await send.mutateAsync(message.trim());
    setActive(r.conversation_id);
    await Promise.all([qc.invalidateQueries({ queryKey: ["conversation", r.conversation_id] }), qc.invalidateQueries({ queryKey: ["conversations"] })]);
  }

  const messages = active ? (convo.data?.messages ?? []) : [];
  const last = [...messages].reverse().find((m) => m.role === "assistant");

  return (
    <>
      <PageHeader title="Sales assistant" description="Ask about products, stock, customer pricing and quotations. It uses the same tools and permissions you have, and can only propose drafts. Approvals, sending and orders stay with people." />
      <div className="grid gap-4 lg:grid-cols-[240px_1fr]">
        <aside className="space-y-2" aria-label="Conversations">
          <Button variant="outline" className="w-full justify-start" onClick={() => setActive(null)}>
            <MessageSquarePlus /> New conversation
          </Button>
          <ul className="space-y-1">
            {list.data?.map((c) => (
              <li key={c.id} className="group flex items-center gap-1">
                <button className={`flex-1 truncate rounded px-2 py-1.5 text-left text-sm hover:bg-muted ${c.id === active ? "bg-muted font-medium" : ""}`} onClick={() => setActive(c.id)} title={dateTime(c.updated_at)}>
                  {c.title}
                </button>
                <Button variant="ghost" size="xs" aria-label={`Delete conversation ${c.title}`} className="opacity-0 group-hover:opacity-100 focus:opacity-100" onClick={() => { remove.mutate(c.id); if (c.id === active) setActive(null); }}>
                  <Trash2 />
                </Button>
              </li>
            ))}
          </ul>
        </aside>
        <section className="flex min-h-[60vh] flex-col rounded-lg border" aria-label="Conversation">
          {convo.data?.context && (convo.data.context.customer || convo.data.context.sku) && (
            <div className="flex gap-2 border-b px-4 py-2 text-xs text-muted-foreground">
              Context: {convo.data.context.customer && <Badge variant="secondary">customer {convo.data.context.customer}</Badge>}
              {convo.data.context.sku && <Badge variant="secondary">product {convo.data.context.sku}</Badge>}
            </div>
          )}
          <div className="flex-1 space-y-4 overflow-y-auto p-4" role="log" aria-live="polite">
            {!messages.length && !send.isPending && (
              <div className="space-y-3 text-sm text-muted-foreground">
                <p>Try one of these:</p>
                <div className="flex flex-wrap gap-2">
                  {STARTERS.map((s) => (
                    <Button key={s} variant="secondary" size="sm" onClick={() => submit(s)}>
                      {s}
                    </Button>
                  ))}
                </div>
              </div>
            )}
            {convo.isError && <ErrorState error={convo.error} />}
            {messages.map((m) => (
              <div key={m.id} className={`flex gap-3 ${m.role === "user" ? "justify-end" : ""}`}>
                {m.role === "assistant" && <Bot className="mt-1 size-5 shrink-0 text-primary" aria-hidden />}
                <div className={`max-w-[85%] space-y-2 rounded-lg px-3 py-2 text-sm ${m.role === "user" ? "bg-primary text-primary-foreground" : "bg-muted"}`}>
                  <p className="whitespace-pre-wrap" data-testid={m.role === "assistant" ? "assistant-reply" : undefined}>
                    <Bold text={m.content} />
                  </p>
                  {m.data.cards?.map((card, i) => (
                    <CardView key={i} card={card} proposalStatus={card.type === "proposal" ? convo.data?.proposals[String(card.id)] : undefined} onConfirm={(id) => confirm.mutateAsync(id).then(() => qc.invalidateQueries({ queryKey: ["conversation", active] }))} confirming={confirm.isPending} />
                  ))}
                  {!!m.data.tool_calls?.length && (
                    <details className="text-xs text-muted-foreground">
                      <summary className="flex cursor-pointer items-center gap-1">
                        <Wrench className="size-3" aria-hidden /> {m.data.tool_calls.length} tool call(s) · planner {m.data.plan?.source}
                      </summary>
                      <ul className="mt-1 space-y-0.5 font-mono">
                        {m.data.tool_calls.map((t, i) => (
                          <li key={i}>
                            {t.tool} {t.ok ? "ok" : `failed: ${t.error}`} {t.duration_ms != null ? `${t.duration_ms} ms` : ""}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                </div>
                {m.role === "user" && <User className="mt-1 size-5 shrink-0 text-muted-foreground" aria-hidden />}
              </div>
            ))}
            {send.isPending && (
              <>
                <div className="flex justify-end gap-3">
                  <p className="max-w-[85%] rounded-lg bg-primary px-3 py-2 text-sm text-primary-foreground">{send.variables}</p>
                </div>
                <Spinner label="Thinking" />
              </>
            )}
            <div ref={end} />
          </div>
          {!!last?.data.suggestions?.length && (
            <div className="flex flex-wrap gap-2 border-t px-4 py-2">
              {last.data.suggestions.map((s) => (
                <Button key={s} variant="outline" size="xs" onClick={() => submit(s)}>
                  {s}
                </Button>
              ))}
            </div>
          )}
          <form className="flex gap-2 border-t p-3" onSubmit={(e) => { e.preventDefault(); submit(text); }}>
            <Textarea aria-label="Message" placeholder="Ask about a product, price, stock or quote…" value={text} maxLength={2000} rows={2} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(text); } }} />
            <Button type="submit" disabled={!text.trim() || send.isPending} aria-label="Send message">
              <Send />
            </Button>
          </form>
        </section>
      </div>
    </>
  );
}
