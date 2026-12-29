"""Generate the mock ERP/CRM datasets from ForgeAI's deterministic demo seed.

    python -m forgeai.tools.export_mock_fixtures      # writes mock_services/data/{erp,crm}.json

The mock systems then hold the same catalog and accounts as the demo tenant, plus deliberate differences so the
sync and reconciliation have something real to do:

* 3 items with a newer standard cost, 3 items that exist only in the ERP, 1 item discontinued in the ERP
* stock spread over two warehouses
* 2 accounts that exist only in the CRM, extra contacts, and one account renamed in the CRM
"""
from __future__ import annotations

import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "mock_services" / "data"
T0 = "2026-01-01T00:00:00+00:00"


def _money(cents: int | None) -> str | None:
    return None if cents is None else f"{Decimal(cents) / 100:.2f}"


def build() -> tuple[dict, dict]:
    os.environ["FORGE_DB"] = os.path.join(tempfile.mkdtemp(prefix="forge-fixtures-"), "seed.db")
    os.environ["FORGE_SEED"] = "demo"
    os.environ.pop("DATABASE_URL", None)
    os.environ["FORGE_EMBED_ON_STARTUP"] = "false"
    from sqlalchemy import select

    from forgeai import models as m
    from forgeai.api.deps import ensure_ready
    from forgeai.db import session_scope
    from mock_services import crm as mock_crm
    from mock_services import erp as mock_erp

    ensure_ready()
    with session_scope() as session:
        tid = session.scalar(select(m.Tenant.id).where(m.Tenant.slug == "demo"))
        products = session.scalars(select(m.Product).where(m.Product.tenant_id == tid).order_by(m.Product.sku)).all()
        items, stock = [], []
        for i, p in enumerate(products):
            cost = p.cost_cents
            if i in (3, 40, 120):  # supplier cost increases not yet in ForgeAI
                cost = int(cost * 1.04) + 1
            items.append({"item_number": p.sku, "description": p.name, "uom": p.unit.upper(), "standard_cost": {"amount": _money(cost), "currency": "USD"},
                          "list_price": {"amount": _money(p.list_price_cents), "currency": "USD"} if p.list_price_cents else None,
                          "category": p.category.name if p.category else None, "attributes": p.specs or {}, "active": i != 200, "updated_at": T0})
            on_hand = session.get(m.Inventory, p.id).on_hand
            main = on_hand * 3 // 4
            stock += [{"item_number": p.sku, "warehouse": "CHI-1", "on_hand": main, "allocated": 0},
                      {"item_number": p.sku, "warehouse": "HOU-2", "on_hand": on_hand - main, "allocated": 0}]
        extra = [x for x in mock_erp.DEFAULT_DATA["items"] if x["item_number"].startswith("SKU-9")]
        items += extra
        stock += [x for x in mock_erp.DEFAULT_DATA["stock"] if x["item_number"].startswith("SKU-9")]

        customers = session.scalars(select(m.Customer).where(m.Customer.tenant_id == tid).order_by(m.Customer.code)).all()
        accounts = []
        for i, c in enumerate(customers):
            contacts = [{"name": x.name, "email": x.email, "title": x.role} for x in c.contacts]
            if i % 5 == 0 and c.email_domain:
                contacts.append({"name": "Accounts Payable", "email": f"ap@{c.email_domain}", "title": "Accounts Payable"})
            accounts.append({"account_id": f"ACC-{i + 1:04d}", "external_code": c.code, "name": c.name + (" Inc." if i == 7 else ""),
                             "primary_email": c.email, "domain": c.email_domain, "industry_segment": c.segment, "territory": c.region,
                             "tier": c.discount_tier.name if c.discount_tier else None, "status": "active" if c.active else "inactive",
                             "modified_at": T0, "contacts": contacts})
        accounts += [a for a in mock_crm.DEFAULT_DATA["accounts"] if a["external_code"].startswith("C9")]
    erp = {"items": items, "stock": stock, "orders": [], "idempotency": {}, "sequence": 0}
    crm = {"accounts": accounts, "activities": [], "idempotency": {}}
    return erp, crm


def main() -> None:
    erp, crm = build()
    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in (("erp", erp), ("crm", crm)):
        (OUT / f"{name}.json").write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    print(f"wrote {len(erp['items'])} items, {len(crm['accounts'])} accounts to {OUT}")


if __name__ == "__main__":
    main()
