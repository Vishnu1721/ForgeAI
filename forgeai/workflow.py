"""RFQ processing entry point: idempotency, lease fencing and retries around the LangGraph run.

A run is keyed by (tenant, source_id); the same key is the LangGraph thread id. LangGraph checkpoints every node, so a
retry after a failure resumes at the failed node instead of starting over (no repeated LLM calls). A time-bounded
lease with an owner token keeps two workers from driving the same run at once.
"""
from __future__ import annotations

import hashlib
import logging
import time
import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from forgeai import graph
from forgeai import models as m
from forgeai import services as s
from forgeai.db import session_scope
from forgeai.observability import metrics, tracing
from forgeai.graph import approval_reasons  # noqa: F401  (re-exported for callers)

log = logging.getLogger("forgeai.workflow")

LEASE_SECONDS = 300


def run_id(tenant: str, source_id: str) -> str:
    return hashlib.sha256(f"{tenant}:{source_id}".encode()).hexdigest()[:24]


def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()


def process_rfq(tenant: str, request: dict[str, Any], actor: str | None = None, role: str | None = None,
                channel: str = "api") -> dict[str, Any]:
    """Run the RFQ agent workflow (traced: one span per run with child spans per graph node; outcome metrics)."""
    started = time.perf_counter()
    with tracing.span("rfq.workflow", **{"forgeai.channel": channel, "forgeai.tenant": tenant}) as span:
        try:
            result = _process_rfq(tenant, request, actor, role, channel)
        except HTTPException as exc:
            outcome = "needs_customer" if exc.status_code == 422 else f"http_{exc.status_code}"
            metrics.RFQ_RUNS.labels(channel, outcome).inc()
            span.set_attribute("forgeai.outcome", outcome)
            if exc.status_code >= 500:
                tracing.set_error(span, outcome)
            raise
        metrics.RFQ_RUNS.labels(channel, result["status"]).inc()
        metrics.RFQ_LATENCY.labels(channel).observe(time.perf_counter() - started)
        span.set_attributes({"forgeai.outcome": result["status"], "forgeai.quote_id": result["id"], "forgeai.lines": len(result.get("items", []))})
        log.info("rfq workflow finished", extra={"quote_id": result["id"], "outcome": result["status"], "channel": channel,
                                                 "duration_ms": round((time.perf_counter() - started) * 1000, 1)})
        return result


def _process_rfq(tenant: str, request: dict[str, Any], actor: str | None, role: str | None, channel: str) -> dict[str, Any]:
    request = {k: v for k, v in request.items() if v is not None}
    request.setdefault("channel", channel)
    rid = run_id(tenant, request["source_id"])
    owner = uuid.uuid4().hex
    with session_scope() as session:
        tid = s.tenant_id(session, tenant)
        existing = session.scalars(select(m.Quote).where(m.Quote.tenant_id == tid, m.Quote.id == rid)).unique().first()
        if existing:
            if (existing.rfq and existing.rfq.text != request["text"]) or (request.get("customer") and existing.customer.code != request["customer"]):
                raise HTTPException(409, "Source ID already used")
            return {**s.quote_dict(existing), "agent_trace": s.live_trace(session, existing)}
        if request.get("customer"):
            s.get_customer(session, tid, request["customer"])  # 404 early for unknown accounts
        run = session.get(m.WorkflowRun, rid)
        if run is not None and run.tenant_id != tid:
            raise HTTPException(409, "Source ID already used")
        if run is None:
            run = m.WorkflowRun(id=rid, tenant_id=tid, status="running", attempts=0, request=request, state={}, engine="langgraph")
            session.add(run)
        elif run.request != request:
            raise HTTPException(409, "Source ID already used")
        elif run.lease_until > time.time():
            raise HTTPException(409, "Workflow already running")
        run.lease_until = time.time() + LEASE_SECONDS
        run.lease_owner = owner
        run.attempts += 1
        run.engine = "langgraph"
        run.status = "running"
        run.last_error = None
        attempt = run.attempts
        fresh = attempt == 1

    try:
        if fresh:
            # A new run must not inherit checkpoints from a thread whose run record no longer exists (e.g. restored DB).
            graph.compiled().checkpointer.delete_thread(rid)
        snapshot = graph.compiled().get_state(graph.config_for(rid))
        if snapshot.values and snapshot.next:
            # Resume from the last checkpoint: completed nodes (including any LLM call) are not re-executed.
            graph.compiled().update_state(graph.config_for(rid), {"attempt": attempt})
            result = graph.run(None, rid)
        elif snapshot.values:
            result = snapshot.values  # finished earlier (e.g. customer could not be identified)
        else:
            result = graph.run({"tenant": tenant, "run_id": rid, "attempt": attempt, "request": request, "actor": actor, "role": role,
                                "issues": [], "questions": [], "warnings": []}, rid)
    except HTTPException as exc:
        _release(rid, owner, "retryable", f"HTTP {exc.status_code}")
        raise
    except Exception as exc:
        _release(rid, owner, "retryable", type(exc).__name__)
        raise HTTPException(503, "Workflow unavailable; retry with same source ID") from exc

    if result.get("outcome") == "needs_customer":
        _release(rid, owner, "needs_customer", "customer not identified")
        raise HTTPException(422, {"message": "Customer could not be identified; select the customer account",
                                  "candidates": (result.get("identification") or {}).get("ambiguous", [])})

    pending = graph.pending_interrupt(rid)
    with session_scope() as session:
        tid = s.tenant_id(session, tenant)
        run = session.get(m.WorkflowRun, rid)
        if run is not None and run.lease_owner == owner:
            run.status = "awaiting_approval" if pending else "completed"
            run.lease_until = 0
            run.state = {"mode": result.get("mode"), "items": len(result.get("items", [])), "graph": graph.GRAPH_VERSION,
                         "extraction": {"items": (result.get("extraction") or {}).get("items", [])}}
        q = s.get_quote(session, tid, rid)
        return {**s.quote_dict(q), "agent_trace": s.live_trace(session, q)}


def _release(rid: str, owner: str, status: str, error: str) -> None:
    with session_scope() as session:
        run = session.get(m.WorkflowRun, rid)
        if run is not None and run.lease_owner == owner:
            run.status = status
            run.lease_until = 0
            run.last_error = error
