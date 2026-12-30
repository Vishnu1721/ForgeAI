"""Identity, audit, orders, outbox, analytics, integrations, documents and health endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile
from sqlalchemy import select, text

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.analytics import summarize
from forgeai.api.deps import ListParams, Principal, auth, can_view_cost, ensure_ready, list_params
from forgeai.db import get_engine, session_scope
from forgeai.ingestion import MAX_BYTES, parse_document
from forgeai.orders import order_dict

router = APIRouter()


@router.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
def readyz(response: Response):
    checks = {}
    try:
        ensure_ready()
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = {"healthy": True, "dialect": get_engine().dialect.name}
    except Exception as exc:
        checks["database"] = {"healthy": False, "error": type(exc).__name__}
    checks["cache"] = cache.health()
    ok = checks["database"]["healthy"]
    response.status_code = 200 if ok else 503
    return {"status": "ready" if ok else "unavailable", "checks": checks}


AUDIT_SORT = {"created_at": m.AuditLog.created_at, "action": m.AuditLog.action, "actor": m.AuditLog.actor}


@router.get("/api/audit")
def audit_log(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = select(m.AuditLog).where(m.AuditLog.tenant_id == tid)
        if not p.can("audit:read"):  # sales representatives see only their own actions
            stmt = stmt.where(m.AuditLog.actor == p.actor)
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.AuditLog.action, m.AuditLog.entity_id, m.AuditLog.actor], sort=lp.sort,
                                   sort_map=AUDIT_SORT, default_sort=m.AuditLog.id.desc(), page=lp.page, page_size=lp.page_size)
        response.headers["X-Total-Count"] = str(total)
        return [s.audit_dict(a) for a in rows]


ORDER_SORT = {"created_at": m.Order.created_at, "total": m.Order.total_cents, "status": m.Order.status, "number": m.Order.number}


@router.get("/api/orders")
def orders(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = select(m.Order).where(m.Order.tenant_id == tid)
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.Order.number, m.Order.quote_id, m.Order.status], sort=lp.sort, sort_map=ORDER_SORT,
                                   default_sort=m.Order.created_at.desc(), page=lp.page, page_size=lp.page_size, status_col=m.Order.status, status=lp.status)
        response.headers["X-Total-Count"] = str(total)
        codes = dict(session.execute(select(m.Customer.id, m.Customer.code).where(m.Customer.tenant_id == tid)).all())
        return [{**order_dict(o), "customer": codes.get(o.customer_id)} for o in rows]


OUTBOX_SORT = {"created_at": m.OutboxMessage.created_at, "status": m.OutboxMessage.status, "customer": m.OutboxMessage.recipient}


@router.get("/api/outbox")
def outbox(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = select(m.OutboxMessage).where(m.OutboxMessage.tenant_id == tid)
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.OutboxMessage.subject, m.OutboxMessage.recipient], sort=lp.sort, sort_map=OUTBOX_SORT,
                                   default_sort=m.OutboxMessage.created_at.desc(), page=lp.page, page_size=lp.page_size,
                                   status_col=m.OutboxMessage.status, status=lp.status)
        quotes = {q.id: q for q in session.scalars(select(m.Quote).where(m.Quote.tenant_id == tid, m.Quote.id.in_([r.quote_id for r in rows if r.quote_id]))).unique()}
        codes = dict(session.execute(select(m.Customer.id, m.Customer.code).where(m.Customer.tenant_id == tid)).all())
        response.headers["X-Total-Count"] = str(total)
        return [{"id": r.id, "customer": codes.get(r.customer_id), "delivery": r.delivery, "status": r.status, "attempts": r.attempts,
                 "created_at": s.ts(r.created_at), "sent_at": s.ts(r.sent_at), "quote_id": r.quote_id,
                 "quote": s.quote_dict(quotes[r.quote_id], can_view_cost(p)) if r.quote_id in quotes else None,
                 "kind": r.kind, "last_error": r.last_error, "document_id": r.document_id, "provider_message_id": r.provider_message_id,
                 "message": {"subject": r.subject, "body": r.body, "body_html": r.body_html, "to": r.recipient}} for r in rows]


@router.get("/api/analytics/summary")
def analytics_summary(p: Principal = Depends(auth)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        rows = session.execute(select(m.Quote.status, m.Quote.total_cents, m.Quote.cost_cents).where(m.Quote.tenant_id == tid)).all()
        summary = summarize([{"status": st, "total": t, "cost": c} for st, t, c in rows])
        if not can_view_cost(p):  # gross profit reveals aggregate cost
            summary["gross_profit"] = None
            summary["gross_margin_percent"] = None
        return summary


@router.post("/api/documents/preview")
def preview_document(file: UploadFile = File(...), p: Principal = Depends(auth)):
    try:
        data = file.file.read(MAX_BYTES + 1)
        return parse_document(file.filename or "", data)
    except Exception as exc:
        raise HTTPException(422, str(exc) if isinstance(exc, ValueError) else "Unable to read document") from exc
    finally:
        file.file.close()


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics(authorization: str = Header("")):
    """Prometheus scrape endpoint. With FORGE_METRICS_TOKEN set, a matching bearer token is required; in production the
    endpoint is disabled unless a token is configured."""
    import hmac
    import os

    from forgeai.config import get_settings
    from forgeai.observability import metrics

    token = os.getenv("FORGE_METRICS_TOKEN", "")
    if not token and get_settings().is_production:
        raise HTTPException(404, "Not Found")
    if token and not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Metrics token required", headers={"WWW-Authenticate": "Bearer"})
    return Response(metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")
