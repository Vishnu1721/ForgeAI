"""Order fulfilment lifecycle and the revenue-recognition events it produces.

    reserved ──ship──► shipped ──deliver──► delivered        (revenue recognized at delivery)
        └──cancel──► cancelled (inventory released; only before shipping and before the order reached the ERP)

Transitions are idempotent (repeating one is a no-op) and can carry the time they happened (ERP sync passes the
ERP's timestamps), so analytics reflect when goods actually moved rather than when ForgeAI heard about it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai import services as s
from forgeai.db import is_postgres


class OrderTransitionError(Exception):
    pass


def _lock(session: Session, tid: int, order_id: str) -> m.Order:
    stmt = select(m.Order).where(m.Order.tenant_id == tid, m.Order.id == order_id)
    if is_postgres(session):
        stmt = stmt.with_for_update()
    order = session.scalar(stmt)
    if order is None:
        raise LookupError("orders record not found")
    return order


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def transition(session: Session, tid: int, order_id: str, action: str, actor: str | None, role: str | None,
               at: datetime | None = None, reason: str | None = None) -> dict[str, Any]:
    """Apply ship / deliver / cancel. Returns {order, changed}. Raises OrderTransitionError for invalid moves."""
    order = _lock(session, tid, order_id)
    when = at or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    before = order.status
    target = {"ship": "shipped", "deliver": "delivered", "cancel": "cancelled"}[action]
    if order.status == target:
        return {"order": order_dict(order), "changed": False}
    if action == "ship":
        if order.status != "reserved":
            raise OrderTransitionError(f"Order is {order.status}; only reserved orders can be shipped")
        order.status, order.shipped_at = "shipped", when
    elif action == "deliver":
        if order.status == "reserved":  # the ERP may report delivery without a separate shipment event
            order.shipped_at = order.shipped_at or when
        elif order.status != "shipped":
            raise OrderTransitionError(f"Order is {order.status}; only shipped orders can be delivered")
        if order.shipped_at and when < _aware(order.shipped_at):
            raise OrderTransitionError("Delivery time is before the shipment time")
        order.status, order.delivered_at = "delivered", when
    elif action == "cancel":
        if order.status != "reserved":
            raise OrderTransitionError(f"Order is {order.status}; only reserved (unshipped) orders can be cancelled")
        if order.external_ref:
            raise OrderTransitionError(f"Order was transferred to the ERP as {order.external_ref}; cancel it there")
        quote = session.get(m.Quote, order.quote_id)
        quantities: dict[int, int] = {}
        for line in quote.lines:
            quantities[line.product_id] = quantities.get(line.product_id, 0) + line.quantity
        stmt = select(m.Inventory).where(m.Inventory.tenant_id == tid, m.Inventory.product_id.in_(sorted(quantities))).order_by(m.Inventory.product_id)
        if is_postgres(session):
            stmt = stmt.with_for_update()
        for inv in session.scalars(stmt):
            inv.on_hand += quantities[inv.product_id]
            inv.version += 1
        order.status, order.cancelled_at = "cancelled", when
    s.audit(session, tid, f"order_{action}", order.id, actor, role, "order",
            {"from": before, "to": order.status, "at": when.isoformat(), **({"reason": reason} if reason else {})})
    session.flush()
    return {"order": order_dict(order), "changed": True}


def order_dict(o: m.Order) -> dict[str, Any]:
    return {"id": o.id, "number": o.number, "quote_id": o.quote_id, "total": o.total_cents, "status": o.status,
            "created_at": s.ts(o.created_at), "shipped_at": s.ts(o.shipped_at), "delivered_at": s.ts(o.delivered_at),
            "cancelled_at": s.ts(o.cancelled_at), "external_ref": o.external_ref}
