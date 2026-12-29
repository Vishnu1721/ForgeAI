"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { FileDown, FileText, Mail, RotateCcw, Save } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { ConfirmAction } from "@/components/confirm-action";
import { StatusBadge } from "@/components/status-badge";
import { ErrorState, Spinner } from "@/components/states";
import { apiDelete, apiDownload, apiGet, apiPost, apiPostBlob, apiPut } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { useApiMutation } from "@/lib/queries";

export type StoredDocument = { id: string; kind: string; reference: string; filename: string; size: number; sha256: string; created_at?: string };
type EmailPreviewData = {
  subject: string;
  body: string;
  body_html?: string | null;
  to?: string;
  draft: boolean;
  sent: boolean;
  status?: string | null;
  attachment?: { filename: string; sha256?: string } | null;
};

/** Open a PDF from the API in a new tab (the API needs the bearer token, so fetch it as a blob). */
export async function openPdf(path: string) {
  openBlob(await apiDownload(path));
}

/** Blob URLs don't load in a `noopener` window (Chromium leaves it blank), so open, then detach the opener. */
function openBlob(blob: Blob) {
  const url = URL.createObjectURL(blob);
  const win = window.open(url, "_blank");
  if (win) win.opener = null;
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export function PdfButton({ quoteId, label = "PDF" }: { quoteId: string; label?: string }) {
  const [busy, setBusy] = useState(false);
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={busy}
      onClick={async () => {
        setBusy(true);
        try {
          await openPdf(`/quotes/${quoteId}/pdf`);
        } finally {
          setBusy(false);
        }
      }}
    >
      <FileText /> {label}
    </Button>
  );
}

/** HTML is shown in a sandboxed iframe (no scripts, no same-origin access). */
export function HtmlPreview({ html, title }: { html: string; title: string }) {
  return <iframe title={title} sandbox="" srcDoc={html} className="h-[50vh] w-full rounded-md border bg-white" />;
}

export function EmailPreview({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const email = useQuery({ queryKey: ["quote", id, "email"], queryFn: () => apiGet<EmailPreviewData>(`/quotes/${id}/email`), enabled: open });
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <Mail /> Email preview
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>{email.data?.subject ?? "Email preview"}</DialogTitle>
          <DialogDescription>
            {email.data ? (
              <>
                To {email.data.to} · attachment {email.data.attachment?.filename ?? "none"} ·{" "}
                {email.data.sent ? `sent (${email.data.status})` : email.data.draft ? "draft: sending requires approval" : "ready to send"}
              </>
            ) : (
              "Rendered from the tenant's templates."
            )}
          </DialogDescription>
        </DialogHeader>
        {email.isPending ? (
          <Spinner />
        ) : email.isError ? (
          <ErrorState error={email.error} />
        ) : (
          <Tabs defaultValue={email.data.body_html ? "html" : "text"}>
            <TabsList>
              {email.data.body_html && <TabsTrigger value="html">HTML</TabsTrigger>}
              <TabsTrigger value="text">Plain text</TabsTrigger>
            </TabsList>
            {email.data.body_html && (
              <TabsContent value="html">
                <HtmlPreview html={email.data.body_html} title="HTML email preview" />
              </TabsContent>
            )}
            <TabsContent value="text">
              <pre className="max-h-[50vh] overflow-auto rounded-md bg-muted p-3 text-sm whitespace-pre-wrap">{email.data.body}</pre>
            </TabsContent>
          </Tabs>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function DocumentList({ quoteId }: { quoteId: string }) {
  const docs = useQuery({ queryKey: ["quote", quoteId, "documents"], queryFn: () => apiGet<StoredDocument[]>(`/quotes/${quoteId}/documents`) });
  if (docs.isPending) return <Spinner />;
  if (docs.isError) return <ErrorState error={docs.error} />;
  if (!docs.data.length) return <p className="text-sm text-muted-foreground">No documents sent yet. The PDF is stored when the quotation is sent.</p>;
  return (
    <ul className="space-y-2 text-sm">
      {docs.data.map((d) => (
        <li key={d.id} className="flex flex-wrap items-center gap-2">
          <Button variant="link" size="sm" className="h-auto p-0" onClick={() => openPdf(`/documents/${d.id}`)}>
            <FileDown /> {d.filename}
          </Button>
          <span className="text-xs text-muted-foreground">
            {d.kind.replace("_", " ")} · {(d.size / 1024).toFixed(1)} KB · {dateTime(d.created_at)}
          </span>
          <span className="font-mono text-[10px] text-muted-foreground" title="SHA-256 of the stored file">
            {d.sha256.slice(0, 16)}…
          </span>
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------- templates editor

type Template = { kind: string; content: Record<string, string>; version: number; customized: boolean; updated_by?: string | null; updated_at?: string | null };
const LABELS: Record<string, string> = { branding: "Branding & terms", quotation_email: "Quotation email", order_confirmation_email: "Order confirmation email" };
const FIELDS: Record<string, { key: string; label: string; rows?: number }[]> = {
  branding: [
    { key: "name", label: "Company name" },
    { key: "address", label: "Address", rows: 3 },
    { key: "email", label: "Email" },
    { key: "phone", label: "Phone" },
    { key: "terms", label: "Terms", rows: 4 },
    { key: "signature", label: "Signature" },
    { key: "footer", label: "PDF footer" },
    { key: "accent", label: "Accent colour (hex)" },
  ],
  quotation_email: [
    { key: "subject", label: "Subject" },
    { key: "body_text", label: "Plain-text body", rows: 10 },
    { key: "body_html", label: "HTML body", rows: 10 },
  ],
  order_confirmation_email: [
    { key: "subject", label: "Subject" },
    { key: "body_text", label: "Plain-text body", rows: 8 },
    { key: "body_html", label: "HTML body", rows: 8 },
  ],
};

function TemplateForm({ template, canEdit }: { template: Template; canEdit: boolean }) {
  const [form, setForm] = useState(template.content);
  const [preview, setPreview] = useState<{ subject: string; body_text: string; body_html?: string | null } | null>(null);
  const save = useApiMutation((content: Record<string, string>) => apiPut<Template>(`/templates/${template.kind}`, { content }), {
    invalidate: ["templates", "audit"],
    success: (t) => `${LABELS[t.kind]} saved (version ${t.version})`,
  });
  const reset = useApiMutation(() => apiDelete<Template>(`/templates/${template.kind}`), { invalidate: ["templates", "audit"], success: "Defaults restored" });
  const runPreview = useApiMutation(async (content: Record<string, string>) => {
    if (template.kind === "branding") {
      openBlob(await apiPostBlob(`/templates/branding/preview`, { content }));
      return null;
    }
    return apiPost<{ subject: string; body_text: string; body_html?: string | null }>(`/templates/${template.kind}/preview`, { content });
  });
  const dirty = JSON.stringify(form) !== JSON.stringify(template.content);
  return (
    <form className="space-y-3" onSubmit={(e) => e.preventDefault()}>
      <p className="text-xs text-muted-foreground">
        {template.customized ? `Version ${template.version}, saved by ${template.updated_by} ${dateTime(template.updated_at)}` : "Using the built-in default."}{" "}
        Jinja syntax in a sandbox; available variables: company, customer, quote, lines, order (confirmations), attachment. Money is preformatted.
      </p>
      {FIELDS[template.kind].map((f) => {
        const id = `tpl-${template.kind}-${f.key}`;
        return (
          <div key={f.key} className="space-y-1">
            <Label htmlFor={id}>{f.label}</Label>
            {f.rows ? (
              <Textarea id={id} rows={f.rows} className="font-mono text-xs" disabled={!canEdit} value={form[f.key] ?? ""} onChange={(e) => setForm({ ...form, [f.key]: e.target.value })} />
            ) : (
              <Input id={id} disabled={!canEdit} value={form[f.key] ?? ""} onChange={(e) => setForm({ ...form, [f.key]: e.target.value })} />
            )}
          </div>
        );
      })}
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={async () => setPreview(await runPreview.mutateAsync(form))} disabled={runPreview.isPending}>
          Preview
        </Button>
        {canEdit && (
          <>
            <Button type="button" size="sm" disabled={!dirty || save.isPending} onClick={() => save.mutate(form)}>
              <Save /> Save template
            </Button>
            {template.customized && (
              <ConfirmAction
                label="Restore defaults"
                icon={<RotateCcw />}
                variant="outline"
                title="Restore the default template?"
                description="Custom changes are removed (they remain in the audit log). Documents already sent are not affected."
                onConfirm={() => reset.mutateAsync(undefined)}
              />
            )}
          </>
        )}
      </div>
      {preview && (
        <div className="space-y-2 rounded-md border p-3">
          <p className="text-sm font-medium">{preview.subject}</p>
          {preview.body_html ? <HtmlPreview html={preview.body_html} title={`${LABELS[template.kind]} preview`} /> : null}
          <pre className="max-h-64 overflow-auto rounded bg-muted p-2 text-xs whitespace-pre-wrap">{preview.body_text}</pre>
        </div>
      )}
    </form>
  );
}

export function TemplatesEditor({ canEdit }: { canEdit: boolean }) {
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => apiGet<Template[]>("/templates") });
  const email = useQuery({ queryKey: ["email-status"], queryFn: () => apiGet<{ mode: string; host?: string | null; port?: number | null; host_allowed: boolean; note: string }>("/email/status") });
  if (templates.isPending) return <Spinner />;
  if (templates.isError) return <ErrorState error={templates.error} />;
  return (
    <div className="space-y-4">
      {email.data && (
        <p className="flex flex-wrap items-center gap-2 text-sm">
          Email delivery <StatusBadge status={email.data.mode} />
          {email.data.mode === "smtp" ? `${email.data.host}:${email.data.port}${email.data.host_allowed ? "" : " (host not allowed: messages are blocked)"}` : "outbox only"}
          <span className="text-xs text-muted-foreground">{email.data.note}</span>
        </p>
      )}
      <Tabs defaultValue="quotation_email">
        <TabsList>
          {templates.data.map((t) => (
            <TabsTrigger key={t.kind} value={t.kind}>
              {LABELS[t.kind]}
            </TabsTrigger>
          ))}
        </TabsList>
        {templates.data.map((t) => (
          <TabsContent key={t.kind} value={t.kind}>
            <TemplateForm key={`${t.kind}-${t.version}-${t.customized}`} template={t} canEdit={canEdit} />
          </TabsContent>
        ))}
      </Tabs>
    </div>
  );
}
