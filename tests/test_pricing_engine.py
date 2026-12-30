"""Phase 9: pricing engine (waterfall, tiers, contracts, overrides, cents) and quote versioning / stale-quote protection."""
import random
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import app
from forgeai import models as m
from forgeai.db import session_scope
from forgeai.pricing import PricingPolicy, VolumeTier, approval_reasons, cost_plus, price, requires_approval, validity_end

client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}
PRODUCT = {"id": "SKU-T", "name": "Test", "unit": "kg", "cost": 1000}
TIERED = PricingPolicy(volume_tiers=[VolumeTier(min_quantity=100, discount_percent=Decimal("2")),
                                     VolumeTier(min_quantity=500, discount_percent=Decimal("3.5")),
                                     VolumeTier(min_quantity=1000, discount_percent=Decimal("5"))])


def deltas_add_up(line):
    steps = line["waterfall"]
    return steps[0]["unit_cents"] + sum(x["delta_cents"] for x in steps[1:]) == line["unit_price"]


# ---------------------------------------------------------------- engine

def test_waterfall_cents_and_exact_totals():
    rnd = random.Random(7)
    for _ in range(500):
        product = {**PRODUCT, "cost": rnd.randint(1, 500_000)}
        qty = rnd.randint(1, 20_000)
        line = price(product, qty, {"discount": rnd.choice([0, 5, 10, 15, 20]), "discount_tier": "X"}, TIERED)
        assert isinstance(line["unit_price"], int) and line["total"] == line["unit_price"] * qty
        assert deltas_add_up(line)
        assert line["margin_bp"] == int((Decimal(line["total"] - line["cost"]) / line["total"] * 10000).quantize(Decimal(1), rounding="ROUND_HALF_UP"))


def test_list_price_tier_and_volume_steps():
    line = price(PRODUCT, 600, {"discount": 10, "discount_tier": "Silver"}, TIERED)
    assert [x["step"] for x in line["waterfall"]] == ["list", "tier_discount", "volume_discount"]
    assert line["waterfall"][0]["unit_cents"] == cost_plus(1000, 30) == 1429  # 1000 / 0.7 = 1428.57 → half-up
    assert line["waterfall"][1]["unit_cents"] == 1286  # 1429 × 0.90 = 1286.1
    assert line["unit_price"] == 1241  # 1286 × 0.965 = 1240.99 (3.5% tier at ≥500)
    assert price(PRODUCT, 99, {"discount": 0}, TIERED)["waterfall"][-1]["step"] == "list"
    assert price({**PRODUCT, "list_price": 2000}, 1, {"discount": 0})["unit_price"] == 2000


def test_policy_validation():
    with pytest.raises(ValidationError):
        PricingPolicy(volume_tiers=[VolumeTier(min_quantity=10, discount_percent=5), VolumeTier(min_quantity=20, discount_percent=3)])
    with pytest.raises(ValidationError):
        PricingPolicy(volume_tiers=[VolumeTier(min_quantity=10, discount_percent=5), VolumeTier(min_quantity=10, discount_percent=6)])
    with pytest.raises(ValidationError):
        PricingPolicy(target_margin=20, minimum_margin=25)
    assert PricingPolicy().tiers()[0].min_quantity == 1000  # legacy single break stays the default


def test_discount_cap_requires_approval():
    policy = PricingPolicy(max_discount_percent=15, volume_tiers=[VolumeTier(min_quantity=1, discount_percent=10)])
    line = price(PRODUCT, 5, {"discount": 10}, policy)
    assert line["waterfall"][-1]["step"] == "discount_cap" and line["unit_price"] == round(1429 * 0.85)
    assert requires_approval([line], line["total"], policy) and any("cap" in r for r in approval_reasons([line], line["total"], policy))


def test_contract_validity_window():
    today = date(2026, 6, 1)
    contracts = {"SKU-T": {"unit_price": 1300, "valid_from": "2026-01-01", "valid_to": "2026-06-30", "reference": "K-1"}}
    line = price(PRODUCT, 10, {"discount": 5, "contracts": contracts}, on=today)
    assert line["pricing"]["method"] == "contract" and line["unit_price"] == 1300 and line["pricing"]["contract"] == "K-1"
    assert validity_end(today, PricingPolicy(), [line]) == date(2026, 6, 30)  # quote validity never outlives the contract
    assert price(PRODUCT, 10, {"discount": 5, "contracts": contracts}, on=date(2026, 7, 1))["pricing"]["method"] == "cost_plus"
    assert price(PRODUCT, 10, {"discount": 5, "contracts": contracts}, on=date(2025, 12, 31))["pricing"]["method"] == "cost_plus"
    assert price(PRODUCT, 10, {"discount": 0, "contract": {"SKU-T": 1111}})["unit_price"] == 1111  # legacy shape
    with pytest.raises(ValueError):
        price(PRODUCT, 10, {"discount": 0, "contract": {"SKU-T": -5}})


def test_manual_override_below_price_requires_approval():
    low = price(PRODUCT, 10, {"discount": 0}, override={"unit_price": 1350, "reason": "match competitor", "by": "rep"})
    assert low["pricing"]["method"] == "override" and low["unit_price"] == 1350 and deltas_add_up(low)
    assert any("override" in r.lower() for r in low["approval_reasons"])
    high = price(PRODUCT, 10, {"discount": 0}, override={"unit_price": 1500, "reason": "expedite", "by": "rep"})
    assert high["approval_reasons"] == []
    below_floor = price(PRODUCT, 10, {"discount": 0}, override={"unit_price": 1100, "reason": "x", "by": "rep"})
    assert any("Margin" in r for r in below_floor["approval_reasons"])
    with pytest.raises(ValueError):
        price(PRODUCT, 0, {"discount": 0})


# ---------------------------------------------------------------- API

def make_quote(qty=7, text="Sodium chloride industrial grade", unit="kg", headers=SALES):
    q = client.post("/api/rfq", json={"customer": "C1", "text": f"{qty} {unit} of {text}", "source_id": uuid.uuid4().hex, "allow_duplicate": True},
                    headers=headers).json()
    assert q["status"] == "review", q
    return q


def test_simulation_hides_cost_from_sales():
    body = {"customer": "C2", "sku": "SKU-003", "quantity": 1200}
    manager = client.post("/api/pricing/simulate", json=body, headers=MANAGER).json()
    sales = client.post("/api/pricing/simulate", json=body, headers=SALES).json()
    assert manager["unit_price"] == sales["unit_price"] and manager["waterfall"] == manager["pricing"]["waterfall"]
    assert "margin" in manager and "floor_unit_price" in manager["pricing"]
    flat = repr(sales)
    for key in ("'cost'", "'margin'", "margin_bp", "floor_unit_price", "target_margin"):
        assert key not in flat
    assert [x["step"] for x in sales["waterfall"]] == ["list", "tier_discount", "volume_discount"]
    assert client.post("/api/pricing/simulate", json={**body, "quantity": 0}, headers=SALES).status_code == 422


def test_policy_versions_and_quote_records_version():
    before = client.get("/api/pricing/policy/versions", headers=MANAGER).json()
    policy = client.get("/api/pricing/policy", headers=MANAGER).json()
    saved = client.post("/api/pricing/policy", json={**policy, "validity_days": 21}, headers=MANAGER).json()
    try:
        after = client.get("/api/pricing/policy/versions", headers=MANAGER).json()
        assert saved["version"] == after[0]["version"] == (before[0]["version"] if before else 0) + 1
        assert after[0]["policy"]["validity_days"] == 21 and after[0]["created_by"] == "demo-manager"
        assert client.post("/api/pricing/policy", json={**policy, "validity_days": 21}, headers=SALES).status_code == 403
        q = make_quote()
        assert q["pricing_policy_version"] == saved["version"]
        assert q["valid_until"].startswith((date.today() + timedelta(days=21)).isoformat())
    finally:
        client.post("/api/pricing/policy", json=policy, headers=MANAGER)


def test_cost_change_flags_quote_blocks_send_and_revision_requires_reapproval():
    q = make_quote(qty=9, text="Ethanol 99%", unit="L")
    assert client.post(f"/api/quotes/{q['id']}/approve", headers=SALES).json()["status"] == "approved"
    cost = next(x for x in client.get("/api/products", headers=MANAGER).json() if x["id"] == "SKU-002")["cost"]
    change = client.post("/api/products/SKU-002/cost", json={"cost": cost + 30}, headers=MANAGER).json()
    try:
        assert q["id"] in change["affected_quotes"]
        detail = client.get(f"/api/quotes/{q['id']}", headers=SALES).json()
        assert detail["intelligence"]["pricing_alert"]["action"] == "revise" and "new_cost" not in detail["intelligence"]["pricing_alert"]
        check = client.get(f"/api/quotes/{q['id']}/price-check", headers=MANAGER).json()
        assert check["current"] is False and check["lines"][0]["changed"] and check["lines"][0]["delta_cents"] > 0
        sales_check = repr(client.get(f"/api/quotes/{q['id']}/price-check", headers=SALES).json())
        assert "quoted_cost" not in sales_check and "current_margin" not in sales_check
        r = client.post(f"/api/quotes/{q['id']}/send", headers=SALES)
        assert r.status_code == 409 and "Price changed" in r.json()["detail"]

        new = client.post(f"/api/quotes/{q['id']}/revise", json={"note": "cost increase"}, headers=SALES).json()
        assert new["version"] == 2 and new["parent_quote_id"] == q["id"] and new["status"] == "review"
        assert new["total"] > q["total"] and new["number"] != q["number"]
        assert client.get(f"/api/quotes/{q['id']}", headers=SALES).json()["status"] == "superseded"
        assert client.post(f"/api/quotes/{q['id']}/approve", headers=SALES).status_code == 409  # old version is dead
        assert client.post(f"/api/quotes/{new['id']}/send", headers=SALES).status_code == 409  # reapproval required
        assert client.post(f"/api/quotes/{new['id']}/approve", headers=SALES).json()["status"] == "approved"
        assert client.get(f"/api/quotes/{new['id']}/price-check", headers=SALES).json()["current"] is True
        assert [v["version"] for v in client.get(f"/api/quotes/{new['id']}/versions", headers=SALES).json()] == [1, 2]
        assert client.post(f"/api/quotes/{q['id']}/revise", json={}, headers=SALES).status_code == 409  # superseded
    finally:
        client.post("/api/products/SKU-002/cost", json={"cost": cost}, headers=MANAGER)


def test_override_revision_routes_to_manager_with_four_eyes():
    q = make_quote(qty=11)
    unit = q["items"][0]["unit_price"]
    bad = client.post(f"/api/quotes/{q['id']}/revise", json={"overrides": [{"sku": "SKU-999", "unit_price": 1, "reason": "nope"}]}, headers=SALES)
    assert bad.status_code == 422
    new = client.post(f"/api/quotes/{q['id']}/revise",
                      json={"overrides": [{"sku": "SKU-001", "unit_price": unit - 5, "reason": "competitor match"}]}, headers=SALES).json()
    assert new["status"] == "approval" and any("override" in r.lower() for r in new["approval_reasons"])
    line = new["items"][0]
    assert line["unit_price"] == unit - 5 and line["pricing"]["method"] == "override" and line["pricing"]["override"]["reason"] == "competitor match"
    assert client.post(f"/api/quotes/{new['id']}/approve", headers=SALES).status_code == 403
    assert client.post(f"/api/quotes/{new['id']}/approve", headers=MANAGER).json()["status"] == "approved"
    # The override is kept when the quote is checked again, so it isn't reported as stale.
    assert client.get(f"/api/quotes/{new['id']}/price-check", headers=SALES).json()["current"] is True


def test_sent_quotes_cannot_be_revised_and_price_history():
    q = make_quote(qty=13)
    client.post(f"/api/quotes/{q['id']}/approve", headers=SALES)
    client.post(f"/api/quotes/{q['id']}/send", headers=SALES)
    assert client.post(f"/api/quotes/{q['id']}/revise", json={}, headers=SALES).status_code == 409
    sales = client.get("/api/pricing/history", params={"sku": "SKU-001", "customer": "C1"}, headers=SALES).json()
    assert any(x["quote_id"] == q["id"] for x in sales["quoted"]) and "cost_changes" not in sales and "margin" not in repr(sales)
    manager = client.get("/api/pricing/history", params={"sku": "SKU-002"}, headers=MANAGER).json()
    assert "cost_changes" in manager


def test_contract_from_database_is_applied_and_expires():
    with session_scope() as session:
        tid = session.query(m.Tenant).filter_by(slug="demo").one().id
        customer = session.query(m.Customer).filter_by(tenant_id=tid, code="C3").one()
        product = session.query(m.Product).filter_by(tenant_id=tid, sku="SKU-005").one()
        contract = m.Contract(tenant_id=tid, customer_id=customer.id, product_id=product.id, unit_price_cents=399,
                              valid_from=date.today() - timedelta(days=10), valid_to=date.today() + timedelta(days=5), reference="K-TEST")
        session.add(contract)
    try:
        body = {"customer": "C3", "sku": "SKU-005", "quantity": 50}
        now = client.post("/api/pricing/simulate", json=body, headers=MANAGER).json()
        assert now["unit_price"] == 399 and now["pricing"]["contract"] == "K-TEST"
        later = client.post("/api/pricing/simulate", json={**body, "on": (date.today() + timedelta(days=6)).isoformat()}, headers=MANAGER).json()
        assert later["pricing"]["method"] != "contract"
    finally:
        with session_scope() as session:
            session.query(m.Contract).filter_by(reference="K-TEST").delete()


def test_discount_waterfall_labels_are_plain_percentages():
    policy = PricingPolicy(volume_tiers=[VolumeTier(min_quantity=100, discount_percent=Decimal("10.00"))])
    line = price(PRODUCT, 100, {"discount": 10, "discount_tier": "Silver"}, policy)
    assert line["waterfall"][1]["label"] == "Silver tier −10%"
    assert line["waterfall"][2]["label"] == "Volume ≥100 −10%"
    fractional = price(PRODUCT, 1, {"discount": Decimal("2.50")}, policy)
    assert fractional["waterfall"][1]["label"] == "Customer tier −2.5%"
