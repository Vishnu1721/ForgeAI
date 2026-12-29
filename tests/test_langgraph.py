"""Phase 6: LangGraph orchestration, durable checkpoints, human approval gate and real traces."""
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app import app
from forgeai import extraction, graph
from forgeai.api.deps import ensure_ready

client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}
OTHER = {"Authorization": "Bearer other-sales"}


def rfq(text, customer="C1", headers=SALES):
    r = client.post("/api/rfq", json={"customer": customer, "text": text, "source_id": uuid.uuid4().hex, "allow_duplicate": True},
                    headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_graph_structure():
    nodes = set(graph.build_graph().compile().get_graph().nodes)
    assert {"extract", "identify_customer", "match_products", "price_quote", "validate_inventory", "route_and_persist",
            "human_approval", "apply_decision"} <= nodes
    body = client.get("/api/workflows/graph", headers=SALES).json()
    assert "human_approval" in body["mermaid"] and body["version"] == graph.GRAPH_VERSION


def test_manager_approval_pauses_and_resumes_with_grant():
    q = rfq("9000 m of Copper wire")  # above the approval threshold
    assert q["status"] == "approval"
    pending = graph.pending_interrupt(q["id"])
    assert pending["required_role"] == "manager" and pending["reasons"]
    wf = client.get(f"/api/workflows/{q['id']}", headers=SALES).json()
    assert wf["status"] == "awaiting_approval" and wf["pending"]["type"] == "approval" and wf["checkpoints"]
    assert [x["node"] for x in wf["steps"]][-1] == "route_and_persist"

    assert client.post(f"/api/quotes/{q['id']}/approve", headers=SALES).status_code == 403  # sales can't approve escalations
    assert client.post(f"/api/quotes/{q['id']}/approve", headers=OTHER).status_code == 404  # tenant isolation
    assert graph.pending_interrupt(q["id"]) is not None

    approved = client.post(f"/api/quotes/{q['id']}/approve", headers=MANAGER).json()
    assert approved["status"] == "approved" and approved["approved_by"]
    nodes = [x["node"] for x in approved["agent_trace"]]
    assert nodes[-2:] == ["human_approval", "apply_decision"]
    assert graph.pending_interrupt(q["id"]) is None
    assert client.get(f"/api/workflows/{q['id']}", headers=SALES).json()["status"] == "completed"
    assert client.post(f"/api/quotes/{q['id']}/approve", headers=MANAGER).status_code == 409  # not twice


def test_review_quote_rejected_through_graph():
    q = rfq("15 L of Ethanol 99%")
    assert q["status"] == "review" and graph.pending_interrupt(q["id"])["required_role"] == "sales"
    rejected = client.post(f"/api/quotes/{q['id']}/reject", headers=SALES).json()
    assert rejected["status"] == "rejected" and rejected["agent_trace"][-1]["node"] == "apply_decision"


@pytest.mark.parametrize("tamper", ["signature", "decision", "quote", "expired", "missing", "sales_role", "submitter"])
def test_graph_cannot_be_resumed_without_valid_human_grant(tamper):
    q = rfq("9000 m of Copper wire")
    grant = graph.mint_grant(q["id"], "approve", "demo-manager", "manager")
    if tamper == "signature":
        grant["signature"] = "0" * 64
    elif tamper == "decision":
        grant["actor"] = "agent"  # altered after signing
    elif tamper == "quote":
        grant = graph.mint_grant("someotherquote", "approve", "demo-manager", "manager")
    elif tamper == "expired":
        grant["issued_at"] = int(time.time()) - 3600
        body = {k: grant[k] for k in ("quote_id", "decision", "actor", "role", "issued_at")}
        grant = {**graph.mint_grant(q["id"], "approve", "demo-manager", "manager"), **body}
    elif tamper == "missing":
        grant = {"decision": "approve"}
    elif tamper == "sales_role":
        grant = graph.mint_grant(q["id"], "approve", "demo-sales-2", "sales")
    elif tamper == "submitter":
        grant = graph.mint_grant(q["id"], "approve", "demo-sales", "manager")  # the RFQ submitter
    with pytest.raises(PermissionError):
        graph.resume(q["id"], grant)
    assert graph.pending_interrupt(q["id"]) is not None
    assert client.get(f"/api/quotes/{q['id']}", headers=SALES).json()["status"] == "approval"


def test_failure_resumes_from_checkpoint_without_repeating_extraction(monkeypatch):
    ensure_ready()
    calls = {"extract": 0, "price": 0}
    real_extract, real_price = graph.extract_request, graph.price

    def counting_extract(text):
        calls["extract"] += 1
        return real_extract(text)

    def flaky_price(*args, **kwargs):
        calls["price"] += 1
        if calls["price"] == 1:
            raise TimeoutError("pricing service timeout")
        return real_price(*args, **kwargs)

    monkeypatch.setattr(graph, "extract_request", counting_extract)
    monkeypatch.setattr(graph, "price", flaky_price)
    body = {"customer": "C1", "text": "25 kg of Sodium chloride industrial grade", "source_id": uuid.uuid4().hex}
    first = client.post("/api/rfq", json=body, headers=SALES)
    assert first.status_code == 503
    second = client.post("/api/rfq", json=body, headers=SALES)
    assert second.status_code == 200 and second.json()["status"] == "review"
    assert calls == {"extract": 1, "price": 2}
    trace = second.json()["agent_trace"]
    assert [(x["attempt"], x["node"]) for x in trace][:2] == [(1, "extract"), (1, "identify_customer")]
    assert any(x["attempt"] == 2 and x["node"] == "price_quote" for x in trace)
    assert not any(x["attempt"] == 2 and x["node"] == "extract" for x in trace)
    wf = client.get(f"/api/workflows/{second.json()['id']}", headers=SALES).json()
    assert wf["attempts"] == 2 and wf["status"] == "awaiting_approval"
    # Idempotent replay returns the same quote without re-running the graph.
    assert client.post("/api/rfq", json=body, headers=SALES).json()["id"] == second.json()["id"]
    assert calls["extract"] == 1


def test_llm_node_records_real_tool_calls():
    class FakeLLM:
        model = "mock-model"

        def structured(self, system, user, schema, name):
            return ({"items": [{"description": "SKU-001", "quantity": 5, "unit": "kg", "original_unit": "kg", "specifications": [],
                                "evidence": "5 kg of SKU-001", "confidence": 0.9}], "issues": [], "questions": [], "customer": None, "delivery": None},
                    {"model": "mock-model", "latency_ms": 42.0, "prompt_tokens": 100, "completion_tokens": 20, "attempts": 1})

    extraction.set_llm_client(FakeLLM())
    try:
        q = rfq("5 kg of SKU-001")
    finally:
        extraction.set_llm_client(None)
    step = q["agent_trace"][0]
    assert step["node"] == "extract" and step["tool_calls"][0]["tool"] == "openai.chat.completions" and step["tool_calls"][0]["tokens"] == 120
    assert all(x["duration_ms"] >= 0 for x in q["agent_trace"])


def test_unidentified_customer_ends_graph_without_quote():
    r = client.post("/api/rfq", json={"text": "3 kg of SKU-001", "source_id": uuid.uuid4().hex}, headers=SALES)
    assert r.status_code == 422
