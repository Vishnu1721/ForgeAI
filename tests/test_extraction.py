import pytest
from forgeai.extraction import deterministic, extract_request, verify_line

def test_valid():
    result = deterministic("500 kg of SKU-001; 200 L of SKU-002")
    assert [x.quantity for x in result.items] == [500,200]
    assert not result.issues

@pytest.mark.parametrize("text", ["-5 kg of SKU-001","1.5 kg of SKU-001","0 kg of SKU-001","1000001 kg of SKU-001","SKU-001","5 gallons of SKU-001"])
def test_invalid(text):
    result = deterministic(text)
    assert not result.items
    assert result.issues

def test_partial():
    result = deterministic("500 kg of SKU-001; ethanol")
    assert len(result.items)==1
    assert result.issues

def test_no_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    result, mode = extract_request("5 liters of SKU-002")
    assert mode=="deterministic"
    assert result.items[0].unit=="l"


@pytest.mark.parametrize(("prefix", "evidence_prefix", "valid"), [
    ("Please quote:\n- ", "- ", True),
    ("Please quote:\n  -\t", "-\t", True),
    ("Please quote:\n- ", "", True),
    ("Please quote:\n* ", "* ", True),
    ("Please quote:\n1. ", "1. ", True),
    ("Please quote:\n", "", True),
    ("Please quote:\n-", "-", False),
    ("Please quote:\n-", "", False),
    ("Please quote - ", "- ", False),
    ("Please quote - ", "", False),
    ("Please quote 1", "", False),  # cropped 75 from 175
])
def test_llm_quantity_evidence_respects_source_context(prefix, evidence_prefix, valid):
    product_line = "75 kg Potassium chloride food grade"
    item = {"description": "Potassium chloride food grade", "quantity": 75,
            "unit": "kg", "evidence": evidence_prefix + product_line}
    assert (verify_line(item, prefix + product_line) is None) == valid
