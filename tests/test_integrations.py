"""Phase 10: mock ERP/CRM services, resilient adapters, sync, order push, reconciliation and the integration API.

Runs against the ``other`` tenant so catalog changes made by the sync don't affect other test modules.
"""
import copy
import socket
import threading
import time
import uuid

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import app
from forgeai import models as m
from forgeai.api.deps import ensure_ready
from forgeai.db import session_scope
from forgeai.integrations import sync
from forgeai.integrations.adapters import configure
from forgeai.integrations.resilience import CircuitBreaker, IntegrationError, ResilientClient
from forgeai.security import create_access_token
from mock_services import crm as mock_crm
from mock_services import erp as mock_erp

client = TestClient(app)
OTHER_SALES = {"Authorization": "Bearer other-sales"}
DEMO_MANAGER = {"Authorization": "Bearer demo-manager"}

ERP_DATA = copy.deepcopy(mock_erp.DEFAULT_DATA)
ERP_DATA["items"] = [i for i in ERP_DATA["items"] if not i["item_number"].startswith("SKU-9")] + [
    mock_erp._item("SKU-T900", "Zirconium test coupon", "KG", "12.50", "Test Materials", {"material": "zirconium"}, list_price="19.99")]
ERP_DATA["stock"] = [x for x in ERP_DATA["stock"] if not x["item_number"].startswith("SKU-9")] + [
    {"item_number": "SKU-T900", "warehouse": "PIT-1", "on_hand": 40, "allocated": 0}]
CRM_DATA = copy.deepcopy(mock_crm.DEFAULT_DATA)
CRM_DATA["accounts"] = [a for a in CRM_DATA["accounts"] if a["external_code"] in ("C1", "C2", "C3")] + [
    mock_crm._account("ACC-T901", "C-T901", "Test Harbor Works", "test-harbor.example", "OEM", "West", "Diamond",
                      [("Ana Test", "ana@test-harbor.example", "Buyer")])]
NOOP = lambda _seconds: None  # noqa: E731


def manager_headers(tenant="other"):
    with session_scope() as session:
        user = session.scalar(select(m.User).where(m.User.email == f"manager@{tenant}.example"))
        token, _ = create_access_token(user.id, tenant, "manager", user.email)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def systems():
    ensure_ready()
    erp_app, crm_app = mock_erp.create_app(copy.deepcopy(ERP_DATA)), mock_crm.create_app(copy.deepcopy(CRM_DATA))
    erp_http, crm_http = TestClient(erp_app), TestClient(crm_app)
    configure("erp", client=erp_http, api_key="mock-erp-dev-key", tenant="other", backoff=0, sleep=NOOP)
    configure("crm", client=crm_http, api_key="mock-crm-dev-key", tenant="other", backoff=0, sleep=NOOP)
    erp_http.headers["Authorization"] = "Bearer mock-erp-dev-key"  # for direct admin calls in tests
    crm_http.headers["X-API-Key"] = "mock-crm-dev-key"
    yield {"erp": erp_http, "crm": crm_http, "erp_store": erp_app.state.store, "crm_store": crm_app.state.store}
    configure("erp")
    configure("crm")


def other_tid():
    with session_scope() as session:
        return session.scalar(select(m.Tenant.id).where(m.Tenant.slug == "other"))


def product(sku):
    tid = other_tid()
    with session_scope() as session:
        p = session.scalar(select(m.Product).where(m.Product.tenant_id == tid, m.Product.sku == sku))
        return {"cost": p.cost_cents, "list": p.list_price_cents, "on_hand": session.get(m.Inventory, p.id).on_hand, "active": p.active} if p else None


def other_order(qty=6):
    q = client.post("/api/rfq", json={"customer": "C1", "text": f"{qty} kg of Sodium chloride industrial grade", "source_id": uuid.uuid4().hex,
                                      "allow_duplicate": True}, headers=OTHER_SALES).json()
    assert q["status"] == "review", q
    for action in ("approve", "send", "accept"):
        r = client.post(f"/api/quotes/{q['id']}/{action}", headers=OTHER_SALES)
        assert r.status_code == 200, r.text
    with session_scope() as session:
        return session.scalar(select(m.Order).where(m.Order.quote_id == q["id"])).id


# ---------------------------------------------------------------- resilience primitives

def test_circuit_breaker_transitions():
    now = [0.0]
    b = CircuitBreaker("t", threshold=3, reset_seconds=10, clock=lambda: now[0])
    for _ in range(3):
        assert b.allow()
        b.failure()
    assert b.snapshot()["state"] == "open" and not b.allow()
    now[0] = 10.5
    assert b.allow() and b.snapshot()["state"] == "half_open"
    assert not b.allow()  # only one probe while half-open
    b.failure()
    assert b.snapshot()["state"] == "open"
    now[0] = 21
    assert b.allow()
    b.success()
    assert b.snapshot()["state"] == "closed" and b.allow()


def _fake(status, calls):
    def handler(request):
        calls.append((request.method, request.headers.get("Idempotency-Key")))
        return httpx.Response(status, json={"detail": "x"})
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://fake")


def test_retries_only_safe_requests_and_never_on_client_errors():
    calls = []
    http = ResilientClient("erp", "http://fake", {"Authorization": "Bearer secret-value"}, CircuitBreaker("x", threshold=100),
                           retries=2, client=_fake(503, calls), sleep=NOOP)
    with pytest.raises(IntegrationError) as e:
        http.request("GET", "/v1/items")
    assert e.value.kind == "unavailable" and len(calls) == 3
    calls.clear()
    with pytest.raises(IntegrationError):
        http.request("POST", "/v1/sales-orders", json={})
    assert len(calls) == 1  # unsafe write: no retry
    calls.clear()
    with pytest.raises(IntegrationError):
        http.request("POST", "/v1/sales-orders", json={}, idempotency_key="k-12345678")
    assert len(calls) == 3 and {k for _, k in calls} == {"k-12345678"}
    for status, kind in ((401, "auth"), (422, "rejected")):
        calls.clear()
        http.client = _fake(status, calls)
        with pytest.raises(IntegrationError) as e:
            http.request("GET", "/v1/items")
        assert e.value.kind == kind and len(calls) == 1 and "secret-value" not in str(e.value)


def test_open_circuit_fails_fast_without_network_calls():
    calls = []
    http = ResilientClient("erp", "http://fake", {}, CircuitBreaker("y", threshold=2, reset_seconds=60), retries=0, client=_fake(500, calls), sleep=NOOP)
    for _ in range(2):
        with pytest.raises(IntegrationError):
            http.request("GET", "/v1/items")
    with pytest.raises(IntegrationError) as e:
        http.request("GET", "/v1/items")
    assert e.value.kind == "circuit_open" and len(calls) == 2


def test_timeout_against_a_real_slow_server():
    erp_app = mock_erp.create_app(copy.deepcopy(ERP_DATA))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(erp_app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        http = ResilientClient("erp", f"http://127.0.0.1:{port}", {"Authorization": "Bearer mock-erp-dev-key"}, CircuitBreaker("z", threshold=10),
                               timeout=0.3, retries=1, backoff=0, sleep=NOOP)
        assert http.request("GET", "/v1/items")["items"]
        erp_app.state.store.fault = mock_erp.Fault(mode="slow", delay_ms=1500)
        started = time.perf_counter()
        with pytest.raises(IntegrationError) as e:
            http.request("GET", "/v1/items")
        assert e.value.kind == "timeout" and time.perf_counter() - started < 1.4  # 2 attempts × 0.3 s, not 2 × 1.5 s
    finally:
        server.should_exit = True
        thread.join(timeout=5)


# ---------------------------------------------------------------- sync jobs

def test_erp_item_sync_is_incremental_and_flags_quotes(systems):
    q = client.post("/api/rfq", json={"customer": "C2", "text": "40 kg of Steel sheet 304", "source_id": uuid.uuid4().hex, "allow_duplicate": True},
                    headers=OTHER_SALES).json()
    runs = sync.run("erp", ["items"])
    assert runs[0]["status"] == "succeeded", runs
    stats = runs[0]["stats"]
    assert stats["created"] >= 1 and product("SKU-T900") == {"cost": 1250, "list": 1999, "on_hand": 0, "active": True}
    assert product("SKU-003")["cost"] == 465 and stats["flagged_quotes"] >= 1
    detail = client.get(f"/api/quotes/{q['id']}", headers=manager_headers()).json()
    assert detail["intelligence"]["pricing_alert"]["source"] == "erp_sync"
    assert sync.run("erp", ["items"])[0]["stats"]["received"] == 0  # cursor: nothing new
    systems["erp"].patch("/_admin/items/SKU-T900", json={"standard_cost": "13.10"})
    again = sync.run("erp", ["items"])[0]["stats"]
    assert again["received"] == 1 and again["cost_changes"] == 1 and product("SKU-T900")["cost"] == 1310
    tid = other_tid()
    with session_scope() as session:
        assert session.scalar(select(m.PriceHistory.source).where(m.PriceHistory.tenant_id == tid, m.PriceHistory.cost_cents == 1310)) == "erp_sync"


def test_stock_accounts_for_unpushed_orders_and_push_is_idempotent(systems):
    sync.run("erp", ["items"])
    sync.run("erp", ["orders"])  # push anything earlier tests created
    sync.run("erp", ["stock"])
    assert product("SKU-001")["on_hand"] == _erp_available(systems, "SKU-001")
    order_id = other_order(qty=6)
    before = product("SKU-001")["on_hand"]
    sync.run("erp", ["stock"])  # the ERP doesn't know the order yet: local deduction must survive the sync
    assert product("SKU-001")["on_hand"] == before == _erp_available(systems, "SKU-001") - 6
    pushed = sync.run("erp", ["orders"])[0]
    assert pushed["status"] == "succeeded" and pushed["stats"]["pushed"] == 1
    assert sync.run("erp", ["orders"])[0]["stats"]["pending"] == 0
    sync.run("erp", ["stock"])
    assert product("SKU-001")["on_hand"] == before == _erp_available(systems, "SKU-001")
    erp_orders = systems["erp"].get("/v1/sales-orders", params={"external_ref": order_id}).json()["orders"]
    assert len(erp_orders) == 1
    with session_scope() as session:
        assert session.get(m.Order, order_id).external_ref == erp_orders[0]["order_number"]


def _erp_available(systems, sku):
    rows = systems["erp"].get("/v1/stock", params={"item_number": sku}).json()["stock"]
    return sum(r["on_hand"] - r["allocated"] for r in rows)


def test_dropped_response_is_retried_without_duplicate_erp_order(systems):
    sync.run("erp", ["orders"])
    order_id = other_order(qty=3)
    systems["erp"].post("/_admin/fault", json={"mode": "drop", "remaining": 1})
    result = sync.run("erp", ["orders"])[0]
    assert result["status"] == "succeeded" and result["stats"]["replayed"] == 1 and result["stats"]["pushed"] == 0
    assert len(systems["erp"].get("/v1/sales-orders", params={"external_ref": order_id}).json()["orders"]) == 1


def test_outage_marks_run_failed_and_opens_the_circuit(systems):
    systems["erp"].post("/_admin/fault", json={"mode": "error"})
    first = sync.run("erp")
    assert len(first) == 1 and first[0]["status"] == "failed" and first[0]["stats"]["error"]["kind"] == "unavailable"
    later = sync.run("erp")
    assert later[0]["stats"]["error"]["kind"] == "circuit_open"
    status = client.get("/api/integrations/status", headers=manager_headers()).json()["erp"]
    assert status["circuit"]["state"] == "open" and status["healthy"] is False and status["recent_runs"][0]["status"] == "failed"
    systems["erp"].post("/_admin/fault", json={"mode": "none"})


def test_crm_accounts_and_activities(systems):
    result = sync.run("crm")
    accounts, activities = result
    assert accounts["status"] == "succeeded" and activities["status"] == "succeeded"
    assert any("unknown tier 'Diamond'" in w for w in accounts["stats"]["warnings"])
    tid = other_tid()
    with session_scope() as session:
        c = session.scalar(select(m.Customer).where(m.Customer.tenant_id == tid, m.Customer.code == "C-T901"))
        assert c.crm_id == "ACC-T901" and c.discount_tier_id is None and {x.email for x in c.contacts} == {"ana@test-harbor.example"}
        acme = session.scalar(select(m.Customer).where(m.Customer.tenant_id == tid, m.Customer.code == "C1"))
        assert "dana.ortiz@acme-manufacturing.example" in {x.email for x in acme.contacts}
    again = sync.run("crm")
    assert again[0]["stats"]["received"] == 0 and again[1]["stats"]["pending"] == 0
    logged = systems["crm"].get("/v1/activities").json()["data"]
    assert len(logged) == len({a["reference"] for a in logged}) and all(a["type"] == "order_placed" for a in logged)


def test_reconciliation_reports_drift(systems):
    sync.run("all", full=True)  # this fixture's ERP is older than the stored cursor; a full resync realigns
    clean = sync.run_reconcile()
    assert clean["status"] == "succeeded"
    erp = clean["stats"]["erp"]
    assert erp["cost_mismatch"]["count"] == 0 and erp["orders_not_pushed"]["count"] == 0 and erp["stock_mismatch"]["count"] == 0
    systems["erp"].patch("/_admin/items/SKU-002", json={"standard_cost": "9.99"})
    systems["erp"].post("/v1/sales-orders", headers={"Idempotency-Key": "manual-entry-1"},
                        json={"external_ref": "entered-in-erp", "customer_account": "C1", "lines": [{"item_number": "SKU-001", "quantity": 1, "unit_price": "1.00"}],
                              "total": "1.00"})
    drift = sync.run_reconcile()["stats"]
    assert drift["erp"]["cost_mismatch"]["sample"] == [{"sku": "SKU-002", "forgeai": product("SKU-002")["cost"], "erp": 999}]
    assert drift["erp"]["erp_orders_unknown_to_forgeai"]["count"] == 1 and drift["drift"] >= 2


# ---------------------------------------------------------------- API

def test_integration_api_permissions_and_tenant_scope(systems):
    manager = manager_headers()
    assert client.post("/api/integrations/sync", json={}, headers=OTHER_SALES).status_code == 403
    assert client.post("/api/integrations/sync", json={}, headers=DEMO_MANAGER).status_code == 403  # connected to another tenant
    r = client.post("/api/integrations/sync", json={"system": "erp", "jobs": ["items"]}, headers=manager)
    assert r.status_code == 200 and r.json()["runs"][0]["job"] == "items"
    status = client.get("/api/integrations/status", headers=manager).json()
    assert status["erp"]["provider"] == "mock-erp" and status["erp"]["mode"] == "live" and "local stand-in" in status["erp"]["label"]
    assert "mock-erp-dev-key" not in repr(status) and "mock-crm-dev-key" not in repr(status)
    demo_view = client.get("/api/integrations/status", headers=DEMO_MANAGER).json()["erp"]
    assert "recent_runs" not in demo_view and demo_view["note"] == "Connected to another tenant"
    assert client.post("/api/integrations/reconcile", headers=manager).json()["job"] == "reconcile"
    assert client.get("/api/integrations/runs", headers=manager).json()[0]["system"] in ("erp", "crm", "all")
    assert client.get("/api/integrations/runs", headers=OTHER_SALES).status_code == 403


def test_unconfigured_integrations_report_simulated_mode():
    status = client.get("/api/integrations/status", headers=DEMO_MANAGER).json()
    assert status["erp"]["mode"] == "simulated" and status["erp"]["configured"] is False
    assert client.post("/api/integrations/sync", json={}, headers=DEMO_MANAGER).status_code == 409


def test_bad_credentials_are_an_auth_failure_not_an_outage(systems):
    configure("erp", client=systems["erp"], api_key="wrong", tenant="other", backoff=0, sleep=NOOP)
    systems["erp"].headers.pop("Authorization")
    run = sync.run("erp", ["items"])[0]
    assert run["stats"]["error"]["kind"] == "auth" and "wrong" not in repr(run)
    status = client.get("/api/integrations/status", headers=manager_headers()).json()["erp"]
    assert status["circuit"]["state"] == "closed"


def test_generated_datasets_match_the_demo_seed_identifiers():
    """mock_services/data/*.json come from forgeai.tools.export_mock_fixtures (demo seed + deliberate drift)."""
    erp_data = mock_erp.create_app().state.store.data
    crm_data = mock_crm.create_app().state.store.data
    skus = {i["item_number"] for i in erp_data["items"]}
    assert {"SKU-001", "SKU-1001", "SKU-9001"} <= skus and len(skus) > 300
    assert all(i["standard_cost"]["amount"].count(".") == 1 for i in erp_data["items"])
    assert {"C1", "C9101"} <= {a["external_code"] for a in crm_data["accounts"]}
    assert mock_erp.create_app().state.store.data is not mock_erp.create_app().state.store.data  # independent state


def test_erp_shipment_and_delivery_events_drive_revenue_recognition(systems):
    order_id = other_order(qty=3)
    assert sync.run("erp", ["orders"])[0]["status"] == "succeeded"
    with session_scope() as session:
        number = session.get(m.Order, order_id).external_ref
    shipped, delivered = "2026-11-02T08:00:00+00:00", "2026-11-05T15:30:00+00:00"
    assert systems["erp"].post(f"/_admin/sales-orders/{number}/status", json={"status": "shipped", "at": shipped}).status_code == 200
    run = sync.run("erp", ["order_status"])[0]
    assert run["status"] == "succeeded" and run["stats"]["shipped"] >= 1
    systems["erp"].post(f"/_admin/sales-orders/{number}/status", json={"status": "delivered", "at": delivered})
    assert sync.run("erp", ["order_status"])[0]["stats"]["delivered"] >= 1
    with session_scope() as session:
        o = session.get(m.Order, order_id)
        assert o.status == "delivered"
        assert o.shipped_at.isoformat().startswith("2026-11-02T08:00") and o.delivered_at.isoformat().startswith("2026-11-05T15:30")
    again = sync.run("erp", ["order_status"])[0]["stats"]  # idempotent replay
    assert again["delivered"] == 0 and again["shipped"] == 0 and again["rejected"] == 0
    # A transferred order can no longer be cancelled locally.
    r = client.post(f"/api/orders/{order_id}/cancel", headers=manager_headers())
    assert r.status_code == 409
