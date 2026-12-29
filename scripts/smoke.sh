#!/usr/bin/env bash
# End-to-end smoke test against a running stack (./scripts/start.sh [lite|full]), through the web UI's /api proxy.
# RFQ → quote → manager approval → send → customer acceptance → order → ship → deliver. Uses the demo bearer tokens,
# so it needs FORGE_DEMO_AUTH=true (the default outside production).
set -euo pipefail
BASE="${1:-http://localhost:${FORGE_WEB_PORT:-3000}}"
run="$(date +%s)"
python3 - "$BASE" "$run" <<'PY'
import json, sys, time, urllib.error, urllib.request

base, run = sys.argv[1].rstrip("/"), sys.argv[2]

def call(method, path, token, body=None):
    req = urllib.request.Request(f"{base}/api{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"FAIL {method} {path}: HTTP {e.code} {e.read()[:300]!r}")

def step(msg):
    print(f"  ok  {msg}")

qty = 11 + int(run) % 37  # small (within stock) and varied per run (duplicate-RFQ detection)
q = call("POST", "/rfq", "demo-sales", {"text": f"{qty} kg Potassium chloride food grade\n60 m Tinned copper wire 6mm2",
                                         "customer": "C2", "source_id": f"smoke-{run}"})
assert q["status"] in ("review", "approval"), (q["status"], q.get("issues"))
assert [i["sku"] for i in q["items"]] == ["SKU-1063", "SKU-1138"], q["items"]
COST_KEYS = {"cost", "margin", "margin_bp", "floor_unit_price", "target_margin", "minimum_margin", "approval_reasons"}

def keys(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from keys(v)
    elif isinstance(o, list):
        for v in o:
            yield from keys(v)

assert not COST_KEYS & set(keys(q)), "cost or margin data leaked to the sales role"
step(f"RFQ → quote {q.get('number') or q['id']} ({q['status']}, total {q['total'] / 100:,.2f})")
q = call("POST", f"/quotes/{q['id']}/approve", "demo-manager")
assert q["status"] == "approved", q["status"]
step("manager approved")
q = call("POST", f"/quotes/{q['id']}/send", "demo-sales")
assert q["status"] == "sent", q["status"]
step("sent to customer (outbox)")
q = call("POST", f"/quotes/{q['id']}/accept", "demo-sales")
assert q["status"] in ("ordered", "accepted"), q["status"]
step(f"customer accepted → {q['status']}")
order = None
for _ in range(30):
    orders = call("GET", f"/orders?q={q['id']}", "demo-manager")
    items = orders["items"] if isinstance(orders, dict) else orders
    order = next((o for o in items if o.get("quote_id") == q["id"]), None)
    if order:
        break
    time.sleep(1)
assert order, "no order was created"
step(f"order {order['id']} ({order['status']})")
order = call("POST", f"/orders/{order['id']}/ship", "demo-manager", {})
assert order["status"] == "shipped", order["status"]
order = call("POST", f"/orders/{order['id']}/deliver", "demo-manager", {})
assert order["status"] == "delivered", order["status"]
step("shipped → delivered (revenue recognized)")
outbox = call("GET", "/outbox?limit=50", "demo-manager")
msgs = [m for m in (outbox["items"] if isinstance(outbox, dict) else outbox) if m.get("quote_id") == q["id"]]
step(f"outbox: {', '.join(sorted(f'{m['kind']}={m['status']}' for m in msgs)) or 'none'}")
print("SMOKE TEST PASSED")
PY
