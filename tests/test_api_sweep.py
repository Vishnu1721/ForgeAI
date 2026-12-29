"""Route sweeps over the whole REST API.

Routes are enumerated from the application, so new endpoints are covered automatically:
* every non-public route rejects missing and invalid credentials (401);
* every route that takes a resource id returns 404 to another tenant (even its admin) and leaks nothing;
* the sales role is refused (403) on every manager/admin-only route, and managers on admin-only routes.
"""
import re
import uuid

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import app
from forgeai import models as m
from forgeai.api.deps import ensure_ready
from forgeai.db import session_scope
from forgeai.security import create_access_token

client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}
PUBLIC = {("GET", "/api/auth/config"), ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"), ("POST", "/api/auth/refresh")}


def api_routes(routes, prefix=""):
    """All APIRoutes, including those inside routers that newer FastAPI keeps as unflattened included routers."""
    for r in routes:
        if isinstance(r, APIRoute):
            yield prefix + r.path, r
        elif hasattr(r, "original_router") and hasattr(r, "include_context"):
            yield from api_routes(r.original_router.routes, prefix + r.include_context.prefix)


ROUTES = sorted({(method, path) for path, r in api_routes(app.routes) if path.startswith("/api/") for method in r.methods if method != "HEAD"})
FIXED = {"action": None, "kind": "branding", "sku": "SKU-001"}
BODIES = {  # minimal valid bodies so validation never masks the authorization or tenant check
    ("POST", "/api/assistant/conversations/{conversation_id}/confirm"): {"proposal_id": "p1"},
    ("POST", "/api/quotes/{quote_id}/revise"): {},
    ("PATCH", "/api/users/{user_id}"): {"role": "sales"},
    ("POST", "/api/orders/{order_id}/{action}"): {},
}


def token(tenant, role):
    with session_scope() as session:
        user = session.scalar(select(m.User).where(m.User.email == f"{role}@{tenant}.example"))
        return {"Authorization": f"Bearer {create_access_token(user.id, tenant, role, user.email)[0]}"}


def fill(path, ids, action="approve"):
    out = path
    for name in [p.strip("{}") for p in path.split("/") if p.startswith("{")]:
        value = ids.get(name) if ids else None
        if value is None:
            value = action if name == "action" else FIXED.get(name) or "zz" + uuid.uuid4().hex[:10]
        out = out.replace("{" + name + "}", str(value))
    return out


def call(method, path, headers, body=None):
    return client.request(method, path, headers=headers, json=body if method in ("POST", "PUT", "PATCH") else None)


@pytest.fixture(scope="module")
def demo_ids():
    """Real demo-tenant resources of every kind that appears in a path."""
    ensure_ready()
    q = client.post("/api/rfq", json={"customer": "C1", "text": "6 kg of Sodium chloride industrial grade", "source_id": uuid.uuid4().hex,
                                      "allow_duplicate": True}, headers=SALES).json()
    for action in ("approve", "send", "accept"):
        assert client.post(f"/api/quotes/{q['id']}/{action}", headers=SALES).status_code == 200
    escalated = client.post("/api/rfq", json={"customer": "C3", "text": "17 L of Ethanol 99%", "source_id": uuid.uuid4().hex, "allow_duplicate": True},
                            headers=SALES).json()
    assert escalated["status"] == "approval", escalated["status"]  # margin-based escalation: reasons quote margins
    conv = client.post("/api/assistant/messages", json={"message": "Is SKU-001 in stock?"}, headers=SALES).json()
    with session_scope() as session:
        order = session.scalar(select(m.Order).where(m.Order.quote_id == q["id"]))
        msg = session.scalar(select(m.OutboxMessage).where(m.OutboxMessage.quote_id == q["id"]))
        doc = session.scalar(select(m.Document).where(m.Document.quote_id == q["id"]))
        user = session.scalar(select(m.User).where(m.User.email == "sales@demo.example"))
        return {"quote_id": q["id"], "order_id": order.id, "message_id": msg.id, "document_id": doc.id, "conversation_id": conv["conversation_id"],
                "run_id": q["id"], "user_id": user.id}


def test_route_inventory_is_complete():
    assert len(ROUTES) >= 55, ROUTES  # guards against the sweep silently covering nothing


@pytest.mark.parametrize("method,path", [r for r in ROUTES if r not in PUBLIC])
def test_every_private_route_requires_valid_credentials(method, path):
    url = fill(path, None)
    for headers in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic Zm9vOmJhcg=="},
                    {"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"}):
        r = call(method, url, headers, BODIES.get((method, path), {}))
        assert r.status_code == 401, (method, path, headers, r.status_code, r.text[:200])


ID_ROUTES = [r for r in ROUTES if "{" in r[1] and r not in PUBLIC and not set(p.strip("{}") for p in r[1].split("/") if p.startswith("{")) <= {"kind", "action", "sku"}]


@pytest.mark.parametrize("method,path", ID_ROUTES)
def test_other_tenants_cannot_see_or_touch_resources_by_id(method, path, demo_ids):
    other_admin = token("other", "admin")
    actions = ["ship", "deliver", "cancel"] if "order_id" in path else ["approve", "reject", "send", "accept"] if "{action}" in path else [None]
    before = client.get(f"/api/quotes/{demo_ids['quote_id']}", headers=MANAGER).json()
    for action in actions:
        r = call(method, fill(path, demo_ids, action or "approve"), other_admin, BODIES.get((method, path), {}))
        assert r.status_code == 404, (method, path, action, r.status_code, r.text[:300])
        body = r.text
        assert demo_ids["quote_id"] not in body.replace(f"/{demo_ids['quote_id']}", "") or "not found" in body.lower()
        assert "Acme" not in body and "Sodium" not in body
    after = client.get(f"/api/quotes/{demo_ids['quote_id']}", headers=MANAGER).json()
    assert (after["status"], after["total"], after.get("version")) == (before["status"], before["total"], before.get("version"))


MANAGER_ONLY = {
    ("POST", "/api/pricing/policy"), ("POST", "/api/products/{sku}/cost"), ("POST", "/api/integrations/sync"), ("POST", "/api/integrations/reconcile"),
    ("POST", "/api/outbox/dispatch"), ("POST", "/api/outbox/{message_id}/retry"), ("POST", "/api/orders/{order_id}/{action}"),
    ("PUT", "/api/templates/{kind}"), ("DELETE", "/api/templates/{kind}"),
}
ADMIN_ONLY = {("GET", "/api/users"), ("POST", "/api/users"), ("PATCH", "/api/users/{user_id}")}


def test_permission_lists_refer_to_real_routes():
    assert MANAGER_ONLY | ADMIN_ONLY <= set(ROUTES)


@pytest.mark.parametrize("method,path", sorted(MANAGER_ONLY | ADMIN_ONLY))
def test_role_matrix_for_privileged_routes(method, path, demo_ids):
    body = BODIES.get((method, path), {})
    url = fill(path, demo_ids, "ship")
    r = call(method, url, SALES, body)
    assert r.status_code == 403, (method, path, r.status_code, r.text[:200])
    manager = call(method, url, MANAGER, body).status_code
    if (method, path) in ADMIN_ONLY:
        assert manager == 403, (method, path, manager)
    else:
        assert manager != 403, (method, path, manager)


def test_cost_fields_never_reach_sales_on_any_read_route(demo_ids):
    """GET every readable route as sales and look for cost/margin keys anywhere in JSON responses."""
    forbidden = {"cost", "cost_cents", "margin", "margin_bp", "floor_unit_price", "unit_cost", "gross_profit", "recognized_gross_profit",
                 "target_margin", "minimum_margin", "approval_reasons"}
    leaks = []
    margin_text = re.compile(r"\bmargin\b[^.;]*\d+(\.\d+)?\s*%", re.I)

    def walk(obj, where):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in forbidden and v is not None:
                    leaks.append((where, k))
                walk(v, where)
        elif isinstance(obj, list):
            for v in obj:
                walk(v, where)
        elif isinstance(obj, str) and margin_text.search(obj):
            leaks.append((where, obj[:80]))

    for method, path in ROUTES:
        if method != "GET" or (method, path) in PUBLIC or (method, path) in ADMIN_ONLY or path.endswith(("/pdf", ".csv")) or "/documents/" in path:
            continue
        r = client.get(fill(path, demo_ids), headers=SALES, params={"q": "", "unit": "kg", "description": "sodium", "quantity": 5, "customer_id": "C1"})
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/json"):
            walk(r.json(), path)
    assert not leaks, leaks
