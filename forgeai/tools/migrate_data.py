"""Data migration utility.

  legacy  Import a prototype database (tables of `(tenant, id, data JSON)`) into the relational schema.
          python -m forgeai.tools.migrate_data legacy --source forge.db --target postgresql://user:pass@host/db
  copy    Copy every table from one relational ForgeAI database to another (e.g. SQLite -> PostgreSQL).
          python -m forgeai.tools.migrate_data copy --source sqlite:///forgeai.db --target postgresql://...

The target schema is created/upgraded with Alembic first. Both modes run in a single target
transaction: on any error nothing is written. `copy` requires an empty target.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone

from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai.bootstrap import migrate
from forgeai.config import Settings
from forgeai.db import Base
from forgeai.pricing import PricingPolicy


def normalize_url(url: str) -> str:
    if "://" not in url:
        return f"sqlite:///{url}"
    return Settings(database_url=url).sqlalchemy_url


def _ts(value) -> datetime:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    return datetime.now(timezone.utc)


def import_legacy(source_path: str, target_url: str) -> dict[str, int]:
    src = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def rows(table: str):
        if table not in tables:
            return []
        return [(t, i, json.loads(d)) for t, i, d in src.execute(f"SELECT tenant, id, data FROM {table}")]  # noqa: S608 (fixed names)

    target = normalize_url(target_url)
    migrate(target)
    engine = create_engine(target)
    counts: dict[str, int] = {}
    with Session(engine) as session, session.begin():
        tenants: dict[str, int] = {}

        def tenant(slug: str) -> int:
            if slug not in tenants:
                t = session.scalar(select(m.Tenant).where(m.Tenant.slug == slug))
                if t is None:
                    t = m.Tenant(slug=slug, name=slug.title())
                    session.add(t)
                    session.flush()
                tenants[slug] = t.id
            return tenants[slug]

        products: dict[tuple[str, str], int] = {}
        for slug, sku, d in rows("products"):
            tid = tenant(slug)
            p = m.Product(tenant_id=tid, sku=sku, name=d["name"], unit=d["unit"], cost_cents=int(d["cost"]), specs={})
            session.add(p)
            session.flush()
            session.add(m.Inventory(product_id=p.id, tenant_id=tid, on_hand=int(d.get("stock", 0))))
            products[(slug, sku)] = p.id
        counts["products"] = len(products)

        tier_ids: dict[tuple[int, int], int] = {}
        customers: dict[tuple[str, str], int] = {}
        for slug, code, d in rows("customers"):
            tid = tenant(slug)
            pct = int(d.get("discount", 0))
            if (tid, pct) not in tier_ids:
                tier = m.DiscountTier(tenant_id=tid, name=f"Legacy {pct}%", percent=pct)
                session.add(tier)
                session.flush()
                tier_ids[(tid, pct)] = tier.id
            c = m.Customer(tenant_id=tid, code=code, name=d["name"], discount_tier_id=tier_ids[(tid, pct)])
            session.add(c)
            session.flush()
            customers[(slug, code)] = c.id
            for sku, cents in (d.get("contract") or {}).items():
                if (slug, sku) in products:
                    session.add(m.Contract(tenant_id=tid, customer_id=c.id, product_id=products[(slug, sku)], unit_price_cents=int(cents), reference="legacy"))
        counts["customers"] = len(customers)

        for slug, key, d in rows("settings"):
            if key == "pricing":
                from forgeai import services as svc

                svc.save_pricing_policy(session, tenant(slug), PricingPolicy.model_validate(d), "legacy-import", "imported from legacy database")

        inbox = {(t, i): d for t, i, d in rows("inbox")}
        n_quotes = 0
        for slug, qid, d in rows("quotes"):
            tid = tenant(slug)
            cid = customers.get((slug, d["customer"]))
            if cid is None:
                continue
            req = inbox.get((slug, qid), {})
            from forgeai.workflow import content_hash

            session.add(m.Rfq(id=qid, tenant_id=tid, customer_id=cid, source_id=req.get("source_id", f"legacy-{qid}"), channel="legacy",
                              text=d.get("text", ""), content_hash=content_hash(d.get("text", "")), created_at=_ts(d.get("created_at"))))
            q = m.Quote(id=qid, tenant_id=tid, rfq_id=qid, customer_id=cid, status=d["status"], total_cents=int(d.get("total", 0)),
                        cost_cents=int(d.get("cost", 0)), issues=d.get("issues", []), extraction_mode=d.get("extraction_mode"),
                        extracted_lines=d.get("extracted_lines", []), agent_trace=[], created_at=_ts(d.get("created_at")), created_by="legacy-import")
            session.add(q)
            session.flush()
            for n, item in enumerate(d.get("items", []), start=1):
                pid = products.get((slug, item["sku"]))
                if pid is None:
                    continue
                session.add(m.QuoteLine(tenant_id=tid, quote_id=qid, line_no=n, product_id=pid, sku=item["sku"], name=item["name"],
                                        quantity=int(item["quantity"]), unit=item["unit"], unit_price_cents=round(item["total"] / item["quantity"]),
                                        total_cents=int(item["total"]), cost_cents=int(item["cost"]), margin_bp=int(round(item["margin"] * 100)),
                                        pricing=item.get("pricing", {})))
            n_quotes += 1
        counts["quotes"] = n_quotes
        session.flush()

        quote_customer = dict(session.execute(select(m.Quote.id, m.Quote.customer_id)).all())
        n_orders = 0
        for slug, oid, d in rows("orders"):
            qid = d.get("quote_id", oid)
            if qid not in quote_customer:
                continue
            session.add(m.Order(id=oid[:32], tenant_id=tenant(slug), quote_id=qid, customer_id=quote_customer[qid], total_cents=int(d["total"]),
                                status=d.get("status", "reserved"), idempotency_key=f"order:{qid}", created_at=_ts(d.get("created_at"))))
            n_orders += 1
        counts["orders"] = n_orders

        n_out = 0
        for slug, oid, d in rows("outbox"):
            msg = d.get("message") or {}
            session.add(m.OutboxMessage(id=oid[:32], tenant_id=tenant(slug), quote_id=oid if oid in quote_customer else None,
                                        customer_id=quote_customer.get(oid), subject=msg.get("subject", "Quotation"), body=msg.get("body", ""),
                                        status="simulated", delivery=d.get("delivery", "simulated"), idempotency_key=f"legacy-outbox:{slug}:{oid}",
                                        created_at=_ts(d.get("created_at"))))
            n_out += 1
        counts["outbox"] = n_out

        n_audit = 0
        for slug, _aid, d in rows("audit"):
            session.add(m.AuditLog(tenant_id=tenant(slug), action=d.get("action", "unknown"), entity_id=d.get("record"), actor=d.get("actor"),
                                   details={"legacy": True}, created_at=_ts(d.get("created_at"))))
            n_audit += 1
        counts["audit"] = n_audit
    engine.dispose()
    src.close()
    return counts


def copy_database(source_url: str, target_url: str) -> dict[str, int]:
    source, target = normalize_url(source_url), normalize_url(target_url)
    migrate(target)
    src_engine, dst_engine = create_engine(source), create_engine(target)
    counts: dict[str, int] = {}
    src_tables = set(inspect(src_engine).get_table_names())
    with src_engine.connect() as src, dst_engine.begin() as dst:
        for table in Base.metadata.sorted_tables:
            if dst.execute(select(func.count()).select_from(table)).scalar():
                raise SystemExit(f"Target table {table.name} is not empty; refusing to copy")
        for table in Base.metadata.sorted_tables:
            if table.name not in src_tables:
                continue
            batch, total = [], 0
            for row in src.execute(select(table)).mappings():
                batch.append(dict(row))
                if len(batch) >= 1000:
                    dst.execute(table.insert(), batch)
                    total += len(batch)
                    batch = []
            if batch:
                dst.execute(table.insert(), batch)
                total += len(batch)
            counts[table.name] = total
        if dst.dialect.name == "postgresql":
            # Move identity sequences past the copied ids.
            for table in Base.metadata.sorted_tables:
                pk = list(table.primary_key.columns)
                if len(pk) == 1 and pk[0].type.python_type is int and pk[0].autoincrement in (True, "auto"):
                    dst.execute(text(f"SELECT setval(pg_get_serial_sequence('{table.name}', '{pk[0].name}'), "
                                     f"COALESCE((SELECT MAX({pk[0].name}) FROM {table.name}), 0) + 1, false)"))
    src_engine.dispose()
    dst_engine.dispose()
    return counts


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)
    legacy = sub.add_parser("legacy")
    legacy.add_argument("--source", required=True, help="Path to the prototype SQLite file")
    legacy.add_argument("--target", required=True, help="Target database URL or SQLite path")
    copy = sub.add_parser("copy")
    copy.add_argument("--source", required=True)
    copy.add_argument("--target", required=True)
    args = parser.parse_args(argv)
    counts = import_legacy(args.source, args.target) if args.mode == "legacy" else copy_database(args.source, args.target)
    json.dump(counts, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
