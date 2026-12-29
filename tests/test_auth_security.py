"""Authentication, authorization, tenant isolation and hardening tests."""
import base64
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from app import app
from forgeai.security import create_access_token

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "ForgeAI-Demo-2026!"
client = TestClient(app)


def login(email, password=PASSWORD, c=client):
    return c.post("/api/auth/login", json={"email": email, "password": password})


def bearer(email, password=PASSWORD):
    r = login(email, password)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def new_user(role="sales", tenant_admin="admin@demo.example"):
    email = f"user-{uuid.uuid4().hex[:8]}@demo.example"
    r = client.post("/api/users", json={"email": email, "name": "Test User", "role": role, "password": PASSWORD}, headers=bearer(tenant_admin))
    assert r.status_code == 201, r.text
    return email, r.json()["id"]


def test_login_issues_jwt_and_secure_refresh_cookie():
    r = login("sales@demo.example")
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["user"]["role"] == "sales" and "password" not in json.dumps(body)
    cookie = r.headers["set-cookie"]
    assert "forgeai_refresh=" in cookie and "HttpOnly" in cookie and "samesite=strict" in cookie.lower() and "Path=/api/auth" in cookie
    me = client.get("/api/me", headers={"Authorization": f"Bearer {body['access_token']}"}).json()
    assert me["email"] == "sales@demo.example" and me["tenant"] == "demo" and me["demo"] is False


def test_invalid_credentials_are_indistinguishable():
    a = login("sales@demo.example", "Wrong-Password-123!")
    b = login("nobody@demo.example", "Wrong-Password-123!")
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_account_lockout_after_repeated_failures():
    email, _ = new_user()
    for _ in range(5):
        assert login(email, "Wrong-Password-123!").status_code == 401
    assert login(email).status_code == 401  # locked even with the right password
    audit = client.get("/api/audit?q=login_failed", headers=bearer("manager@demo.example")).json()
    assert any(a["actor"] == email and a["details"]["reason"] == "locked" for a in audit)


def test_tampered_forged_and_alg_none_tokens_rejected():
    token = login("sales@demo.example").json()["access_token"]
    header, payload, sig = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["role"] = "admin"
    forged_payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    assert client.get("/api/me", headers={"Authorization": f"Bearer {header}.{forged_payload}.{sig}"}).status_code == 401
    other_secret = jwt.encode({**claims, "exp": int(time.time()) + 600}, "attacker-secret-attacker-secret-1234", algorithm="HS256")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {other_secret}"}).status_code == 401
    none_alg = jwt.encode({**claims, "exp": int(time.time()) + 600}, None, algorithm="none")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {none_alg}"}).status_code == 401


def test_expired_token_rejected(monkeypatch):
    monkeypatch.setenv("JWT_ACCESS_TTL_SECONDS", "-5")
    token, _ = create_access_token(1, "demo", "sales", "sales@demo.example")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_refresh_rotation_and_reuse_detection():
    c = TestClient(app)
    first = login("manager@demo.example", c=c)
    old_cookie = first.cookies.get("forgeai_refresh")
    rotated = c.post("/api/auth/refresh")
    assert rotated.status_code == 200 and rotated.json()["access_token"] != first.json()["access_token"]
    new_cookie = rotated.cookies.get("forgeai_refresh")
    assert new_cookie and new_cookie != old_cookie
    attacker = TestClient(app)
    attacker.cookies.set("forgeai_refresh", old_cookie, path="/api/auth")
    replay = attacker.post("/api/auth/refresh")
    assert replay.status_code == 401 and "reuse" in replay.json()["detail"]
    legit = TestClient(app)
    legit.cookies.set("forgeai_refresh", new_cookie, path="/api/auth")
    assert legit.post("/api/auth/refresh").status_code == 401  # whole family revoked


def test_logout_revokes_access_and_refresh_tokens():
    c = TestClient(app)
    r = login("sales@demo.example", c=c)
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    cookie = r.cookies.get("forgeai_refresh")
    assert c.post("/api/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401
    replay = TestClient(app)
    replay.cookies.set("forgeai_refresh", cookie, path="/api/auth")
    assert replay.post("/api/auth/refresh").status_code == 401


def test_cross_tenant_access_is_denied():
    q = client.post("/api/rfq", json={"customer": "C1", "text": "7 kg of Sodium chloride industrial grade", "source_id": uuid.uuid4().hex},
                    headers=bearer("sales@demo.example")).json()
    other = bearer("manager@other.example")
    assert client.get(f"/api/quotes/{q['id']}", headers=other).status_code == 404
    assert client.post(f"/api/quotes/{q['id']}/approve", headers=other).status_code == 404
    assert all(x["id"] != q["id"] for x in client.get("/api/quotes", headers=other).json())
    demo_users = client.get("/api/users", headers=bearer("admin@demo.example")).json()
    other_admin = bearer("admin@other.example")
    assert all(u["tenant"] == "other" for u in client.get("/api/users", headers=other_admin).json())
    assert client.patch(f"/api/users/{demo_users[0]['id']}", json={"active": False}, headers=other_admin).status_code == 404


def test_privilege_escalation_is_blocked():
    sales = bearer("sales@demo.example")
    manager = bearer("manager@demo.example")
    admin_headers = bearer("admin@demo.example")
    me = client.get("/api/me", headers=sales).json()
    assert client.post("/api/users", json={"email": "x@demo.example", "name": "x", "role": "admin", "password": PASSWORD}, headers=sales).status_code == 403
    assert client.patch(f"/api/users/{me['user_id']}", json={"role": "admin"}, headers=sales).status_code == 403
    assert client.get("/api/users", headers=manager).status_code == 403
    assert client.post("/api/pricing/policy", json={"target_margin": 5, "minimum_margin": 1, "volume_threshold": 1, "volume_discount": 0,
                                                    "approval_total": 1}, headers=sales).status_code == 403
    assert client.post("/api/products/SKU-001/cost", json={"cost": 1}, headers=sales).status_code == 403
    big = client.post("/api/rfq", json={"customer": "C3", "text": "9000 m of Copper wire", "source_id": uuid.uuid4().hex}, headers=sales).json()
    assert big["status"] == "approval"
    assert client.post(f"/api/quotes/{big['id']}/approve", headers=sales).status_code == 403
    admin_me = client.get("/api/me", headers=admin_headers).json()
    assert client.patch(f"/api/users/{admin_me['user_id']}", json={"role": "sales"}, headers=admin_headers).status_code == 403


def test_role_change_and_deactivation_apply_immediately():
    email, uid = new_user("manager")
    headers = bearer(email)
    assert client.get("/api/me", headers=headers).json()["role"] == "manager"
    admin_headers = bearer("admin@demo.example")
    client.patch(f"/api/users/{uid}", json={"role": "sales"}, headers=admin_headers)
    assert client.get("/api/me", headers=headers).json()["role"] == "sales"
    client.patch(f"/api/users/{uid}", json={"active": False}, headers=admin_headers)
    assert client.get("/api/me", headers=headers).status_code == 401
    assert login(email).status_code == 401


def test_internal_costs_hidden_from_sales_role():
    sales, manager = bearer("sales@demo.example"), bearer("manager@demo.example")
    q = client.post("/api/rfq", json={"customer": "C2", "text": "40 L of Ethanol 99%", "source_id": uuid.uuid4().hex}, headers=sales).json()
    for path in ("/api/products", "/api/quotes", f"/api/quotes/{q['id']}", "/api/catalog/search?description=Ethanol%2099%25&unit=L",
                 "/api/selling/recommendations?description=ethanol&unit=L&customer_id=C2&quantity=5", "/api/guidance/SKU-002"):
        body = json.dumps(client.get(path, headers=sales).json())
        assert '"cost"' not in body and '"margin"' not in body, path
    assert client.get("/api/analytics/summary", headers=sales).json()["gross_profit"] is None
    assert '"cost"' in json.dumps(client.get(f"/api/quotes/{q['id']}", headers=manager).json())
    assert client.post(f"/api/quotes/{q['id']}/approve", headers=sales).status_code == 200
    email = client.get(f"/api/quotes/{q['id']}/email", headers=manager).json()
    internal_cost = client.get(f"/api/quotes/{q['id']}", headers=manager).json()["cost"]
    assert "cost" not in email["body"].lower() and f"{internal_cost / 100:,.2f}" not in email["body"]


def test_demo_tokens_can_be_disabled(monkeypatch):
    monkeypatch.setenv("FORGE_DEMO_AUTH", "false")
    assert client.get("/api/me", headers={"Authorization": "Bearer demo-sales"}).status_code == 401


def _python(code, env):
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(ROOT), **env})


def test_production_guard_rejects_insecure_configuration():
    weak = _python("import forgeai.main", {"FORGE_ENV": "production", "JWT_SECRET": "short"})
    assert weak.returncode != 0 and "JWT_SECRET" in weak.stderr
    demo = _python("import forgeai.main", {"FORGE_ENV": "production", "JWT_SECRET": "x" * 40, "FORGE_DEMO_AUTH": "true"})
    assert demo.returncode != 0 and "FORGE_DEMO_AUTH" in demo.stderr
    ok = _python(
        "from fastapi.testclient import TestClient; import forgeai.main as m; c=TestClient(m.app);"
        "print(c.get('/api/me', headers={'Authorization':'Bearer demo-sales'}).status_code, c.get('/docs').status_code)",
        {"FORGE_ENV": "production", "JWT_SECRET": "x" * 40, "FORGE_SEED": "none", "FORGE_DB": os.path.join(os.environ.get("TMPDIR", "/tmp"), f"prod-{uuid.uuid4().hex}.db"), "DATABASE_URL": ""},
    )
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.split() == ["401", "404"]


def test_cors_allows_only_configured_origins(monkeypatch):
    monkeypatch.setenv("FORGE_CORS_ORIGINS", "https://app.forge.example")
    from forgeai.main import create_app

    c = TestClient(create_app())
    ok = c.options("/api/me", headers={"Origin": "https://app.forge.example", "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "https://app.forge.example"
    bad = c.options("/api/me", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in bad.headers
    assert "access-control-allow-origin" not in client.get("/api/auth/config", headers={"Origin": "https://evil.example"}).headers


def test_security_headers_and_body_limit():
    r = client.get("/api/auth/config")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in r.headers["content-security-policy"] and r.headers["cache-control"] == "no-store"
    big = client.post("/api/rfq", content=b"x" * (3 * 1024 * 1024 + 10), headers={"Authorization": "Bearer demo-sales", "Content-Type": "application/json"})
    assert big.status_code == 413


@pytest.mark.parametrize("name,data", [("rfq.pdf", b"PK\x03\x04 not really a pdf"), ("rfq.xlsx", b"%PDF-1.7 not a workbook"), ("rfq.txt", b"500 kg\x00 of salt")])
def test_upload_content_validation(name, data):
    r = client.post("/api/documents/preview", files={"file": (name, data)}, headers={"Authorization": "Bearer demo-sales"})
    assert r.status_code == 422


def test_weak_passwords_rejected():
    r = client.post("/api/users", json={"email": "weak@demo.example", "name": "Weak", "role": "sales", "password": "password12345"},
                    headers=bearer("admin@demo.example"))
    assert r.status_code == 422


def test_api_and_login_rate_limits(monkeypatch):
    email, _ = new_user()
    headers = bearer(email)
    monkeypatch.setenv("FORGE_RATE_LIMIT_PER_MINUTE", "3")
    codes = [client.get("/api/me", headers=headers).status_code for _ in range(5)]
    assert codes[:2] == [200, 200] and 429 in codes
    monkeypatch.setenv("FORGE_LOGIN_RATE_PER_EMAIL", "2")
    target = f"rl-{uuid.uuid4().hex[:6]}@demo.example"
    codes = [login(target, "Wrong-Password-123!").status_code for _ in range(4)]
    assert codes[-1] == 429
