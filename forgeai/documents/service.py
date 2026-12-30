"""Document generation, template storage and message composition."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai import services as s
from forgeai.documents import pdf
from forgeai.documents.templates import DEFAULT_BRANDING, DEFAULTS, KINDS, render_message, validate


def money(cents: int | None) -> str:
    return "—" if cents is None else f"${Decimal(cents) / 100:,.2f}"


# ---------------------------------------------------------------- templates

def get_template(session: Session, tid: int, kind: str) -> dict[str, Any]:
    if kind not in KINDS:
        raise KeyError(kind)
    row = session.get(m.DocumentTemplate, (tid, kind))
    default = DEFAULT_BRANDING if kind == "branding" else DEFAULTS[kind]
    content = {**default, **(row.content if row else {})}
    return {"kind": kind, "content": content, "version": row.version if row else 0, "customized": row is not None,
            "updated_by": row.updated_by if row else None, "updated_at": s.ts(row.updated_at) if row else None}


def save_template(session: Session, tid: int, kind: str, content: dict[str, Any], actor: str | None, role: str | None) -> dict[str, Any]:
    allowed = set(DEFAULT_BRANDING) if kind == "branding" else {"subject", "body_text", "body_html"}
    content = {k: v for k, v in content.items() if k in allowed}
    merged = {**(DEFAULT_BRANDING if kind == "branding" else DEFAULTS[kind]), **content}
    validate(kind, merged)  # raises ValueError
    row = session.get(m.DocumentTemplate, (tid, kind))
    before = dict(row.content) if row else None
    if row is None:
        row = m.DocumentTemplate(tenant_id=tid, kind=kind, content=merged, version=1, updated_by=actor)
        session.add(row)
    else:
        row.content, row.version, row.updated_by = merged, row.version + 1, actor
    session.flush()
    s.audit(session, tid, "template_change", kind, actor, role, "template", {"version": row.version, "before": before, "after": merged})
    return get_template(session, tid, kind)


def reset_template(session: Session, tid: int, kind: str, actor: str | None, role: str | None) -> dict[str, Any]:
    row = session.get(m.DocumentTemplate, (tid, kind))
    if row is not None:
        s.audit(session, tid, "template_reset", kind, actor, role, "template", {"before": dict(row.content)})
        session.delete(row)
        session.flush()
    return get_template(session, tid, kind)


# ---------------------------------------------------------------- context and rendering

def utc_date(value: datetime | None) -> str:
    if value is None:
        return ""
    # SQLite persists timestamps without tzinfo; the application stores them as UTC.
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).date().isoformat()

def context(session: Session, tid: int, q: m.Quote, order: m.Order | None = None) -> dict[str, Any]:
    company = get_template(session, tid, "branding")["content"]
    c = q.customer
    lines = [{"no": i, "sku": x.sku, "name": x.name, "quantity": x.quantity, "unit": x.unit, "unit_price": money(x.unit_price_cents),
              "total": money(x.total_cents)} for i, x in enumerate(q.lines, start=1)]
    delivery = (q.intelligence or {}).get("delivery") or {}
    ctx = {
        "company": company,
        "customer": {"name": c.name, "code": c.code, "email": c.email or ""},
        "quote": {"number": q.number or q.id, "version": q.version, "date": utc_date(q.created_at),
                  "valid_until": q.valid_until.isoformat() if q.valid_until else "", "total": money(q.total_cents), "currency": "USD",
                  "approved_by": q.approved_by or "", "approved_at": utc_date(q.approved_at)},
        "delivery": {key: delivery.get(key) for key in ("date", "location", "incoterm")},
        "lines": lines,
        "attachment": quote_filename(q),
    }
    if order is not None:
        ctx["order"] = {"number": order.number or order.id, "total": money(order.total_cents),
                        "date": utc_date(order.created_at)}
        ctx["attachment"] = f"{order.number or order.id}.pdf"
    return ctx


def quote_filename(q: m.Quote) -> str:
    return f"{q.number or q.id}-v{q.version}.pdf"


def quote_pdf(session: Session, tid: int, q: m.Quote) -> tuple[bytes, str]:
    """Render the quotation PDF. Unapproved quotes carry a DRAFT watermark and can't be sent."""
    approved = q.approved_by is not None and q.status in ("approved", "sent", "ordered", "expired", "rejected")
    content = pdf.render(context(session, tid, q), watermark=None if approved else "DRAFT - NOT APPROVED")
    return content, quote_filename(q)


def store_document(session: Session, tid: int, *, kind: str, reference: str, filename: str, content: bytes, quote_id: str | None,
                   order_id: str | None, actor: str | None) -> m.Document:
    """Idempotent: one immutable document per (kind, reference)."""
    existing = session.scalar(select(m.Document).where(m.Document.tenant_id == tid, m.Document.kind == kind, m.Document.reference == reference))
    if existing is not None:
        return existing
    template = session.get(m.DocumentTemplate, (tid, "branding"))
    doc = m.Document(id=s.uid(), tenant_id=tid, kind=kind, reference=reference, quote_id=quote_id, order_id=order_id, filename=filename,
                     size=len(content), sha256=hashlib.sha256(content).hexdigest(), content=content,
                     template_version=template.version if template else 0, created_by=actor)
    session.add(doc)
    session.flush()
    return doc


def quotation_message(session: Session, tid: int, q: m.Quote) -> dict[str, Any]:
    return render_message(get_template(session, tid, "quotation_email")["content"], context(session, tid, q))


def confirmation_message(session: Session, tid: int, q: m.Quote, order: m.Order) -> dict[str, Any]:
    return render_message(get_template(session, tid, "order_confirmation_email")["content"], context(session, tid, q, order))


def document_dict(d: m.Document) -> dict[str, Any]:
    return {"id": d.id, "kind": d.kind, "reference": d.reference, "filename": d.filename, "size": d.size, "sha256": d.sha256,
            "quote_id": d.quote_id, "order_id": d.order_id, "template_version": d.template_version, "created_by": d.created_by,
            "created_at": s.ts(d.created_at)}
