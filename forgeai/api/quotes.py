"""RFQ intake, quotation lifecycle, inbox and workflow endpoints."""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from typing import Literal

from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import ListParams, Principal, auth, can_view_cost, list_params, require
from forgeai.connectors import DatabaseERP
from forgeai.db import session_scope
from forgeai.pricing import price
from forgeai.quote_email import compose
from forgeai import graph
from forgeai.workflow import process_rfq

router = APIRouter(prefix="/api")

def QuoteId():
    return Path(..., min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


class RFQ(BaseModel):
    customer: str | None = Field(None, min_length=1, max_length=40, description="Customer account code; omit to auto-identify")
    text: str = Field(min_length=1, max_length=20000)
    source_id: str = Field(min_length=1, max_length=200)
    sender_email: EmailStr | None = None
    subject: str | None = Field(None, max_length=300)
    channel: Literal["api", "email", "upload", "portal"] | None = None
    allow_duplicate: bool = Field(False, description="Confirm that a repeat of a recent identical RFQ is intentional")


@router.post("/rfq")
def create_rfq(body: RFQ, p: Principal = Depends(require("rfq:create"))):
    payload = body.model_dump(exclude_none=True)
    if not payload.get("allow_duplicate"):
        payload.pop("allow_duplicate", None)
    result = process_rfq(p.tenant, payload, actor=p.actor, role=p.role)
    with session_scope() as session:
        cache.bump(s.tenant_id(session, p.tenant))
    return s.visible(result, can_view_cost(p))


QUOTE_SORT = {"created_at": m.Quote.created_at, "total": m.Quote.total_cents, "status": m.Quote.status,
              "customer": m.Customer.name, "number": m.Quote.number}


@router.get("/quotes")
def list_quotes(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params)):
    if not can_view_cost(p) and lp.sort.lstrip("-") in ("cost", "margin"):
        lp.sort = ""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = select(m.Quote).join(m.Customer, m.Quote.customer_id == m.Customer.id).outerjoin(m.Rfq, m.Quote.rfq_id == m.Rfq.id).where(m.Quote.tenant_id == tid)
        sku_match = select(m.QuoteLine.quote_id).where(m.QuoteLine.tenant_id == tid, m.QuoteLine.sku.ilike(f"%{lp.q}%"))
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.Quote.id, m.Quote.number, m.Customer.name, m.Customer.code, m.Rfq.text, m.Quote.status],
                                   sort=lp.sort, sort_map=QUOTE_SORT, default_sort=m.Quote.created_at.desc(), page=lp.page,
                                   page_size=lp.page_size, status_col=m.Quote.status, status=lp.status)
        if lp.q and not rows and lp.page == 1:  # fall back to SKU search across quote lines
            rows, total = s.apply_list(session, stmt.where(m.Quote.id.in_(sku_match)), q="", search=[], sort=lp.sort, sort_map=QUOTE_SORT,
                                       default_sort=m.Quote.created_at.desc(), page=lp.page, page_size=lp.page_size,
                                       status_col=m.Quote.status, status=lp.status)
        response.headers["X-Total-Count"] = str(total)
        return [s.quote_dict(q, can_view_cost(p)) for q in rows]


@router.get("/quotes/{quote_id}")
def quote_detail(quote_id: str = QuoteId(), p: Principal = Depends(auth)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        q = s.get_quote(session, tid, quote_id)
        run = session.get(m.WorkflowRun, quote_id)
        d = s.quote_dict(q, can_view_cost(p))
        d["agent_trace"] = s.live_trace(session, q)
        d["workflow"] = {"status": run.status, "attempts": run.attempts, "mode": (run.state or {}).get("mode"), "engine": run.engine} \
            if run and run.tenant_id == tid else None
        return d


@router.get("/quotes/{quote_id}/email")
def email_preview(quote_id: str = QuoteId(), p: Principal = Depends(auth)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        q = s.get_quote(session, tid, quote_id)
        if q.status not in ("approved", "sent", "ordered"):
            raise HTTPException(409, "Approval required")
        return compose(q.id, s.quote_dict(q), s.customer_dict(q.customer))


def _prices_current(session, tid: int, q: m.Quote) -> bool:
    customer = s.customer_dict(q.customer)
    policy = s.pricing_policy(session, tid)
    for line in q.lines:
        product = s.product_dict(s.get_product(session, tid, line.sku))
        fresh = price(product, line.quantity, customer, policy)
        if fresh["total"] != line.total_cents or fresh["cost"] != line.cost_cents:
            return False
    return True


def _authorize_decision(q: m.Quote, action: str, p: Principal) -> None:
    """Deterministic authorization for approve/reject; the graph never makes this decision."""
    if action == "approve":
        if not p.can("quote:review"):
            raise HTTPException(403, "Missing permission: quote:review")
        if q.status == "approval":
            if not p.can("quote:approve"):
                raise HTTPException(403, "Manager required")
            if q.created_by and q.created_by == p.actor:
                raise HTTPException(403, "Four-eyes rule: you cannot approve a quotation you submitted")


def _graph_decision(quote_id: str, action: str, p: Principal):
    """Resume a paused LangGraph run with a signed human grant. Returns None when the quote isn't graph-managed."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        q = s.get_quote(session, tid, quote_id)
        if q.status not in ("approval", "review") or not (q.intelligence or {}).get("graph"):
            return None
        _authorize_decision(q, action, p)
    if not graph.pending_interrupt(quote_id):
        return None
    try:
        graph.resume(quote_id, graph.mint_grant(quote_id, action, p.actor, p.role))
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        run = session.get(m.WorkflowRun, quote_id)
        if run is not None and run.tenant_id == tid:
            run.status = "completed"
        q = s.get_quote(session, tid, quote_id)
        cache.bump(tid)
        d = s.quote_dict(q, can_view_cost(p))
        d["agent_trace"] = s.live_trace(session, q)
        return d


@router.post("/quotes/{quote_id}/{action}")
def transition(action: str = Path(..., pattern=r"^(approve|send|accept|reject)$"), quote_id: str = QuoteId(), p: Principal = Depends(auth)):
    if action in ("approve", "reject"):
        result = _graph_decision(quote_id, action, p)
        if result is not None:
            return result
    try:
        with session_scope() as session:
            tid = s.tenant_id(session, p.tenant)
            q = s.get_quote(session, tid, quote_id, lock=True)
            status = q.status
            now = datetime.now(timezone.utc)
            if action == "approve" and status in ("approval", "review"):
                _authorize_decision(q, action, p)
                if status == "approval":
                    approval = session.scalars(select(m.Approval).where(m.Approval.quote_id == q.id, m.Approval.decision.is_(None))).first()
                    if approval:
                        approval.decision, approval.decided_by, approval.decided_at = "approved", p.actor, now
                q.status, q.approved_by, q.approved_at = "approved", p.actor, now
            elif action == "send" and status == "approved":
                if not p.can("quote:send"):
                    raise HTTPException(403, "Missing permission: quote:send")
                if q.valid_until and q.valid_until < date.today():
                    raise HTTPException(409, "Quotation expired; create new quote")
                if not _prices_current(session, tid, q):
                    raise HTTPException(409, "Price changed; create new quote")
                quote_view = s.quote_dict(q)
                message = compose(q.id, quote_view, s.customer_dict(q.customer))
                session.add(m.OutboxMessage(id=s.uid(), tenant_id=tid, quote_id=q.id, customer_id=q.customer_id, recipient=q.customer.email,
                                            subject=message["subject"], body=message["body"], status="simulated", delivery="simulated",
                                            idempotency_key=f"quote-send:{q.id}:v{q.version}"))
                q.status, q.sent_at = "sent", now
            elif action == "accept" and status == "sent":
                DatabaseERP(session, tid).reserve(q, p.actor)
                q.status = "ordered"
            elif action == "reject" and status in ("review", "approval", "approved"):
                approval = session.scalars(select(m.Approval).where(m.Approval.quote_id == q.id, m.Approval.decision.is_(None))).first()
                if approval:
                    approval.decision, approval.decided_by, approval.decided_at = "rejected", p.actor, now
                q.status = "rejected"
            else:
                raise HTTPException(409, "Invalid state transition")
            s.audit(session, tid, action, q.id, p.actor, p.role, "quote", {"from": status, "to": q.status})
            session.flush()
            cache.bump(tid)
            return s.quote_dict(q, can_view_cost(p))
    except StaleDataError as exc:  # optimistic lock: another request changed the quote first
        raise HTTPException(409, "Quote was modified concurrently; reload and retry") from exc


INBOX_SORT = {"created_at": m.Rfq.created_at, "customer": m.Customer.name, "status": m.Quote.status}


@router.get("/inbox")
def inbox(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = select(m.Rfq).join(m.Customer, m.Rfq.customer_id == m.Customer.id).outerjoin(m.Quote, m.Quote.rfq_id == m.Rfq.id).where(m.Rfq.tenant_id == tid)
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.Rfq.text, m.Rfq.source_id, m.Customer.name, m.Customer.code], sort=lp.sort,
                                   sort_map=INBOX_SORT, default_sort=m.Rfq.created_at.desc(), page=lp.page, page_size=lp.page_size,
                                   status_col=m.Quote.status, status=lp.status)
        status_by_rfq = dict(session.execute(select(m.Quote.rfq_id, m.Quote.status).where(m.Quote.tenant_id == tid, m.Quote.rfq_id.in_([r.id for r in rows]))).all())
        response.headers["X-Total-Count"] = str(total)
        return [{"id": r.id, "customer": r.customer.code, "text": r.text, "source_id": r.source_id, "channel": r.channel,
                 "created_at": s.ts(r.created_at), "status": status_by_rfq.get(r.id)} for r in rows]


WORKFLOW_SORT = {"status": m.WorkflowRun.status, "attempts": m.WorkflowRun.attempts, "created_at": m.WorkflowRun.created_at, "updated_at": m.WorkflowRun.updated_at}


def _run_dict(r: m.WorkflowRun) -> dict:
    return {"id": r.id, "kind": r.kind, "engine": r.engine, "status": r.status, "attempts": r.attempts, "mode": (r.state or {}).get("mode"),
            "customer": (r.request or {}).get("customer"), "items": len((r.state or {}).get("extraction", {}).get("items", [])),
            "last_error": r.last_error, "created_at": s.ts(r.created_at), "updated_at": s.ts(r.updated_at)}


@router.get("/workflows")
def workflows(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = select(m.WorkflowRun).where(m.WorkflowRun.tenant_id == tid)
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.WorkflowRun.id, m.WorkflowRun.status], sort=lp.sort, sort_map=WORKFLOW_SORT,
                                   default_sort=m.WorkflowRun.created_at.desc(), page=lp.page, page_size=lp.page_size,
                                   status_col=m.WorkflowRun.status, status=lp.status)
        response.headers["X-Total-Count"] = str(total)
        return [_run_dict(r) for r in rows]


@router.get("/workflows/graph")
def workflow_graph(p: Principal = Depends(auth)):
    """The compiled RFQ graph as Mermaid (for documentation and the workflow monitor)."""
    return {"version": graph.GRAPH_VERSION, "mermaid": graph.mermaid()}


@router.get("/workflows/{run_id}")
def workflow_status(run_id: str = QuoteId(), p: Principal = Depends(auth)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        run = session.get(m.WorkflowRun, run_id)
        if run is None or run.tenant_id != tid:
            raise HTTPException(404, "workflows record not found")
        d = _run_dict(run)
        d["steps"] = [{"attempt": x.attempt, "seq": x.seq, "node": x.node, "status": x.status, "duration_ms": x.duration_ms,
                       "summary": x.summary, "tool_calls": x.tool_calls, "started_at": s.ts(x.started_at)}
                      for x in session.scalars(select(m.AgentStep).where(m.AgentStep.run_id == run_id, m.AgentStep.tenant_id == tid)
                                               .order_by(m.AgentStep.attempt, m.AgentStep.seq))]
    if d["engine"] == "langgraph":
        d["pending"] = graph.pending_interrupt(run_id)
        d["checkpoints"] = graph.history(run_id, limit=30)
    return d
