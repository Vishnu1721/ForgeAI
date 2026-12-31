"""The opt-in probe must never mistake a fallback for a verified live LLM response."""
from copy import deepcopy

import pytest

from scripts.verify_live_llm import VerificationError, local_api, verify


def fixtures():
    return [
        {"number": "Q-demo", "status": "review", "extraction_mode": "openai",
         "items": [{"sku": "SKU-1063", "quantity": 75, "unit": "kg"}, {"sku": "SKU-1138", "quantity": 140, "unit": "m"}],
         "extracted_lines": [{"evidence": "75 kg Potassium chloride food grade"}, {"evidence": "140 m Tinned copper wire 6mm2"}],
         "intelligence": {"delivery": {"date": "2027-03-15", "location": "Plant 2"}}},
        {"status": "clarification", "extraction_mode": "openai", "items": []},
        {"plan": {"source": "llm", "intent": "stock", "provider": "openai"}, "tool_calls": [{"tool": "check_inventory", "ok": True}],
         "cards": [{"type": "stock", "sku": "SKU-1063"}], "proposals": []},
    ]


def run(responses, provider="openai"):
    replies = iter(responses)
    paths = []
    def call(path, body):
        paths.append(path)
        assert isinstance(body, dict)
        return next(replies)
    verify(call, provider=provider)
    assert paths == ["/rfq", "/rfq", "/assistant/messages"]


def test_live_probe_verifies_all_three_contracts(capsys):
    run(fixtures())
    assert "LIVE LLM SMOKE PASSED" in capsys.readouterr().out


@pytest.mark.parametrize(("index", "key", "value"), [
    (0, "extraction_mode", "deterministic_fallback"),
    (0, "extracted_lines", [{"evidence": "invented"}]),
    (1, "items", [{"sku": "SKU-1063", "quantity": 1}]),
    (2, "plan", {"source": "deterministic", "intent": "stock"}),
    (2, "plan", {"source": "llm", "intent": "stock", "provider": "groq"}),
    (2, "tool_calls", [{"tool": "check_inventory", "ok": False}]),
])
def test_live_probe_fails_closed(index, key, value):
    data = deepcopy(fixtures())
    data[index][key] = value
    with pytest.raises(VerificationError):
        run(data)


def test_live_probe_restricts_endpoint_to_loopback():
    for url in ("https://example.org", "http://localhost.example.org", "http://user@localhost", "http://localhost/api"):
        with pytest.raises(VerificationError):
            local_api(url)


def test_groq_probe_requires_groq_on_all_three_requests():
    data = fixtures()
    with pytest.raises(VerificationError):
        run(data, provider="groq")
    data[0]["extraction_mode"] = data[1]["extraction_mode"] = "groq"
    data[2]["plan"]["provider"] = "groq"
    run(data, provider="groq")


def test_live_probe_reports_clarification_reason():
    data = fixtures()
    data[0]["status"] = "clarification"
    data[0]["issues"] = ["Unverified extraction (quantity and unit not found in evidence)"]
    with pytest.raises(VerificationError, match="got clarification.*quantity and unit not found in evidence"):
        run(data)
