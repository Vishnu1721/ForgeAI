"""ERP and CRM adapter interfaces with the database-backed (simulated) implementations.

The database adapters stand in for real systems. Order creation reserves inventory and inserts the
order in the caller's transaction, so the reservation and the order commit or roll back together.
"""
from __future__ import annotations

from typing import Any, Protocol

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai import services as s
from forgeai.db import is_postgres


class ERP(Protocol):
    def catalog(self) -> list[dict[str, Any]]: ...
    def product(self, sku: str) -> dict[str, Any]: ...
    def reserve(self, quote: m.Quote) -> m.Order: ...


class CRM(Protocol):
    def accounts(self) -> list[dict[str, Any]]: ...
    def account(self, customer_id: str) -> dict[str, Any]: ...


class DatabaseERP:
    provider = "database"
    mode = "simulated"

    def __init__(self, session: Session, tid: int):
        self.session, self.tid = session, tid

    def catalog(self) -> list[dict[str, Any]]:
        return s.catalog(self.session, self.tid)

    def product(self, sku: str) -> dict[str, Any]:
        return s.product_dict(s.get_product(self.session, self.tid, sku))

    def reserve(self, quote: m.Quote, actor: str | None = None) -> m.Order:
        """Atomically deduct inventory for every line and create exactly one order for the quote."""
        quantities: dict[int, int] = {}
        for line in quote.lines:
            quantities[line.product_id] = quantities.get(line.product_id, 0) + line.quantity
        # Lock inventory rows in a stable order to avoid deadlocks between concurrent conversions.
        stmt = select(m.Inventory).where(m.Inventory.tenant_id == self.tid, m.Inventory.product_id.in_(sorted(quantities))).order_by(m.Inventory.product_id)
        if is_postgres(self.session):
            stmt = stmt.with_for_update()
        rows = {inv.product_id: inv for inv in self.session.scalars(stmt)}
        for pid, qty in quantities.items():
            inv = rows.get(pid)
            if inv is None or inv.on_hand - inv.reserved < qty:
                raise HTTPException(409, "Insufficient inventory")
        for pid, qty in quantities.items():
            rows[pid].on_hand -= qty
            rows[pid].version += 1
        order = m.Order(
            id=s.uid(),
            tenant_id=self.tid,
            quote_id=quote.id,
            customer_id=quote.customer_id,
            number=s.next_number(self.session, self.tid, "order", "SO"),
            total_cents=quote.total_cents,
            cost_cents=quote.cost_cents,
            status="reserved",
            idempotency_key=f"order:{quote.id}",
        )
        self.session.add(order)
        try:
            self.session.flush()
        except IntegrityError as exc:  # unique(quote_id): a concurrent conversion already won
            raise HTTPException(409, "Order already exists for this quote") from exc
        return order


class DatabaseCRM:
    provider = "database"
    mode = "simulated"

    def __init__(self, session: Session, tid: int):
        self.session, self.tid = session, tid

    def accounts(self) -> list[dict[str, Any]]:
        rows = self.session.scalars(select(m.Customer).where(m.Customer.tenant_id == self.tid).order_by(m.Customer.code)).unique()
        return [s.customer_dict(c) for c in rows]

    def account(self, customer_id: str) -> dict[str, Any]:
        return s.customer_dict(s.get_customer(self.session, self.tid, customer_id))
