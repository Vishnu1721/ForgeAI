"""Catalog, customers, pricing policy, guided selling and guidance endpoints."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import ListParams, Principal, auth, can_view_cost, list_params, require
from forgeai.db import session_scope
from forgeai.search import hybrid_search, make_semantic
from forgeai.pricing import PricingPolicy, cost_plus, price

router = APIRouter(prefix="/api")

def Sku():
    return Path(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")

PRODUCT_SORT = {"id": m.Product.sku, "name": m.Product.name, "cost": m.Product.cost_cents, "stock": m.Inventory.on_hand,
                "category": m.ProductCategory.name, "unit": m.Product.unit}


@router.get("/products")
def products(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params), category: str = Query("", max_length=120)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = (select(m.Product).outerjoin(m.Inventory, m.Inventory.product_id == m.Product.id)
                .outerjoin(m.ProductCategory, m.ProductCategory.id == m.Product.category_id).where(m.Product.tenant_id == tid))
        if category:
            stmt = stmt.where(m.ProductCategory.name == category)
        if not can_view_cost(p) and lp.sort.lstrip("-") == "cost":
            lp.sort = ""
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.Product.sku, m.Product.name, m.ProductCategory.name, m.Product.description],
                                   sort=lp.sort, sort_map=PRODUCT_SORT, default_sort=m.Product.sku.asc(), page=lp.page, page_size=lp.page_size)
        response.headers["X-Total-Count"] = str(total)
        return [s.product_dict(x, can_view_cost(p)) for x in rows]


class Cost(BaseModel):
    cost: int = Field(gt=0, le=100_000_000)


OPEN_STATUSES = ("clarification", "review", "approval", "approved", "sent")


@router.post("/products/{sku}/cost")
def change_cost(b: Cost, sku: str = Sku(), p: Principal = Depends(require("catalog:write"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        product = s.get_product(session, tid, sku)
        old = product.cost_cents
        product.cost_cents = b.cost
        session.add(m.PriceHistory(tenant_id=tid, product_id=product.id, cost_cents=b.cost, previous_cost_cents=old, changed_by=p.actor))
        s.audit(session, tid, "cost_change", sku, p.actor, p.role, "product", {"old": old, "new": b.cost})
        policy = s.pricing_policy(session, tid)
        affected = session.scalars(select(m.Quote).join(m.QuoteLine, m.Quote.id == m.QuoteLine.quote_id)
                                   .where(m.QuoteLine.tenant_id == tid, m.QuoteLine.product_id == product.id, m.Quote.status.in_(OPEN_STATUSES))).unique().all()
        # Cost-change detection: flag open quotes so reviewers see the alert; sending re-validates prices and is blocked
        # (409) until the quote is revised and approved again. Sent quotes keep their binding price (informational alert).
        alert = {"sku": sku, "old_cost": old, "new_cost": b.cost, "at": datetime.now(timezone.utc).isoformat(), "by": p.actor}
        for q in affected:
            q.intelligence = {**(q.intelligence or {}), "pricing_alert": {**alert, "action": "informational" if q.status == "sent" else "revise"}}
        cache.bump(tid)
        recommended = cost_plus(b.cost, policy.target_margin)
        return {"old": old, "new": b.cost, "recommended_unit_price": recommended, "affected_quotes": sorted(q.id for q in affected)}


CUSTOMER_SORT = {"id": m.Customer.code, "name": m.Customer.name, "segment": m.Customer.segment, "discount": m.DiscountTier.percent, "region": m.Customer.region}


@router.get("/customers")
def customers(response: Response, p: Principal = Depends(auth), lp: ListParams = Depends(list_params)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        stmt = select(m.Customer).outerjoin(m.DiscountTier, m.DiscountTier.id == m.Customer.discount_tier_id).where(m.Customer.tenant_id == tid)
        rows, total = s.apply_list(session, stmt, q=lp.q, search=[m.Customer.code, m.Customer.name, m.Customer.segment, m.Customer.region],
                                   sort=lp.sort, sort_map=CUSTOMER_SORT, default_sort=m.Customer.code.asc(), page=lp.page, page_size=lp.page_size)
        response.headers["X-Total-Count"] = str(total)
        return [s.customer_dict(c) for c in rows]


def _search(tid: int, description: str, unit: str, limit: int = 10) -> dict:
    with session_scope() as session:
        products = s.catalog(session, tid)
    key = cache.tenant_key(tid, "hybrid-search", description.casefold(), unit.casefold(), str(limit))
    return cache.cached(key, lambda: hybrid_search(description, unit, products, make_semantic(products, session_scope, tid), limit=limit), ttl=120)


@router.get("/catalog/search")
def catalog_search(description: str = Query(..., min_length=1, max_length=300), unit: str = Query(..., min_length=1, max_length=16),
                   p: Principal = Depends(auth)):
    """Compatible candidates only (legacy shape: list of {product, score, method, ...})."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
    return s.visible(_search(tid, description, unit)["candidates"], can_view_cost(p))


@router.get("/search/products")
def product_search(q: str = Query(..., min_length=1, max_length=300), unit: str = Query(..., min_length=1, max_length=16),
                   limit: int = Query(10, ge=1, le=25), p: Principal = Depends(auth)):
    """Explainable hybrid search: per-signal scores, specification checks, rejections and the selection decision."""
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
    return s.visible(_search(tid, q, unit, limit), can_view_cost(p))


@router.get("/pricing/policy")
def read_policy(p: Principal = Depends(auth)):
    with session_scope() as session:
        return s.pricing_policy(session, s.tenant_id(session, p.tenant))


@router.post("/pricing/policy")
def update_policy(policy: PricingPolicy, p: Principal = Depends(require("policy:write"))):
    if policy.minimum_margin > policy.target_margin:
        raise HTTPException(422, "Minimum exceeds target margin")
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        before = s.pricing_policy(session, tid).model_dump(mode="json")
        version = s.save_pricing_policy(session, tid, policy, p.actor)
        s.audit(session, tid, "pricing_policy_change", "pricing", p.actor, p.role, "policy",
                {"before": before, "after": policy.model_dump(mode="json"), "version": version})
        cache.bump(tid)
    return {**policy.model_dump(mode="json"), "version": version}


@router.get("/selling/recommendations")
def recommendations(description: str = Query(..., min_length=1, max_length=300), unit: str = Query(..., min_length=1, max_length=16),
                    customer_id: str = Query(..., min_length=1, max_length=40), quantity: int = 1, p: Principal = Depends(auth)):
    if not 0 < quantity <= 1_000_000:
        raise HTTPException(422, "Invalid quantity")
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        products = s.catalog(session, tid)
        customer = s.customer_dict(s.get_customer(session, tid, customer_id))
        policy = s.pricing_policy(session, tid)
    found = hybrid_search(description, unit, products, make_semantic(products, session_scope, tid), limit=5)
    result = []
    for candidate in found["candidates"]:
        prod = candidate["product"]
        result.append(dict(sku=prod["id"], name=prod["name"], score=candidate["score"], method=candidate["method"], available=prod["stock"] >= quantity,
                           stock=prod["stock"], estimate=price(prod, quantity, customer, policy), verified=candidate["compatibility"]["verified"],
                           explanation=candidate["explanation"], requires_specification_review=not candidate["compatibility"]["verified"]))
    return s.visible({"recommendations": result, "rejected": found["rejected"], "decision": found["decision"], "reason": found["reason"],
                      "corrections": found["corrections"], "warning": "Suggestions are not approved substitutes or binding quotations"}, can_view_cost(p))


@router.get("/guidance/{sku}")
def guidance(sku: str = Sku(), p: Principal = Depends(auth)):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        product = s.get_product(session, tid, sku)
        policy = s.pricing_policy(session, tid)
        # Only same-category, same-unit products are offered, and only as candidates needing review.
        stmt = select(m.Product).where(m.Product.tenant_id == tid, m.Product.unit == product.unit, m.Product.id != product.id, m.Product.active.is_(True))
        if product.category_id is not None:
            stmt = stmt.where(m.Product.category_id == product.category_id)
        alternatives = [s.product_dict(x) for x in session.scalars(stmt.order_by(m.Product.sku).limit(10)).unique()]
        recommended = cost_plus(product.cost_cents, policy.target_margin)
        return s.visible(dict(product=s.product_dict(product), recommended_unit_price=recommended, alternatives=alternatives,
                              warning="Alternatives require specification verification"), can_view_cost(p))
