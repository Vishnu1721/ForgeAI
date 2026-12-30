"""Integration status, sync, reconciliation and run history."""
from __future__ import annotations

import time
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import Principal, auth, require
from forgeai.db import session_scope
from forgeai.integrations import sync
from forgeai.integrations.adapters import adapter, breaker, integration_tenant
from forgeai.integrations.resilience import IntegrationError

router = APIRouter(prefix="/api/integrations")


def _system_status(system: str, tid: int) -> dict:
    client = adapter(system)
    if client is None:
        return {"provider": "database", "mode": "simulated", "configured": False,
                "note": f"No external {system.upper()} configured; ForgeAI's own database is the system of record."}
    started = time.perf_counter()
    try:
        health = client.health()
        healthy, error = health.get("status") == "ok", None
    except IntegrationError as exc:
        healthy, error = False, exc.kind
    latency = round((time.perf_counter() - started) * 1000, 1)
    url = urlsplit(client.http.base_url)
    with session_scope() as session:
        last = session.scalars(select(m.IntegrationRun).where(m.IntegrationRun.tenant_id == tid, m.IntegrationRun.system == system)
                               .order_by(m.IntegrationRun.started_at.desc()).limit(5)).all()
        cursors = {c.job: {"cursor": c.cursor, "last_success_at": s.ts(c.last_success_at)}
                   for c in session.scalars(select(m.IntegrationCursor).where(m.IntegrationCursor.tenant_id == tid, m.IntegrationCursor.system == system))}
        return {"provider": client.provider, "label": client.label, "mode": "live", "configured": True,
                "endpoint": f"{url.scheme}://{url.netloc}" if url.netloc else "in-process", "healthy": healthy, "error": error,
                "latency_ms": latency, "circuit": breaker(system).snapshot(), "tenant": integration_tenant(system), "cursors": cursors,
                "recent_runs": [sync.run_dict(r) for r in last]}


@router.get("/status")
def integration_status(p: Principal = Depends(auth)):
    """Actual connector modes. Endpoints are shown without credentials; run history only for the integration's tenant."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
    out = {}
    for system in ("erp", "crm"):
        status = _system_status(system, tid)
        if status["configured"] and status["tenant"] != p.tenant:
            status = {k: status[k] for k in ("provider", "label", "mode", "configured", "healthy")} | {"note": "Connected to another tenant"}
        out[system] = status
    health = cache.health()
    out["cache"] = {"provider": health["backend"], "mode": "live", "healthy": health["healthy"]}
    return out


class SyncRequest(BaseModel):
    system: Literal["all", "erp", "crm"] = "all"
    jobs: list[Literal["items", "stock", "orders", "order_status", "accounts", "activities"]] | None = Field(None, max_length=6)
    full: bool = Field(False, description="Ignore incremental cursors and re-read everything")


def _own_tenant(p: Principal, systems: tuple[str, ...]) -> None:
    configured = [x for x in systems if adapter(x) is not None]
    if not configured:
        raise HTTPException(409, "No external system configured (set FORGE_ERP_URL / FORGE_CRM_URL)")
    if any(integration_tenant(x) != p.tenant for x in configured):
        raise HTTPException(403, "Integrations are connected to another tenant")


@router.post("/sync")
def run_sync(body: SyncRequest, p: Principal = Depends(require("integration:sync"))):
    _own_tenant(p, ("erp", "crm") if body.system == "all" else (body.system,))
    results = sync.run(body.system, list(body.jobs) if body.jobs else None, actor=p.actor, full=body.full)
    with session_scope() as session:
        s.audit(session, s.tenant_id(session, p.tenant), "integration_sync", body.system, p.actor, p.role, "integration",
                {"jobs": [f"{r['system']}/{r['job']}:{r['status']}" for r in results]})
    return {"runs": results}


@router.post("/reconcile")
def run_reconcile(p: Principal = Depends(require("integration:sync"))):
    _own_tenant(p, ("erp", "crm"))
    return sync.run_reconcile(actor=p.actor)


@router.get("/runs")
def runs(response: Response, p: Principal = Depends(require("integration:sync")), limit: int = Query(50, ge=1, le=200)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        rows = session.scalars(select(m.IntegrationRun).where(m.IntegrationRun.tenant_id == tid)
                               .order_by(m.IntegrationRun.started_at.desc()).limit(limit)).all()
        response.headers["X-Total-Count"] = str(len(rows))
        return [sync.run_dict(r) for r in rows]
