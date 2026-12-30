"""Pricing engine endpoints: simulation, policy versions, price history, stale-quote checks and quote revisions."""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import Principal, can_view_cost, require
from forgeai.db import session_scope
from forgeai.pricing import approval_reasons, price, requires_approval, validity_end

router = APIRouter(prefix="/api")
REVISABLE = ("review", "approval", "approved", "expired")


class Override(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    unit_price: int = Field(gt=0, le=100_000_000, description="Unit price in cents")
    reason: str = Field(min_length=3, max_length=300)


class Simulation(BaseModel):
    customer: str = Field(min_length=1, max_length=40)
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=10_000_000)
    on: date | None = None
    override_unit_price: int | None = Field(None, gt=0, le=100_000_000)
    reason: str | None = Field(None, max_length=300)


@router.post("/pricing/simulate")
def simulate(body: Simulation, p: Principal = Depends(require("catalog:read"))):
    """Price one line without saving anything: full waterfall, margin and approval reasons."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        product = s.product_dict(s.get_product(session, tid, body.sku))
        customer = s.customer_dict(s.get_customer(session, tid, body.customer))
        policy = s.pricing_policy(session, tid)
        version = s.policy_version(session, tid)
    override = {"unit_price": body.override_unit_price, "reason": body.reason or "", "by": p.actor} if body.override_unit_price else None
    try:
        line = price(product, body.quantity, customer, policy, on=body.on, override=override)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result = {**line, "policy_version": version, "requires_approval": requires_approval([line], line["total"], policy)}
    if not can_view_cost(p):
        result.pop("approval_reasons")  # reason texts quote margins
        result["pricing"] = {k: v for k, v in result["pricing"].items() if k != "approval_required"} | {"approval_required": result["requires_approval"]}
    return s.visible(result, can_view_cost(p))


@router.get("/pricing/policy/versions")
def policy_versions(p: Principal = Depends(require("policy:read"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        rows = session.scalars(select(m.PricingPolicyVersion).where(m.PricingPolicyVersion.tenant_id == tid)
                               .order_by(m.PricingPolicyVersion.version.desc()).limit(50)).all()
        return [{"version": r.version, "policy": s.visible(r.policy, can_view_cost(p)), "created_by": r.created_by, "created_at": s.ts(r.created_at),
                 "note": r.note} for r in rows]


@router.get("/pricing/history")
def price_history(sku: str = Query(..., min_length=1, max_length=64), customer: str | None = Query(None, max_length=40),
                  p: Principal = Depends(require("catalog:read"))):
    """Quoted unit prices for a SKU (optionally one customer), plus cost changes for roles that may see cost."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        product = s.get_product(session, tid, sku)
        stmt = (select(m.QuoteLine, m.Quote).join(m.Quote, m.Quote.id == m.QuoteLine.quote_id)
                .where(m.QuoteLine.tenant_id == tid, m.QuoteLine.product_id == product.id).order_by(m.Quote.created_at.desc()).limit(100))
        if customer:
            stmt = stmt.where(m.Quote.customer_id == s.get_customer(session, tid, customer).id)
        quoted = [{"quote_id": q.id, "number": q.number, "version": q.version, "customer": q.customer.code, "status": q.status,
                   "quantity": line.quantity, "unit_price": line.unit_price_cents, "method": (line.pricing or {}).get("method"),
                   "margin": round(line.margin_bp / 100, 2), "created_at": s.ts(q.created_at)} for line, q in session.execute(stmt).unique()]
        costs = [{"cost": h.cost_cents, "previous_cost": h.previous_cost_cents, "changed_by": h.changed_by, "source": h.source,
                  "changed_at": s.ts(h.changed_at)}
                 for h in session.scalars(select(m.PriceHistory).where(m.PriceHistory.tenant_id == tid, m.PriceHistory.product_id == product.id)
                                          .order_by(m.PriceHistory.changed_at.desc()).limit(50))]
    result = {"sku": sku, "quoted": quoted}
    if can_view_cost(p):
        result["cost_changes"] = costs
    return s.visible(result, can_view_cost(p))


def price_check(session, tid: int, q: m.Quote) -> dict:
    """Compare recorded lines with a re-price today (current costs, policy, contracts; recorded overrides kept)."""
    fresh = s.reprice_lines(session, tid, q) if q.lines else []
    lines = []
    for f, line in zip(fresh, q.lines):
        lines.append({"sku": line.sku, "quoted_unit_price": line.unit_price_cents, "current_unit_price": f["unit_price"],
                      "delta_cents": f["unit_price"] - line.unit_price_cents, "quoted_cost": line.cost_cents, "current_cost": f["cost"],
                      "current_margin": f["margin"], "changed": f["total"] != line.total_cents or f["cost"] != line.cost_cents})
    expired = q.valid_until is not None and q.valid_until < date.today()
    return {"quote_id": q.id, "status": q.status, "current": not expired and not any(x["changed"] for x in lines), "expired": expired,
            "valid_until": s.ts(q.valid_until), "policy_version_quoted": (q.pricing_snapshot or {}).get("policy_version"),
            "policy_version_current": s.policy_version(session, tid), "lines": lines,
            "alert": (q.intelligence or {}).get("pricing_alert")}


@router.get("/quotes/{quote_id}/price-check")
def quote_price_check(quote_id: str, p: Principal = Depends(require("quote:read"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        return s.visible(price_check(session, tid, s.get_quote(session, tid, quote_id)), can_view_cost(p))


class Revision(BaseModel):
    overrides: list[Override] = Field(default_factory=list, max_length=200)
    note: str | None = Field(None, max_length=300)


@router.post("/quotes/{quote_id}/revise")
def revise(body: Revision, quote_id: str, p: Principal = Depends(require("quote:review"))):
    """Create the next version of a quotation, re-priced with current costs, policy and contracts.

    The previous version becomes ``superseded``. The new version always goes back through review (or manager approval
    when the price, margin or an override requires it), so a changed quotation can never be sent without reapproval.
    """
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        old = s.get_quote(session, tid, quote_id, lock=True)
        if old.status not in REVISABLE:
            raise HTTPException(409, f"Quote is {old.status}; only {', '.join(REVISABLE)} quotes can be revised")
        if not old.lines:
            raise HTTPException(409, "Quote has no priced lines")
        skus = {line.sku for line in old.lines}
        unknown = [o.sku for o in body.overrides if o.sku not in skus]
        if unknown:
            raise HTTPException(422, f"Override for SKU not on the quote: {', '.join(unknown)}")
        # Sales may propose overrides; one that lowers the price below the computed price routes to manager approval.
        overrides = {o.sku: {"unit_price": o.unit_price, "reason": o.reason, "by": p.actor} for o in body.overrides}
        customer = s.customer_dict(old.customer)
        policy = s.pricing_policy(session, tid)
        items = []
        try:
            for line in old.lines:
                product = s.product_dict(s.get_product(session, tid, line.sku))
                override = overrides.get(line.sku, (line.pricing or {}).get("override"))
                items.append(price(product, line.quantity, customer, policy, override=override))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        total = sum(i["total"] for i in items)
        status = "approval" if requires_approval(items, total, policy) else "review"
        reasons = approval_reasons(items, total, policy) if status == "approval" else []
        intelligence = {k: v for k, v in (old.intelligence or {}).items() if k not in ("graph", "pricing_alert")}
        intelligence["revision"] = {"from": old.id, "from_number": old.number, "from_version": old.version, "by": p.actor,
                                    "note": body.note, "at": datetime.now(timezone.utc).isoformat(), "overrides": sorted(overrides)}
        new = m.Quote(id=s.uid(), tenant_id=tid, rfq_id=old.rfq_id, customer_id=old.customer_id, status=status,
                      number=s.next_number(session, tid, "quote", "Q"), version=old.version + 1, parent_quote_id=old.id,
                      total_cents=total, cost_cents=sum(i["cost"] for i in items), issues=[], extraction_mode=old.extraction_mode,
                      extracted_lines=list(old.extracted_lines or []), agent_trace=[], pricing_snapshot=s.pricing_snapshot(session, tid, policy),
                      intelligence=intelligence, valid_until=validity_end(date.today(), policy, items), created_by=p.actor)
        session.add(new)
        session.flush()
        s.replace_lines(session, new, items, {line.sku: line.product_id for line in old.lines})
        if status == "approval":
            session.add(m.Approval(tenant_id=tid, quote_id=new.id, required_role="manager", reasons=reasons))
        for pending in session.scalars(select(m.Approval).where(m.Approval.quote_id == old.id, m.Approval.decision.is_(None))):
            pending.decision, pending.decided_by, pending.decided_at = "superseded", p.actor, datetime.now(timezone.utc)
        previous = old.status
        old.status = "superseded"
        s.audit(session, tid, "revise", new.id, p.actor, p.role, "quote",
                {"from": old.id, "from_status": previous, "status": status, "total": total, "previous_total": old.total_cents,
                 "overrides": sorted(overrides), "reasons": reasons})
        session.flush()
        cache.bump(tid)
        d = s.quote_dict(new, can_view_cost(p))
        d["approval_reasons"] = reasons
        return d


@router.get("/quotes/{quote_id}/versions")
def versions(quote_id: str, p: Principal = Depends(require("quote:read"))):
    """All versions in a quotation's revision chain, oldest first."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        q = s.get_quote(session, tid, quote_id)
        root = q
        for _ in range(100):
            if not root.parent_quote_id:
                break
            root = s.get_quote(session, tid, root.parent_quote_id)
        chain, current = [], root
        for _ in range(100):
            chain.append({"id": current.id, "number": current.number, "version": current.version, "status": current.status,
                          "total": current.total_cents, "created_at": s.ts(current.created_at), "created_by": current.created_by,
                          "policy_version": (current.pricing_snapshot or {}).get("policy_version")})
            child = session.scalars(select(m.Quote).where(m.Quote.tenant_id == tid, m.Quote.parent_quote_id == current.id)
                                    .order_by(m.Quote.created_at)).first()
            if child is None:
                break
            current = child
        return chain
