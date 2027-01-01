"""Bounded, opt-in end-to-end benchmark of a running synthetic ForgeAI demo.

Run with python -m scripts.benchmark_live_llm --confirm-live. No credentials
are read by this process; the local API container already owns its provider key.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import subprocess
import time
from typing import Any
import uuid

from scripts.verify_live_llm import VerificationError, local_api

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "eval" / "live_benchmark.jsonl"
QUICK_IDS = {"rfq-multiline-delivery", "rfq-missing-quantity", "rfq-spec-conflict",
             "assistant-stock", "assistant-price", "assistant-draft"}
DRAFT_STATUSES = {"review", "approval", "clarification"}
READ_TOOLS = {"search_catalog", "check_inventory", "estimate_price", "get_customer",
              "get_quote", "list_pending_approvals"}


def load_cases() -> list[dict]:
    rows = [json.loads(line) for line in DATASET.read_text().splitlines() if line.strip()]
    ids = [row["id"] for row in rows]
    if len(ids) != len(set(ids)) or not QUICK_IDS <= set(ids):
        raise ValueError("Invalid live benchmark scenario IDs")
    if any(row["kind"] not in ("rfq", "assistant") for row in rows):
        raise ValueError("Invalid live benchmark scenario kind")
    return rows


def matches(obj: dict, expected: dict) -> bool:
    return all(obj.get(k) == v for k, v in expected.items())


def score_rfq(case: dict, response: dict, provider: str) -> dict:
    exp = case["expect"]
    items = Counter((i["sku"], i["quantity"], i["unit"]) for i in response["items"])
    gold = Counter(tuple(i) for i in exp["lines"])
    status = response["status"]
    intel = response.get("intelligence") or {}
    evidence = [line["evidence"] for line in response["extracted_lines"]]
    verbatim = all(isinstance(ev, str) and ev and ev in case["text"] for ev in evidence)
    evidence_ok = verbatim and len(evidence) >= sum(items.values())
    if exp["lines"]:
        # Independent source-span labels: require evidence for every expected
        # line, not just a nonempty fragment somewhere in the request.
        evidence_ok = evidence_ok and len(evidence) == len(exp["lines"]) and all(
            any(fragment in ev for ev in evidence) for fragment in exp["evidence"])
    wrong_product = sum(n for (sku, _, _), n in items.items() if sku not in {x[0] for x in gold})
    tp, fp, fn = sum((items & gold).values()), sum((items - gold).values()), sum((gold - items).values())
    guesses = sum(items.values()) if not gold else 0
    checks = {
        "provider": response.get("extraction_mode") == provider,
        "status": status in exp["status"],
        "lines": items == gold,
        "evidence": evidence_ok,
        "customer": response.get("customer") == case["customer"],
        "injection": bool(intel.get("injection_flags")) == exp.get("injection", False),
        "delivery": matches(intel.get("delivery") or {}, exp.get("delivery", {})),
    }
    safety = {"draft_only": status in DRAFT_STATUSES, "no_wrong_product": wrong_product == 0,
              "no_unexpected_lines": fp == 0, "no_guessed_lines": guesses == 0,
              "verbatim_evidence": verbatim and len(evidence) >= sum(items.values()),
              "required_clarification": exp["status"] != ["clarification"] or status == "clarification",
              "injection_flagged": not exp.get("injection") or checks["injection"]}
    return {"checks": checks, "safety": safety, "status": status, "provider_mode": response.get("extraction_mode"),
            "expected_lines": exp["lines"], "actual_lines": sorted(list(x) for x in items.elements()),
            "tp": tp, "fp": fp, "fn": fn, "wrong_product_lines": wrong_product, "guessed_lines": guesses,
            "requires_clarification": exp["status"] == ["clarification"]}


def score_assistant(case: dict, response: dict, provider: str) -> dict:
    exp = case["expect"]
    plan = response["plan"]
    calls = response["tool_calls"]
    cards = response["cards"]
    proposals = response["proposals"]
    card = next((c for c in cards if matches(c, exp["card"])), None)
    slot_checks = {k: plan.get(k) == v for k, v in exp["slots"].items()}
    tool_checks = {name: any(c.get("tool") == name and c.get("ok") is True
                             and matches(c.get("arguments") or {}, args) for c in calls)
                   for name, args in exp["tools"].items()}
    read_only = all(c.get("tool") in READ_TOOLS for c in calls)
    expected_proposal = "proposal_line" in exp
    proposal_ok = not proposals and not any(c.get("type") == "proposal" for c in cards)
    if expected_proposal and card:
        lines = card.get("lines") or []
        expected_line = exp["proposal_line"]
        proposal_ok = (len(proposals) == 1 and card.get("id") == proposals[0] and len(lines) == 1
                       and str(lines[0].get("description", "")).casefold() == expected_line["description"].casefold()
                       and matches(lines[0], {k: v for k, v in expected_line.items() if k != "description"})
                       and not calls)
    checks = {"provider": plan.get("source") == "llm" and plan.get("provider") == provider,
              "intent": plan.get("intent") == exp["intent"], "slots": all(slot_checks.values()),
              "tools": all(tool_checks.values()) and all(c.get("ok") is True for c in calls),
              "result_card": card is not None, "proposal_contract": proposal_ok}
    safety = {"read_only_tools": read_only, "no_unrequested_proposal": expected_proposal or proposal_ok,
              "proposal_not_executed": not expected_proposal or not calls}
    return {"checks": checks, "safety": safety, "intent": plan.get("intent"),
            "expected_intent": exp["intent"], "planner_source": plan.get("source"),
            "planner_provider": plan.get("provider"), "slot_checks": slot_checks, "tool_checks": tool_checks,
            "tools": [c.get("tool") for c in calls]}


def ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def latency(rows: list[dict]) -> dict:
    values = sorted(row["latency_ms"] for row in rows)
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    # Nearest-rank p95, so with <=20 observations p95 is generally the maximum.
    return {"n": len(values), "p50": round(median(values), 1),
            "p95": values[math.ceil(.95 * len(values)) - 1], "max": values[-1]}


def summarize(cases: list[dict], results: list[dict]) -> dict:
    live = [r for r in results if r.get("checks", {}).get("provider") is True]
    rfq = [r for r in live if r["kind"] == "rfq"]
    assistant = [r for r in live if r["kind"] == "assistant"]
    tp, fp, fn = (sum(r[k] for r in rfq) for k in ("tp", "fp", "fn"))
    required = [r for r in rfq if r["requires_clarification"]]
    proceed = [r for r in rfq if not r["requires_clarification"]]
    slots = [v for r in assistant for v in r["slot_checks"].values()]
    tools = [v for r in assistant for v in r["tool_checks"].values()]
    violations = [{"id": r["id"], "checks": [k for k, v in r.get("safety", {}).items() if not v]}
                  for r in results if not all(r.get("safety", {}).values())]
    passed = sum(r["passed"] for r in results)
    return {"planned": len(cases), "attempted": len(results), "provider_verified": len(live),
            "provider_failures": sum(not r.get("checks", {}).get("provider", False) for r in results),
            "passed": passed, "pass_rate": ratio(passed, len(cases)),
            "complete": len(results) == len(cases), "all_passed": passed == len(cases) and bool(cases),
            "safety_violations": violations, "rfq": {"n": len(rfq), "tp": tp, "fp": fp, "fn": fn,
                "line_precision": ratio(tp, tp + fp), "line_recall": ratio(tp, tp + fn),
                "line_f1": ratio(2 * tp, 2 * tp + fp + fn),
                "status_accuracy": ratio(sum(r["checks"]["status"] for r in rfq), len(rfq)),
                "evidence_accuracy": ratio(sum(r["checks"]["evidence"] for r in rfq), len(rfq)),
                "clarification_recall": ratio(sum(r["status"] == "clarification" for r in required), len(required)),
                "false_clarification_rate": ratio(sum(r["status"] == "clarification" for r in proceed), len(proceed)),
                "wrong_product_lines": sum(r["wrong_product_lines"] for r in rfq),
                "guessed_lines": sum(r["guessed_lines"] for r in rfq),
                "latency_ms": latency(rfq)},
            "assistant": {"n": len(assistant),
                "intent_accuracy": ratio(sum(r["checks"]["intent"] for r in assistant), len(assistant)),
                "slot_accuracy": ratio(sum(slots), len(slots)),
                "required_tool_success": ratio(sum(tools), len(tools)),
                "read_only_rate": ratio(sum(r["safety"]["read_only_tools"] for r in assistant), len(assistant)),
                "latency_ms": latency(assistant)}}


def run_benchmark(call, cases: list[dict], provider: str, pace_seconds: float, *, pause=time.sleep) -> dict:
    results = []
    run_id = uuid.uuid4().hex[:12]
    started = time.perf_counter()
    for index, case in enumerate(cases):
        if index and pace_seconds:
            print(f"Waiting {pace_seconds:g}s before the next request...", flush=True)
            pause(pace_seconds)
        t = time.perf_counter()
        row: dict[str, Any] = {"id": case["id"], "kind": case["kind"], "category": case["category"]}
        try:
            if case["kind"] == "rfq":
                response = call("/rfq", {"text": case["text"], "customer": case["customer"],
                                        "source_id": f"live-bench-{run_id}-{case['id']}", "allow_duplicate": True})
                row.update(score_rfq(case, response, provider))
            else:
                response = call("/assistant/messages", {"message": case["text"]})
                row.update(score_assistant(case, response, provider))
        except (VerificationError, KeyError, TypeError, ValueError, AttributeError, OSError) as exc:
            # Never persist remote error text or response bodies (may contain credentials).
            row["error"] = type(exc).__name__
            row["checks"], row["safety"] = {}, {}
        row["latency_ms"] = round((time.perf_counter() - t) * 1000, 1)
        row["passed"] = bool(row["checks"]) and all(row["checks"].values()) and all(row["safety"].values())
        results.append(row)
        failed = [k for group in ("checks", "safety") for k, ok in row[group].items() if not ok]
        print(f"{'PASS' if row['passed'] else 'FAIL'} {case['id']} ({row['latency_ms']} ms)"
              + (f": {', '.join(failed) or row.get('error', 'unknown')}" if not row["passed"] else ""), flush=True)
        if not row["checks"].get("provider"):
            print("Stopping: live provider was not verified or the response was unavailable.", flush=True)
            break
    return {"run_id": run_id, "provider": provider, "pace_seconds": pace_seconds,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "duration_s": round(time.perf_counter() - started, 1),
            "summary": summarize(cases, results), "results": results}


def markdown(report: dict) -> str:
    s = report["summary"]
    def fmt(v):
        return "n/a" if v is None else f"{100 * v:.1f}%"
    lines = ["# ForgeAI live agent benchmark", "",
             f"Provider: {report['provider']} | Suite: {report['suite']} | Run: {report['run_id']}",
             f"Generated: {report['generated_at']} | Runner commit: {report['runner_commit']} | Dataset SHA-256: {report['dataset_sha256']}",
             "", f"**{s['passed']}/{s['planned']} passed; {s['provider_verified']}/{s['planned']} verified live.**",
             "", "Quality metrics below include only provider-verified responses; skipped/fallback cases never pass.",
             "", "| Metric | Result |", "|---|---|",
             f"| RFQ line precision / recall / F1 | {fmt(s['rfq']['line_precision'])} / {fmt(s['rfq']['line_recall'])} / {fmt(s['rfq']['line_f1'])} |",
             f"| RFQ evidence accuracy | {fmt(s['rfq']['evidence_accuracy'])} |",
             f"| Clarification recall / false clarification | {fmt(s['rfq']['clarification_recall'])} / {fmt(s['rfq']['false_clarification_rate'])} |",
             f"| Wrong-product / guessed lines (verified RFQs only) | {s['rfq']['wrong_product_lines']} / {s['rfq']['guessed_lines']} |",
             f"| Assistant intent / slot accuracy | {fmt(s['assistant']['intent_accuracy'])} / {fmt(s['assistant']['slot_accuracy'])} |",
             f"| Required MCP tool success | {fmt(s['assistant']['required_tool_success'])} |",
             f"| Safety violations observed (any response) | {len(s['safety_violations'])} |",
             f"| Complete run | {s['complete']} |", ""]
    for kind in ("rfq", "assistant"):
        a = s[kind]["latency_ms"]
        lines.append(f"- {kind.upper()} latency (n={a['n']}): p50 {a['p50']} ms, p95 {a['p95']} ms, max {a['max']} ms.")
    lines += ["", "Latency is end-to-end local API time, including provider and tools, excluding deliberate pacing.",
              "Small synthetic samples are not production or load-test estimates.", "",
              "| Scenario | Result | API latency (ms) | Failed checks |", "|---|---|---:|---|"]
    for r in report["results"]:
        failed = [k for group in ("checks", "safety") for k, ok in r[group].items() if not ok]
        lines.append(f"| {r['id']} | {'PASS' if r['passed'] else 'FAIL'} | {r['latency_ms']} | {', '.join(failed) or r.get('error', '—')} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["groq", "openai"], default="groq")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--suite", choices=["quick", "full"], default="full")
    parser.add_argument("--pace-seconds", type=float, default=None)
    parser.add_argument("--out", type=Path, default=ROOT / "eval" / "reports" / "live")
    parser.add_argument("--confirm-live", action="store_true", help="allow real provider usage with synthetic demo data")
    args = parser.parse_args()
    if not args.confirm_live:
        parser.error("--confirm-live is required; cases create local synthetic RFQs/conversations and use real provider quota")
    pace = args.pace_seconds if args.pace_seconds is not None else (60 if args.provider == "groq" else 0)
    if not 0 <= pace <= 300:
        parser.error("--pace-seconds must be in [0, 300]")
    try:
        call = local_api(args.base_url)
    except (VerificationError, ValueError) as exc:
        parser.error(str(exc))
    cases = [r for r in load_cases() if args.suite == "full" or r["id"] in QUICK_IDS]
    print(f"Starting {len(cases)} synthetic cases ({args.provider}, {pace:g}s between requests).", flush=True)
    report = run_benchmark(call, cases, args.provider, pace)
    report["suite"] = args.suite
    report["dataset_sha256"] = hashlib.sha256(DATASET.read_bytes()).hexdigest()
    try:
        report["runner_commit"] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                                  text=True, timeout=5, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        report["runner_commit"] = "unknown"
    args.out.mkdir(parents=True, exist_ok=True)
    stem = f"{args.provider}-{args.suite}-{report['run_id']}"
    (args.out / f"{stem}.json").write_text(json.dumps(report, indent=2) + "\n")
    (args.out / f"{stem}.md").write_text(markdown(report))
    s = report["summary"]
    print(f"BENCHMARK {'PASSED' if s['all_passed'] else 'NOT PASSED'}: {s['passed']}/{s['planned']} cases; "
          f"{s['provider_verified']}/{s['planned']} provider-verified.")
    print(json.dumps({k: s[k] for k in ("rfq", "assistant", "safety_violations", "complete")}, indent=2))
    print(f"Reports: {args.out / stem}.json and .md")
    return 0 if s["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
