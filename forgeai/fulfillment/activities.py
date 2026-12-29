"""Post-approval fulfillment steps. Each one is idempotent and safe to retry.

* ``send_quotation``: one outbox message per quote version (unique idempotency key), status approved → sent.
* ``convert_to_order``: inventory deduction and order creation in one transaction. ``orders.quote_id`` is unique,
  and an existing order is returned instead of deducting again.
* ``send_order_confirmation``: one outbox message per order.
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
from forgeai.pricing import price
from forgeai.quote_email import compose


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
    customer = s.customer_dict(q.customer)
    policy = s.pricing_policy(session, tid)
    for line in q.lines:
        product = s.product_dict(s.get_product(session, tid, line.sku))
        fresh = price(product, line.quantity, customer, policy)
        if fresh["total"] != line.total_cents or fresh["cost"] != line.cost_cents:
            return False
    return True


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
        message = compose(q.id, s.quote_dict(q), s.customer_dict(q.customer))
        outbox = m.OutboxMessage(id=s.uid(), tenant_id=tid, quote_id=q.id, customer_id=q.customer_id, recipient=q.customer.email,
                                 subject=message["subject"], body=message["body"], status="simulated", delivery="simulated", idempotency_key=key)
        session.add(outbox)
        q.status, q.sent_at = "sent", datetime.now(timezone.utc)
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
            customer = session.get(m.Customer, order.customer_id)
            existing = m.OutboxMessage(id=s.uid(), tenant_id=tid, quote_id=order.quote_id, customer_id=order.customer_id, recipient=customer.email,
                                       subject=f"Order confirmation {order.number}",
                                       body=f"Thank you. Your order {order.number} has been received and inventory is reserved.",
                                       status="simulated", delivery="simulated", idempotency_key=key)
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


STEPS = {f.__name__: f for f in (send_quotation, convert_to_order, send_order_confirmation, record_rejection, expire_quote)}
