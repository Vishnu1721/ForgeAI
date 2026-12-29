"""RFQ processing workflow with persistent checkpoints and lease fencing.

A run is keyed by (tenant, source_id). The extraction result is checkpointed so a retry after a
failure resumes from the checkpoint instead of re-extracting. A time-bounded lease with an owner
token prevents two workers from completing the same run.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from forgeai import models as m
from forgeai import services as s
from forgeai.agents import orchestrate
from forgeai.db import session_scope
from forgeai.extraction import Extraction, extract_request

LEASE_SECONDS = 300
QUOTE_VALIDITY_DAYS = 30


def run_id(tenant: str, source_id: str) -> str:
    return hashlib.sha256(f"{tenant}:{source_id}".encode()).hexdigest()[:24]


def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()


def _owned(session, rid: str, owner: str) -> m.WorkflowRun:
    run = session.get(m.WorkflowRun, rid)
    if run is None or run.lease_owner != owner:
        raise HTTPException(409, "Workflow lease lost")
    return run


def process_rfq(tenant: str, request: dict[str, Any], actor: str | None = None, role: str | None = None,
                channel: str = "api") -> dict[str, Any]:
    rid = run_id(tenant, request["source_id"])
    owner = uuid.uuid4().hex
    with session_scope() as session:
        tid = s.tenant_id(session, tenant)
        existing = session.scalars(select(m.Quote).where(m.Quote.tenant_id == tid, m.Quote.id == rid)).unique().first()
        if existing:
            if (existing.rfq and existing.rfq.text != request["text"]) or existing.customer.code != request["customer"]:
                raise HTTPException(409, "Source ID already used")
            return s.quote_dict(existing)
        customer = s.get_customer(session, tid, request["customer"])
        run = session.get(m.WorkflowRun, rid)
        if run is not None and run.tenant_id != tid:
            raise HTTPException(409, "Source ID already used")
        if run is None:
            run = m.WorkflowRun(id=rid, tenant_id=tid, status="running", attempts=0, request=request, state={})
            session.add(run)
        elif run.request != request:
            raise HTTPException(409, "Source ID already used")
        elif run.lease_until > time.time():
            raise HTTPException(409, "Workflow already running")
        run.lease_until = time.time() + LEASE_SECONDS
        run.lease_owner = owner
        run.attempts += 1
        run.status = "running"
        run.last_error = None
        state = dict(run.state or {})
        snapshot = {
            "customer": s.customer_dict(customer),
            "products": s.catalog(session, tid),
            "policy": s.pricing_policy(session, tid),
        }

    try:
        if "extraction" in state:
            extracted = Extraction.model_validate(state["extraction"])
            mode = state["mode"]
        else:
            extracted, mode = extract_request(request["text"])
            with session_scope() as session:
                run = _owned(session, rid, owner)
                run.state = {**state, "extraction": extracted.model_dump(), "mode": mode}
                run.status = "extracted"
        quote = orchestrate(extracted, mode, request["customer"], request["text"], snapshot["customer"], snapshot["products"], snapshot["policy"])
    except HTTPException:
        _release(rid, owner, "retryable", "lease or validation conflict")
        raise
    except Exception as exc:
        _release(rid, owner, "retryable", type(exc).__name__)
        raise HTTPException(503, "Workflow unavailable; retry with same source ID") from exc

    with session_scope() as session:
        tid = s.tenant_id(session, tenant)
        if session.get(m.Quote, rid) is not None:
            raise HTTPException(409, "Concurrent request; retry")
        run = _owned(session, rid, owner)
        customer = s.get_customer(session, tid, request["customer"])
        rfq = m.Rfq(id=rid, tenant_id=tid, customer_id=customer.id, source_id=request["source_id"], channel=channel,
                    text=request["text"], content_hash=content_hash(request["text"]))
        session.add(rfq)
        q = m.Quote(
            id=rid, tenant_id=tid, rfq_id=rid, customer_id=customer.id, status=quote["status"],
            number=s.next_number(session, tid, "quote", "Q"),
            total_cents=quote["total"], cost_cents=quote["cost"], issues=quote["issues"],
            extraction_mode=quote["extraction_mode"], extracted_lines=quote["extracted_lines"],
            agent_trace=quote["agent_trace"], pricing_snapshot=snapshot["policy"].model_dump(),
            valid_until=date.today() + timedelta(days=QUOTE_VALIDITY_DAYS), created_by=actor,
        )
        session.add(q)
        session.flush()
        skus = {p["id"] for p in snapshot["products"]}
        by_sku = dict(session.execute(select(m.Product.sku, m.Product.id).where(m.Product.tenant_id == tid, m.Product.sku.in_(skus))).all())
        s.replace_lines(session, q, quote["items"], by_sku)
        if q.status == "approval":
            session.add(m.Approval(tenant_id=tid, quote_id=q.id, required_role="manager", reasons=approval_reasons(quote, snapshot["policy"])))
        s.audit(session, tid, "draft", rid, actor, role, "quote", {"status": q.status, "total": q.total_cents})
        run.status = "completed"
        run.lease_until = 0
        session.flush()
        return s.quote_dict(q)


def approval_reasons(quote: dict[str, Any], policy) -> list[str]:
    reasons = [f"{i['sku']} margin {i['margin']}% below minimum {policy.minimum_margin}%" for i in quote["items"] if i["margin"] < policy.minimum_margin]
    if quote["total"] > policy.approval_total:
        reasons.append(f"Total {quote['total']} exceeds approval threshold {policy.approval_total}")
    return reasons


def _release(rid: str, owner: str, status: str, error: str) -> None:
    with session_scope() as session:
        run = session.get(m.WorkflowRun, rid)
        if run is not None and run.lease_owner == owner:
            run.status = status
            run.lease_until = 0
            run.last_error = error
