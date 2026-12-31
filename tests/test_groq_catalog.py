"""Live Groq regression: the exact smoke RFQ must survive extraction and catalog selection."""
import pytest

from forgeai.extraction import extract_request
from forgeai.search import InMemorySemantic, hybrid_search
from forgeai.seed import ORIGINAL_PRODUCTS, TENANTS, _catalog_templates


def _demo_catalog():
    # Same template order and SKU numbering as seed_demo, with in-memory inventory.
    products = [{"id": sku, "name": name, "unit": unit, "category": cat, "specs": specs, "stock": 5000}
                for sku, name, unit, _, cat, specs in ORIGINAL_PRODUCTS]
    originals = {p["name"] for p in products}
    templates = [t for t in _catalog_templates() if t[1] not in originals]
    for i, (cat, name, unit, _, specs) in enumerate(templates[:TENANTS["demo"][1]], start=1001):
        products.append({"id": f"SKU-{i}", "name": name, "unit": unit, "category": cat, "specs": specs, "stock": 5000})
    return products


CATALOG = _demo_catalog()
SEMANTIC = InMemorySemantic(CATALOG)


class MockGroq:
    provider = "groq"
    model = "openai/gpt-oss-120b"

    def __init__(self, items, delivery=None):
        self.items, self.delivery = items, delivery

    def structured(self, *args):
        return {"items": self.items, "issues": [], "questions": [], "customer": None, "delivery": self.delivery}, {"provider": self.provider}


def _item(description, quantity, unit, evidence, specs=()):
    return {"description": description, "quantity": quantity, "unit": unit, "original_unit": unit,
            "specifications": [{"name": k, "value": v} for k, v in specs],
            "evidence": evidence, "confidence": 0.95}


def _match(line):
    return hybrid_search(line.description, line.unit, CATALOG, SEMANTIC, line.specifications or None)


@pytest.mark.parametrize("clipped", [False, True])
def test_live_smoke_restores_full_source_description_and_canonical_specs(clipped):
    first = "- 75 kg Potassium chloride food grade"
    second = "- 140 m Tinned copper wire 6mm2"
    delivery = "Delivery to Plant 2 by 2027-03-15."
    text = f"Please quote:\n{first}\n{second}\n{delivery}"
    mock = MockGroq([
        _item("Potassium chloride", 75, "kg", first.removesuffix(" food grade") if clipped else first,
              [("grade", "food grade")]),
        _item("Tinned copper wire", 140, "m", second.removesuffix(" 6mm2") if clipped else second,
              [("size", "6mm2"), ("material", "copper")]),
    ], {"date": "2027-03-15", "location": "Plant 2", "incoterm": None, "evidence": delivery})
    result, mode = extract_request(text, client=mock)
    assert mode == "groq" and not result.issues
    assert [(line.description, line.evidence) for line in result.items] == [
        ("Potassium chloride food grade", first), ("Tinned copper wire 6mm2", second)]
    assert result.items[0].specifications == {"grade": "food"}
    assert result.items[1].specifications["cross_section_mm2"] == "6"
    assert "size" not in result.items[1].specifications
    assert result.delivery.date == "2027-03-15" and result.delivery.location == "Plant 2"
    assert [(_match(line)["selected"], line.quantity, line.unit) for line in result.items] == [
        ("SKU-1063", 75, "kg"), ("SKU-1138", 140, "m")]


@pytest.mark.parametrize(("description", "quantity", "unit", "suffix"), [
    ("Potassium chloride", 75, "kg", ""),
    ("Potassium chloride", 75, "kg", " pharmaceutical grade"),
    ("Tinned copper wire", 140, "m", ""),
    ("Tinned copper wire", 140, "m", " 3mm2"),
])
def test_missing_and_unavailable_specs_still_require_clarification(description, quantity, unit, suffix):
    evidence = f"- {quantity} {unit} {description}"
    text = "Please quote:\n" + evidence + suffix
    result, mode = extract_request(text, client=MockGroq([_item(description, quantity, unit, evidence)]))
    assert mode == "groq" and len(result.items) == 1
    assert _match(result.items[0])["selected"] is None


def test_identical_clipped_evidence_with_different_grades_is_ambiguous():
    evidence = "- 75 kg Potassium chloride"
    text = f"Please quote:\n{evidence} food grade\n{evidence} USP grade"
    result, mode = extract_request(text, client=MockGroq([_item("Potassium chloride", 75, "kg", evidence)]))
    assert mode == "groq" and not result.items
    assert any("Ambiguous source evidence" in issue for issue in result.issues)


def test_noncanonical_spec_remains_a_catalog_requirement():
    text = "- 140 m Tinned copper wire 6mm2 20 bar"
    result, mode = extract_request(text, client=MockGroq([
        _item("Tinned copper wire", 140, "m", text, [("pressure", "20 bar")])]))
    assert mode == "groq"
    assert result.items[0].specifications["pressure"] == "20 bar"
    assert _match(result.items[0])["selected"] is None


def test_source_recovery_does_not_add_delivery_prose_to_product_name():
    evidence = "40 L of Ethanol 99%"
    text = f"Please quote {evidence} to Plant 7 by 2027-04-01."
    result, mode = extract_request(text, client=MockGroq([
        _item("Ethanol 99%", 40, "l", evidence)]))
    assert mode == "groq" and not result.issues
    line = result.items[0]
    assert line.description == "Ethanol 99%" and _match(line)["selected"] == "SKU-002"
