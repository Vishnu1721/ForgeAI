"""Quotation PDFs, email previews, stored documents, tenant templates and email delivery controls."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import Principal, auth, require
from forgeai.db import session_scope
from forgeai.documents import mailer, pdf
from forgeai.documents import service as docs
from forgeai.documents.templates import KINDS, render_message, sample_context

router = APIRouter(prefix="/api")


def QuoteId():
    return Path(..., min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


def _pdf_response(content: bytes, filename: str, sha256: str | None = None, stored: bool = False) -> Response:
    headers = {"Content-Disposition": f'inline; filename="{filename}"', "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "X-Document-Stored": "true" if stored else "false"}
    if sha256:
        headers["X-Document-SHA256"] = sha256
    return Response(content, media_type="application/pdf", headers=headers)


def _sent_document(session, tid: int, q: m.Quote) -> m.Document | None:
    return session.scalar(select(m.Document).where(m.Document.tenant_id == tid, m.Document.kind == "quotation",
                                                   m.Document.reference == f"{q.number or q.id}-v{q.version}"))


@router.get("/quotes/{quote_id}/pdf")
def quote_pdf(quote_id: str = QuoteId(), p: Principal = Depends(require("quote:read"))):
    """The exact stored PDF once the quotation was sent; otherwise a live render (DRAFT watermark until approved)."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        q = s.get_quote(session, tid, quote_id)
        if not q.lines:
            raise HTTPException(409, "Quotation has no priced lines")
        stored = _sent_document(session, tid, q)
        if stored is not None:
            return _pdf_response(stored.content, stored.filename, stored.sha256, stored=True)
        content, filename = docs.quote_pdf(session, tid, q)
        return _pdf_response(content, filename)


@router.get("/quotes/{quote_id}/email")
def email_preview(quote_id: str = QuoteId(), p: Principal = Depends(require("quote:read"))):
    """Email as it will be (or was) sent. ``draft`` means it can't be sent yet: sending requires approval."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        q = s.get_quote(session, tid, quote_id)
        sent = session.scalar(select(m.OutboxMessage).where(m.OutboxMessage.tenant_id == tid, m.OutboxMessage.quote_id == q.id,
                                                            m.OutboxMessage.idempotency_key == f"quote-send:{q.id}:v{q.version}"))
        if sent is not None:
            doc = session.get(m.Document, sent.document_id) if sent.document_id else None
            return {"subject": sent.subject, "body": sent.body, "body_html": sent.body_html, "to": sent.recipient, "draft": False,
                    "sent": True, "status": sent.status, "attachment": docs.document_dict(doc) if doc else None}
        try:
            message = docs.quotation_message(session, tid, q)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"subject": message["subject"], "body": message["body_text"], "body_html": message["body_html"], "to": q.customer.email,
                "draft": q.status != "approved", "sent": False, "status": None, "attachment": {"filename": docs.quote_filename(q)}}


@router.get("/quotes/{quote_id}/documents")
def quote_documents(quote_id: str = QuoteId(), p: Principal = Depends(require("quote:read"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        q = s.get_quote(session, tid, quote_id)
        rows = session.scalars(select(m.Document).where(m.Document.tenant_id == tid, m.Document.quote_id == q.id).order_by(m.Document.created_at))
        return [docs.document_dict(d) for d in rows]


@router.get("/documents/{document_id}")
def download_document(document_id: str = QuoteId(), p: Principal = Depends(require("quote:read"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        d = session.get(m.Document, document_id)
        if d is None or d.tenant_id != tid:
            raise HTTPException(404, "documents record not found")
        return _pdf_response(d.content, d.filename, d.sha256, stored=True)


# ---------------------------------------------------------------- templates

def Kind():
    return Path(..., pattern="^(" + "|".join(KINDS) + ")$")


@router.get("/templates")
def list_templates(p: Principal = Depends(require("policy:read"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        return [docs.get_template(session, tid, k) for k in KINDS]


class TemplateBody(BaseModel):
    content: dict[str, str] = Field(..., max_length=20)


@router.put("/templates/{kind}")
def save_template(body: TemplateBody, kind: str = Kind(), p: Principal = Depends(require("policy:write"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        try:
            result = docs.save_template(session, tid, kind, body.content, p.actor, p.role)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        cache.bump(tid)
        return result


@router.delete("/templates/{kind}")
def reset_template(kind: str = Kind(), p: Principal = Depends(require("policy:write"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        return docs.reset_template(session, tid, kind, p.actor, p.role)


class PreviewBody(BaseModel):
    content: dict[str, str] = Field(default_factory=dict, max_length=20)
    quote_id: str | None = Field(None, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/templates/{kind}/preview")
def preview_template(body: PreviewBody = Body(...), kind: str = Kind(), p: Principal = Depends(require("policy:read"))):
    """Render unsaved template content against a quote (or sample data). Branding previews return a PDF."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        current = docs.get_template(session, tid, kind)["content"]
        content = {**current, **body.content}
        if body.quote_id:
            q = s.get_quote(session, tid, body.quote_id)
            ctx: dict[str, Any] = docs.context(session, tid, q)
            order = session.scalar(select(m.Order).where(m.Order.quote_id == q.id))
            if kind == "order_confirmation_email":
                if order is None:
                    raise HTTPException(409, "Quote has no order")
                ctx = docs.context(session, tid, q, order)
        else:
            ctx = sample_context()
            ctx["company"] = docs.get_template(session, tid, "branding")["content"]
    if kind == "branding":
        from forgeai.documents.templates import validate

        try:
            validate("branding", content)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return _pdf_response(pdf.render({**ctx, "company": content}, watermark="PREVIEW"), "branding-preview.pdf")
    try:
        return render_message(content, ctx)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


# ---------------------------------------------------------------- delivery

@router.get("/email/status")
def email_status(p: Principal = Depends(auth)):
    return mailer.public_status()


@router.post("/outbox/{message_id}/retry")
def retry_message(message_id: str = QuoteId(), p: Principal = Depends(require("workflow:operate"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        msg = session.get(m.OutboxMessage, message_id)
        if msg is None or msg.tenant_id != tid:
            raise HTTPException(404, "outbox record not found")
        if mailer.delivery_mode() != "smtp":
            raise HTTPException(409, "Email delivery is simulated; nothing to retry")
        if msg.status not in ("failed", "dead"):
            raise HTTPException(409, f"Message is {msg.status}")
        msg.status = "failed"  # re-arm (dead → failed); attempts keep counting
        s.audit(session, tid, "email_retry", msg.id, p.actor, p.role, "outbox", {})
    result = mailer.deliver(message_id)
    with session_scope() as session:
        cache.bump(s.tenant_id(session, p.tenant))
    return {"id": message_id, **result}


@router.post("/outbox/dispatch")
def dispatch(p: Principal = Depends(require("workflow:operate"))):
    """Deliver this tenant's queued messages and due retries now (the dispatcher CLI does this on a schedule)."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
    results = mailer.dispatch_pending(tenant_id=tid)
    with session_scope() as session:
        cache.bump(tid)
    return {"mode": mailer.delivery_mode(), "results": results}
