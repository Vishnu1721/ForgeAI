"""Provider selection, strict Groq request contract, and no credential crossover."""
import io
import json
import urllib.error

import pytest

from forgeai import extraction
from forgeai.extraction import GroqChatClient, OpenAIChatClient, extract_request, get_llm_client


def test_provider_selection_is_explicit(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-only")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-only")
    monkeypatch.setenv("FORGE_LLM_PROVIDER", "openai")
    client = get_llm_client()
    assert type(client) is OpenAIChatClient and client.api_key == "test-openai-only"
    monkeypatch.setenv("FORGE_LLM_PROVIDER", "groq")
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    client = get_llm_client()
    assert isinstance(client, GroqChatClient) and client.api_key == "test-groq-only"
    assert client.model == "openai/gpt-oss-120b"
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-20b")
    assert get_llm_client().model == "openai/gpt-oss-20b"
    monkeypatch.delenv("GROQ_API_KEY")
    assert get_llm_client() is None  # must never use the OpenAI key on Groq or silently switch providers
    assert extract_request("10 kg of SKU-001")[1] == "deterministic"
    monkeypatch.setenv("FORGE_LLM_PROVIDER", "unexpected")
    with pytest.raises(ValueError):
        get_llm_client()


@pytest.mark.parametrize("cls,model,endpoint,provider", [
    (OpenAIChatClient, "gpt-4o-mini", "https://api.openai.com/v1/chat/completions", "openai"),
    (GroqChatClient, "openai/gpt-oss-120b", "https://api.groq.com/openai/v1/chat/completions", "groq"),
])
def test_structured_payload_and_provider(monkeypatch, cls, model, endpoint, provider):
    raw = {"items": [], "issues": ["quantity missing"], "questions": ["How much?"], "customer": None, "delivery": None}
    def open_request(req, timeout):
        assert req.full_url == endpoint
        assert req.get_header("Authorization") == "Bearer test-provider-credential"
        assert req.get_header("User-agent") == f"ForgeAI/{extraction.__version__} (industrial quotation API client)"
        payload = json.loads(req.data)
        assert payload["model"] == model
        assert payload["response_format"]["json_schema"]["strict"] is True
        assert payload["response_format"]["json_schema"]["schema"] == extraction.LLM_SCHEMA
        assert payload.get("reasoning_effort") == ("low" if provider == "groq" else None)
        return io.BytesIO(json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}],
                                      "model": model, "usage": {"prompt_tokens": 100, "completion_tokens": 20}}).encode())
    monkeypatch.setattr(extraction.urllib.request, "urlopen", open_request)
    result, meta = cls("test-provider-credential", model)._structured("system", "user", extraction.LLM_SCHEMA, "rfq_extraction")
    assert result == raw and meta["provider"] == provider and meta["model"] == model


def test_groq_extraction_mode_and_failure(monkeypatch):
    client = GroqChatClient("test-provider-credential", "openai/gpt-oss-120b", max_attempts=1)
    raw = {"items": [{"description": "SKU-001", "quantity": 10, "unit": "kg", "original_unit": "kg",
                      "specifications": [], "evidence": "10 kg of SKU-001", "confidence": 1.0}],
           "issues": [], "questions": [], "customer": None, "delivery": None}
    monkeypatch.setattr(client, "structured", lambda *args: (raw, {"provider": "groq", "model": client.model}))
    result, mode = extract_request("10 kg of SKU-001", client=client)
    assert mode == "groq" and result.items[0].quantity == 10
    assert result.meta["llm"]["provider"] == "groq"

    def unavailable(*args):
        raise urllib.error.URLError("simulated failure")
    monkeypatch.setattr(client, "structured", unavailable)
    result, mode = extract_request("10 kg of SKU-001", client=client)
    assert mode == "deterministic_fallback" and result.meta["llm_provider"] == "groq"
    assert result.items[0].quantity == 10


def test_groq_assistant_plan_reports_actual_provider(monkeypatch):
    from forgeai.assistant import llm_plan

    client = GroqChatClient("test-provider-credential", "openai/gpt-oss-120b")
    raw = {"intent": "stock", "customer": None, "sku": "SKU-1063", "description": None,
           "quantity": None, "unit": None, "quote": None, "lines_text": None}
    monkeypatch.setattr(client, "structured", lambda *args: (raw, {"provider": "groq"}))
    monkeypatch.setattr(extraction, "get_llm_client", lambda: client)
    monkeypatch.setenv("FORGE_ASSISTANT_LLM", "auto")
    plan = llm_plan("Is SKU-1063 in stock?", {}, [])
    assert plan["source"] == "llm" and plan["provider"] == "groq" and plan["sku"] == "SKU-1063"


def test_groq_http_denial_preserves_status_without_sensitive_response(monkeypatch):
    client = GroqChatClient("test-provider-credential", "openai/gpt-oss-120b")
    attempts = []

    def blocked(req, timeout):
        attempts.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"error code: 1010; private response"))

    monkeypatch.setattr(extraction.urllib.request, "urlopen", blocked)
    monkeypatch.setattr(extraction.time, "sleep", lambda seconds: None)
    result, mode = extract_request("10 kg of SKU-001", client=client)
    assert mode == "deterministic_fallback" and result.items[0].quantity == 10
    assert result.meta["llm_http_status"] == 403 and result.meta["llm_provider"] == "groq"
    assert "HTTP 403" in result.warnings[-1]
    assert "private response" not in result.model_dump_json()
    assert "test-provider-credential" not in result.model_dump_json()
    assert attempts == [client.endpoint]  # do not retry a provider denial


def test_groq_bulleted_rfq_preserves_verbatim_evidence(monkeypatch):
    client = GroqChatClient("test-provider-credential", "openai/gpt-oss-120b", max_attempts=1)
    first = "- 75 kg Potassium chloride food grade"
    second = "- 140 m Tinned copper wire 6mm2"
    delivery = "Delivery to Plant 2 by 2027-03-15."
    text = f"Please quote:\n{first}\n{second}\n{delivery}"
    raw = {
        "items": [
            {"description": "Potassium chloride food grade", "quantity": 75, "unit": "kg",
             "original_unit": "kg", "specifications": [], "evidence": first, "confidence": 1.0},
            {"description": "Tinned copper wire 6mm2", "quantity": 140, "unit": "m",
             "original_unit": "m", "specifications": [], "evidence": second, "confidence": 1.0},
        ],
        "issues": [], "questions": [], "customer": None,
        "delivery": {"date": "2027-03-15", "location": "Plant 2", "incoterm": None, "evidence": delivery},
    }
    monkeypatch.setattr(client, "structured", lambda *args: (raw, {"provider": "groq", "model": client.model}))
    result, mode = extract_request(text, client=client)
    assert mode == "groq" and not result.issues
    assert [(i.quantity, i.unit, i.evidence) for i in result.items] == [(75, "kg", first), (140, "m", second)]
    assert str(result.delivery.date) == "2027-03-15" and result.delivery.location == "Plant 2"
