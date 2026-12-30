"""Sync, push and reconciliation jobs between ForgeAI and the configured ERP/CRM.

Jobs (each recorded as an ``IntegrationRun``):

* ``erp/items``     pull the item master incrementally (cursor = last ``updated_at``); costs go through
                    ``apply_cost_change`` so open quotes are flagged
* ``erp/stock``     set local available stock = ERP available − quantities of local orders not yet pushed to the ERP
* ``erp/orders``    push local orders with an ``Idempotency-Key`` (``forgeai-order-<id>``), so retries never duplicate
* ``erp/order_status`` apply ERP shipment and delivery events (with the ERP's timestamps) to linked orders;
                    delivery is when revenue is recognized
* ``crm/accounts``  pull accounts and contacts incrementally (cursor over ``modified_at``)
* ``crm/activities`` log an ``order_placed`` activity per order (idempotent)
* ``all/reconcile`` read-only comparison of both systems with ForgeAI; returns a drift report

Every job is safe to re-run: upserts are keyed by SKU, customer code or contact email, and pushes are idempotent.
CLI: ``python -m forgeai.integrations.sync --system all [--every 300]``.
"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import func, select

from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.db import is_postgres, session_scope
from forgeai.integrations.adapters import adapter, integration_tenant
from forgeai.integrations.resilience import IntegrationError

log = logging.getLogger("forgeai.integrations")
JOBS = {"erp": ("items", "stock", "orders", "order_status"), "crm": ("accounts", "activities")}
SAMPLE = 25
ACTOR = "integration-sync"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cursor(session, tid: int, system: str, job: str) -> m.IntegrationCursor:
    row = session.get(m.IntegrationCursor, (tid, system, job))
    if row is None:
        row = m.IntegrationCursor(tenant_id=tid, system=system, job=job)
        session.add(row)
    return row


# ---------------------------------------------------------------- ERP

def sync_items(tid: int, erp, full: bool = False) -> dict[str, Any]:
    with session_scope() as session:
        since = None if full else _cursor(session, tid, "erp", "items").cursor
    items = list(erp.items(since))  # network first; no DB locks held during I/O
    stats = {"received": len(items), "created": 0, "updated": 0, "unchanged": 0, "cost_changes": 0, "flagged_quotes": 0}
    if not items:
        return stats
    with session_scope() as session:
        cats = {c.name: c.id for c in session.scalars(select(m.ProductCategory).where(m.ProductCategory.tenant_id == tid))}
        for item in items:
            product = session.scalar(select(m.Product).where(m.Product.tenant_id == tid, m.Product.sku == item["sku"]))
            category_id = None
            if item.get("category"):
                if item["category"] not in cats:
                    cat = m.ProductCategory(tenant_id=tid, name=item["category"])
                    session.add(cat)
                    session.flush()
                    cats[item["category"]] = cat.id
                category_id = cats[item["category"]]
            if product is None:
                product = m.Product(tenant_id=tid, sku=item["sku"], name=item["name"], unit=item["unit"], cost_cents=item["cost_cents"],
                                    list_price_cents=item["list_price_cents"], category_id=category_id, specs=item["specs"],
                                    active=item["active"], description=f"{item['name']}. Unit of measure: {item['unit']}.")
                session.add(product)
                session.flush()
                session.add(m.Inventory(product_id=product.id, tenant_id=tid, on_hand=0, reserved=0))
                session.add(m.PriceHistory(tenant_id=tid, product_id=product.id, cost_cents=item["cost_cents"], changed_by=ACTOR, source="erp_sync"))
                stats["created"] += 1
                continue
            changed = False
            for attr, key in (("name", "name"), ("unit", "unit"), ("list_price_cents", "list_price_cents"), ("specs", "specs"), ("active", "active")):
                if getattr(product, attr) != item[key]:
                    setattr(product, attr, item[key])
                    changed = True
            if category_id and product.category_id != category_id:
                product.category_id, changed = category_id, True
            if product.cost_cents != item["cost_cents"]:
                stats["flagged_quotes"] += len(s.apply_cost_change(session, tid, product, item["cost_cents"], ACTOR, "system", source="erp_sync"))
                stats["cost_changes"] += 1
                changed = True
            stats["updated" if changed else "unchanged"] += 1
        cursor = _cursor(session, tid, "erp", "items")
        cursor.cursor = max([i["updated_at"] for i in items] + ([cursor.cursor] if cursor.cursor and not full else []))
        cursor.last_success_at = _now()
    if stats["created"] or stats["updated"]:
        _reindex(tid)
    return stats


def _reindex(tid: int) -> None:
    try:
        from forgeai.embeddings import index_tenant

        with session_scope() as session:
            index_tenant(session, tid)
    except Exception as exc:  # search falls back to lexical signals
        log.warning("embedding refresh after sync skipped: %s", type(exc).__name__)


def unpushed_quantities(session, tid: int) -> dict[int, int]:
    """Quantities of local orders the ERP doesn't know about yet (deducted locally, not yet allocated in the ERP)."""
    rows = session.execute(select(m.QuoteLine.product_id, func.sum(m.QuoteLine.quantity))
                           .join(m.Order, m.Order.quote_id == m.QuoteLine.quote_id)
                           .where(m.Order.tenant_id == tid, m.Order.external_ref.is_(None), m.Order.status != "cancelled")
                           .group_by(m.QuoteLine.product_id)).all()
    return {pid: int(q) for pid, q in rows}


def expected_stock(session, tid: int, erp_stock: dict[str, dict[str, int]]) -> dict[str, tuple[m.Inventory, int]]:
    pending = unpushed_quantities(session, tid)
    products = dict(session.execute(select(m.Product.sku, m.Product.id).where(m.Product.tenant_id == tid, m.Product.sku.in_(list(erp_stock)))).all())
    stmt = select(m.Inventory).where(m.Inventory.tenant_id == tid, m.Inventory.product_id.in_(list(products.values()))).order_by(m.Inventory.product_id)
    if is_postgres(session):
        stmt = stmt.with_for_update()  # same lock order as order reservation
    inventory = {inv.product_id: inv for inv in session.scalars(stmt)}
    out = {}
    for sku, pid in products.items():
        if pid in inventory:
            out[sku] = (inventory[pid], max(0, erp_stock[sku]["available"] - pending.get(pid, 0)))
    return out


def sync_stock(tid: int, erp) -> dict[str, Any]:
    erp_stock = erp.stock()
    stats = {"received": len(erp_stock), "updated": 0, "unchanged": 0, "unknown_skus": 0}
    with session_scope() as session:
        expected = expected_stock(session, tid, erp_stock)
        stats["unknown_skus"] = len(set(erp_stock) - set(expected))
        for inv, value in expected.values():
            if inv.on_hand != value:
                inv.on_hand, inv.version = value, inv.version + 1
                stats["updated"] += 1
            else:
                stats["unchanged"] += 1
        _cursor(session, tid, "erp", "stock").last_success_at = _now()
    return stats


def _order_payload(session, order: m.Order) -> dict[str, Any]:
    quote = session.get(m.Quote, order.quote_id)
    return {"id": order.id, "number": order.number, "customer": quote.customer.code, "total_cents": order.total_cents,
            "lines": [{"sku": x.sku, "quantity": x.quantity, "unit_price_cents": x.unit_price_cents} for x in quote.lines]}


def push_orders(tid: int, erp, limit: int = 200) -> dict[str, Any]:
    with session_scope() as session:
        pending = [(o.id, _order_payload(session, o)) for o in session.scalars(
            select(m.Order).where(m.Order.tenant_id == tid, m.Order.external_ref.is_(None), m.Order.status != "cancelled")
            .order_by(m.Order.created_at).limit(limit))]
    stats: dict[str, Any] = {"pending": len(pending), "pushed": 0, "replayed": 0, "rejected": 0, "errors": []}
    for order_id, payload in pending:
        try:
            result = erp.create_sales_order(payload, idempotency_key=f"forgeai-order-{order_id}")
        except IntegrationError as exc:
            if exc.kind == "rejected":  # permanent for this order (e.g. unknown item in the ERP); others continue
                stats["rejected"] += 1
                stats["errors"].append({"order": payload["number"], "error": exc.message})
                continue
            raise  # outage: stop; the next run resumes (same idempotency keys)
        with session_scope() as session:
            order = session.get(m.Order, order_id)
            if order.external_ref is None:
                order.external_ref, order.erp_synced_at = result["number"], _now()
                s.audit(session, tid, "erp_order_push", order.id, ACTOR, "system", "order", {"erp_order": result["number"], "replayed": result["replayed"]})
        stats["replayed" if result["replayed"] else "pushed"] += 1
    return stats


def sync_order_status(tid: int, erp) -> dict[str, Any]:
    from forgeai import orders as order_ops

    events = [o for o in erp.orders() if o.get("status") in ("shipped", "delivered")]
    stats: dict[str, Any] = {"received": len(events), "shipped": 0, "delivered": 0, "unchanged": 0, "unknown": 0, "rejected": 0, "errors": []}
    for event in events:
        with session_scope() as session:
            order = session.scalar(select(m.Order).where(m.Order.tenant_id == tid, m.Order.id == event["external_ref"]))
            if order is None:
                stats["unknown"] += 1
                continue
            try:
                changed = False
                if event.get("shipped_at") and order.status == "reserved":
                    changed |= order_ops.transition(session, tid, order.id, "ship", ACTOR, "system", at=_parse(event["shipped_at"]))["changed"]
                    stats["shipped"] += 1
                if event["status"] == "delivered" and order.status != "delivered":
                    changed |= order_ops.transition(session, tid, order.id, "deliver", ACTOR, "system", at=_parse(event["delivered_at"]))["changed"]
                    stats["delivered"] += 1
                if not changed:
                    stats["unchanged"] += 1
            except order_ops.OrderTransitionError as exc:  # e.g. cancelled locally: report, never force
                session.rollback()
                stats["rejected"] += 1
                stats["errors"].append({"order": order.number, "error": str(exc)})
    with session_scope() as session:
        _cursor(session, tid, "erp", "order_status").last_success_at = _now()
    return stats


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- CRM

def sync_accounts(tid: int, crm, full: bool = False) -> dict[str, Any]:
    with session_scope() as session:
        since = None if full else _cursor(session, tid, "crm", "accounts").cursor
    accounts = list(crm.accounts(since))
    stats: dict[str, Any] = {"received": len(accounts), "created": 0, "updated": 0, "unchanged": 0, "contacts_added": 0, "warnings": []}
    if not accounts:
        return stats
    with session_scope() as session:
        tiers = dict(session.execute(select(m.DiscountTier.name, m.DiscountTier.id).where(m.DiscountTier.tenant_id == tid)).all())
        for a in accounts:
            c = session.scalar(select(m.Customer).where(m.Customer.tenant_id == tid, m.Customer.code == a["code"]))
            tier_id = tiers.get(a["tier"]) if a.get("tier") else None
            if a.get("tier") and tier_id is None:
                stats["warnings"].append(f"{a['code']}: unknown tier {a['tier']!r}; tier left unchanged")
            fields = {"name": a["name"], "email": a["email"], "email_domain": a["domain"], "segment": a["segment"], "region": a["region"],
                      "active": a["active"], "crm_id": a["crm_id"]}
            if c is None:
                c = m.Customer(tenant_id=tid, code=a["code"], discount_tier_id=tier_id, **fields)
                session.add(c)
                session.flush()
                stats["created"] += 1
            else:
                changed = False
                for k, v in fields.items():
                    if getattr(c, k) != v:
                        setattr(c, k, v)
                        changed = True
                if tier_id and c.discount_tier_id != tier_id:
                    c.discount_tier_id, changed = tier_id, True
                stats["updated" if changed else "unchanged"] += 1
            known = {x.email.lower() for x in c.contacts}
            for contact in a["contacts"]:
                if contact["email"].lower() not in known:
                    session.add(m.Contact(tenant_id=tid, customer_id=c.id, name=contact["name"], email=contact["email"], role=contact.get("role")))
                    stats["contacts_added"] += 1
        cursor = _cursor(session, tid, "crm", "accounts")
        cursor.cursor = max([a["modified_at"] for a in accounts] + ([cursor.cursor] if cursor.cursor and not full else []))
        cursor.last_success_at = _now()
    return stats


def push_activities(tid: int, crm, limit: int = 200) -> dict[str, Any]:
    with session_scope() as session:
        pending = [(o.id, o.number, o.total_cents, o.customer_id) for o in session.scalars(
            select(m.Order).where(m.Order.tenant_id == tid, m.Order.crm_synced_at.is_(None)).order_by(m.Order.created_at).limit(limit))]
        codes = dict(session.execute(select(m.Customer.id, m.Customer.code).where(m.Customer.tenant_id == tid)).all())
    stats: dict[str, Any] = {"pending": len(pending), "logged": 0, "replayed": 0, "rejected": 0, "errors": []}
    for order_id, number, total, customer_id in pending:
        try:
            result = crm.log_activity(codes[customer_id], "order_placed", f"Order {number} placed via ForgeAI", number, total,
                                      idempotency_key=f"forgeai-order-activity-{order_id}")
        except IntegrationError as exc:
            if exc.kind == "rejected":
                stats["rejected"] += 1
                stats["errors"].append({"order": number, "error": exc.message})
                continue
            raise
        with session_scope() as session:
            session.get(m.Order, order_id).crm_synced_at = _now()
        stats["replayed" if result.get("replayed") else "logged"] += 1
    return stats


# ---------------------------------------------------------------- reconciliation

def reconcile(tid: int, erp, crm) -> dict[str, Any]:
    """Read-only drift report. Each section lists counts and up to SAMPLE examples."""
    report: dict[str, Any] = {"generated_at": _now().isoformat()}

    def section(rows: list) -> dict[str, Any]:
        return {"count": len(rows), "sample": rows[:SAMPLE]}

    if erp is not None:
        items = {i["sku"]: i for i in erp.items()}
        erp_stock = erp.stock()
        erp_orders = erp.orders()
        with session_scope() as session:
            local = {p.sku: p for p in session.scalars(select(m.Product).where(m.Product.tenant_id == tid))}
            expected = expected_stock(session, tid, erp_stock)
            orders = list(session.scalars(select(m.Order).where(m.Order.tenant_id == tid)))
            by_id = {o.id: o for o in orders}
            report["erp"] = {
                "items_missing_in_forgeai": section(sorted(k for k, v in items.items() if v["active"] and k not in local)),
                "products_not_in_erp": section(sorted(k for k, p in local.items() if p.active and k not in items)),
                "cost_mismatch": section([{"sku": k, "forgeai": local[k].cost_cents, "erp": v["cost_cents"]}
                                          for k, v in sorted(items.items()) if k in local and local[k].cost_cents != v["cost_cents"]]),
                "list_price_mismatch": section([{"sku": k, "forgeai": local[k].list_price_cents, "erp": v["list_price_cents"]}
                                                for k, v in sorted(items.items()) if k in local and local[k].list_price_cents != v["list_price_cents"]]),
                "stock_mismatch": section([{"sku": k, "forgeai": inv.on_hand, "expected": value}
                                           for k, (inv, value) in sorted(expected.items()) if inv.on_hand != value]),
                "orders_not_pushed": section(sorted(o.number or o.id for o in orders if o.external_ref is None and o.status != "cancelled")),
                "erp_orders_unknown_to_forgeai": section(sorted(o["number"] for o in erp_orders if o["external_ref"] not in by_id)),
                "order_total_mismatch": section([{"order": by_id[o["external_ref"]].number, "forgeai": by_id[o["external_ref"]].total_cents,
                                                  "erp": o["total_cents"]} for o in erp_orders
                                                 if o["external_ref"] in by_id and by_id[o["external_ref"]].total_cents != o["total_cents"]]),
                "order_link_mismatch": section([{"order": by_id[o["external_ref"]].number, "forgeai_ref": by_id[o["external_ref"]].external_ref,
                                                 "erp_order": o["number"]} for o in erp_orders
                                                if o["external_ref"] in by_id and by_id[o["external_ref"]].external_ref not in (None, o["number"])]),
            }
    if crm is not None:
        accounts = {a["code"]: a for a in crm.accounts()}
        with session_scope() as session:
            local_c = {c.code: c for c in session.scalars(select(m.Customer).where(m.Customer.tenant_id == tid))}
            report["crm"] = {
                "accounts_missing_in_forgeai": section(sorted(k for k, a in accounts.items() if a["active"] and k not in local_c)),
                "customers_not_in_crm": section(sorted(k for k, c in local_c.items() if c.active and k not in accounts)),
                "field_mismatch": section([{"code": k, "field": f, "forgeai": getattr(local_c[k], f), "crm": a[f]}
                                           for k, a in sorted(accounts.items()) if k in local_c
                                           for f in ("name", "email") if getattr(local_c[k], f) != a[f]]),
            }
    report["drift"] = sum(v["count"] for sys in ("erp", "crm") for v in report.get(sys, {}).values())
    return report


# ---------------------------------------------------------------- runner

def _record(tid: int, system: str, job: str, actor: str | None, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    rid = s.uid()
    with session_scope() as session:
        session.add(m.IntegrationRun(id=rid, tenant_id=tid, system=system, job=job, status="running", triggered_by=actor))
    started = time.perf_counter()
    status, error, stats = "succeeded", None, {}
    try:
        stats = fn()
        if stats.get("rejected"):
            status = "partial"
    except IntegrationError as exc:
        status, error = "failed", exc.message
        stats = {"error": exc.as_dict()}
    except Exception as exc:  # unexpected: recorded, never leaks secrets (messages come from our own code paths)
        log.exception("integration job %s/%s failed", system, job)
        status, error = "failed", f"{type(exc).__name__}: {exc}"[:500]
    with session_scope() as session:
        run = session.get(m.IntegrationRun, rid)
        run.status, run.error, run.finished_at = status, error, _now()
        run.stats = {**stats, "duration_ms": round((time.perf_counter() - started) * 1000, 1)}
        cache.bump(tid)
        return run_dict(run)


def run_dict(r: m.IntegrationRun) -> dict[str, Any]:
    return {"id": r.id, "system": r.system, "job": r.job, "status": r.status, "stats": r.stats, "error": r.error,
            "triggered_by": r.triggered_by, "started_at": s.ts(r.started_at), "finished_at": s.ts(r.finished_at)}


def run(system: str = "all", jobs: list[str] | None = None, actor: str | None = ACTOR, full: bool = False) -> list[dict[str, Any]]:
    """Run sync jobs for each configured system. A failed job stops later jobs of the same system (they depend on it).

    ``full`` ignores the incremental cursors (use after a source-system restore, or when reconciliation reports drift).
    """
    results = []
    for name in (("erp", "crm") if system == "all" else (system,)):
        client = adapter(name)
        if client is None:
            continue
        with session_scope() as session:
            tid = s.tenant_id(session, integration_tenant(name))
        handlers = {"items": sync_items, "stock": sync_stock, "orders": push_orders, "order_status": sync_order_status,
                    "accounts": sync_accounts, "activities": push_activities}
        for job in JOBS[name]:
            if jobs and job not in jobs:
                continue
            fn = (lambda h=handlers[job]: h(tid, client, full=True)) if full and job in ("items", "accounts") else (lambda h=handlers[job]: h(tid, client))
            result = _record(tid, name, f"{job}:full" if full and job in ("items", "accounts") else job, actor, fn)
            results.append(result)
            if result["status"] == "failed":
                break
    return results


def run_reconcile(actor: str | None = ACTOR) -> dict[str, Any]:
    erp, crm = adapter("erp"), adapter("crm")
    if erp is None and crm is None:
        raise IntegrationError("integrations", "not_configured", "no external systems configured")
    with session_scope() as session:
        tid = s.tenant_id(session, integration_tenant("erp" if erp else "crm"))
    return _record(tid, "all", "reconcile", actor, lambda: reconcile(tid, erp, crm))


def main() -> None:  # pragma: no cover - CLI
    parser = argparse.ArgumentParser(description="ForgeAI ERP/CRM sync")
    parser.add_argument("--system", choices=("all", "erp", "crm"), default="all")
    parser.add_argument("--every", type=int, default=0, help="repeat every N seconds (0 = once)")
    parser.add_argument("--reconcile", action="store_true")
    parser.add_argument("--full", action="store_true", help="ignore incremental cursors")
    args = parser.parse_args()
    from forgeai.observability.logs import configure_logging
    from forgeai.observability.tracing import setup_tracing

    configure_logging()
    setup_tracing("forgeai-sync")
    from forgeai.api.deps import ensure_ready

    ensure_ready()
    while True:
        for r in run(args.system, full=args.full):
            log.info("%s/%s %s %s", r["system"], r["job"], r["status"], r["stats"])
        if args.reconcile:
            r = run_reconcile()
            log.info("reconcile %s drift=%s", r["status"], r["stats"].get("drift"))
        if not args.every:
            return
        time.sleep(args.every)


if __name__ == "__main__":  # pragma: no cover
    main()
