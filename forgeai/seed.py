"""Reproducible synthetic seed data. All companies, people and emails are fictional (.example domains).

Profiles:
  minimal  the original prototype data set: 2 tenants x (5 products, 3 customers). Used by tests.
  demo     minimal + a realistic catalog (300+ products), 30+ accounts, contracts, discount tiers,
           inventory levels, historical quotations, orders and outbox messages across 3 tenants.

Usage: python -m forgeai.seed --profile demo
"""
from __future__ import annotations

import argparse
import hashlib
import random
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai.db import session_scope
from forgeai.pricing import PricingPolicy, price

SEED = 20261228

TIERS = [("Standard", 0), ("Bronze", 5), ("Silver", 10), ("Gold", 15), ("Platinum", 20)]
# Demo profile volume breaks (the minimal profile keeps the legacy single 1,000-unit break used by tests).
DEMO_VOLUME_TIERS = [(100, "2"), (500, "3.5"), (1000, "5"), (5000, "7.5")]

ORIGINAL_PRODUCTS = [
    ("SKU-001", "Sodium chloride industrial grade", "kg", 120, "Chemicals", {"grade": "industrial"}),
    ("SKU-002", "Ethanol 99%", "L", 240, "Solvents", {"concentration_pct": 99}),
    ("SKU-003", "Steel sheet 304", "kg", 450, "Metals", {"material": "304"}),
    ("SKU-004", "Acetone technical grade", "L", 180, "Solvents", {"grade": "technical"}),
    ("SKU-005", "Copper wire", "m", 320, "Electrical", {"material": "copper"}),
]
ORIGINAL_CUSTOMERS = [
    ("C1", "Acme Manufacturing", "Bronze", "OEM", "Midwest"),
    ("C2", "Midwest Chemicals", "Silver", "Distributor", "Midwest"),
    ("C3", "Globex Industries", "Gold", "OEM", "Northeast"),
]

TENANTS = {
    "demo": ("Demo Industrial Supply", 315, 30, 160),
    "other": ("Other Tenant Distribution", 60, 8, 25),
    "harbor": ("Harbor Fabrication Supply", 80, 10, 30),
}


def _catalog_templates():
    """Yield (category, name, unit, cost_range_cents, specs) for the generated catalog."""
    chem_bases = ["Potassium hydroxide", "Citric acid", "Sodium bicarbonate", "Calcium carbonate", "Sodium hydroxide", "Magnesium sulfate",
                  "Sodium carbonate", "Ammonium sulfate", "Zinc oxide", "Titanium dioxide", "Calcium chloride", "Sodium sulfate",
                  "Potassium chloride", "Boric acid", "Sodium chloride"]
    for base in chem_bases:
        for grade in ["technical grade", "industrial grade", "food grade", "reagent grade", "USP grade"]:
            yield "Chemicals", f"{base} {grade}", "kg", (80, 900), {"grade": grade.split()[0].lower()}
    for base in ["Steel sheet 304", "Steel sheet 316", "Aluminum sheet 6061", "Galvanized steel sheet", "Brass sheet C260", "Aluminum sheet 5052"]:
        for t in ["1mm", "1.5mm", "2mm", "3mm", "5mm"]:
            yield "Metals", f"{base} {t}", "kg", (300, 1400), {"thickness_mm": float(t[:-2]), "material": base.split()[-1]}
    for base in ["Aluminum round bar 6061", "Steel round bar 1045", "Stainless round bar 304", "Brass round bar C360"]:
        for d in ["10mm", "20mm", "25mm", "40mm", "50mm"]:
            yield "Metals", f"{base} {d}", "kg", (350, 1600), {"diameter_mm": float(d[:-2]), "material": base.split()[-1]}
    for base in ["Copper wire", "Aluminum wire", "Tinned copper wire", "Power cable 3-core", "Control cable 12-core", "Welding cable"]:
        for g in ["1.5mm2", "2.5mm2", "4mm2", "6mm2", "10mm2"]:
            yield "Electrical", f"{base} {g}", "m", (40, 1200), {"cross_section_mm2": float(g[:-3])}
    for base in ["Hex bolt M8", "Hex bolt M10", "Hex bolt M12", "Hex nut M8", "Hex nut M10", "Hex nut M12", "Flat washer M10", "Socket cap screw M6",
                 "Anchor bolt M12", "Threaded rod M10"]:
        for mat in ["zinc plated", "stainless 304", "stainless 316", "hot-dip galvanized"]:
            yield "Fasteners", f"{base} {mat}", "pcs", (5, 260), {"thread": base.split()[-1], "finish": mat}
    for base in ["HDPE pellets", "LDPE pellets", "PVC resin", "Polypropylene pellets", "Nylon 6 pellets", "ABS pellets", "Polycarbonate pellets", "PET flakes"]:
        for v in ["natural", "black", "UV stabilized", "food contact"]:
            yield "Polymers", f"{base} {v}", "kg", (110, 600), {"variant": v}
    for base in ["Hydraulic oil ISO 32", "Hydraulic oil ISO 46", "Hydraulic oil ISO 68", "Gear oil 80W-90", "Compressor oil ISO 100",
                 "Cutting fluid semi-synthetic", "Turbine oil ISO 32", "Way oil ISO 68", "Heat transfer fluid", "Food grade lubricant H1"]:
        for pack in ["bulk", "drum"]:
            yield "Lubricants", f"{base} {pack}", "L", (250, 1500), {"packaging": pack}
    for base in ["Nitrile gloves", "Cut-resistant gloves", "Safety goggles", "Hearing protection earmuffs", "Hard hat", "High-visibility vest"]:
        for size in ["S", "M", "L", "XL"]:
            yield "Safety", f"{base} size {size}", "pcs", (150, 4500), {"size": size}
    for base in ["PVC pipe schedule 40", "HDPE pipe PE100", "Carbon steel pipe schedule 40", "Copper tube type L"]:
        for d in ["15mm", "25mm", "32mm", "50mm", "80mm", "100mm"]:
            yield "Piping", f"{base} {d}", "m", (180, 6000), {"diameter_mm": float(d[:-2])}
    for base in ["EPDM gasket", "Viton O-ring", "PTFE gasket", "Spiral wound gasket", "Nitrile O-ring"]:
        for d in ["DN25", "DN50", "DN80", "DN100"]:
            yield "Seals", f"{base} {d}", "pcs", (60, 3500), {"size": d}


CUSTOMER_PREFIX = ["Apex", "Summit", "Granite", "Ironclad", "Bluewater", "Redwood", "Keystone", "Pioneer", "Liberty", "Cascade", "Frontier",
                   "Silverline", "Northstar", "Eagle Ridge", "Prairie", "Riverside", "Titan", "Vanguard", "Crescent", "Lakeshore", "Highland",
                   "Sterling", "Meridian", "Pinnacle", "Cobalt", "Evergreen", "Horizon", "Atlas", "Beacon", "Copperline", "Bayview", "Ridgeway"]
CUSTOMER_SUFFIX = ["Fabrication", "Plastics", "Chemical Co.", "Machining", "Industries", "Manufacturing", "Energy Services", "Water Treatment",
                   "Packaging", "Construction", "Foods", "Automation"]
SEGMENTS = ["OEM", "Distributor", "Contractor", "Utility", "Food & Beverage", "Maintenance & Repair"]
REGIONS = ["Midwest", "Northeast", "South", "West", "Pacific Northwest"]
FIRST = ["Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn", "Drew", "Sam", "Robin"]
LAST = ["Rivera", "Chen", "Patel", "Okafor", "Novak", "Schmidt", "Larsen", "Moreau", "Ito", "Silva", "Kowalski", "Haddad"]


def _slug(name: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in name.lower()).strip("-").replace("--", "-")


def _ensure_tenant(session: Session, slug: str, name: str) -> m.Tenant:
    tenant = session.scalar(select(m.Tenant).where(m.Tenant.slug == slug))
    if tenant is None:
        tenant = m.Tenant(slug=slug, name=name)
        session.add(tenant)
        session.flush()
        from forgeai import services as s

        s.save_pricing_policy(session, tenant.id, PricingPolicy(), "seed", "initial policy")
        for tier, pct in TIERS:
            session.add(m.DiscountTier(tenant_id=tenant.id, name=tier, percent=pct))
        session.flush()
    return tenant


def _category(session: Session, tid: int, name: str, cache: dict) -> int:
    key = (tid, name)
    if key not in cache:
        cat = session.scalar(select(m.ProductCategory).where(m.ProductCategory.tenant_id == tid, m.ProductCategory.name == name))
        if cat is None:
            cat = m.ProductCategory(tenant_id=tid, name=name)
            session.add(cat)
            session.flush()
        cache[key] = cat.id
    return cache[key]


def _add_product(session: Session, tid: int, sku: str, name: str, unit: str, cost: int, category_id: int, specs: dict, stock: int) -> m.Product:
    p = m.Product(tenant_id=tid, sku=sku, name=name, unit=unit, cost_cents=cost, category_id=category_id, specs=specs,
                  description=f"{name}. Unit of measure: {unit}.")
    session.add(p)
    session.flush()
    session.add(m.Inventory(product_id=p.id, tenant_id=tid, on_hand=stock, reserved=0))
    session.add(m.PriceHistory(tenant_id=tid, product_id=p.id, cost_cents=cost, changed_by="seed", source="seed"))
    return p


def _tiers(session: Session, tid: int) -> dict[str, int]:
    return dict(session.execute(select(m.DiscountTier.name, m.DiscountTier.id).where(m.DiscountTier.tenant_id == tid)).all())


def seed_minimal(session: Session) -> None:
    for slug, label in (("demo", TENANTS["demo"][0]), ("other", TENANTS["other"][0])):
        tenant = _ensure_tenant(session, slug, label)
        if session.scalar(select(m.Product.id).where(m.Product.tenant_id == tenant.id).limit(1)):
            continue
        cats: dict = {}
        for sku, name, unit, cost, cat, specs in ORIGINAL_PRODUCTS:
            _add_product(session, tenant.id, sku, name, unit, cost, _category(session, tenant.id, cat, cats), specs, 10000)
        tiers = _tiers(session, tenant.id)
        for code, name, tier, segment, region in ORIGINAL_CUSTOMERS:
            domain = f"{_slug(name)}.example"
            c = m.Customer(tenant_id=tenant.id, code=code, name=name, email=f"purchasing@{domain}", email_domain=domain, segment=segment,
                           region=region, discount_tier_id=tiers[tier])
            session.add(c)
            session.flush()
            session.add(m.Contact(tenant_id=tenant.id, customer_id=c.id, name="Purchasing Desk", email=f"purchasing@{domain}", role="Buyer"))


def seed_demo(session: Session) -> None:
    seed_minimal(session)
    rnd = random.Random(SEED)
    templates = list(_catalog_templates())
    originals = {p[1] for p in ORIGINAL_PRODUCTS}
    templates = [t for t in templates if t[1] not in originals]
    for slug, (label, n_products, n_customers, n_quotes) in TENANTS.items():
        tenant = _ensure_tenant(session, slug, label)
        tid = tenant.id
        if session.scalar(select(m.Product.id).where(m.Product.tenant_id == tid, m.Product.sku == "SKU-1001")):
            continue
        from forgeai import services as s
        from forgeai.pricing import VolumeTier, cost_plus

        demo_policy = PricingPolicy(volume_tiers=[VolumeTier(min_quantity=q, discount_percent=d) for q, d in DEMO_VOLUME_TIERS])
        s.save_pricing_policy(session, tid, demo_policy, "seed", "demo volume tiers")
        cats: dict = {}
        chosen = templates[:n_products] if slug == "demo" else rnd.sample(templates, n_products)
        products = []
        for i, (cat, name, unit, (lo, hi), specs) in enumerate(chosen, start=1001):
            roll = rnd.random()
            stock = 0 if roll < 0.07 else rnd.randint(5, 200) if roll < 0.2 else rnd.randint(500, 50000)
            product = _add_product(session, tid, f"SKU-{i}", name, unit, rnd.randint(lo, hi), _category(session, tid, cat, cats), specs, stock)
            if rnd.random() < 0.1:  # some products carry an explicit catalog list price
                product.list_price_cents = cost_plus(product.cost_cents, 36)
            products.append(product)
        tiers = _tiers(session, tid)
        existing_codes = set(session.scalars(select(m.Customer.code).where(m.Customer.tenant_id == tid)))
        names = rnd.sample([f"{a} {b}" for a in CUSTOMER_PREFIX for b in CUSTOMER_SUFFIX], n_customers)
        customers = []
        for n, name in enumerate(names, start=len(existing_codes) + 1):
            code = f"C{n}"
            domain = f"{_slug(name)}.example"
            c = m.Customer(tenant_id=tid, code=code, name=name, email=f"rfq@{domain}", email_domain=domain, segment=rnd.choice(SEGMENTS),
                           region=rnd.choice(REGIONS), discount_tier_id=tiers[rnd.choice([t for t, _ in TIERS])])
            session.add(c)
            session.flush()
            for _ in range(rnd.randint(1, 3)):
                first, last = rnd.choice(FIRST), rnd.choice(LAST)
                session.add(m.Contact(tenant_id=tid, customer_id=c.id, name=f"{first} {last}", email=f"{first}.{last}@{domain}".lower(),
                                      role=rnd.choice(["Buyer", "Procurement Manager", "Plant Engineer", "Maintenance Lead"])))
            customers.append(c)
        today = date.today()
        catalog_products = products + list(session.scalars(select(m.Product).where(m.Product.tenant_id == tid, m.Product.sku.like("SKU-00%"))).unique())
        for c in customers:
            if rnd.random() < 0.45:
                for p in rnd.sample(catalog_products, rnd.randint(2, 6)):
                    margin = rnd.uniform(0.12, 0.35)
                    expired = rnd.random() < 0.1
                    session.add(m.Contract(tenant_id=tid, customer_id=c.id, product_id=p.id, unit_price_cents=max(1, round(p.cost_cents / (1 - margin))),
                                           valid_from=today - timedelta(days=rnd.randint(30, 400)),
                                           valid_to=today - timedelta(days=rnd.randint(1, 30)) if expired else today + timedelta(days=rnd.randint(60, 365)),
                                           reference=f"CT-{rnd.randint(10000, 99999)}"))
        session.flush()
        _seed_history(session, tenant, customers + list(session.scalars(select(m.Customer).where(m.Customer.tenant_id == tid, m.Customer.code.in_(["C1", "C2", "C3"]))).unique()),
                      catalog_products, n_quotes, rnd)


def _seed_history(session: Session, tenant: m.Tenant, customers: list[m.Customer], products: list[m.Product], n: int, rnd: random.Random) -> None:
    from forgeai import services as s

    session.expire_all()
    policy = s.pricing_policy(session, tenant.id)
    snapshot = s.pricing_snapshot(session, tenant.id, policy)
    statuses = ["ordered"] * 30 + ["rejected"] * 14 + ["sent"] * 14 + ["approved"] * 8 + ["review"] * 12 + ["approval"] * 10 + ["clarification"] * 12
    now = datetime.now(timezone.utc)
    for k in range(n):
        customer = session.get(m.Customer, rnd.choice(customers).id)
        cdict = s.customer_dict(customer)
        status = rnd.choice(statuses)
        created = now - timedelta(days=rnd.uniform(1, 180), hours=rnd.uniform(0, 23))
        lines = rnd.sample(products, rnd.randint(1, 4))
        items, text_parts = [], []
        for p in lines:
            qty = rnd.choice([5, 10, 25, 50, 100, 200, 250, 500, 1000, 2000])
            items.append(price(s.product_dict(p), qty, cdict, policy, on=created.date()))
            text_parts.append(f"{qty} {p.unit} of {p.name}")
        issues = []
        if status == "clarification":
            text_parts.append("plus some gaskets for the pump, size to be confirmed")
            issues = ["Unparsed request segment: plus some gaskets for the pump, size to be confirmed"]
        text = "; ".join(text_parts)
        source_id = f"seed-{tenant.slug}-{k:04d}"
        rid = hashlib.sha256(f"{tenant.slug}:{source_id}".encode()).hexdigest()[:24]
        session.add(m.Rfq(id=rid, tenant_id=tenant.id, customer_id=customer.id, source_id=source_id, channel="seed", text=text,
                          content_hash=hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest(), meta={"synthetic": True}, created_at=created))
        total = sum(i["total"] for i in items)
        cost = sum(i["cost"] for i in items)
        q = m.Quote(id=rid, tenant_id=tenant.id, rfq_id=rid, customer_id=customer.id, status=status, number=s.next_number(session, tenant.id, "quote", "Q"),
                    total_cents=total, cost_cents=cost, issues=issues, extraction_mode="deterministic",
                    extracted_lines=[{"description": p.name, "quantity": i["quantity"], "unit": p.unit.lower(), "evidence": f"{i['quantity']} {p.unit} of {p.name}"} for p, i in zip(lines, items)],
                    agent_trace=[], pricing_snapshot=snapshot, valid_until=(created + timedelta(days=policy.validity_days)).date(), created_by="seed",
                    created_at=created, updated_at=created)
        if status in ("approved", "sent", "ordered", "rejected"):
            q.approved_by = "seed-manager" if status != "rejected" else None
            q.approved_at = created + timedelta(hours=rnd.uniform(0.5, 72)) if status != "rejected" else None
        if status in ("sent", "ordered"):
            q.sent_at = (q.approved_at or created) + timedelta(hours=rnd.uniform(0.1, 24))
        session.add(q)
        session.flush()
        by_sku = {p.sku: p.id for p in lines}
        s.replace_lines(session, q, items, by_sku)
        session.add(m.WorkflowRun(id=rid, tenant_id=tenant.id, status="completed", attempts=1, request={"customer": customer.code, "text": text, "source_id": source_id},
                                  state={"mode": "deterministic", "synthetic": True}, created_at=created, updated_at=created))
        session.add(m.AuditLog(tenant_id=tenant.id, action="draft", entity_id=rid, entity_type="quote", actor="seed", details={"synthetic": True}, created_at=created))
        if status in ("sent", "ordered"):
            session.add(m.OutboxMessage(id=s.uid(), tenant_id=tenant.id, quote_id=rid, customer_id=customer.id, recipient=customer.email,
                                        subject=f"Quotation {q.number}", body=f"Synthetic historical quotation {q.number}.", status="simulated",
                                        delivery="simulated", idempotency_key=f"quote-send:{rid}:v1", created_at=q.sent_at, sent_at=q.sent_at))
        if status == "ordered":
            order = m.Order(id=s.uid(), tenant_id=tenant.id, quote_id=rid, customer_id=customer.id, number=s.next_number(session, tenant.id, "order", "SO"),
                            total_cents=total, cost_cents=cost, status=rnd.choice(["reserved", "confirmed", "shipped", "shipped"]),
                            idempotency_key=f"order:{rid}", created_at=q.sent_at + timedelta(days=rnd.uniform(0.5, 10)))
            _order_lifecycle(order, now, random.Random(f"{SEED}:{rid}"))  # separate stream: keeps the rest of the demo data stable
            session.add(order)
    session.flush()


def _order_lifecycle(order: m.Order, now: datetime, rnd: random.Random) -> None:
    """Realistic fulfilment history: older orders are delivered (revenue recognized), recent ones shipped or reserved."""
    created = order.created_at if order.created_at.tzinfo else order.created_at.replace(tzinfo=timezone.utc)
    if created > now:
        order.created_at = created = now - timedelta(hours=1)
    age = (now - created).days
    order.status = "reserved"
    if rnd.random() < 0.04 and age > 3:
        order.status, order.cancelled_at = "cancelled", created + timedelta(days=rnd.uniform(0.2, 3))
        return
    ship = created + timedelta(days=rnd.uniform(1, 6))
    deliver = ship + timedelta(days=rnd.uniform(2, 12))
    if deliver < now and rnd.random() < 0.92:
        order.status, order.shipped_at, order.delivered_at = "delivered", ship, deliver
    elif ship < now:
        order.status, order.shipped_at = "shipped", ship


DEV_SEED_PASSWORD = "ForgeAI-Demo-2026!"  # development-only default; documented, never valid in production


def seed_users(session: Session) -> int:
    """Create sales/manager/admin users per tenant. Password: FORGE_SEED_PASSWORD (dev default otherwise)."""
    import os

    from forgeai.config import get_settings
    from forgeai.security import hash_password

    password = os.getenv("FORGE_SEED_PASSWORD") or (None if get_settings().is_production else DEV_SEED_PASSWORD)
    if not password:
        return 0
    digest = hash_password(password)
    created = 0
    for tenant in session.scalars(select(m.Tenant)):
        for role, label in (("sales", "Sales Representative"), ("manager", "Sales Manager"), ("admin", "Administrator")):
            email = f"{role}@{tenant.slug}.example"
            if session.scalar(select(m.User.id).where(m.User.email == email)) is None:
                session.add(m.User(tenant_id=tenant.id, email=email, name=f"{tenant.name.split()[0]} {label}", password_hash=digest, role=role))
                created += 1
    return created


def seed(profile: str = "minimal") -> None:
    with session_scope() as session:
        if profile == "minimal":
            seed_minimal(session)
        elif profile == "demo":
            seed_demo(session)
        else:
            raise ValueError(f"Unknown seed profile {profile!r}")
        session.flush()
        seed_users(session)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", choices=["minimal", "demo"], default="demo")
    args = parser.parse_args()
    from forgeai.bootstrap import migrate

    migrate()
    seed(args.profile)
    print(f"Seeded profile {args.profile}")


if __name__ == "__main__":
    main()
