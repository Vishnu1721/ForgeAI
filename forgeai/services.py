"""Tenant-scoped data access and serializers.

Every function takes the tenant explicitly and filters on it; there is no unscoped query path for
business records. Serializers keep the JSON contract used by both frontends (money in cents).
"""
from __future__ import annotations

import time
import uuid
from datetime import date, datetime, timezone
from typing import Any, Iterable

from fastapi import HTTPException
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai.db import is_postgres
from forgeai.pricing import PricingPolicy

_tenant_cache: dict[str, int] = {}


def uid() -> str:
    return uuid.uuid4().hex[:24]


def tenant_id(session: Session, slug: str) -> int:
    cached = _tenant_cache.get(slug)
    if cached is not None:
        return cached
    tid = session.scalar(select(m.Tenant.id).where(m.Tenant.slug == slug, m.Tenant.active.is_(True)))
    if tid is None:
        raise HTTPException(403, "Unknown or inactive tenant")
    _tenant_cache[slug] = tid
    return tid


def clear_tenant_cache() -> None:
    _tenant_cache.clear()


def ts(value: datetime | date | None) -> str | None:
    """ISO-8601; naive datetimes (SQLite drops tzinfo) are stored as UTC."""
    if value is None:
        return None
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


# ---------------------------------------------------------------- catalog / ERP data

def product_dict(p: m.Product, include_cost: bool = True) -> dict[str, Any]:
    d = {
        "id": p.sku,
        "name": p.name,
        "unit": p.unit,
        "stock": p.inventory.on_hand - p.inventory.reserved if p.inventory else 0,
        "category": p.category.name if p.category else None,
        "description": p.description,
        "specs": p.specs or {},
        "list_price": p.list_price_cents,
    }
    if include_cost:
        d["cost"] = p.cost_cents
    return d


def catalog(session: Session, tid: int) -> list[dict[str, Any]]:
    rows = session.scalars(select(m.Product).where(m.Product.tenant_id == tid, m.Product.active.is_(True)).order_by(m.Product.sku)).unique()
    return [product_dict(p) for p in rows]


def get_product(session: Session, tid: int, sku: str, lock: bool = False) -> m.Product:
    stmt = select(m.Product).where(m.Product.tenant_id == tid, m.Product.sku == sku)
    product = session.scalars(stmt).unique().first()
    if product is None:
        raise HTTPException(404, "products record not found")
    return product


# ---------------------------------------------------------------- customers / CRM data

def active_contracts(c: m.Customer, on: date | None = None) -> dict[str, int]:
    on = on or date.today()
    out: dict[str, int] = {}
    for k in c.contracts:
        if (k.valid_from is None or k.valid_from <= on) and (k.valid_to is None or k.valid_to >= on):
            out[k.product.sku] = k.unit_price_cents
    return out


def contract_details(c: m.Customer) -> dict[str, dict[str, Any]]:
    """All contracts by SKU with validity (the pricing engine checks validity on the pricing date).

    When several contracts exist for a SKU, the one currently valid (else the latest-ending) wins.
    """
    today = date.today()
    out: dict[str, dict[str, Any]] = {}
    for k in sorted(c.contracts, key=lambda k: (k.valid_to or date.max)):
        entry = {"unit_price": k.unit_price_cents, "valid_from": k.valid_from.isoformat() if k.valid_from else None,
                 "valid_to": k.valid_to.isoformat() if k.valid_to else None, "reference": k.reference}
        current = out.get(k.product.sku)
        active = (k.valid_from is None or k.valid_from <= today) and (k.valid_to is None or k.valid_to >= today)
        if current is None or active:
            out[k.product.sku] = entry
    return out


def customer_dict(c: m.Customer) -> dict[str, Any]:
    return {
        "id": c.code,
        "name": c.name,
        "discount": c.discount_tier.percent if c.discount_tier else 0,
        "discount_tier": c.discount_tier.name if c.discount_tier else None,
        "contract": active_contracts(c),
        "contracts": contract_details(c),
        "email": c.email,
        "segment": c.segment,
        "region": c.region,
    }


def get_customer(session: Session, tid: int, code: str) -> m.Customer:
    c = session.scalars(select(m.Customer).where(m.Customer.tenant_id == tid, m.Customer.code == code)).unique().first()
    if c is None:
        raise HTTPException(404, "customers record not found")
    return c


# ---------------------------------------------------------------- pricing policy

def pricing_policy(session: Session, tid: int) -> PricingPolicy:
    row = session.get(m.PricingPolicyRow, tid)
    return PricingPolicy.model_validate(row.policy) if row else PricingPolicy()


def policy_version(session: Session, tid: int) -> int:
    return session.scalar(select(func.max(m.PricingPolicyVersion.version)).where(m.PricingPolicyVersion.tenant_id == tid)) or 0


def save_pricing_policy(session: Session, tid: int, policy: PricingPolicy, actor: str | None, note: str | None = None) -> int:
    """Store the current policy and append an immutable version. Returns the new version number."""
    data = policy.model_dump(mode="json")
    row = session.get(m.PricingPolicyRow, tid)
    if row is None:
        session.add(m.PricingPolicyRow(tenant_id=tid, policy=data, updated_by=actor))
    else:
        row.policy = data
        row.updated_by = actor
    version = policy_version(session, tid) + 1
    session.add(m.PricingPolicyVersion(tenant_id=tid, version=version, policy=data, created_by=actor, note=note))
    session.flush()
    return version


OPEN_QUOTE_STATUSES = ("clarification", "review", "approval", "approved", "sent")


def apply_cost_change(session: Session, tid: int, product: m.Product, new_cost: int, actor: str | None, role: str | None,
                      source: str = "manual") -> list[str]:
    """Set a product's cost, record price history and audit, and flag open quotes that use it.

    Flagged quotes show a pricing alert; sending re-prices and is blocked until the quote is revised and reapproved.
    Sent quotes keep their binding price (informational alert). Returns the affected quote ids.
    """
    old = product.cost_cents
    if old == new_cost:
        return []
    product.cost_cents = new_cost
    session.add(m.PriceHistory(tenant_id=tid, product_id=product.id, cost_cents=new_cost, previous_cost_cents=old, changed_by=actor, source=source))
    audit(session, tid, "cost_change", product.sku, actor, role, "product", {"old": old, "new": new_cost, "source": source})
    affected = session.scalars(select(m.Quote).join(m.QuoteLine, m.Quote.id == m.QuoteLine.quote_id)
                               .where(m.QuoteLine.tenant_id == tid, m.QuoteLine.product_id == product.id,
                                      m.Quote.status.in_(OPEN_QUOTE_STATUSES))).unique().all()
    alert = {"sku": product.sku, "old_cost": old, "new_cost": new_cost, "at": datetime.now(timezone.utc).isoformat(), "by": actor, "source": source}
    for q in affected:
        q.intelligence = {**(q.intelligence or {}), "pricing_alert": {**alert, "action": "informational" if q.status == "sent" else "revise"}}
    return sorted(q.id for q in affected)


def pricing_snapshot(session: Session, tid: int, policy: PricingPolicy) -> dict[str, Any]:
    return {**policy.model_dump(mode="json"), "policy_version": policy_version(session, tid)}


def reprice_lines(session: Session, tid: int, q: m.Quote, on: date | None = None) -> list[dict[str, Any]]:
    """Price a quote's lines again with current costs, policy and contracts, keeping recorded manual overrides."""
    from forgeai.pricing import price

    customer = customer_dict(q.customer)
    policy = pricing_policy(session, tid)
    out = []
    for line in q.lines:
        product = product_dict(get_product(session, tid, line.sku))
        override = (line.pricing or {}).get("override")
        out.append(price(product, line.quantity, customer, policy, on=on, override=override))
    return out


# ---------------------------------------------------------------- quotes

def line_dict(line: m.QuoteLine, include_cost: bool = True) -> dict[str, Any]:
    d = {
        "sku": line.sku,
        "name": line.name,
        "quantity": line.quantity,
        "unit": line.unit,
        "unit_price": line.unit_price_cents,
        "total": line.total_cents,
        "pricing": dict(line.pricing or {}) if include_cost else strip_cost(dict(line.pricing or {})),
    }
    if include_cost:
        d["cost"] = line.cost_cents
        d["margin"] = round(line.margin_bp / 100, 2)
    return d


def quote_dict(q: m.Quote, include_cost: bool = True) -> dict[str, Any]:
    d = {
        "id": q.id,
        "number": q.number,
        "version": q.version,
        "parent_quote_id": q.parent_quote_id,
        "customer": q.customer.code,
        "customer_name": q.customer.name,
        "text": q.rfq.text if q.rfq else "",
        "items": [line_dict(line, include_cost) for line in q.lines],
        "issues": list(q.issues or []),
        "extraction_mode": q.extraction_mode,
        "extracted_lines": list(q.extracted_lines or []),
        "total": q.total_cents,
        "status": q.status,
        "agent_trace": list(q.agent_trace or []),
        "intelligence": dict(q.intelligence or {}),
        "sender_email": (q.rfq.meta or {}).get("sender_email") if q.rfq else None,
        "valid_until": ts(q.valid_until),
        "created_at": ts(q.created_at),
        "updated_at": ts(q.updated_at),
        "approved_by": q.approved_by,
        "created_by": q.created_by,
        "pricing_policy_version": (q.pricing_snapshot or {}).get("policy_version"),
    }
    if include_cost:
        d["cost"] = q.cost_cents
    else:
        d["intelligence"] = strip_cost(d["intelligence"])
    return d


def get_quote(session: Session, tid: int, quote_id: str, lock: bool = False) -> m.Quote:
    stmt = select(m.Quote).where(m.Quote.tenant_id == tid, m.Quote.id == quote_id)
    if lock and is_postgres(session):
        stmt = stmt.with_for_update(of=m.Quote)
    q = session.scalars(stmt).unique().first()
    if q is None:
        raise HTTPException(404, "quotes record not found")
    return q


def replace_lines(session: Session, quote: m.Quote, items: Iterable[dict], catalog_by_sku: dict[str, int]) -> None:
    quote.lines.clear()
    session.flush()
    for i, item in enumerate(items, start=1):
        qty = int(item["quantity"])
        quote.lines.append(
            m.QuoteLine(
                tenant_id=quote.tenant_id,
                line_no=i,
                product_id=catalog_by_sku[item["sku"]],
                sku=item["sku"],
                name=item["name"],
                quantity=qty,
                unit=item["unit"],
                unit_price_cents=int(item.get("unit_price") or round(item["total"] / qty)),
                total_cents=int(item["total"]),
                cost_cents=int(item["cost"]),
                margin_bp=int(item["margin_bp"]) if item.get("margin_bp") is not None else int(round(float(item["margin"]) * 100)),
                pricing=item.get("pricing", {}),
            )
        )


# ---------------------------------------------------------------- numbering and audit

def next_number(session: Session, tid: int, name: str, prefix: str) -> str:
    """Allocate the next per-tenant document number under a row lock."""
    stmt = select(m.Sequence).where(m.Sequence.tenant_id == tid, m.Sequence.name == name)
    if is_postgres(session):
        stmt = stmt.with_for_update()
    seq = session.scalars(stmt).first()
    if seq is None:
        seq = m.Sequence(tenant_id=tid, name=name, value=0)
        session.add(seq)
    seq.value += 1
    session.flush()
    return f"{prefix}-{datetime.now().year}-{seq.value:06d}"


def audit(session: Session, tid: int, action: str, entity_id: str | None, actor: str | None = None, role: str | None = None,
          entity_type: str | None = None, details: dict | None = None, ip: str | None = None) -> None:
    from forgeai.observability import context, metrics

    details = dict(details or {})
    rid = context.request_id()
    if rid and "request_id" not in details:
        details["request_id"] = rid  # correlate audit entries with logs and traces
    session.add(m.AuditLog(tenant_id=tid, action=action, entity_id=entity_id, entity_type=entity_type, actor=actor,
                           actor_role=role, details=details, ip=ip))
    metrics.BUSINESS.labels(action).inc()


def audit_dict(a: m.AuditLog) -> dict[str, Any]:
    return {"id": str(a.id), "action": a.action, "record": a.entity_id, "entity_type": a.entity_type, "actor": a.actor,
            "actor_role": a.actor_role, "details": a.details or None, "created_at": ts(a.created_at)}


# ---------------------------------------------------------------- list helpers

def apply_list(session: Session, stmt: Select, *, q: str, search: list, sort: str, sort_map: dict, default_sort, page: int,
               page_size: int, status_col=None, status: str = "") -> tuple[list, int]:
    """Server-side search, filter, sort and pagination returning (rows, total)."""
    if q:
        needle = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(or_(*[col.ilike(f"%{needle}%", escape="\\") for col in search]))
    if status and status_col is not None:
        stmt = stmt.where(status_col == status)
    total = session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    key = sort.lstrip("-")
    col = sort_map.get(key)
    if col is None:
        order = default_sort
    else:
        order = col.desc() if sort.startswith("-") else col.asc()
    rows = session.scalars(stmt.order_by(order).limit(page_size).offset((page - 1) * page_size)).unique().all()
    return list(rows), int(total)


COST_KEYS = {"cost", "margin", "margin_bp", "floor_unit_price", "target_margin", "minimum_margin", "old_cost", "new_cost", "quoted_cost",
             "current_cost", "current_margin", "approval_reasons"}  # approval reason texts quote margins


def strip_cost(obj: Any) -> Any:
    """Recursively remove internal cost and margin fields (for roles without cost:read)."""
    if isinstance(obj, dict):
        return {k: strip_cost(v) for k, v in obj.items() if k not in COST_KEYS}
    if isinstance(obj, list):
        return [strip_cost(v) for v in obj]
    return obj


def live_trace(session: Session, q: m.Quote) -> list[dict[str, Any]]:
    """Recorded node executions for a quote's workflow run (falls back to the stored snapshot)."""
    steps = session.scalars(select(m.AgentStep).where(m.AgentStep.run_id == q.id, m.AgentStep.tenant_id == q.tenant_id)
                            .order_by(m.AgentStep.attempt, m.AgentStep.seq)).all()
    if not steps:
        return list(q.agent_trace or [])
    return [{"node": x.node, "status": x.status, "duration_ms": x.duration_ms, "summary": x.summary, "tool_calls": x.tool_calls,
             "attempt": x.attempt, "started_at": ts(x.started_at)} for x in steps]


def visible(obj: Any, can_view_cost: bool) -> Any:
    return obj if can_view_cost else strip_cost(obj)


def now() -> float:
    return time.time()
