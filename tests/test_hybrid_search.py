"""Phase 5: hybrid search (SKU / keyword / fuzzy / semantic), specification safety, embeddings index, explainability."""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import app
from forgeai import embeddings, models as m, services as s
from forgeai.api.deps import ensure_ready
from forgeai.db import session_scope
from forgeai.embeddings import LocalHashEmbedder, index_tenant, normalize_text
from forgeai.search import InMemorySemantic, compatible_alternatives, hybrid_search
from forgeai.seed import ORIGINAL_PRODUCTS, _catalog_templates

client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}


def _catalog():
    products = [{"id": sku, "name": name, "unit": unit, "stock": 5000, "category": cat, "specs": specs, "cost": cost}
                for sku, name, unit, cost, cat, specs in ORIGINAL_PRODUCTS]
    names = {p["name"] for p in products}
    for i, (cat, name, unit, _, specs) in enumerate(_catalog_templates(), start=1000):
        if name in names:
            continue
        products.append({"id": f"SKU-{i}", "name": name, "unit": unit, "stock": 5000, "category": cat, "specs": specs, "cost": 500})
    return products


CATALOG = _catalog()
SEM = InMemorySemantic(CATALOG)
BY_NAME = {p["name"]: p["id"] for p in CATALOG}


def run(q, unit):
    return hybrid_search(q, unit, CATALOG, SEM)


@pytest.mark.parametrize("query,unit,expected", [
    ("SKU-001", "kg", "SKU-001"), ("sku 002", "L", "SKU-002"), ("Ethanol 99%", "L", "SKU-002"),
    ("ethyl alcohol 99%", "l", "SKU-002"),                                            # synonym
    ("caustic soda food grade", "kg", "Sodium hydroxide food grade"),                  # synonym
    ("Sodum chlorid industrial grade", "kg", "SKU-001"),                              # typos
    ("SS sheet 304 3 mm", "kg", "Steel sheet 304 3mm"),                                # abbreviation + spacing
    ("hex bolts M10 zinc plated", "pcs", "Hex bolt M10 zinc plated"),
    ("copper wire 4 mm2", "m", "Copper wire 4mm2"),
    ("viton orings DN 50", "pcs", "Viton O-ring DN50"),
    ("teflon gasket DN 100", "pcs", "PTFE gasket DN100"),
    ("hydraulic fluid ISO VG 46 in bulk", "l", "Hydraulic oil ISO 46 bulk"),
    ("Aluminium sheet 6061 5mm", "kg", "Aluminum sheet 6061 5mm"),
    ("stainless 316 hex nut M12", "pcs", "Hex nut M12 stainless 316"),
])
def test_resolves_variants(query, unit, expected):
    result = run(query, unit)
    assert result["decision"] == "selected", result["reason"]
    assert result["selected"] == BY_NAME.get(expected, expected)
    top = result["candidates"][0]
    assert top["explanation"] and set(top["signals"]) >= {"sku", "keyword", "fuzzy", "semantic"}
    assert 0 < result["confidence"] <= 1


@pytest.mark.parametrize("query,unit", [
    ("Ethanol 95%", "l"), ("Ethanol 96%", "l"), ("Hex bolt M14 zinc plated", "pcs"), ("Copper wire 3mm2", "m"),
    ("Steel sheet 304 4mm", "kg"), ("Viton O-ring DN65", "pcs"), ("Nitrile gloves size XXL", "pcs"),
    ("Sodium chloride pharmaceutical grade", "kg"), ("Aluminum round bar 6061 30mm", "kg"), ("isopropyl alcohol", "l"),
    ("Hydraulic oil ISO 100 bulk", "l"),        # same spec, different product type: never substituted
    ("Copper wire 4mm2", "kg"), ("Steel sheet 304 2mm", "m"),                   # unit mismatch
    ("unobtainium", "kg"), ("SKU-999", "kg"),
])
def test_never_selects_incompatible_products(query, unit):
    result = run(query, unit)
    assert result["selected"] is None and result["decision"] == "clarify"


@pytest.mark.parametrize("query,unit,missing", [
    ("Ethanol", "l", "concentration_pct"), ("Hex bolt M10", "pcs", "finish"), ("Hydraulic oil ISO 46", "l", "packaging"),
    ("Sodium hydroxide", "kg", "grade"),
])
def test_unstated_critical_attributes_require_clarification(query, unit, missing):
    result = run(query, unit)
    assert result["selected"] is None and missing in result["reason"]


def test_conflicts_and_unit_mismatches_are_explained():
    result = run("Ethanol 95%", "l")
    assert any("concentration_pct requested 95 vs catalog 99" in r["reason"] for r in result["rejected"])
    result = run("Copper wire 4mm2", "kg")
    assert any("Unit mismatch" in r["reason"] for r in result["rejected"])
    assert result["candidates"] == []


def test_spelling_corrections_are_reported():
    result = run("Sodum chlorid industrial grade", "kg")
    assert result["corrections"] == {"sodum": "sodium", "chlorid": "chloride"}


def test_semantic_signal_contributes_and_failure_degrades_gracefully():
    with_sem = run("zinc plated hex bolts M10", "pcs")
    assert with_sem["semantic"] == "ok" and with_sem["candidates"][0]["signals"]["semantic"] > 0.5

    class Broken:
        def scores(self, *a, **k):
            raise TimeoutError

    degraded = hybrid_search("zinc plated hex bolts M10", "pcs", CATALOG, Broken())
    assert degraded["semantic"].startswith("unavailable") and degraded["selected"] == with_sem["selected"]
    assert degraded["candidates"][0]["method"] == "lexical"


def test_compatible_alternatives_respect_requirements():
    ethanol = next(p for p in CATALOG if p["id"] == "SKU-002")
    assert compatible_alternatives(ethanol, "Ethanol 99%", {"concentration_pct": "99"}, CATALOG) == []  # no other 99% ethanol
    oil = next(p for p in CATALOG if p["name"] == "Hydraulic oil ISO 46 bulk")
    alts = compatible_alternatives(oil, "Hydraulic oil ISO 46 bulk", {"iso_vg": "46"}, CATALOG)
    assert [a["name"] for a in alts] == ["Hydraulic oil ISO 46 drum"]
    assert alts[0]["requires_approval"] and alts[0]["differences"] == ["packaging: bulk → drum"]
    bolt = next(p for p in CATALOG if p["name"] == "Hex bolt M10 stainless 304")
    names = {a["name"] for a in compatible_alternatives(bolt, "Hex bolt M10 stainless 304", {"thread": "M10", "material": "304"}, CATALOG)}
    assert names and all("M10" in n and "304" in n for n in names)  # never another thread size or grade


def test_local_embedder_is_deterministic_and_synonym_aware():
    e = LocalHashEmbedder()
    a, b, c = e.embed(["caustic soda", "sodium hydroxide", "copper wire"])
    assert a == e.embed(["caustic soda"])[0] and len(a) == 256
    assert embeddings.cosine(a, b) > embeddings.cosine(a, c)
    assert "sodium hydroxide" in normalize_text("Caustic soda")


# ---------------------------------------------------------------- database index + API

def _tid(session, slug="demo"):
    return s.tenant_id(session, slug)


def test_embedding_index_is_incremental_and_versioned():
    ensure_ready()
    with session_scope() as session:
        tid = _tid(session)
        assert index_tenant(session, tid)["embedded"] == 0  # built on startup
        product = session.scalar(select(m.Product).where(m.Product.tenant_id == tid, m.Product.sku == "SKU-003"))
        original = product.description
        product.description = "Austenitic stainless sheet"
        session.flush()
        assert index_tenant(session, tid)["embedded"] == 1
        product.description = original
        session.flush()
        index_tenant(session, tid)

    class FakeEmbedder(LocalHashEmbedder):
        model, version = "fake-embedder", "test"

    with session_scope() as session:
        tid = _tid(session)
        stats = index_tenant(session, tid, FakeEmbedder())
        models = set(session.scalars(select(m.ProductEmbedding.model).where(m.ProductEmbedding.tenant_id == tid)))
        assert stats["removed"] > 0 and models == {"fake-embedder"}
        index_tenant(session, tid, LocalHashEmbedder())


def test_product_search_api_is_explainable_and_tenant_scoped():
    r = client.get("/api/search/products", params={"q": "ethyl alcohol 99%", "unit": "L"}, headers=MANAGER)
    body = r.json()
    assert r.status_code == 200 and body["selected"] == "SKU-002" and body["semantic"] == "ok"
    assert body["candidates"][0]["signals"]["semantic_rank"] == 1 and "cost" in body["candidates"][0]["product"]
    sales = client.get("/api/search/products", params={"q": "ethyl alcohol 99%", "unit": "L"}, headers=SALES).json()
    assert "cost" not in sales["candidates"][0]["product"]
    other = client.get("/api/search/products", params={"q": "SKU-001", "unit": "kg"}, headers={"Authorization": "Bearer other-sales"}).json()
    assert all(c["product"]["name"] != "Sodium chloride industrial grade" or c["product"]["id"] == "SKU-001" for c in other["candidates"])
    legacy = client.get("/api/catalog/search", params={"description": "Ethanol 99%", "unit": "L"}, headers=SALES).json()
    assert legacy[0]["product"]["id"] == "SKU-002" and legacy[0]["score"] == 1.0


def test_recommendations_include_explanations_and_rejections():
    body = client.get("/api/selling/recommendations", params={"description": "Ethanol 95%", "unit": "L", "customer_id": "C1", "quantity": 10},
                      headers=SALES).json()
    assert body["recommendations"] == [] and body["rejected"] and body["decision"] == "clarify"
    ok = client.get("/api/selling/recommendations", params={"description": "ethyl alcohol 99%", "unit": "L", "customer_id": "C1", "quantity": 10},
                    headers=SALES).json()
    assert ok["recommendations"][0]["verified"] and ok["recommendations"][0]["explanation"]


def test_quote_records_matching_explanations():
    q = client.post("/api/rfq", json={"customer": "C1", "text": "12 L of ethyl alcohol 99%; 5 L of Ethanol 95%", "source_id": uuid.uuid4().hex},
                    headers=SALES).json()
    matching = q["intelligence"]["matching"]
    assert matching[0]["selected"] == "SKU-002" and matching[0]["candidates"][0]["explanation"]
    assert matching[1]["selected"] is None and matching[1]["rejected"]
    assert q["status"] == "clarification" and [i["sku"] for i in q["items"]] == ["SKU-002"]
    assert any("Clarify product: Ethanol 95%" in i for i in q["issues"])


def test_insufficient_stock_never_substitutes():
    q = client.post("/api/rfq", json={"customer": "C1", "text": "900000 kg of Sodium chloride industrial grade", "source_id": uuid.uuid4().hex},
                    headers=SALES).json()
    assert q["status"] == "clarification" and [i["sku"] for i in q["items"]] == ["SKU-001"]
    assert "SKU-001" in q["intelligence"]["alternatives"]
    assert all(a["requires_approval"] for a in q["intelligence"]["alternatives"]["SKU-001"])
