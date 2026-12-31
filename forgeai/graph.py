"""LangGraph orchestration of RFQ → quotation with durable checkpoints and a human approval gate.

Graph (one thread per RFQ, thread_id = workflow run id):

    extract ─► identify_customer ─┬─► match_products ─► price_quote ─► validate_inventory ─► route_and_persist ─┬─► human_approval ─► apply_decision ─► END
                                  └─► END (customer unknown)                                                    └─► END (clarification)

* ``extract`` is the only node that may call a language model (structured extraction with verification and a
  deterministic fallback). Matching, pricing, inventory, routing and authorization are deterministic code.
* ``human_approval`` calls ``interrupt()``: the run pauses with its state checkpointed (PostgreSQL schema
  ``langgraph`` or a SQLite sidecar file) and resumes only through the approval API.
* The resume payload must carry an HMAC approval grant minted by the API **after** RBAC and four-eyes checks. Nodes
  can't mint grants, so no agent or graph path can approve a quotation on its own.
* Every node execution is recorded in ``agent_steps`` (attempt, sequence, duration, tool calls, status). The UI trace
  is that table, not a template.
"""
from __future__ import annotations

import functools

import hashlib
import hmac
import json
import logging
import operator
import os
import sqlite3
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from fastapi import HTTPException
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import func, select

from forgeai import models as m
from forgeai import services as s
from forgeai.agents import match_summary
from forgeai.config import get_settings
from forgeai.db import session_scope
from forgeai.extraction import Extraction, extract_request
from forgeai.intelligence import customer_directory, find_duplicate, identify_customer
from forgeai.pricing import approval_reasons, price, requires_approval, validity_end
from forgeai.search import compatible_alternatives, hybrid_search, make_semantic

log = logging.getLogger("forgeai.graph")
GRAPH_VERSION = "rfq-graph/1"


class QuoteState(TypedDict, total=False):
    # input
    tenant: str
    run_id: str
    attempt: int
    request: dict[str, Any]
    actor: str | None
    role: str | None
    # extraction
    extraction: dict[str, Any]
    mode: str
    # customer
    customer_code: str | None
    identification: dict[str, Any] | None
    outcome: str
    # matching / pricing / inventory
    matching: list[dict[str, Any]]
    matched: list[dict[str, Any]]
    items: list[dict[str, Any]]
    issues: Annotated[list[str], operator.add]
    questions: Annotated[list[str], operator.add]
    warnings: Annotated[list[str], operator.add]
    alternatives: dict[str, list[dict[str, Any]]]
    duplicate: dict[str, Any] | None
    # routing / approval
    status: str
    approval_reasons: list[str]
    quote_id: str
    decision: dict[str, Any] | None


# ---------------------------------------------------------------- tracing

def _record(state: QuoteState, node: str, started: float, summary: str, status: str = "completed",
            tool_calls: list[dict[str, Any]] | None = None) -> None:
    """Persist one node execution in agent_steps (best effort; tracing never breaks the workflow)."""
    try:
        with session_scope() as session:
            tid = s.tenant_id(session, state["tenant"])
            attempt = state.get("attempt", 1)
            seq = (session.scalar(select(func.max(m.AgentStep.seq)).where(m.AgentStep.run_id == state["run_id"], m.AgentStep.attempt == attempt)) or 0) + 1
            session.add(m.AgentStep(tenant_id=tid, run_id=state["run_id"], attempt=attempt, seq=seq, node=node, status=status,
                                    duration_ms=round((time.perf_counter() - started) * 1000, 2), summary=summary[:2000],
                                    tool_calls=tool_calls or []))
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("trace write failed for %s: %s", node, type(exc).__name__)


def _extraction(state: QuoteState) -> Extraction:
    return Extraction.model_validate(state["extraction"])


# ---------------------------------------------------------------- nodes

def extract(state: QuoteState) -> dict[str, Any]:
    t = time.perf_counter()
    extracted, mode = extract_request(state["request"]["text"])
    llm = extracted.meta.get("llm")
    calls = [{"tool": f"{llm.get('provider', mode)}.chat.completions", "status": "ok", "duration_ms": llm.get("latency_ms"),
              "tokens": (llm.get("prompt_tokens") or 0) + (llm.get("completion_tokens") or 0)}] if llm else []
    if mode == "deterministic_fallback":
        error = extracted.meta.get("llm_error")
        if isinstance(extracted.meta.get("llm_http_status"), int):
            error = f"HTTP {extracted.meta['llm_http_status']}"
        calls.append({"tool": f"{extracted.meta.get('llm_provider', 'openai')}.chat.completions", "status": "error", "error": error})
    calls.append({"tool": "evidence_verifier" if mode in ("openai", "groq") else "deterministic_parser", "status": "ok"})
    _record(state, "extract", t, f"{len(extracted.items)} lines, {len(extracted.issues)} issues, mode={mode}", tool_calls=calls)
    return {"extraction": extracted.model_dump(), "mode": mode, "issues": list(extracted.issues), "questions": list(extracted.questions),
            "warnings": list(extracted.warnings)}


def identify(state: QuoteState) -> dict[str, Any]:
    t = time.perf_counter()
    extracted = _extraction(state)
    request = state["request"]
    with session_scope() as session:
        tid = s.tenant_id(session, state["tenant"])
        directory = customer_directory(session, tid)
    identification = identify_customer(extracted.customer, request.get("sender_email"), directory, request.get("text"))
    code = request.get("customer")
    warnings: list[str] = []
    if not code:
        if not identification or "code" not in identification:
            _record(state, "identify_customer", t, "customer not identified", status="needs_input",
                    tool_calls=[{"tool": "crm.customer_directory", "status": "ok"}])
            return {"identification": identification, "customer_code": None, "outcome": "needs_customer"}
        code = identification["code"]
    elif identification and identification.get("code") and identification["code"] != code:
        warnings.append(f"Request appears to come from {identification['name']} but was filed under account {code}")
    with session_scope() as session:
        tid = s.tenant_id(session, state["tenant"])
        customer_row = s.get_customer(session, tid, code)
        duplicate = find_duplicate(session, tid, _content_hash(request["text"]), request["source_id"], customer_row.id)
    if duplicate and request.get("allow_duplicate"):
        warnings.append(f"Repeat of RFQ {duplicate.get('quote_number') or duplicate['rfq_id']} confirmed as intentional by {state.get('actor')}")
        duplicate = None
    issues = [f"Possible duplicate of RFQ {duplicate.get('quote_number') or duplicate['rfq_id']} received {duplicate['received_at'][:10]}; confirm before quoting"] \
        if duplicate else []
    method = (identification or {}).get("method", "selected") if not request.get("customer") else "selected"
    _record(state, "identify_customer", t, f"customer={code} via {method}" + ("; duplicate suspected" if duplicate else ""),
            tool_calls=[{"tool": "crm.customer_directory", "status": "ok"}, {"tool": "rfq.duplicate_check", "status": "ok"}])
    return {"identification": identification, "customer_code": code, "outcome": "continue", "duplicate": duplicate,
            "warnings": warnings, "issues": issues}


def match_products(state: QuoteState) -> dict[str, Any]:
    t = time.perf_counter()
    with session_scope() as session:
        tid = s.tenant_id(session, state["tenant"])
        products = s.catalog(session, tid)
    semantic = make_semantic(products, session_scope, tid)
    lines = _extraction(state).items
    matching, matched, issues, questions, calls = [], [], [], [], []
    if not lines:
        issues.append("No complete product lines extracted")
    for line in lines:
        started = time.perf_counter()
        result = hybrid_search(line.description, line.unit, products, semantic, line.specifications or None)
        calls.append({"tool": "catalog.hybrid_search", "status": "ok", "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                      "input": line.description[:80], "decision": result["decision"]})
        matching.append(match_summary(line, result))
        if result["selected"]:
            matched.append({"sku": result["selected"], "quantity": line.quantity, "description": line.description,
                            "specifications": line.specifications})
        else:
            # The closest product by name may have been rejected for a stated specification (schedule 80 requested, only
            # schedule 40 stocked). Say so rather than suggesting unrelated products; a human decides, nothing is substituted.
            conflict = next((r for r in result["rejected"] if r["reason"].startswith("Specification conflict")), None)
            best = result["candidates"][0]["score"] if result["candidates"] else 0.0
            if conflict and conflict["score"] >= best:
                detail = conflict["reason"].removeprefix("Specification conflict: ")
                issues.append(f"Clarify product: {line.description} (closest product {conflict['name']} differs: {detail})")
                questions.append(f"We don't stock '{line.description}' as specified. The closest product is '{conflict['name']}' ({detail}). "
                                 "Would that be acceptable, or must it match the requested specification?")
                continue
            issues.append(f"Clarify product: {line.description} ({result['reason']})")
            names = [c["product"]["name"] for c in result["candidates"][:2]]
            questions.append(f"We could not uniquely identify '{line.description}'. "
                             + (f"Did you mean {' or '.join(repr(n) for n in names)}?" if names else "Can you provide a part number or full specification?"))
    _record(state, "match_products", t, f"{len(matched)} matched, {len(lines) - len(matched)} need clarification", tool_calls=calls)
    return {"matching": matching, "matched": matched, "issues": issues, "questions": questions}


def price_quote(state: QuoteState) -> dict[str, Any]:
    t = time.perf_counter()
    with session_scope() as session:
        tid = s.tenant_id(session, state["tenant"])
        customer = s.customer_dict(s.get_customer(session, tid, state["customer_code"]))
        policy = s.pricing_policy(session, tid)
        products = {p["id"]: p for p in s.catalog(session, tid)}
    items = [price(products[x["sku"]], x["quantity"], customer, policy) for x in state.get("matched", [])]
    _record(state, "price_quote", t, f"{len(items)} lines priced (deterministic, integer cents)",
            tool_calls=[{"tool": "pricing.engine", "status": "ok", "policy": "tenant"}])
    return {"items": items}


def validate_inventory(state: QuoteState) -> dict[str, Any]:
    t = time.perf_counter()
    with session_scope() as session:
        tid = s.tenant_id(session, state["tenant"])
        products = s.catalog(session, tid)
    stock = {p["id"]: p["stock"] for p in products}
    by_sku = {p["id"]: p for p in products}
    issues, questions, alternatives = [], [], {}
    items = state.get("items", [])
    for sku in sorted({i["sku"] for i in items}):
        needed = sum(i["quantity"] for i in items if i["sku"] == sku)
        if needed > stock.get(sku, 0):
            issues.append(f"Insufficient stock: {sku}")
            questions.append(f"Only {stock.get(sku, 0)} available for {sku}; can you accept a partial or later delivery?")
            line = next(x for x in state.get("matched", []) if x["sku"] == sku)
            alternatives[sku] = compatible_alternatives(by_sku[sku], line["description"], line.get("specifications") or {}, products, min_stock=needed)
    _record(state, "validate_inventory", t, f"{len(issues)} shortages" if issues else "stock available for all lines",
            tool_calls=[{"tool": "erp.inventory", "status": "ok", "skus": len(stock)}])
    return {"issues": issues, "questions": questions, "alternatives": alternatives}


def route_and_persist(state: QuoteState) -> dict[str, Any]:
    """Deterministic routing; persists the RFQ, quote, lines and approval request (idempotent per run)."""
    t = time.perf_counter()
    rid, request = state["run_id"], state["request"]
    items = state.get("items", [])
    issues = state.get("issues", [])
    with session_scope() as session:
        tid = s.tenant_id(session, state["tenant"])
        policy = s.pricing_policy(session, tid)
        total = sum(i["total"] for i in items)
        status = "clarification" if issues else "approval" if requires_approval(items, total, policy) else "review"
        reasons = approval_reasons(items, total, policy) if status == "approval" else []
        valid_until = validity_end(date.today(), policy, items)
        existing = session.get(m.Quote, rid)
        if existing is None:
            customer_row = s.get_customer(session, tid, state["customer_code"])
            meta = {k: request[k] for k in ("sender_email", "subject") if request.get(k)}
            session.add(m.Rfq(id=rid, tenant_id=tid, customer_id=customer_row.id, source_id=request["source_id"], channel=request.get("channel", "api"),
                              text=request["text"], content_hash=_content_hash(request["text"]), meta=meta))
            extracted = _extraction(state)
            trace = [{"node": x.node, "status": x.status, "duration_ms": x.duration_ms, "summary": x.summary, "tool_calls": x.tool_calls}
                     for x in session.scalars(select(m.AgentStep).where(m.AgentStep.run_id == rid).order_by(m.AgentStep.attempt, m.AgentStep.seq))]
            intelligence = {
                "questions": list(dict.fromkeys(state.get("questions", []))), "warnings": list(dict.fromkeys(state.get("warnings", []))),
                "delivery": extracted.delivery.model_dump() if extracted.delivery else None,
                "customer_identification": state.get("identification"), "injection_flags": list(extracted.injection_flags),
                "confidence": extracted.confidence, "duplicate_of": state.get("duplicate"), "llm": extracted.meta.get("llm"),
                "matching": state.get("matching", []), "alternatives": state.get("alternatives", {}), "graph": GRAPH_VERSION,
            }
            q = m.Quote(id=rid, tenant_id=tid, rfq_id=rid, customer_id=customer_row.id, status=status, number=s.next_number(session, tid, "quote", "Q"),
                        total_cents=total, cost_cents=sum(i["cost"] for i in items), issues=list(dict.fromkeys(issues)),
                        extraction_mode=state["mode"], extracted_lines=[line.model_dump() for line in extracted.items], agent_trace=trace,
                        pricing_snapshot=s.pricing_snapshot(session, tid, policy), intelligence=intelligence,
                        valid_until=valid_until, created_by=state.get("actor"))
            session.add(q)
            session.flush()
            skus = {i["sku"] for i in items}
            by_sku = dict(session.execute(select(m.Product.sku, m.Product.id).where(m.Product.tenant_id == tid, m.Product.sku.in_(skus))).all()) if skus else {}
            s.replace_lines(session, q, items, by_sku)
            if status == "approval":
                session.add(m.Approval(tenant_id=tid, quote_id=q.id, required_role="manager", reasons=reasons))
            s.audit(session, tid, "draft", rid, state.get("actor"), state.get("role"), "quote",
                    {"status": status, "total": total, "mode": state["mode"], "engine": "langgraph"})
        else:
            status = existing.status
    _record(state, "route_and_persist", t, f"status={status}" + (f"; {len(reasons)} approval reasons" if reasons else ""),
            tool_calls=[{"tool": "quotes.persist", "status": "ok"}])
    return {"status": status, "approval_reasons": reasons, "quote_id": rid}


def human_approval(state: QuoteState) -> dict[str, Any]:
    """Pause for a human decision. Only a valid, API-minted grant for this quote can resume the run."""
    required = "manager" if state["status"] == "approval" else "sales"
    payload = interrupt({"type": "approval", "quote_id": state["quote_id"], "required_role": required,
                         "reasons": state.get("approval_reasons", []), "status": state["status"]})
    t = time.perf_counter()
    decision = verify_grant(payload, state["quote_id"])
    if decision is None:
        _record(state, "human_approval", t, "resume rejected: missing or invalid human approval grant", status="rejected")
        raise PermissionError("Invalid approval grant")
    if required == "manager" and decision["role"] not in ("manager", "admin"):
        raise PermissionError("Manager approval required")
    if decision["decision"] == "approve" and decision["actor"] == state.get("actor") and required == "manager":
        raise PermissionError("Four-eyes rule")
    _record(state, "human_approval", t, f"{decision['decision']} by {decision['actor']} ({decision['role']})",
            tool_calls=[{"tool": "approval.grant_verify", "status": "ok"}])
    return {"decision": decision}


def apply_decision(state: QuoteState) -> dict[str, Any]:
    t = time.perf_counter()
    d = state["decision"]
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        tid = s.tenant_id(session, state["tenant"])
        q = s.get_quote(session, tid, state["quote_id"], lock=True)
        if q.status not in ("approval", "review"):
            raise HTTPException(409, "Invalid state transition")
        before = q.status
        approval = session.scalars(select(m.Approval).where(m.Approval.quote_id == q.id, m.Approval.decision.is_(None))).first()
        if approval:
            approval.decision, approval.decided_by, approval.decided_at = ("approved" if d["decision"] == "approve" else "rejected"), d["actor"], now
        if d["decision"] == "approve":
            q.status, q.approved_by, q.approved_at = "approved", d["actor"], now
        else:
            q.status = "rejected"
        s.audit(session, tid, d["decision"], q.id, d["actor"], d["role"], "quote", {"from": before, "to": q.status, "engine": "langgraph"})
        status = q.status
    _record(state, "apply_decision", t, f"quote {status}", tool_calls=[{"tool": "quotes.transition", "status": "ok"}])
    return {"status": status}


# ---------------------------------------------------------------- helpers

def _content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()


def _grant_key() -> bytes:
    from forgeai.security import jwt_secret

    return hashlib.sha256(b"forgeai-approval-grant:" + jwt_secret().encode()).digest()


def mint_grant(quote_id: str, decision: Literal["approve", "reject"], actor: str, role: str) -> dict[str, Any]:
    """Called only by the approval API after RBAC and four-eyes checks."""
    body = {"quote_id": quote_id, "decision": decision, "actor": actor, "role": role, "issued_at": int(time.time())}
    sig = hmac.new(_grant_key(), json.dumps(body, sort_keys=True).encode(), hashlib.sha256).hexdigest()
    return {**body, "signature": sig}


def verify_grant(payload: Any, quote_id: str, max_age: int = 300) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or payload.get("quote_id") != quote_id or payload.get("decision") not in ("approve", "reject"):
        return None
    body = {k: payload.get(k) for k in ("quote_id", "decision", "actor", "role", "issued_at")}
    expected = hmac.new(_grant_key(), json.dumps(body, sort_keys=True).encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(payload.get("signature", ""))):
        return None
    if not isinstance(body["issued_at"], int) or time.time() - body["issued_at"] > max_age:
        return None
    return body


# ---------------------------------------------------------------- graph

def _after_identify(state: QuoteState) -> str:
    return END if state.get("outcome") == "needs_customer" else "match_products"


def _after_route(state: QuoteState) -> str:
    return "human_approval" if state.get("status") in ("approval", "review") else END


def _observed(name: str, fn):
    """Span and duration metric per node execution. GraphInterrupt (human approval pause) is control flow, not an error."""
    from langgraph.errors import GraphInterrupt

    from forgeai.observability import metrics, tracing

    @functools.wraps(fn)
    def run(state: QuoteState) -> dict[str, Any]:
        started = time.perf_counter()
        status = "ok"
        with tracing.tracer.start_as_current_span(f"agent.node {name}", record_exception=False) as span:
            span.set_attributes({"forgeai.node": name, "forgeai.run_id": state.get("run_id", ""), "forgeai.attempt": state.get("attempt", 1)})
            try:
                return fn(state)
            except GraphInterrupt:
                status = "interrupted"
                raise
            except Exception as exc:
                status = "error"
                span.record_exception(exc)
                tracing.set_error(span, type(exc).__name__)
                raise
            finally:
                span.set_attribute("forgeai.status", status)
                metrics.AGENT_NODE.labels(name, status).observe(time.perf_counter() - started)
    return run


def build_graph() -> StateGraph:
    g = StateGraph(QuoteState)
    for name, fn in (("extract", extract), ("identify_customer", identify), ("match_products", match_products), ("price_quote", price_quote),
                     ("validate_inventory", validate_inventory), ("route_and_persist", route_and_persist), ("human_approval", human_approval),
                     ("apply_decision", apply_decision)):
        g.add_node(name, _observed(name, fn))
    g.add_edge(START, "extract")
    g.add_edge("extract", "identify_customer")
    g.add_conditional_edges("identify_customer", _after_identify, ["match_products", END])
    g.add_edge("match_products", "price_quote")
    g.add_edge("price_quote", "validate_inventory")
    g.add_edge("validate_inventory", "route_and_persist")
    g.add_conditional_edges("route_and_persist", _after_route, ["human_approval", END])
    g.add_edge("human_approval", "apply_decision")
    g.add_edge("apply_decision", END)
    return g


_compiled = None
_compiled_key: str | None = None
_lock = threading.Lock()


def _checkpointer():
    settings = get_settings()
    url = settings.sqlalchemy_url
    if url.startswith("postgresql"):
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg import connect
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        dsn = url.replace("postgresql+psycopg://", "postgresql://")
        with connect(dsn, autocommit=True) as conn:
            conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        pool = ConnectionPool(dsn, min_size=1, max_size=int(os.getenv("FORGE_GRAPH_POOL_SIZE", "4")), open=True,
                              kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                                      "options": "-c search_path=langgraph"})
        saver = PostgresSaver(pool)
        saver.setup()
        return saver, url
    from langgraph.checkpoint.sqlite import SqliteSaver

    path = os.getenv("FORGE_GRAPH_DB") or str(Path(settings.forge_db).with_suffix("")) + ".checkpoints.sqlite"
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    saver = SqliteSaver(conn)
    saver.setup()
    return saver, url + "|" + path


def compiled():
    """The compiled graph bound to the configured checkpointer (rebuilt if the database changes)."""
    global _compiled, _compiled_key
    key = get_settings().sqlalchemy_url
    with _lock:
        if _compiled is None or not (_compiled_key or "").startswith(key):
            saver, ckey = _checkpointer()
            _compiled, _compiled_key = build_graph().compile(checkpointer=saver), ckey
        return _compiled


def reset_graph() -> None:
    global _compiled, _compiled_key
    with _lock:
        _compiled, _compiled_key = None, None


def config_for(run_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": run_id}}


def run(initial: QuoteState | None, run_id: str) -> dict[str, Any]:
    return compiled().invoke(initial, config_for(run_id))


def resume(run_id: str, grant: dict[str, Any]) -> dict[str, Any]:
    return compiled().invoke(Command(resume=grant), config_for(run_id))


def pending_interrupt(run_id: str) -> dict[str, Any] | None:
    snapshot = compiled().get_state(config_for(run_id))
    for task in snapshot.tasks or ():
        for intr in task.interrupts or ():
            return dict(intr.value)
    return None


def history(run_id: str, limit: int = 50) -> list[dict[str, Any]]:
    out = []
    for snap in compiled().get_state_history(config_for(run_id), limit=limit):
        out.append({"checkpoint_id": snap.config["configurable"].get("checkpoint_id"), "step": snap.metadata.get("step"),
                    "source": snap.metadata.get("source"), "next": list(snap.next), "created_at": snap.created_at,
                    "status": (snap.values or {}).get("status")})
    return out


def mermaid() -> str:
    return build_graph().compile().get_graph().draw_mermaid()
