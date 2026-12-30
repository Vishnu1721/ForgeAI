#!/usr/bin/env python3
"""Exercise the full local Compose stack. Use only an isolated synthetic demo."""
from __future__ import annotations

import argparse
import hashlib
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

    def request(self, path, method="GET", token=None, body=None, raw=False, expected=200):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = Request(self.base + path, method=method, headers=headers,
                      data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(req, timeout=90) as res:
                check(res.status == expected, f"{path}: expected {expected}, got {res.status}")
                data = res.read()
                return (data, dict(res.headers)) if raw else json.loads(data or b"null")
        except HTTPError as exc:
            raise VerificationFailure(f"{method} {path}: HTTP {exc.code} (expected {expected})") from None
        except (URLError, TimeoutError, ValueError) as exc:
            raise VerificationFailure(f"{method} {path}: {type(exc).__name__}") from None


def verify(api, web, mail):
    ready = api.request("/readyz")
    check(ready["checks"]["database"] == {"healthy": True, "dialect": "postgresql"}, "Expected healthy PostgreSQL; SQLite fallback is not valid")
    check(ready["checks"]["cache"] == {"backend": "redis", "healthy": True}, "Expected healthy Redis")
    print("PASS PostgreSQL and Redis readiness")
    run = uuid.uuid4().hex
    today = datetime.now(timezone.utc).date()
    # Include tomorrow so the scenario remains valid across UTC midnight.
    params = urlencode({"customer": "C2", "from": today.isoformat(), "to": (today + timedelta(days=1)).isoformat(), "granularity": "day"})
    def overview():
        return web.request("/api/analytics/overview?" + params, token="demo-manager")["revenue"]["totals"]
    baseline = overview()
    q = web.request("/api/rfq", "POST", "demo-sales",
                    {"customer": "C2", "text": "75 kg Potassium chloride food grade\n140 m Tinned copper wire 6mm2",
                     "source_id": "full-smoke-" + run, "allow_duplicate": True})
    check(q.get("status") in ("review", "approval"), "RFQ did not reach review")
    check(q["extraction_mode"] == "deterministic", "This no-key full stack test must use deterministic extraction")
    check({i["sku"] for i in q["items"]} == {"SKU-1063", "SKU-1138"}, "Wrong products")
    check(q["total"] == 34070, "Unexpected fresh demo total")
    check("cost" not in q and all("cost" not in i for i in q["items"]), "Sales cost leak")
    qid, number, total = q["id"], q["number"], q["total"]
    approved = web.request(f"/api/quotes/{qid}/approve", "POST", "demo-manager")
    check(approved["status"] == "approved", "Approval did not complete")
    sent = web.request(f"/api/quotes/{qid}/send", "POST", "demo-sales")
    check(sent["status"] == "sent" and sent["fulfillment"]["engine"] == "temporal", "Send did not run through Temporal")
    accepted = web.request(f"/api/quotes/{qid}/accept", "POST", "demo-sales")
    check(accepted["status"] == "ordered" and accepted["fulfillment"]["engine"] == "temporal", "Acceptance did not run through Temporal")
    check(accepted["fulfillment"]["state"] == "completed", "Temporal workflow not completed")
    orders = web.request("/api/orders?" + urlencode({"q": qid}), token="demo-manager")
    check(len(orders) == 1 and orders[0]["quote_id"] == qid and orders[0]["status"] == "reserved", "Expected exactly one reserved order")
    order = orders[0]
    print(f"PASS Temporal send and acceptance: {number} -> {order['number']}")
    records = web.request(f"/api/quotes/{qid}/documents", token="demo-manager")
    check(len(records) == 2 and {d["kind"] for d in records} == {"quotation", "order_confirmation"}, "Both immutable documents required")
    for record in records:
        content, _ = web.request(f"/api/documents/{record['id']}", token="demo-manager", raw=True)
        check(content.startswith(b"%PDF-") and hashlib.sha256(content).hexdigest() == record["sha256"], "Document signature or SHA-256 mismatch")
    messages = [m for m in web.request("/api/outbox", token="demo-manager") if m["quote_id"] == qid]
    check(len(messages) == 2 and all(m["delivery"] == "smtp" and m["status"] == "sent" for m in messages),
          "Expected two successful SMTP outbox deliveries")
    inbox = mail.request("/api/v1/messages")
    subjects = [m.get("Subject", m.get("subject", "")) for m in inbox.get("messages", [])]
    check(any(number in s and "Quotation" in s for s in subjects) and any(order["number"] in s for s in subjects),
          "Mailpit did not capture both messages")
    print("PASS immutable PDFs, SMTP outbox and Mailpit inbox")
    booked = overview()
    check(booked["booked"] - baseline["booked"] == total and booked["recognized"] == baseline["recognized"],
          "Booked amount did not increase exactly once or revenue recognized before delivery")
    shipped = web.request(f"/api/orders/{order['id']}/ship", "POST", "demo-manager", {})
    check(shipped["status"] == "shipped" and overview()["recognized"] == baseline["recognized"], "Shipment must not recognize revenue")
    delivered = web.request(f"/api/orders/{order['id']}/deliver", "POST", "demo-manager", {})
    check(delivered["status"] == "delivered", "Delivery failed")
    final = overview()
    check(final["recognized"] - baseline["recognized"] == total, "Expected exact recognized revenue change (also checks Redis cache invalidation)")
    replay = web.request(f"/api/orders/{order['id']}/deliver", "POST", "demo-manager", {})
    check(replay["changed"] is False and overview()["recognized"] == final["recognized"], "Delivery replay is not idempotent")
    print("PASS booked -> shipped -> delivered; exact revenue delta and idempotent replay")
    print("FULL STACK VERIFICATION PASSED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--web-url", default="http://127.0.0.1:3000")
    parser.add_argument("--mailpit-url", default="http://127.0.0.1:8025")
    parser.add_argument("--confirm-isolated-demo", action="store_true", help="Creates and fulfills one synthetic order; never use on a real tenant")
    args = parser.parse_args()
    if not args.confirm_isolated_demo:
        parser.error("Start a fresh isolated full demo and pass --confirm-isolated-demo")
    try:
        verify(LocalHTTP(args.api_url), LocalHTTP(args.web_url), LocalHTTP(args.mailpit_url))
    except VerificationFailure as exc:
        parser.exit(1, f"FAIL: {exc}\n")


if __name__ == "__main__":
    main()
