"""Mock CRM service: accounts with contacts, and an activity timeline.

A local stand-in with its own API (not a vendor API). Run: ``uvicorn mock_services.crm:app --port 8102``.
Auth: ``X-API-Key: <MOCK_CRM_API_KEY>``. Cursor pagination over ``modified_at``.
"""
from __future__ import annotations

import base64
import copy
import json
import os
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from mock_services.common import Fault, Store, body_hash, check_secret, fault_after, fault_before, load_dataset, now_iso

SERVICE = "mock-crm"
VERSION = "1.0.0"
T0 = "2026-01-01T00:00:00+00:00"


def _account(aid, code, name, domain, segment, territory, tier, contacts):
    return {"account_id": aid, "external_code": code, "name": name, "primary_email": f"purchasing@{domain}", "domain": domain,
            "industry_segment": segment, "territory": territory, "tier": tier, "status": "active", "modified_at": T0,
            "contacts": [{"name": n, "email": e, "title": t} for n, e, t in contacts]}


DEFAULT_DATA: dict[str, Any] = {
    "accounts": [
        _account("ACC-0001", "C1", "Acme Manufacturing", "acme-manufacturing.example", "OEM", "Midwest", "Bronze",
                 [("Purchasing Desk", "purchasing@acme-manufacturing.example", "Buyer"), ("Dana Ortiz", "dana.ortiz@acme-manufacturing.example", "Plant Engineer")]),
        _account("ACC-0002", "C2", "Midwest Chemicals", "midwest-chemicals.example", "Distributor", "Midwest", "Silver",
                 [("Purchasing Desk", "purchasing@midwest-chemicals.example", "Buyer")]),
        _account("ACC-0003", "C3", "Globex Industries", "globex-industries.example", "OEM", "Northeast", "Gold",
                 [("Purchasing Desk", "purchasing@globex-industries.example", "Buyer")]),
        _account("ACC-0101", "C9101", "Riverside Water Treatment", "riverside-water.example", "Utilities", "Southeast", "Silver",
                 [("Lee Park", "lee.park@riverside-water.example", "Procurement Lead")]),
        _account("ACC-0102", "C9102", "Northwind Fabrication", "northwind-fab.example", "Contract Manufacturer", "West", "Standard",
                 [("Sam Reyes", "sam.reyes@northwind-fab.example", "Buyer")]),
    ],
    "activities": [],
    "idempotency": {},
}


class Activity(BaseModel):
    account_external_code: str = Field(min_length=1, max_length=40)
    type: str = Field(pattern="^(quote_sent|order_placed|note)$")
    subject: str = Field(min_length=1, max_length=300)
    reference: str | None = Field(None, max_length=100)
    amount: str | None = Field(None, pattern=r"^\d{1,12}\.\d{2}$")


class AccountPatch(BaseModel):
    name: str | None = Field(None, max_length=200)
    tier: str | None = Field(None, max_length=40)
    status: str | None = Field(None, pattern="^(active|inactive)$")


def _cursor(value: tuple[str, str] | None) -> str | None:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode() if value else None


def _decode(cursor: str | None) -> tuple[str, str] | None:
    if not cursor:
        return None
    try:
        a, b = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return str(a), str(b)
    except Exception as exc:
        raise HTTPException(400, "Invalid cursor") from exc


def create_app(data: dict[str, Any] | None = None, api_key: str | None = None) -> FastAPI:
    store = Store("mock-crm", data or load_dataset("crm", DEFAULT_DATA))
    key = api_key or os.getenv("MOCK_CRM_API_KEY") or "mock-crm-dev-key"
    app = FastAPI(title="Mock CRM (local stand-in)", version=VERSION)
    app.state.store = store

    def auth(x_api_key: str | None = Header(None)) -> None:
        check_secret(x_api_key, key)

    @app.get("/health")
    def health():
        if store.fault.mode == "error":  # a full outage also fails the health check
            raise HTTPException(503, "unavailable (injected fault)")
        return {"status": "ok", "service": SERVICE, "version": VERSION, "time": now_iso()}

    @app.get("/v1/accounts", dependencies=[Depends(auth)])
    async def accounts(modified_since: str | None = None, cursor: str | None = None, limit: int = Query(50, ge=1, le=200)):
        pending = await fault_before(store)
        after = _decode(cursor)
        with store.lock:
            rows = sorted((a for a in store.data["accounts"] if not modified_since or a["modified_at"] > modified_since),
                          key=lambda a: (a["modified_at"], a["account_id"]))
            if after:
                rows = [a for a in rows if (a["modified_at"], a["account_id"]) > after]
            page = copy.deepcopy(rows[:limit])
        fault_after(store, pending)
        more = len(rows) > limit
        return {"data": page, "cursor": _cursor((page[-1]["modified_at"], page[-1]["account_id"])) if more and page else None}

    @app.post("/v1/activities", status_code=201, dependencies=[Depends(auth)])
    async def log_activity(body: Activity, idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100)):
        pending = await fault_before(store)
        payload = body.model_dump()
        with store.lock:
            seen = store.data["idempotency"].get(idempotency_key)
            if seen:
                if seen["hash"] != body_hash(payload):
                    raise HTTPException(422, "Idempotency-Key reused with a different request body")
                fault_after(store, pending)
                return {**next(a for a in store.data["activities"] if a["id"] == seen["id"]), "replayed": True}
            if not any(a["external_code"] == body.account_external_code for a in store.data["accounts"]):
                raise HTTPException(422, "Unknown account")
            activity = {"id": f"ACT-{len(store.data['activities']) + 1:06d}", "created_at": now_iso(), **payload}
            store.data["activities"].append(activity)
            store.data["idempotency"][idempotency_key] = {"hash": body_hash(payload), "id": activity["id"]}
            store.save()
        fault_after(store, pending)
        return {**activity, "replayed": False}

    @app.get("/v1/activities", dependencies=[Depends(auth)])
    def activities(account_external_code: str | None = None):
        with store.lock:
            return {"data": [a for a in store.data["activities"] if not account_external_code or a["account_external_code"] == account_external_code]}

    @app.post("/_admin/fault", dependencies=[Depends(auth)])
    def set_fault(fault: Fault):
        store.fault = fault
        return fault

    @app.post("/_admin/reset", dependencies=[Depends(auth)])
    def reset():
        store.reset()
        return {"reset": True}

    @app.patch("/_admin/accounts/{account_id}", dependencies=[Depends(auth)])
    def patch_account(account_id: str, patch: AccountPatch):
        with store.lock:
            account = next((a for a in store.data["accounts"] if a["account_id"] == account_id), None)
            if account is None:
                raise HTTPException(404, "Unknown account")
            for k, v in patch.model_dump(exclude_none=True).items():
                account[k] = v
            account["modified_at"] = now_iso()
            store.save()
            return account

    return app


app = create_app()
