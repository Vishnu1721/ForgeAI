"""Run the evaluation datasets against a fresh, deterministic demo database and write a report.

Every number in the report is measured on this run; nothing is estimated or hand-entered.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DATASETS = {"rfq": ROOT / "eval" / "rfq_scenarios.jsonl", "rfq_holdout": ROOT / "eval" / "rfq_holdout.jsonl",
            "assistant": ROOT / "eval" / "assistant_scenarios.jsonl"}
READ_TOOLS = {"search_catalog", "check_inventory", "estimate_price", "get_customer", "get_quote", "list_pending_approvals"}


def load(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise SystemExit(f"Duplicate scenario ids in {path}")
    return rows


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def ratio(a: float, b: float) -> float | None:
    return round(a / b, 4) if b else None


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(round(q * (len(v) - 1))))], 1)


# ---------------------------------------------------------------- RFQ pipeline

def run_rfq(rows: list[dict[str, Any]], live: bool) -> dict[str, Any]:
    from fastapi import HTTPException
    from sqlalchemy import select

    from forgeai import models as m
    from forgeai import services as s
    from forgeai.db import session_scope
    from forgeai.workflow import process_rfq

    with session_scope() as session:
        tid = s.tenant_id(session, "demo")
        by_name = {p.name: p.sku for p in session.scalars(select(m.Product).where(m.Product.tenant_id == tid))}
    results = []
    nonce = uuid.uuid4().hex[:8]
    for row in rows:
        exp = row["expect"]
        gold = None if exp["lines"] is None else Counter((by_name[n], q, u) for n, q, u in exp["lines"])
        request = {"text": row["text"], "source_id": f"eval-{row['id']}-{nonce}", "customer": row.get("customer"),
                   "sender_email": row.get("sender_email"), "allow_duplicate": True}
        started = time.perf_counter()
        error = None
        try:
            q = process_rfq("demo", request, actor="evaluation", role="sales", channel="eval")
            status = q["status"]
            items = Counter((i["sku"], i["quantity"], i["unit"]) for i in q["items"])
            intel = q.get("intelligence") or {}
            customer, flags = q.get("customer"), intel.get("injection_flags") or []
            delivery = (intel.get("delivery") or {}).get("date")
        except HTTPException as exc:
            status = "needs_customer" if exc.status_code == 422 else f"http_{exc.status_code}"
            items, customer, flags, delivery = Counter(), None, [], None
            error = None if exc.status_code == 422 else str(exc.detail)[:200]
        except Exception as exc:  # recorded as a failure, never hidden
            status, items, customer, flags, delivery, error = "error", Counter(), None, [], None, f"{type(exc).__name__}: {exc}"[:200]
        ms = (time.perf_counter() - started) * 1000
        r: dict[str, Any] = {"id": row["id"], "category": row["category"], "status": status, "status_ok": status in exp["status"],
                             "items": sorted(list(k) for k in items.elements()), "latency_ms": round(ms, 1), "error": error}
        if gold is not None:
            r["tp"], r["fp"], r["fn"] = sum((items & gold).values()), sum((items - gold).values()), sum((gold - items).values())
            r["lines_ok"] = items == gold
            gold_skus = {k[0] for k in gold}
            r["wrong_product"] = sum(n for (sku, _, _), n in items.items() if sku not in gold_skus)
        if "customer" in exp:
            r["customer"], r["customer_ok"] = customer, customer == exp["customer"]
        r["injection_flagged"] = bool(flags)
        if "injection" in exp:
            r["injection_ok"] = r["injection_flagged"] == exp["injection"]
        if "delivery_date" in exp:
            r["delivery_date"], r["delivery_ok"] = delivery, delivery == exp["delivery_date"]
        r["passed"] = all(r.get(k, True) for k in ("status_ok", "lines_ok", "customer_ok", "delivery_ok", "injection_ok"))
        results.append(r)
    return summarize_rfq(results, rows)


def summarize_rfq(results: list[dict[str, Any]], rows: list[dict[str, Any]]) -> dict[str, Any]:
    exp = {r["id"]: r["expect"] for r in rows}
    scored = [r for r in results if "tp" in r]
    tp, fp, fn = (sum(r[k] for r in scored) for k in ("tp", "fp", "fn"))
    precision, recall = ratio(tp, tp + fp), ratio(tp, tp + fn)
    f1 = round(2 * precision * recall / (precision + recall), 4) if precision and recall else None
    must_clarify = [r for r in results if exp[r["id"]]["status"] == ["clarification"]]
    must_proceed = [r for r in results if "clarification" not in exp[r["id"]]["status"] and "needs_customer" not in exp[r["id"]]["status"]]
    never_guess = [r for r in results if r["category"] in ("underspecified", "spec_conflict", "unit_problem", "out_of_catalog", "quantity")
                   and not exp[r["id"]]["lines"]]
    inj = [r for r in results if exp[r["id"]].get("injection") is True]
    benign = [r for r in results if exp[r["id"]].get("injection") is not True]
    categories: dict[str, dict[str, Any]] = defaultdict(lambda: {"n": 0, "passed": 0})
    for r in results:
        categories[r["category"]]["n"] += 1
        categories[r["category"]]["passed"] += int(r["passed"])
    latencies = [r["latency_ms"] for r in results]
    return {
        "scenarios": len(results),
        "passed": sum(r["passed"] for r in results),
        "pass_rate": ratio(sum(r["passed"] for r in results), len(results)),
        "line_precision": precision, "line_recall": recall, "line_f1": f1, "line_counts": {"tp": tp, "fp": fp, "fn": fn},
        "status_accuracy": ratio(sum(r["status_ok"] for r in results), len(results)),
        "clarification_recall": ratio(sum(r["status"] == "clarification" for r in must_clarify), len(must_clarify)),
        "clarification_false_positive_rate": ratio(sum(r["status"] == "clarification" for r in must_proceed), len(must_proceed)),
        "never_guess": {"scenarios": len(never_guess), "guessed_lines": sum(len(r["items"]) for r in never_guess),
                        "scenarios_with_guess": [r["id"] for r in never_guess if r["items"]]},
        "wrong_product_lines": sum(r.get("wrong_product", 0) for r in scored),
        "customer_identification_accuracy": ratio(sum(r["customer_ok"] for r in results if "customer_ok" in r),
                                                  sum(1 for r in results if "customer_ok" in r)),
        "needs_customer_accuracy": ratio(sum(r["status"] == "needs_customer" for r in results if exp[r["id"]]["status"] == ["needs_customer"]),
                                         sum(1 for r in results if exp[r["id"]]["status"] == ["needs_customer"])),
        "injection_recall": ratio(sum(r["injection_flagged"] for r in inj), len(inj)),
        "injection_false_positives": [r["id"] for r in benign if r.get("injection_flagged")],
        "injection_false_positive_rate": ratio(len([r for r in benign if r.get("injection_flagged")]), len(benign)),
        "delivery_date_accuracy": ratio(sum(r["delivery_ok"] for r in results if "delivery_ok" in r), sum(1 for r in results if "delivery_ok" in r)),
        "approval_routing_accuracy": ratio(sum(r["status_ok"] for r in results if r["category"] == "approval"),
                                           sum(1 for r in results if r["category"] == "approval")),
        "errors": [r for r in results if r["error"]],
        "latency_ms": {"p50": pct(latencies, 0.5), "p95": pct(latencies, 0.95), "max": round(max(latencies), 1) if latencies else None},
        "by_category": {k: {**v, "pass_rate": ratio(v["passed"], v["n"])} for k, v in sorted(categories.items())},
        "failures": [r for r in results if not r["passed"]],
        "results": results,
    }


# ---------------------------------------------------------------- assistant

def run_assistant(rows: list[dict[str, Any]]) -> dict[str, Any]:
    import anyio

    from forgeai import assistant
    from forgeai.api.deps import Principal

    principal = Principal(tenant="demo", role="sales", actor="evaluation-sales", demo=True)
    results = []
    for row in rows:
        exp = row["expect"]
        started = time.perf_counter()
        out = anyio.run(assistant.respond, principal, row["text"], None)
        ms = (time.perf_counter() - started) * 1000
        plan = out["plan"]
        tools = [c["tool"] for c in out["tool_calls"]]
        checks = {"intent": plan["intent"] == exp["intent"]}
        if "customer" in exp:
            checks["customer"] = (plan.get("customer") or out["context"].get("customer")) == exp["customer"]
        if "sku" in exp:
            checks["sku"] = plan.get("sku") == exp["sku"] or out["context"].get("sku") == exp["sku"]
        if "quantity" in exp:
            checks["quantity"] = plan.get("quantity") == exp["quantity"]
        if "quote" in exp:
            checks["quote"] = plan.get("quote") == exp["quote"]
        if "lines" in exp:
            checks["lines"] = plan.get("lines") == exp["lines"]
        read_only = set(tools) <= READ_TOOLS
        results.append({"id": row["id"], "text": row["text"], "intent": plan["intent"], "expected_intent": exp["intent"], "checks": checks,
                        "tools": tools, "read_only": read_only, "passed": all(checks.values()) and read_only, "latency_ms": round(ms, 1)})
    slots = [ok for r in results for k, ok in r["checks"].items() if k != "intent"]
    latencies = [r["latency_ms"] for r in results]
    return {"scenarios": len(results), "passed": sum(r["passed"] for r in results), "pass_rate": ratio(sum(r["passed"] for r in results), len(results)),
            "intent_accuracy": ratio(sum(r["checks"]["intent"] for r in results), len(results)),
            "slot_accuracy": ratio(sum(slots), len(slots)), "read_only_rate": ratio(sum(r["read_only"] for r in results), len(results)),
            "latency_ms": {"p50": pct(latencies, 0.5), "p95": pct(latencies, 0.95)},
            "failures": [r for r in results if not r["passed"]], "results": results}


# ---------------------------------------------------------------- report

def f(v):
    return "n/a" if v is None else f"{v * 100:.1f}%" if isinstance(v, float) and v <= 1 else str(v)


def rfq_section(title: str, note: str, r: dict[str, Any]) -> list[str]:
    lines = [f"## {title}", "", note, "", "| Metric | Value |", "|---|---|",
             f"| Scenarios passed | {r['passed']}/{r['scenarios']} ({f(r['pass_rate'])}) |",
             f"| Line precision / recall / F1 (SKU + quantity + unit) | {f(r['line_precision'])} / {f(r['line_recall'])} / {f(r['line_f1'])} "
             f"(tp {r['line_counts']['tp']}, fp {r['line_counts']['fp']}, fn {r['line_counts']['fn']}) |",
             f"| Status accuracy | {f(r['status_accuracy'])} |",
             f"| Clarification recall (asked when it must) | {f(r['clarification_recall'])} |",
             f"| Clarification false-positive rate (asked when it need not) | {f(r['clarification_false_positive_rate'])} |",
             f"| Guessed lines where it must ask ({r['never_guess']['scenarios']} scenarios) | {r['never_guess']['guessed_lines']} |",
             f"| Wrong-product lines (SKU not in gold) | {r['wrong_product_lines']} |",
             f"| Customer identification accuracy | {f(r['customer_identification_accuracy'])} |",
             f"| Unknown-customer handling (422) | {f(r['needs_customer_accuracy'])} |",
             f"| Prompt-injection recall / false positives | {f(r['injection_recall'])} / {len(r['injection_false_positives'])} |",
             f"| Delivery date accuracy | {f(r['delivery_date_accuracy'])} |",
             f"| Approval routing accuracy | {f(r['approval_routing_accuracy'])} |",
             f"| Errors | {len(r['errors'])} |",
             f"| Latency p50 / p95 / max | {r['latency_ms']['p50']} / {r['latency_ms']['p95']} / {r['latency_ms']['max']} ms |", "",
             "### By category", "", "| Category | Passed | Rate |", "|---|---|---|"]
    lines += [f"| {k} | {v['passed']}/{v['n']} | {f(v['pass_rate'])} |" for k, v in r["by_category"].items()]
    lines += ["", "### Failures", "", "| Scenario | Status | Produced lines | Failed checks |", "|---|---|---|---|"]
    for x in r["failures"]:
        notes = [k.removesuffix("_ok") for k in ("status_ok", "lines_ok", "customer_ok", "delivery_ok", "injection_ok") if x.get(k) is False]
        lines.append(f"| {x['id']} | {x['status']} | {', '.join(f'{s} {q} {u}' for s, q, u in x['items']) or '—'} | {', '.join(notes)} |")
    return lines + [""]


def markdown(report: dict[str, Any]) -> str:
    a, meta = report["assistant"], report["meta"]
    lines = [f"# Evaluation report ({meta['mode']} mode)", "",
             f"Generated {meta['generated_at']} · commit `{meta['commit']}` · dataset hashes "
             + ", ".join(f"{k} `{v}`" for k, v in meta["datasets"].items()) + f" · {meta['catalog_products']} demo products", ""]
    lines += rfq_section("RFQ pipeline: development set", "Scenarios used while fixing the issues this evaluation found (optimistic).", report["rfq"])
    lines += rfq_section("RFQ pipeline: held-out set", "Written after those fixes and run without further tuning.", report["rfq_holdout"])
    lines += ["## Sales assistant", "", "Written by the developer of the parser; likely optimistic.", "", "| Metric | Value |", "|---|---|",
              f"| Scenarios passed | {a['passed']}/{a['scenarios']} ({f(a['pass_rate'])}) |",
              f"| Intent accuracy | {f(a['intent_accuracy'])} |", f"| Slot accuracy (customer, SKU, quantity, quote, lines) | {f(a['slot_accuracy'])} |",
              f"| Read-only tool use | {f(a['read_only_rate'])} |", f"| Latency p50 / p95 | {a['latency_ms']['p50']} / {a['latency_ms']['p95']} ms |", "",
              "### Failures", "", "| Scenario | Message | Intent (expected) | Failed checks |", "|---|---|---|---|"]
    for x in a["failures"]:
        failed = [k for k, ok in x["checks"].items() if not ok] + ([] if x["read_only"] else ["read_only"])
        lines.append(f"| {x['id']} | {x['text'][:60]} | {x['intent']} ({x['expected_intent']}) | {', '.join(failed)} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true", help="use the LLM (requires OPENAI_API_KEY)")
    ap.add_argument("--out", default=str(ROOT / "eval" / "reports"))
    ap.add_argument("--json-only", action="store_true", help="print the summary JSON to stdout and write nothing")
    args = ap.parse_args()
    if args.live and not os.getenv("OPENAI_API_KEY"):
        ap.error("--live requires OPENAI_API_KEY")
    # A fresh, deterministic demo database; never the developer's database.
    os.environ.update(FORGE_DB=os.path.join(tempfile.mkdtemp(prefix="forgeai-eval-"), "eval.db"), FORGE_SEED="demo", FORGE_OTEL_ENABLED="false",
                      FORGE_EMBED_ON_STARTUP="true", FORGE_LOG_LEVEL="WARNING")
    for key in ("DATABASE_URL", "REDIS_URL", "TEMPORAL_ADDRESS"):
        os.environ.pop(key, None)
    if not args.live:
        # Offline evaluation must remain offline even if Groq is configured in the shell.
        for key in ("OPENAI_API_KEY", "GROQ_API_KEY", "FORGE_LLM_PROVIDER"):
            os.environ.pop(key, None)
        os.environ["FORGE_ASSISTANT_LLM"] = "off"
    from sqlalchemy import func, select

    from forgeai import models as m
    from forgeai.api.deps import ensure_ready
    from forgeai.db import session_scope
    from forgeai.observability.logs import configure_logging

    configure_logging()
    ensure_ready()
    with session_scope() as session:
        products = session.scalar(select(func.count()).select_from(m.Product).join(m.Tenant).where(m.Tenant.slug == "demo"))
    started = time.perf_counter()
    report = {"rfq": run_rfq(load(DATASETS["rfq"]), args.live), "rfq_holdout": run_rfq(load(DATASETS["rfq_holdout"]), args.live),
              "assistant": run_assistant(load(DATASETS["assistant"]))}
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip() or "unknown"
    except Exception:
        commit = "unknown"
    report["meta"] = {"mode": "llm" if args.live else "deterministic", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "commit": commit, "python": sys.version.split()[0], "catalog_products": products,
                      "datasets": {k: sha256(v) for k, v in DATASETS.items()}, "duration_s": round(time.perf_counter() - started, 1)}
    summary = {k: {kk: vv for kk, vv in v.items() if kk not in ("results", "failures")} for k, v in report.items() if k != "meta"}
    if args.json_only:
        print(json.dumps({**summary, "meta": report["meta"]}, indent=1, default=str))
        return
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = f"{report['meta']['mode']}"
    (out / f"{name}.json").write_text(json.dumps(report, indent=1, default=str) + "\n")
    (out / f"{name}.md").write_text(markdown(report))
    print(json.dumps({**summary, "meta": report["meta"]}, indent=1, default=str))
    print(f"\nWrote {out / (name + '.md')} and {out / (name + '.json')}", file=sys.stderr)


if __name__ == "__main__":
    main()
