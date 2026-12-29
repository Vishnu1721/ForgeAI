"""Relational schema, tenant isolation, transactions, concurrency, cache, seed and migration tests.

Runs on SQLite by default and on PostgreSQL when FORGE_TEST_DATABASE_URL is set.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import app
from forgeai import cache
from forgeai import models as m
from forgeai import services as s
from forgeai.api.deps import Principal, ensure_ready
from forgeai.api.quotes import transition
from forgeai.db import session_scope

ROOT = Path(__file__).resolve().parent.parent
client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}
OTHER = {"Authorization": "Bearer other-sales"}


def _rfq(text, customer="C1", headers=SALES):
    r = client.post("/api/rfq", json={"customer": customer, "text": text, "source_id": uuid.uuid4().hex, "allow_duplicate": True}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _to_sent(qid):
    for action in ("approve", "send"):
        assert client.post(f"/api/quotes/{qid}/{action}", headers=MANAGER).status_code == 200


def _set_stock(sku, on_hand, tenant="demo"):
    with session_scope() as session:
        p = s.get_product(session, s.tenant_id(session, tenant), sku)
        p.inventory.on_hand = on_hand
        p.inventory.reserved = 0


def _stock(sku, tenant="demo"):
    with session_scope() as session:
        return s.get_product(session, s.tenant_id(session, tenant), sku).inventory.on_hand


def test_constraints_reject_invalid_rows():
    ensure_ready()
    with pytest.raises(IntegrityError):
        with session_scope() as session:
            tid = s.tenant_id(session, "demo")
            session.add(m.Product(tenant_id=tid, sku="SKU-001", name="dup", unit="kg", cost_cents=1))
    with pytest.raises(IntegrityError):
        with session_scope() as session:
            p = s.get_product(session, s.tenant_id(session, "demo"), "SKU-002")
            p.inventory.on_hand = -1
    with pytest.raises(IntegrityError):
        with session_scope() as session:
            p = s.get_product(session, s.tenant_id(session, "demo"), "SKU-002")
            p.cost_cents = 0


def test_transaction_rolls_back_on_error():
    before = _stock("SKU-004")
    with pytest.raises(RuntimeError):
        with session_scope() as session:
            p = s.get_product(session, s.tenant_id(session, "demo"), "SKU-004")
            p.inventory.on_hand = 1
            raise RuntimeError("boom")
    assert _stock("SKU-004") == before


def test_tenant_isolation_across_resources():
    q = _rfq("10 kg of Sodium chloride industrial grade")
    for path in (f"/api/quotes/{q['id']}", f"/api/workflows/{q['id']}", f"/api/quotes/{q['id']}/email"):
        assert client.get(path, headers=OTHER).status_code == 404
    assert client.post(f"/api/quotes/{q['id']}/approve", headers=OTHER).status_code == 404
    other_quotes = client.get("/api/quotes", headers=OTHER).json()
    assert all(x["id"] != q["id"] for x in other_quotes)
    # Same SKU exists in both tenants as separate rows; a cost change in one tenant does not leak.
    assert client.post("/api/products/SKU-003/cost", json={"cost": 999}, headers=MANAGER).status_code == 200
    token = client.post("/api/auth/login", json={"email": "manager@other.example", "password": "ForgeAI-Demo-2026!"}).json()["access_token"]
    other_cost = client.get("/api/products?q=SKU-003", headers={"Authorization": f"Bearer {token}"}).json()
    assert other_cost[0]["cost"] == 450


def test_quote_numbers_and_price_history():
    q = _rfq("5 kg of Sodium chloride industrial grade")
    assert q["number"].startswith("Q-") and q["valid_until"]
    client.post("/api/products/SKU-001/cost", json={"cost": 121}, headers=MANAGER)
    with session_scope() as session:
        tid = s.tenant_id(session, "demo")
        pid = s.get_product(session, tid, "SKU-001").id
        history = session.scalars(select(m.PriceHistory).where(m.PriceHistory.product_id == pid).order_by(m.PriceHistory.id)).all()
        assert history[-1].cost_cents == 121 and history[-1].previous_cost_cents == 120
    client.post("/api/products/SKU-001/cost", json={"cost": 120}, headers=MANAGER)


def test_concurrent_acceptance_creates_exactly_one_order():
    _set_stock("SKU-005", 100000)
    q = _rfq("100 m of Copper wire")
    _to_sent(q["id"])
    principal = Principal(tenant="demo", role="sales", actor="demo-sales")

    def accept(_):
        try:
            transition(action="accept", quote_id=q["id"], p=principal)
            return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(accept, range(8)))
    assert results.count(200) == 1 and set(results) <= {200, 409}
    with session_scope() as session:
        assert session.scalar(select(func.count()).select_from(m.Order).where(m.Order.quote_id == q["id"])) == 1
    assert _stock("SKU-005") == 100000 - 100


def test_inventory_race_never_oversells():
    _set_stock("SKU-005", 1000)
    quotes = [_rfq("600 m of Copper wire") for _ in range(3)]
    for q in quotes:
        _to_sent(q["id"])
    principal = Principal(tenant="demo", role="sales", actor="demo-sales")

    def accept(qid):
        try:
            transition(action="accept", quote_id=qid, p=principal)
            return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(accept, [q["id"] for q in quotes]))
    assert results.count(200) == 1 and results.count(409) == 2
    assert _stock("SKU-005") == 400
    _set_stock("SKU-005", 10000)


def test_four_eyes_rule_for_manager_approval():
    big = _rfq("5000 m of Copper wire", headers=MANAGER)  # exceeds approval threshold, submitted by the manager
    assert big["status"] == "approval"
    r = client.post(f"/api/quotes/{big['id']}/approve", headers=MANAGER)
    assert r.status_code == 403 and "Four-eyes" in r.json()["detail"]
    assert client.post(f"/api/quotes/{big['id']}/approve", headers=SALES).status_code == 403


def test_cache_generation_invalidation():
    with session_scope() as session:
        tid = s.tenant_id(session, "demo")
    key = cache.tenant_key(tid, "probe")
    cache.set_json(key, {"v": 1})
    assert cache.get_json(key) == {"v": 1}
    cache.bump(tid)
    assert cache.get_json(cache.tenant_key(tid, "probe")) is None


def test_readiness_endpoint():
    r = client.get("/readyz")
    assert r.status_code == 200 and r.json()["checks"]["database"]["healthy"]
    assert client.get("/healthz").json() == {"status": "ok"}


def _run(args, env):
    return subprocess.run([sys.executable, *args], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT), **env}, capture_output=True, text=True, timeout=180)


def test_demo_seed_is_reproducible_and_large_enough():
    counts = []
    for _ in range(2):
        db = os.path.join(tempfile.mkdtemp(), "demo.db")
        r = _run(["-m", "forgeai.seed", "--profile", "demo"], {"FORGE_DB": db, "DATABASE_URL": ""})
        assert r.returncode == 0, r.stderr
        con = sqlite3.connect(db)
        counts.append(con.execute("""select t.slug, (select count(*) from products p where p.tenant_id=t.id),
            (select count(*) from customers c where c.tenant_id=t.id), (select count(*) from quotes q where q.tenant_id=t.id),
            (select sum(total_cents) from quotes q where q.tenant_id=t.id) from tenants t order by t.slug""").fetchall())
    assert counts[0] == counts[1]
    demo = next(row for row in counts[0] if row[0] == "demo")
    assert demo[1] >= 300 and demo[2] >= 30 and demo[3] >= 100 and len(counts[0]) >= 3


def test_alembic_downgrade_and_upgrade_roundtrip():
    db = os.path.join(tempfile.mkdtemp(), "mig.db")
    env = {"FORGE_DB": db, "DATABASE_URL": ""}
    for cmd in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
        r = _run(["-m", "alembic", *cmd], env)
        assert r.returncode == 0, r.stderr
    assert "quote_lines" in {row[0] for row in sqlite3.connect(db).execute("select name from sqlite_master where type='table'")}


def test_legacy_prototype_import():
    src = os.path.join(tempfile.mkdtemp(), "legacy.db")
    con = sqlite3.connect(src)
    for table in ["products", "customers", "quotes", "audit", "orders", "inbox", "outbox", "settings", "workflows"]:
        con.execute(f"CREATE TABLE {table}(tenant TEXT,id TEXT,data TEXT,PRIMARY KEY(tenant,id))")
    con.execute("INSERT INTO products VALUES('demo','SKU-001',?)", (json.dumps({"name": "Salt", "unit": "kg", "cost": 120, "stock": 50}),))
    con.execute("INSERT INTO customers VALUES('demo','C1',?)", (json.dumps({"name": "Acme", "discount": 5, "contract": {"SKU-001": 150}}),))
    item = {"sku": "SKU-001", "name": "Salt", "quantity": 10, "unit": "kg", "cost": 1200, "total": 1500, "margin": 20.0, "pricing": {}}
    con.execute("INSERT INTO quotes VALUES('demo','q1',?)", (json.dumps({"customer": "C1", "text": "10 kg of Salt", "items": [item], "issues": [], "total": 1500, "cost": 1200, "status": "ordered"}),))
    con.execute("INSERT INTO orders VALUES('demo','q1',?)", (json.dumps({"quote_id": "q1", "total": 1500, "status": "reserved"}),))
    con.commit()
    target = os.path.join(tempfile.mkdtemp(), "new.db")
    r = _run(["-m", "forgeai.tools.migrate_data", "legacy", "--source", src, "--target", target], {})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"products": 1, "customers": 1, "quotes": 1, "orders": 1, "outbox": 0, "audit": 0}
    new = sqlite3.connect(target)
    assert new.execute("select unit_price_cents from contracts").fetchone() == (150,)
    assert new.execute("select quantity, total_cents from quote_lines").fetchone() == (10, 1500)
