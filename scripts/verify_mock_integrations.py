#!/usr/bin/env python3
"""Verify the local mock ERP/CRM HTTP integrations on an isolated full demo."""
from __future__ import annotations

import argparse
from decimal import Decimal
import json
import uuid
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class VerificationFailure(RuntimeError):
    pass


def check(ok, message):
    if not ok:
        raise VerificationFailure(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LocalHTTP:
    def __init__(self, base):
        parsed = urlsplit(base)
        check(parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
              and not (parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path.strip("/")),
              "Only loopback demo services are supported")
        self.base = base.rstrip("/")
        self.opener = build_opener(NoRedirect())

    def request(self, path, method="GET", token=None, body=None, extra_headers=None, expected=200):
        headers = {"Content-Type": "application/json", **(extra_headers or {})}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = Request(self.base + path, method=method, headers=headers,
                      data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(req, timeout=180) as res:
                check(res.status == expected, f"{path}: expected {expected}, got {res.status}")
                data = res.read()
                return json.loads(data or b"null")
        except HTTPError as exc:
            if exc.code == expected:
                return None
            raise VerificationFailure(f"{method} {path}: HTTP {exc.code} (expected {expected})") from None
        except (URLError, TimeoutError, ValueError) as exc:
            raise VerificationFailure(f"{method} {path}: {type(exc).__name__}") from None


def verify(api, erp, crm):
    manager, sales = "demo-manager", "demo-sales"
    erp_headers = {"Authorization": "Bearer mock-erp-dev-key"}
    crm_headers = {"X-API-Key": "mock-crm-dev-key"}
    check(api.request("/readyz")["checks"]["database"]["dialect"] == "postgresql", "Use the full profile")
    for client, service in ((erp, "mock-erp"), (crm, "mock-crm")):
        check(client.request("/health")["service"] == service, f"Expected {service}, never a vendor endpoint")
    status = api.request("/api/integrations/status", token=manager)
    for system in ("erp", "crm"):
        st = status[system]
        check(st["provider"] == f"mock-{system}" and st["configured"] and st["healthy"]
              and st["mode"] == "live" and st["tenant"] == "demo", f"{system} is not the healthy local HTTP connector")
    api.request("/api/integrations/sync", "POST", sales, {"system": "erp", "jobs": ["items"]}, expected=403)
    print("PASS live local mock connectors and sales write permission boundary")

    def sync(system, jobs, full=False, allow_partial=False):
        result = api.request("/api/integrations/sync", "POST", manager,
                             {"system": system, "jobs": jobs, "full": full})["runs"]
        check(len(result) == len(jobs), "One recorded run required for each requested job")
        for r in result:
            check(r["status"] in (("succeeded", "partial") if allow_partial else ("succeeded",)),
                  f"{r['system']}/{r['job']} failed: {r.get('error')}")
        return {r["job"]: r["stats"] for r in result}

    def reconcile():
        r = api.request("/api/integrations/reconcile", "POST", manager)
        check(r["status"] == "succeeded", f"Reconciliation failed: {r.get('error')}")
        return r["stats"]

    initial = reconcile()
    check(initial["drift"] > 0, "Fresh synthetic fixture should include deliberate ERP/CRM drift")
    pulled = sync("all", ["items", "stock", "accounts"], full=True)
    check(pulled["items:full"]["received"] > 0 and pulled["accounts:full"]["received"] > 0
          and pulled["stock"]["received"] > 0, "Expected real source records")
    delta = sync("all", ["items", "accounts"])
    check(delta["items"]["received"] == 0 and delta["accounts"]["received"] == 0, "Incremental cursors did not suppress unchanged records")
    after = reconcile()
    for system, fields in (("erp", ("items_missing_in_forgeai", "cost_mismatch", "stock_mismatch")),
                           ("crm", ("accounts_missing_in_forgeai", "field_mismatch"))):
        for field in fields:
            check(after[system][field]["count"] == 0, f"Unresolved {system}/{field} after pull")
    print("PASS reconciliation, full master/stock pull and incremental cursors")

    today = datetime.now(timezone.utc).date()
    params = urlencode({"customer": "C2", "from": today.isoformat(), "to": (today + timedelta(days=1)).isoformat(), "granularity": "day"})
    def revenue():
        return api.request("/api/analytics/overview?" + params, token=manager)["revenue"]["totals"]["recognized"]

    baseline = revenue()
    quote = api.request("/api/rfq", "POST", sales,
                        {"customer": "C2", "text": "3 kg of SKU-001; 5 L of SKU-002",
                         "source_id": "integration-smoke-" + uuid.uuid4().hex, "allow_duplicate": True})
    check(quote["status"] in ("review", "approval") and quote["total"] > 0
          and {i["sku"] for i in quote["items"]} == {"SKU-001", "SKU-002"}, "Unexpected RFQ result")
    qid, total = quote["id"], quote["total"]
    for action, token, expected in (("approve", manager, "approved"), ("send", sales, "sent"), ("accept", sales, "ordered")):
        r = api.request(f"/api/quotes/{qid}/{action}", "POST", token)
        check(r["status"] == expected, f"Quote {action} failed")

    def order():
        rows = api.request("/api/orders?" + urlencode({"q": qid}), token=manager)
        check(len(rows) == 1 and rows[0]["quote_id"] == qid, "Expected exactly one local order")
        return rows[0]

    local = order()
    check(local["status"] == "reserved" and local["total"] == total, "Incorrect reserved order")
    check(revenue() == baseline, "Recognition before delivery")
    # Historical fixture rows can be rejected if not present in the source. Verify this scenario's own row explicitly.
    sync("erp", ["orders"], allow_partial=True)
    sync("crm", ["activities"], allow_partial=True)

    def remote_order():
        rows = erp.request("/v1/sales-orders?" + urlencode({"external_ref": local["id"]}), extra_headers=erp_headers)["orders"]
        check(len(rows) == 1, "Expected exactly one remote ERP order")
        row = rows[0]
        check(row["external_number"] == local["number"] and row["customer_account"] == "C2"
              and Decimal(row["total"]) * 100 == total, "ERP order identity or money mismatch")
        check({x["item_number"]: x["quantity"] for x in row["lines"]} == {"SKU-001": 3, "SKU-002": 5}, "ERP line mismatch")
        return row

    def remote_activity():
        rows = crm.request("/v1/activities?account_external_code=C2", extra_headers=crm_headers)["data"]
        relevant = [r for r in rows if r["reference"] == local["number"] and r["type"] == "order_placed"]
        check(len(relevant) == 1 and Decimal(relevant[0]["amount"]) * 100 == total, "Missing, duplicate or incorrect CRM activity")
        return relevant[0]

    remote = remote_order()
    activity = remote_activity()
    check(order()["external_ref"] == remote["order_number"], "Local order not linked to the ERP")
    sync("erp", ["orders"], allow_partial=True)
    sync("crm", ["activities"], allow_partial=True)
    check(remote_order()["order_number"] == remote["order_number"] and remote_activity()["id"] == activity["id"],
          "Sync replay created duplicate remote records")
    print(f"PASS ERP order and CRM activity pushed once: {local['number']} / {remote['order_number']}")

    for action, expect in (("shipped", baseline), ("delivered", baseline + total)):
        external = erp.request(f"/_admin/sales-orders/{remote['order_number']}/status", "POST",
                               body={"status": action}, extra_headers=erp_headers)
        check(external["status"] == action, "Mock warehouse event failed")
        sync("erp", ["order_status"])
        current = order()
        check(current["status"] == action and revenue() == expect, f"{action} did not propagate or revenue is incorrect")
        check(current.get(action + "_at"), f"{action} timestamp missing")

    replay = sync("erp", ["order_status"])["order_status"]
    check(replay["shipped"] == replay["delivered"] == 0 and revenue() == baseline + total, "ERP events not idempotent")
    final = reconcile()
    for name in ("order_total_mismatch", "order_link_mismatch"):
        check(final["erp"][name]["count"] == 0, f"ERP {name} after push")
    print("PASS ERP shipment/delivery, exact revenue recognition, replay and final reconciliation")
    print("MOCK INTEGRATION VERIFICATION PASSED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--erp-url", default="http://127.0.0.1:8101")
    parser.add_argument("--crm-url", default="http://127.0.0.1:8102")
    parser.add_argument("--confirm-isolated-demo", action="store_true", help="Mutates synthetic demo data, including sync of existing demo orders")
    args = parser.parse_args()
    if not args.confirm_isolated_demo:
        parser.error("Start a fresh isolated full demo and pass --confirm-isolated-demo")
    try:
        verify(LocalHTTP(args.api_url), LocalHTTP(args.erp_url), LocalHTTP(args.crm_url))
    except VerificationFailure as exc:
        parser.exit(1, f"FAIL: {exc}\n")


if __name__ == "__main__":
    main()
