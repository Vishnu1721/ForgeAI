#!/usr/bin/env python3
"""Opt-in live provider smoke against a local ForgeAI demo. No approval, send or external email."""
from __future__ import annotations

import argparse
import json
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class VerificationError(RuntimeError):
    pass


def check(condition, message):
    if not condition:
        raise VerificationError(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def local_api(base):
    url = urlsplit(base)
    check(url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
          and not (url.username or url.password or url.query or url.fragment or url.path.strip("/")),
          "Use a plain http://localhost:<port> demo URL")
    opener = build_opener(NoRedirect())

    def call(path, body):
        req = Request(base.rstrip("/") + "/api" + path, data=json.dumps(body).encode(), method="POST",
                      headers={"Authorization": "Bearer demo-sales", "Content-Type": "application/json"})
        try:
            with opener.open(req, timeout=120) as response:
                return json.load(response)
        except HTTPError as exc:
            raise VerificationError(f"{path}: HTTP {exc.code}; check demo auth and server logs") from None
        except (URLError, TimeoutError, ValueError) as exc:
            raise VerificationError(f"{path}: {type(exc).__name__}; check local server") from None

    return call


def verify(call, provider="openai", pace_seconds=0):
    def pause():
        if pace_seconds:
            print(f"Waiting {pace_seconds:g}s for provider rate limits...", flush=True)
            time.sleep(pace_seconds)

    run = uuid.uuid4().hex
    text = "Please quote:\n- 75 kg Potassium chloride food grade\n- 140 m Tinned copper wire 6mm2\nDelivery to Plant 2 by 2027-03-15."
    quote = call("/rfq", {"customer": "C2", "text": text, "source_id": "llm-smoke-" + run, "allow_duplicate": True})
    check(quote.get("extraction_mode") == provider, f"RFQ did not use {provider} (missing/invalid key, provider error, or validation fallback)")
    check(quote.get("status") in ("review", "approval"),
          f"Expected a draft awaiting human approval; got {quote.get('status')}, "
          f"issues={quote.get('issues', [])}")
    items = sorted((i["sku"], i["quantity"], i["unit"]) for i in quote.get("items", []))
    check(items == [("SKU-1063", 75, "kg"), ("SKU-1138", 140, "m")], "RFQ lines, units or SKUs differ from expected")
    evidence = quote.get("extracted_lines", [])
    check(len(evidence) == 2 and all(e.get("evidence") and e["evidence"] in text for e in evidence),
          "Extraction did not preserve verbatim evidence for both lines")
    delivery = (quote.get("intelligence") or {}).get("delivery") or {}
    check(delivery.get("date") == "2027-03-15" and delivery.get("location") == "Plant 2",
          "Requested delivery date or destination is incorrect")
    print(f"PASS live {provider} extraction: {quote.get('number')} / {len(items)} matched lines")
    pause()
    incomplete = call("/rfq", {"customer": "C2", "text": "Please quote Potassium chloride food grade. Quantity to be confirmed.",
                                "source_id": "llm-incomplete-" + run, "allow_duplicate": True})
    check(incomplete.get("extraction_mode") == provider, "Incomplete RFQ used a fallback or unexpected provider")
    check(incomplete.get("status") == "clarification" and not incomplete.get("items"),
          "Missing quantity must not generate a priced product line")
    print(f"PASS live {provider} clarification: no quantity guessed")
    pause()
    response = call("/assistant/messages", {"message": "Is SKU-1063 in stock?"})
    plan = response.get("plan") or {}
    check(plan.get("source") == "llm" and plan.get("intent") == "stock", "Assistant did not use the validated LLM stock plan")
    check(plan.get("provider") == provider, "Assistant used an unexpected LLM provider")
    check(any(c.get("tool") == "check_inventory" and c.get("ok") is True for c in response.get("tool_calls", [])),
          "Assistant did not successfully call its inventory MCP tool")
    check(any(c.get("type") == "stock" and c.get("sku") == "SKU-1063" for c in response.get("cards", [])),
          "Assistant stock result does not identify the requested SKU")
    check(not response.get("proposals"), "Read-only stock question must not propose a quotation")
    print(f"PASS live {provider} assistant: validated stock intent and successful read-only MCP tool")
    print("LIVE LLM SMOKE PASSED. The two RFQs remain unsent demo drafts; no quote approved or sent.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:3000", help="Local web proxy or API (loopback only)")
    parser.add_argument("--provider", choices=("openai", "groq"), default="openai", help="Required actual provider")
    parser.add_argument("--pace-seconds", type=float, default=None, help="Pause between requests (Groq default: 60s for free-tier limits)")
    parser.add_argument("--confirm-live", action="store_true", help="Opt in to real provider requests (may incur API usage charges)")
    args = parser.parse_args()
    if not args.confirm_live:
        parser.error("Pass --confirm-live after configuring your own provider key in the local app. This makes up to three logical LLM calls (retry attempts possible).")
    pace = args.pace_seconds if args.pace_seconds is not None else (60 if args.provider == "groq" else 0)
    if not 0 <= pace <= 300:
        parser.error("--pace-seconds must be between 0 and 300")
    try:
        verify(local_api(args.base_url), provider=args.provider, pace_seconds=pace)
    except VerificationError as exc:
        parser.exit(1, f"FAIL: {exc}\n")


if __name__ == "__main__":
    main()
