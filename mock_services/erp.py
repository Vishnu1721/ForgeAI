"""Mock ERP service: item master, stock by warehouse and sales orders.

A local stand-in with its own API (not a vendor API). Run: ``uvicorn mock_services.erp:app --port 8101``.
Auth: ``Authorization: Bearer <MOCK_ERP_API_KEY>``. Money is decimal strings ("12.34") in USD.
"""
from __future__ import annotations

import copy
import os
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from mock_services.common import Fault, Store, body_hash, check_secret, fault_after, fault_before, load_dataset, now_iso

SERVICE = "mock-erp"
VERSION = "1.0.0"
T0 = "2026-01-01T00:00:00+00:00"


def _item(number, description, uom, cost, category, attributes, list_price=None, active=True):
    return {"item_number": number, "description": description, "uom": uom, "standard_cost": {"amount": cost, "currency": "USD"},
            "list_price": {"amount": list_price, "currency": "USD"} if list_price else None, "category": category,
            "attributes": attributes, "active": active, "updated_at": T0}


DEFAULT_DATA: dict[str, Any] = {
    "items": [
        _item("SKU-001", "Sodium chloride industrial grade", "KG", "1.20", "Chemicals", {"grade": "industrial"}),
        _item("SKU-002", "Ethanol 99%", "L", "2.40", "Solvents", {"concentration_pct": 99}),
        _item("SKU-003", "Steel sheet 304", "KG", "4.65", "Metals", {"material": "304"}),  # differs from ForgeAI's seed (4.50)
        _item("SKU-004", "Acetone technical grade", "L", "1.80", "Solvents", {"grade": "technical"}),
        _item("SKU-005", "Copper wire", "M", "3.20", "Electrical", {"material": "copper"}),
        _item("SKU-9001", "Isopropyl alcohol 70% solution", "L", "2.10", "Solvents", {"concentration_pct": 70}),
        _item("SKU-9002", "Aluminium sheet 5052", "KG", "3.80", "Metals", {"material": "5052"}, list_price="5.95"),
        _item("SKU-9003", "Stainless steel wire 316", "M", "0.95", "Metals", {"material": "316"}),
    ],
    "stock": [
        {"item_number": "SKU-001", "warehouse": "CHI-1", "on_hand": 6000, "allocated": 0},
        {"item_number": "SKU-001", "warehouse": "HOU-2", "on_hand": 4000, "allocated": 0},
        {"item_number": "SKU-002", "warehouse": "CHI-1", "on_hand": 10000, "allocated": 0},
        {"item_number": "SKU-003", "warehouse": "PIT-1", "on_hand": 8500, "allocated": 0},
        {"item_number": "SKU-004", "warehouse": "HOU-2", "on_hand": 10000, "allocated": 0},
        {"item_number": "SKU-005", "warehouse": "CHI-1", "on_hand": 10000, "allocated": 0},
        {"item_number": "SKU-9001", "warehouse": "CHI-1", "on_hand": 2500, "allocated": 0},
        {"item_number": "SKU-9002", "warehouse": "PIT-1", "on_hand": 1200, "allocated": 0},
        {"item_number": "SKU-9003", "warehouse": "PIT-1", "on_hand": 30000, "allocated": 0},
    ],
    "orders": [],
    "idempotency": {},
    "sequence": 0,
}


class OrderLine(BaseModel):
    item_number: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=10_000_000)
    unit_price: str = Field(pattern=r"^\d{1,9}\.\d{2}$")


class SalesOrder(BaseModel):
    external_ref: str = Field(min_length=1, max_length=100, description="Caller's order id")
    external_number: str | None = Field(None, max_length=40)
    customer_account: str = Field(min_length=1, max_length=40)
    lines: list[OrderLine] = Field(min_length=1, max_length=500)
    total: str = Field(pattern=r"^\d{1,12}\.\d{2}$")


class OrderStatus(BaseModel):
    status: str = Field(pattern="^(shipped|delivered)$")
    at: str | None = Field(None, max_length=40, description="ISO timestamp; defaults to now")


class ItemPatch(BaseModel):
    standard_cost: str | None = Field(None, pattern=r"^\d{1,9}\.\d{2}$")
    description: str | None = Field(None, max_length=300)
    active: bool | None = None
    on_hand: int | None = Field(None, ge=0)


def create_app(data: dict[str, Any] | None = None, api_key: str | None = None) -> FastAPI:
    store = Store("mock-erp", data or load_dataset("erp", DEFAULT_DATA))
    key = api_key or os.getenv("MOCK_ERP_API_KEY") or "mock-erp-dev-key"
    app = FastAPI(title="Mock ERP (local stand-in)", version=VERSION)
    app.state.store = store

    def auth(authorization: str | None = Header(None)) -> None:
        token = authorization[7:] if authorization and authorization.startswith("Bearer ") else None
        check_secret(token, key)

    @app.get("/health")
    def health():
        if store.fault.mode == "error":  # a full outage also fails the health check
            raise HTTPException(503, "unavailable (injected fault)")
        return {"status": "ok", "service": SERVICE, "version": VERSION, "time": now_iso()}

    @app.get("/v1/items", dependencies=[Depends(auth)])
    async def items(updated_since: str | None = None, page_token: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
        pending = await fault_before(store)
        with store.lock:
            rows = sorted((i for i in store.data["items"] if not updated_since or i["updated_at"] > updated_since),
                          key=lambda i: (i["updated_at"], i["item_number"]))
            page = copy.deepcopy(rows[page_token:page_token + limit])
        fault_after(store, pending)
        nxt = page_token + limit if page_token + limit < len(rows) else None
        return {"items": page, "next_page_token": nxt, "server_time": now_iso()}

    @app.get("/v1/stock", dependencies=[Depends(auth)])
    async def stock(item_number: list[str] | None = Query(None)):
        pending = await fault_before(store)
        with store.lock:
            rows = [copy.deepcopy(s) for s in store.data["stock"] if not item_number or s["item_number"] in item_number]
        fault_after(store, pending)
        return {"stock": rows}

    @app.post("/v1/sales-orders", status_code=201, dependencies=[Depends(auth)])
    async def create_order(body: SalesOrder, idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100)):
        pending = await fault_before(store)
        payload = body.model_dump()
        with store.lock:
            seen = store.data["idempotency"].get(idempotency_key)
            if seen:
                if seen["hash"] != body_hash(payload):
                    raise HTTPException(422, "Idempotency-Key reused with a different request body")
                order = next(o for o in store.data["orders"] if o["order_number"] == seen["order_number"])
                fault_after(store, pending)
                return {**copy.deepcopy(order), "replayed": True}
            known = {i["item_number"] for i in store.data["items"]}
            missing = [line.item_number for line in body.lines if line.item_number not in known]
            if missing:
                raise HTTPException(422, f"Unknown items: {', '.join(missing)}")
            for line in body.lines:  # allocate from the first warehouse with stock (the ERP may backorder)
                rows = [s for s in store.data["stock"] if s["item_number"] == line.item_number]
                remaining = line.quantity
                for row in rows:
                    take = min(remaining, max(0, row["on_hand"] - row["allocated"]))
                    row["allocated"] += take
                    remaining -= take
                if remaining and rows:
                    rows[0]["allocated"] += remaining
            store.data["sequence"] += 1
            order = {"order_number": f"ERP-SO-{store.data['sequence']:06d}", "status": "open", "created_at": now_iso(), **payload}
            store.data["orders"].append(order)
            store.data["idempotency"][idempotency_key] = {"hash": body_hash(payload), "order_number": order["order_number"]}
            store.save()
        fault_after(store, pending)
        return {**copy.deepcopy(order), "replayed": False}

    @app.get("/v1/sales-orders", dependencies=[Depends(auth)])
    async def list_orders(external_ref: str | None = None):
        with store.lock:
            return {"orders": [copy.deepcopy(o) for o in store.data["orders"] if not external_ref or o["external_ref"] == external_ref]}

    @app.post("/_admin/sales-orders/{order_number}/status", dependencies=[Depends(auth)])
    def set_order_status(order_number: str, body: OrderStatus):
        """Simulate warehouse events: shipping and proof of delivery."""
        with store.lock:
            order = next((o for o in store.data["orders"] if o["order_number"] == order_number), None)
            if order is None:
                raise HTTPException(404, "Unknown order")
            at = body.at or now_iso()
            if body.status == "shipped":
                order["shipped_at"] = order.get("shipped_at") or at
            else:
                order["shipped_at"] = order.get("shipped_at") or at
                order["delivered_at"] = order.get("delivered_at") or at
            order["status"] = body.status
            order["updated_at"] = now_iso()
            store.save()
            return order

    # ---- admin controls for demos and tests (same credential; a real system would not expose these)
    @app.post("/_admin/fault", dependencies=[Depends(auth)])
    def set_fault(fault: Fault):
        store.fault = fault
        return fault

    @app.post("/_admin/reset", dependencies=[Depends(auth)])
    def reset():
        store.reset()
        return {"reset": True}

    @app.patch("/_admin/items/{item_number}", dependencies=[Depends(auth)])
    def patch_item(item_number: str, patch: ItemPatch):
        with store.lock:
            item = next((i for i in store.data["items"] if i["item_number"] == item_number), None)
            if item is None:
                raise HTTPException(404, "Unknown item")
            if patch.standard_cost is not None:
                item["standard_cost"]["amount"] = patch.standard_cost
            if patch.description is not None:
                item["description"] = patch.description
            if patch.active is not None:
                item["active"] = patch.active
            if patch.on_hand is not None:
                rows = [s for s in store.data["stock"] if s["item_number"] == item_number]
                if rows:
                    rows[0]["on_hand"] = patch.on_hand - sum(r["on_hand"] for r in rows[1:])
            item["updated_at"] = now_iso()
            store.save()
            return item

    return app


app = create_app()
