"""Post-approval fulfillment steps. Each one is idempotent and safe to retry.

* ``send_quotation``: one outbox message per quote version (unique idempotency key), status approved → sent.
* ``convert_to_order``: inventory deduction and order creation in one transaction. ``orders.quote_id`` is unique,
  and an existing order is returned instead of deducting again.
* ``send_order_confirmation``: one outbox message per order.
* ``deliver_message``: hands an outbox message to the mailer (local SMTP capture only; a no-op in simulated mode).

``send_quotation`` and ``send_order_confirmation`` render the tenant's templates and store the PDF that is attached,
so the outbox holds exactly what the customer receives.
* ``record_rejection`` / ``expire_quote``: terminal transitions that are no-ops when repeated.

Business-rule failures raise :class:`BusinessError` and are never retried. Anything else (database or network) is
transient, so the engine retries it.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.connectors import DatabaseERP
from forgeai.db import session_scope
from forgeai.documents import mailer
from forgeai.documents import service as docs


class BusinessError(Exception):
    """Non-retryable outcome (stale quote, invalid state, insufficient inventory, expired)."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


def run_id_for(quote_id: str) -> str:
    return ("f-" + quote_id)[:32]


def _set_run(session, tid: int, quote_id: str, status: str, engine: str | None = None, error: str | None = None, **state: Any) -> None:
    rid = run_id_for(quote_id)
    run = session.get(m.WorkflowRun, rid)
    if run is None:
        run = m.WorkflowRun(id=rid, tenant_id=tid, kind="quote_fulfillment", engine=engine or "inline", status=status, attempts=1,
                            request={"quote_id": quote_id}, state={})
        session.add(run)
    run.status = status
    if engine:
        run.engine = engine
    run.last_error = error
    run.state = {**(run.state or {}), **state}


def prices_current(session, tid: int, q: m.Quote) -> bool:
    """True when re-pricing today (current costs, policy, contracts; recorded overrides kept) gives the same lines."""
    fresh = s.reprice_lines(session, tid, q)
    return all(f["total"] == line.total_cents and f["cost"] == line.cost_cents for f, line in zip(fresh, q.lines))


def send_quotation(inp: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as session:
        tid = s.tenant_id(session, inp["tenant"])
        q = s.get_quote(session, tid, inp["quote_id"], lock=True)
        key = f"quote-send:{q.id}:v{q.version}"
        existing = session.scalar(select(m.OutboxMessage).where(m.OutboxMessage.tenant_id == tid, m.OutboxMessage.quote_id == q.id,
                                                                m.OutboxMessage.idempotency_key.like(f"quote-send:{q.id}:%")))
        if q.status in ("sent", "ordered", "expired") and existing is not None:
            return {"message_id": existing.id, "status": q.status, "duplicate": True}
        if q.status != "approved":
            raise BusinessError("InvalidState", f"Quote is {q.status}; only approved quotes can be sent")
        if q.valid_until and q.valid_until < date.today():
            raise BusinessError("StaleQuote", "Quotation expired; create new quote")
        if not prices_current(session, tid, q):
            raise BusinessError("StaleQuote", "Price changed; create new quote")
        q.status, q.sent_at = "sent", datetime.now(timezone.utc)  # rendered as sent (no draft watermark)
        content, filename = docs.quote_pdf(session, tid, q)
        doc = docs.store_document(session, tid, kind="quotation", reference=f"{q.number or q.id}-v{q.version}", filename=filename,
                                  content=content, quote_id=q.id, order_id=None, actor=inp.get("actor"))
        message = docs.quotation_message(session, tid, q)
        status = mailer.initial_status()
        outbox = m.OutboxMessage(id=s.uid(), tenant_id=tid, quote_id=q.id, customer_id=q.customer_id, recipient=q.customer.email,
                                 subject=message["subject"], body=message["body_text"], body_html=message["body_html"], document_id=doc.id,
                                 kind="quotation", status=status, delivery=mailer.delivery_mode(), idempotency_key=key)
        session.add(outbox)
        s.audit(session, tid, "send", q.id, inp.get("actor"), inp.get("role"), "quote", {"from": "approved", "to": "sent", "engine": inp.get("engine")})
        _set_run(session, tid, q.id, "awaiting_customer", inp.get("engine"), message_id=outbox.id)
        cache.bump(tid)
        return {"message_id": outbox.id, "status": "sent", "duplicate": False}


def convert_to_order(inp: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as session:
        tid = s.tenant_id(session, inp["tenant"])
        q = s.get_quote(session, tid, inp["quote_id"], lock=True)
        order = session.scalar(select(m.Order).where(m.Order.tenant_id == tid, m.Order.quote_id == q.id))
        if order is not None:  # retry after a successful commit: never deduct inventory twice
            return {"order_id": order.id, "number": order.number, "duplicate": True}
        if q.status != "sent":
            raise BusinessError("InvalidState", f"Quote is {q.status}; only sent quotes can be accepted")
        if q.valid_until and q.valid_until < date.today():
            raise BusinessError("Expired", "Quotation expired before acceptance")
        try:
            order = DatabaseERP(session, tid).reserve(q, inp.get("actor"))
        except HTTPException as exc:
            raise BusinessError("InsufficientInventory" if "inventory" in str(exc.detail).lower() else "OrderConflict", str(exc.detail)) from None
        q.status = "ordered"
        s.audit(session, tid, "accept", q.id, inp.get("actor"), inp.get("role"), "quote",
                {"from": "sent", "to": "ordered", "order": order.number, "engine": inp.get("engine")})
        _set_run(session, tid, q.id, "confirming", inp.get("engine"), order_id=order.id, order_number=order.number)
        cache.bump(tid)
        return {"order_id": order.id, "number": order.number, "duplicate": False}


def send_order_confirmation(inp: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as session:
        tid = s.tenant_id(session, inp["tenant"])
        order = session.scalar(select(m.Order).where(m.Order.tenant_id == tid, m.Order.quote_id == inp["quote_id"]))
        if order is None:
            raise BusinessError("InvalidState", "No order for this quote")
        key = f"order-confirm:{order.id}"
        existing = session.scalar(select(m.OutboxMessage).where(m.OutboxMessage.idempotency_key == key))
        if existing is None:
            q = session.get(m.Quote, order.quote_id)
            content = docs.pdf.render(docs.context(session, tid, q, order), kind="order_confirmation")
            doc = docs.store_document(session, tid, kind="order_confirmation", reference=order.number or order.id, filename=f"{order.number or order.id}.pdf",
                                      content=content, quote_id=q.id, order_id=order.id, actor=inp.get("actor"))
            message = docs.confirmation_message(session, tid, q, order)
            existing = m.OutboxMessage(id=s.uid(), tenant_id=tid, quote_id=order.quote_id, customer_id=order.customer_id, recipient=q.customer.email,
                                       subject=message["subject"], body=message["body_text"], body_html=message["body_html"], document_id=doc.id,
                                       kind="order_confirmation", status=mailer.initial_status(), delivery=mailer.delivery_mode(), idempotency_key=key)
            session.add(existing)
            duplicate = False
        else:
            duplicate = True
        _set_run(session, tid, order.quote_id, "completed", inp.get("engine"), confirmation_id=existing.id)
        return {"message_id": existing.id, "duplicate": duplicate}


def record_rejection(inp: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as session:
        tid = s.tenant_id(session, inp["tenant"])
        q = s.get_quote(session, tid, inp["quote_id"], lock=True)
        if q.status == "rejected":
            return {"status": "rejected", "duplicate": True}
        if q.status != "sent":
            raise BusinessError("InvalidState", f"Quote is {q.status}; only sent quotes can be declined by the customer")
        q.status = "rejected"
        s.audit(session, tid, "reject", q.id, inp.get("actor"), inp.get("role"), "quote", {"from": "sent", "to": "rejected", "engine": inp.get("engine")})
        _set_run(session, tid, q.id, "rejected", inp.get("engine"))
        cache.bump(tid)
        return {"status": "rejected", "duplicate": False}


def expire_quote(inp: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as session:
        tid = s.tenant_id(session, inp["tenant"])
        q = s.get_quote(session, tid, inp["quote_id"], lock=True)
        if q.status != "sent":
            return {"status": q.status, "duplicate": True}
        q.status = "expired"
        s.audit(session, tid, "expire", q.id, "system", None, "quote", {"from": "sent", "to": "expired", "engine": inp.get("engine")})
        _set_run(session, tid, q.id, "expired", inp.get("engine"))
        cache.bump(tid)
        return {"status": "expired", "duplicate": False}


def mark_failed(inp: dict[str, Any], error: str) -> None:
    with session_scope() as session:
        tid = s.tenant_id(session, inp["tenant"])
        _set_run(session, tid, inp["quote_id"], "failed", inp.get("engine"), error=error[:500])


def deliver_message(inp: dict[str, Any]) -> dict[str, Any]:
    """Deliver an outbox message (idempotent: the mailer claims the message atomically). Raises on a transient SMTP failure
    so the engine retries; ``blocked``/``dead`` are final and returned."""
    result = mailer.deliver(inp["message_id"])
    if result["status"] == "failed":
        raise RuntimeError(f"email delivery failed: {result.get('error')}")
    return result


STEPS = {f.__name__: f for f in (send_quotation, convert_to_order, send_order_confirmation, record_rejection, expire_quote, deliver_message)}
