"""Operational CLIs: user administration, legacy import, database copy, embedding index and mock-fixture generation.

CLIs that use the process-wide database run as subprocesses against their own temporary SQLite files.
"""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai.tools.migrate_data import copy_database, import_legacy

ROOT = Path(__file__).resolve().parents[1]
STRONG = "Correct-Horse-Battery-9!"


def run(args, tmp_path, **env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("FORGE_", "DATABASE_URL", "REDIS_URL", "OTEL_"))}
    base.update({"PYTHONPATH": str(ROOT), "FORGE_DB": str(tmp_path / "cli.db"), "FORGE_SEED": "minimal", "FORGE_OTEL_ENABLED": "false", **env})
    return subprocess.run([sys.executable, "-m", *args], cwd=ROOT, env=base, capture_output=True, text=True, timeout=180)


def seed(tmp_path):
    r = subprocess.run([sys.executable, "-c", "from forgeai.api.deps import ensure_ready; ensure_ready()"], cwd=ROOT,
                       env={**{k: v for k, v in os.environ.items() if not k.startswith(("FORGE_", "DATABASE_URL", "REDIS_URL"))},
                            "PYTHONPATH": str(ROOT), "FORGE_DB": str(tmp_path / "cli.db"), "FORGE_SEED": "minimal", "FORGE_OTEL_ENABLED": "false"},
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr


def test_production_bootstrap_tenant_then_admin_then_login(tmp_path):
    """An empty production database (no demo seed): create a tenant, then its first admin, who can then sign in."""
    users = ["forgeai.tools.users"]
    env = {"FORGE_SEED": "none", "FORGE_NEW_USER_PASSWORD": STRONG}
    missing = run([*users, "create", "--tenant", "acme", "--email", "ops@acme.example", "--name", "Ops", "--role", "admin"], tmp_path, **env)
    assert missing.returncode != 0 and "tenant create" in missing.stderr
    assert run([*users, "tenant", "create", "--slug", "Bad Slug!", "--name", "x"], tmp_path, **env).returncode != 0
    created = run([*users, "tenant", "create", "--slug", "acme", "--name", "Acme Industrial"], tmp_path, **env)
    assert created.returncode == 0 and created.stdout.strip() == "Created tenant acme", created.stderr
    assert run([*users, "tenant", "create", "--slug", "acme", "--name", "Again"], tmp_path, **env).stdout.strip() == "Tenant acme already exists"
    weak = run([*users, "create", "--tenant", "acme", "--email", "ops@acme.example", "--name", "Ops", "--role", "admin"], tmp_path,
               FORGE_SEED="none", FORGE_NEW_USER_PASSWORD="short")
    assert weak.returncode != 0
    ok = run([*users, "create", "--tenant", "acme", "--email", "Ops@Acme.example", "--name", "Ops", "--role", "admin"], tmp_path, **env)
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.strip() == "Created admin ops@acme.example in tenant acme" and STRONG not in ok.stdout + ok.stderr
    dup = run([*users, "create", "--tenant", "acme", "--email", "ops@acme.example", "--name", "Ops", "--role", "sales"], tmp_path, **env)
    assert dup.returncode != 0 and "already exists" in dup.stderr
    probe = ("from fastapi.testclient import TestClient; from app import app; c = TestClient(app); "
             f"r = c.post('/api/auth/login', json={{'email': 'ops@acme.example', 'password': '{STRONG}'}}); "
             "me = c.get('/api/me', headers={'Authorization': 'Bearer ' + r.json()['access_token']}).json(); "
             "p = c.get('/api/pricing/policy', headers={'Authorization': 'Bearer ' + r.json()['access_token']}); "
             "print(r.status_code, me['tenant'], me['role'], p.status_code)")
    login = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, capture_output=True, text=True, timeout=120,
                           env={**{k: v for k, v in os.environ.items() if not k.startswith(("FORGE_", "DATABASE_URL", "REDIS_URL"))},
                                "PYTHONPATH": str(ROOT), "FORGE_DB": str(tmp_path / "cli.db"), "FORGE_SEED": "none", "FORGE_OTEL_ENABLED": "false"})
    assert login.returncode == 0, login.stderr[-1500:]
    assert login.stdout.split()[-4:] == ["200", "acme", "admin", "200"]
    with sqlite3.connect(tmp_path / "cli.db") as db:
        assert db.execute("SELECT COUNT(*) FROM tenants").fetchone()[0] == 1  # nothing but what we created
        assert db.execute("SELECT COUNT(*) FROM discount_tiers").fetchone()[0] > 0


def _legacy_db(path: Path) -> None:
    db = sqlite3.connect(path)
    for table in ("products", "customers", "settings", "inbox", "quotes", "orders", "outbox", "audit"):
        db.execute(f"CREATE TABLE {table} (tenant TEXT, id TEXT, data TEXT)")
    rows = {
        "products": [("acme", "P-1", {"name": "Caustic soda", "unit": "kg", "cost": 120, "stock": 500}),
                     ("acme", "P-2", {"name": "Glycol", "unit": "L", "cost": 300, "stock": 40})],
        "customers": [("acme", "K1", {"name": "Kiln Works", "discount": 5, "contract": {"P-1": 150}}),
                      ("acme", "K2", {"name": "Lathe Co", "discount": 0})],
        "settings": [("acme", "pricing", {"target_margin": 30, "minimum_margin": 15, "approval_threshold": 500000})],
        "inbox": [("acme", "q1", {"source_id": "mail-1"})],
        "quotes": [("acme", "q1", {"customer": "K1", "status": "ordered", "total": 1500, "cost": 1200, "text": "10 kg caustic soda",
                                   "items": [{"sku": "P-1", "name": "Caustic soda", "quantity": 10, "unit": "kg", "total": 1500, "cost": 1200,
                                              "margin": 20.0}], "created_at": 1767225600}),
                   ("acme", "q2", {"customer": "UNKNOWN", "status": "review", "total": 1})],
        "orders": [("acme", "o1", {"quote_id": "q1", "total": 1500, "status": "reserved", "created_at": 1767312000})],
        "outbox": [("acme", "q1", {"message": {"subject": "Quotation", "body": "..."}, "delivery": "simulated"})],
        "audit": [("acme", "a1", {"action": "approve", "record": "q1", "actor": "legacy-user"})],
    }
    for table, items in rows.items():
        db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)", [(t, i, json.dumps(d)) for t, i, d in items])
    db.commit()
    db.close()


def test_legacy_import_maps_records_and_skips_orphans(tmp_path):
    _legacy_db(tmp_path / "legacy.db")
    target = tmp_path / "imported.db"
    counts = import_legacy(str(tmp_path / "legacy.db"), str(target))
    assert counts == {"products": 2, "customers": 2, "quotes": 1, "orders": 1, "outbox": 1, "audit": 1}
    engine = create_engine(f"sqlite:///{target}")
    with Session(engine) as s:
        tenant = s.scalar(select(m.Tenant).where(m.Tenant.slug == "acme"))
        k1 = s.scalar(select(m.Customer).where(m.Customer.code == "K1"))
        assert k1.discount_tier.percent == 5 and k1.contracts[0].unit_price_cents == 150
        line = s.scalar(select(m.QuoteLine).where(m.QuoteLine.quote_id == "q1"))
        assert (line.quantity, line.unit_price_cents, line.margin_bp) == (10, 150, 2000)
        assert s.get(m.Inventory, s.scalar(select(m.Product.id).where(m.Product.sku == "P-1"))).on_hand == 500
        assert s.scalar(select(m.PricingPolicyVersion).where(m.PricingPolicyVersion.tenant_id == tenant.id)) is not None
    engine.dispose()


def test_legacy_import_is_atomic(tmp_path):
    _legacy_db(tmp_path / "legacy.db")
    with sqlite3.connect(tmp_path / "legacy.db") as db:  # a malformed record late in the import
        db.execute("INSERT INTO orders VALUES ('acme', 'o2', ?)", (json.dumps({"quote_id": "q1"}),))  # missing total
    target = tmp_path / "atomic.db"
    with pytest.raises(KeyError):
        import_legacy(str(tmp_path / "legacy.db"), str(target))
    engine = create_engine(f"sqlite:///{target}")
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(m.Product)) == 0 and s.scalar(select(func.count()).select_from(m.Tenant)) == 0
    engine.dispose()


def test_copy_database_round_trip_and_refuses_non_empty_target(tmp_path):
    seed(tmp_path)
    seeded = run(["forgeai.tools.users", "create", "--tenant", "demo", "--email", "copy@demo.example", "--name", "C", "--role", "sales"],
                 tmp_path, FORGE_NEW_USER_PASSWORD=STRONG)
    assert seeded.returncode == 0, seeded.stderr
    source, target = tmp_path / "cli.db", tmp_path / "copy.db"
    counts = copy_database(str(source), str(target))
    with sqlite3.connect(source) as a, sqlite3.connect(target) as b:
        for table in ("tenants", "users", "products", "customers", "inventory", "contracts", "pricing_policy_versions"):
            n = a.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert n == b.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == counts[table], table
        assert b.execute("SELECT COUNT(*) FROM users WHERE email = 'copy@demo.example'").fetchone()[0] == 1
    with pytest.raises(SystemExit, match="not empty"):
        copy_database(str(source), str(target))


def test_embedding_cli_indexes_and_searches(tmp_path):
    seed(tmp_path)
    r = run(["forgeai.tools.embeddings", "--tenant", "demo", "--query", "sodium chloride", "--unit", "kg"], tmp_path)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    index = json.loads(lines[0])
    assert index["demo"]["products"] == 5 and index["model"]
    assert lines[1].split()[1] == "SKU-001" and lines[-1].split()[0] in ("selected", "clarify")


def test_committed_mock_fixtures_match_the_generator(tmp_path):
    """mock_services/data/*.json must be regenerated when the demo seed changes (python -m forgeai.tools.export_mock_fixtures)."""
    code = ("import json, sys; from forgeai.tools.export_mock_fixtures import build; erp, crm = build(); "
            "json.dump({'erp': erp, 'crm': crm}, sys.stdout, sort_keys=True)")
    base = {k: v for k, v in os.environ.items() if not k.startswith(("FORGE_", "DATABASE_URL", "REDIS_URL"))}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**base, "PYTHONPATH": str(ROOT), "FORGE_OTEL_ENABLED": "false"},
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    generated = json.loads(r.stdout)
    for name in ("erp", "crm"):
        committed = json.loads((ROOT / "mock_services" / "data" / f"{name}.json").read_text())
        assert generated[name] == committed, f"{name}.json is stale; run python -m forgeai.tools.export_mock_fixtures"


@pytest.mark.parametrize("module", ["forgeai.tools.users", "forgeai.tools.migrate_data", "forgeai.tools.embeddings",
                                    "forgeai.documents.mailer", "forgeai.integrations.sync"])
def test_cli_help(module, tmp_path):
    r = run([module, "--help"], tmp_path)
    assert r.returncode == 0 and "usage" in r.stdout.lower(), r.stderr
