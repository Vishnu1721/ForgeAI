"""Phase 13: correlation ids, structured redacted logs, Prometheus metrics and OpenTelemetry traces."""
import io
import json
import logging
import uuid

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select

from app import app
from forgeai import models as m
from forgeai.api.deps import Principal
from forgeai.config import get_settings
from forgeai.db import session_scope
from forgeai.extraction import OpenAIChatClient
from forgeai.integrations.resilience import CircuitBreaker, IntegrationError, ResilientClient
from forgeai.mcp_client import ForgeMCPClient
from forgeai.observability import context, logs, metrics, tracing

client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}
RFQ_TEXT = "7 kg of Sodium chloride industrial grade"


@pytest.fixture(scope="module")
def spans():
    exporter = InMemorySpanExporter()
    provider = tracing.provider()
    assert provider is not None, "tracing should be enabled by default"
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield exporter
    exporter.shutdown()


@pytest.fixture
def captured():
    """JSON-formatted records from every logger, as the production handler would emit them."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logs.JsonFormatter())
    handler.addFilter(logs.CorrelationFilter())
    root = logging.getLogger()
    root.addHandler(handler)
    old = root.level
    root.setLevel(logging.DEBUG)
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    root.removeHandler(handler)
    root.setLevel(old)


def sample(name, **labels):
    value = metrics.REGISTRY.get_sample_value(name, labels)
    return value or 0.0


def rfq(text=RFQ_TEXT, headers=SALES, **extra):
    r = client.post("/api/rfq", json={"customer": "C1", "text": text, "source_id": uuid.uuid4().hex, "allow_duplicate": True},
                    headers={**headers, **extra})
    assert r.status_code == 200, r.text
    return r


# ---------------------------------------------------------------- correlation ids

def test_request_ids_are_generated_echoed_or_replaced():
    generated = client.get("/api/me", headers=SALES)
    assert len(generated.headers["X-Request-ID"]) == 32 and len(generated.headers["X-Trace-ID"]) == 32
    assert client.get("/api/me", headers={**SALES, "X-Request-ID": "client-req-0001"}).headers["X-Request-ID"] == "client-req-0001"
    for bad in ("short", "has space in it", "x" * 200, "inject\nnewline-value", "<script>alert(1)</script>"):
        rid = client.get("/api/me", headers={**SALES, "X-Request-ID": bad.replace("\n", "%0A")}).headers["X-Request-ID"]
        assert rid != bad and len(rid) == 32
    assert client.get("/healthz").headers["X-Request-ID"]  # also on unauthenticated and error responses
    assert client.get("/api/quotes/nope", headers=SALES).headers["X-Request-ID"]


def test_audit_entries_carry_the_request_id():
    q = rfq().json()
    client.post(f"/api/quotes/{q['id']}/approve", headers={**SALES, "X-Request-ID": "approve-req-42"})
    with session_scope() as session:
        entry = session.scalar(select(m.AuditLog).where(m.AuditLog.entity_id == q["id"], m.AuditLog.action == "approve"))
        assert entry.details["request_id"] == "approve-req-42"


# ---------------------------------------------------------------- logs

def test_access_log_is_structured_and_correlated(captured):
    q = rfq().json()
    r = client.get(f"/api/quotes/{q['id']}", headers={**SALES, "X-Request-ID": "trace-me-123"})
    line = next(x for x in captured() if x["logger"] == "forgeai.http" and x.get("request_id") == "trace-me-123")
    assert line["route"] == "/api/quotes/{quote_id}" and q["id"] not in json.dumps(line)  # template, not the raw path
    assert line["status"] == 200 and line["method"] == "GET" and line["duration_ms"] >= 0
    assert line["tenant"] == "demo" and line["actor"] == "demo-sales" and line["trace_id"] == r.headers["X-Trace-ID"]
    workflow = [x for x in captured() if x["logger"] == "forgeai.workflow"]
    assert workflow and workflow[-1]["outcome"] in ("review", "approval") and "Sodium" not in json.dumps(workflow)


def test_secrets_are_redacted_in_messages_extras_and_tracebacks(captured):
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"  # gitleaks:allow (sample token)
    log = logging.getLogger("forgeai.test")
    log.info("calling with Bearer abcdef123456 and %s, key sk-proj-ABCDEFGHIJKLMNOPQRST, db postgresql://forgeai:hunter2@db:5432/x", jwt,
             extra={"password": "hunter2", "headers": {"Authorization": "Bearer zzz999888", "accept": "json"}, "api_key": "k-1",
                    "prompt_tokens": 12, "note": "token=abc123secret"})
    try:
        raise RuntimeError("connect failed for https://user:hunter2@example.invalid with Bearer qwerty12345")
    except RuntimeError:
        log.exception("boom")
    out = json.dumps(captured())
    for secret in ("abcdef123456", jwt, "sk-proj-ABCDEFGHIJKLMNOPQRST", "hunter2", "zzz999888", "k-1", "abc123secret", "qwerty12345"):
        assert secret not in out, secret
    record = next(x for x in captured() if x["msg"].startswith("calling"))
    assert record["prompt_tokens"] == 12 and record["headers"]["accept"] == "json" and record["password"] == logs.REDACTED
    assert "postgresql://forgeai:[REDACTED]@db:5432/x" in record["msg"]


def test_login_attempts_never_log_passwords_or_tokens(captured):
    password = "Very-Secret-Passw0rd!"
    client.post("/api/auth/login", json={"email": "sales@demo.example", "password": password})
    ok = client.post("/api/auth/login", json={"email": "sales@demo.example", "password": "ForgeAI-Demo-2026!"})
    out = json.dumps(captured())
    assert password not in out and "ForgeAI-Demo-2026!" not in out
    if ok.status_code == 200:
        assert ok.json()["access_token"] not in out


# ---------------------------------------------------------------- metrics

def test_metrics_endpoint_token_and_production_gating(monkeypatch):
    assert client.get("/metrics").status_code == 200  # development without a token
    monkeypatch.setenv("FORGE_METRICS_TOKEN", "scrape-token-123")
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer scrape-token-123"}).status_code == 200
    monkeypatch.delenv("FORGE_METRICS_TOKEN")
    monkeypatch.setenv("FORGE_ENV", "production")
    get_settings.cache_clear()
    try:
        assert client.get("/metrics").status_code == 404
    finally:
        monkeypatch.delenv("FORGE_ENV")
        get_settings.cache_clear()


def test_http_workflow_business_and_state_metrics():
    before_http = sample("forgeai_http_requests_total", method="GET", route="/api/quotes/{quote_id}", status="200")
    before_runs = sample("forgeai_rfq_workflow_runs_total", channel="api", outcome="review")
    before_approve = sample("forgeai_business_events_total", action="approve")
    q = rfq().json()
    client.get(f"/api/quotes/{q['id']}", headers=SALES)
    client.post(f"/api/quotes/{q['id']}/approve", headers=SALES)
    assert sample("forgeai_http_requests_total", method="GET", route="/api/quotes/{quote_id}", status="200") == before_http + 1
    assert sample("forgeai_rfq_workflow_runs_total", channel="api", outcome="review") == before_runs + 1
    assert sample("forgeai_business_events_total", action="approve") == before_approve + 1
    assert sample("forgeai_agent_node_duration_seconds_count", node="extract", status="ok") > 0
    text = client.get("/metrics").text
    assert 'forgeai_quotes{status="approved"}' in text and "forgeai_workflow_runs{" in text
    assert q["id"] not in text and "demo" not in text.replace("# HELP", "")  # no ids or tenant labels
    unmatched = client.get(f"/api/does-not-exist/{uuid.uuid4().hex}", headers=SALES)
    assert unmatched.status_code == 404 and 'route="/api/unmatched"' in client.get("/metrics").text


# ---------------------------------------------------------------- traces

def test_rfq_request_produces_one_trace_with_node_spans_and_no_content(spans):
    spans.clear()
    r = rfq(**{"X-Request-ID": "trace-rfq-0001"})
    trace_id = r.headers["X-Trace-ID"]
    finished = [s for s in spans.get_finished_spans() if format(s.context.trace_id, "032x") == trace_id]
    names = {s.name for s in finished}
    assert {"POST /api/rfq", "rfq.workflow", "agent.node extract", "agent.node match_products", "agent.node price_quote",
            "agent.node route_and_persist"} <= names, names
    assert any(n.startswith(("SELECT", "INSERT", "UPDATE", "connect")) for n in names)  # SQLAlchemy spans
    server = next(s for s in finished if s.name == "POST /api/rfq")
    assert server.attributes["forgeai.request_id"] == "trace-rfq-0001" and server.attributes["forgeai.tenant"] == "demo"
    workflow = next(s for s in finished if s.name == "rfq.workflow")
    assert workflow.attributes["forgeai.outcome"] == "review" and workflow.attributes["forgeai.quote_id"] == r.json()["id"]
    by_id = {s.context.span_id: s for s in finished}
    node = next(s for s in finished if s.name == "agent.node extract")
    chain, cur = [], node
    while cur.parent is not None and cur.parent.span_id in by_id:
        cur = by_id[cur.parent.span_id]
        chain.append(cur.name)
    assert "rfq.workflow" in chain and chain[-1] == "POST /api/rfq"
    dump = json.dumps([dict(s.attributes or {}) for s in finished], default=str)
    assert "Sodium" not in dump and "rfq@" not in dump and "demo-sales" not in dump  # no request text, emails or actors


def test_mcp_tool_calls_are_traced_and_counted(spans):
    spans.clear()
    before = sample("forgeai_mcp_tool_calls_total", tool="check_inventory", status="ok", transport="in_process")
    principal = Principal(tenant="demo", role="sales", actor="demo-sales", demo=True)

    async def run():
        async with ForgeMCPClient.in_process(principal) as c:
            return await c.call("check_inventory", {"sku": "SKU-001"})

    assert anyio.run(run).ok
    assert sample("forgeai_mcp_tool_calls_total", tool="check_inventory", status="ok", transport="in_process") == before + 1
    span = next(s for s in spans.get_finished_spans() if s.name == "mcp.tool check_inventory")
    assert span.attributes["forgeai.tool"] == "check_inventory" and span.status.is_ok


def test_llm_calls_record_tokens_without_prompts(spans, monkeypatch):
    spans.clear()
    llm = OpenAIChatClient(api_key="sk-test-not-a-real-key-000000", model="gpt-test")
    monkeypatch.setattr(llm, "_structured", lambda *a: ({"ok": True}, {"model": "gpt-test-2026", "prompt_tokens": 120, "completion_tokens": 30,
                                                                         "attempts": 1}))
    before = sample("forgeai_llm_tokens_total", kind="prompt")
    assert llm.structured("SYSTEM PROMPT TEXT", "USER CONTENT", {}, "rfq_extraction")[0] == {"ok": True}
    assert sample("forgeai_llm_tokens_total", kind="prompt") == before + 120
    span = next(s for s in spans.get_finished_spans() if s.name == "llm.chat")
    assert span.attributes["gen_ai.usage.input_tokens"] == 120 and span.attributes["gen_ai.response.model"] == "gpt-test-2026"
    assert "PROMPT" not in json.dumps(dict(span.attributes)) and "USER CONTENT" not in json.dumps(dict(span.attributes))

    def fail(*a):
        raise RuntimeError("LLM request failed: HTTPError")

    monkeypatch.setattr(llm, "_structured", fail)
    errors = sample("forgeai_llm_requests_total", purpose="rfq_extraction", outcome="error")
    with pytest.raises(RuntimeError):
        llm.structured("s", "u", {}, "rfq_extraction")
    assert sample("forgeai_llm_requests_total", purpose="rfq_extraction", outcome="error") == errors + 1


def test_integration_requests_are_traced_with_retries_and_circuit_state(spans):
    spans.clear()
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] == 1 else httpx.Response(200, json={"ok": True})

    http = httpx.Client(base_url="http://erp.test", transport=httpx.MockTransport(handler))
    rc = ResilientClient("erp", "http://erp.test", {"Authorization": "Bearer key-should-not-leak"}, CircuitBreaker("erp", threshold=5),
                         client=http, backoff=0, sleep=lambda s: None)
    ok_before = sample("forgeai_integration_requests_total", system="erp", method="GET", outcome="ok")
    assert rc.request("GET", "/v1/items") == {"ok": True} and calls["n"] == 2
    assert sample("forgeai_integration_requests_total", system="erp", method="GET", outcome="ok") == ok_before + 1
    span = next(s for s in spans.get_finished_spans() if s.name == "integration.erp GET")
    assert span.attributes["forgeai.outcome"] == "ok"

    calls["n"] = 0
    rc2 = ResilientClient("crm", "http://crm.test", {}, CircuitBreaker("crm", threshold=1), client=httpx.Client(
        base_url="http://crm.test", transport=httpx.MockTransport(lambda r: httpx.Response(503))), retries=0, backoff=0, sleep=lambda s: None)
    with pytest.raises(IntegrationError):
        rc2.request("GET", "/v1/accounts")
    assert sample("forgeai_integration_circuit_open", system="crm") == 1
    assert "key-should-not-leak" not in json.dumps([dict(s.attributes or {}) for s in spans.get_finished_spans()])


def test_outbound_http_spans_propagate_trace_context(spans):
    """Real transport (the httpx instrumentation wraps HTTPTransport): one client span per attempt, W3C traceparent sent."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("traceparent"))
            self.send_response(503 if len(seen) == 1 else 200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        spans.clear()
        base = f"http://127.0.0.1:{server.server_port}"
        rc = ResilientClient("erp", base, {}, CircuitBreaker("erp-real", threshold=5), backoff=0, sleep=lambda s: None)
        assert rc.request("GET", "/v1/items") == {"ok": True}
    finally:
        server.shutdown()
    parent = next(s for s in spans.get_finished_spans() if s.name == "integration.erp GET")
    children = [s for s in spans.get_finished_spans() if s.parent and s.parent.span_id == parent.context.span_id]
    assert len(children) == 2 and all(c.attributes.get("http.response.status_code", c.attributes.get("http.status_code")) for c in children)
    assert len(seen) == 2 and all(t and format(parent.context.trace_id, "032x") in t for t in seen)


def test_context_scope_and_temporal_interceptor():
    with context.scope(request_id="job-1"):
        context.bind(tenant="demo", actor=None)
        assert context.current() == {"request_id": "job-1", "tenant": "demo"}
    assert context.current() == {}
    assert tracing.temporal_interceptors(), "Temporal tracing interceptor should be available"
