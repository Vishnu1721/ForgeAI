"""Quotation pipeline: resolve products, price deterministically, validate inventory and route approval.

The LLM (if any) only extracts; matching, pricing, inventory and routing are deterministic code.
"""
from __future__ import annotations

import time
from typing import Any

from forgeai.pricing import price, requires_approval
from forgeai.search import compatible_alternatives, hybrid_search


def match_summary(line, result: dict[str, Any]) -> dict[str, Any]:
    """Compact, explainable record of how a request line was (or was not) matched."""
    return {
        "description": line.description, "unit": result["unit"], "decision": result["decision"], "reason": result["reason"],
        "selected": result["selected"], "confidence": result["confidence"], "semantic": result["semantic"],
        "corrections": result.get("corrections") or {}, "requested_specs": result["requested_specs"],
        "candidates": [{"sku": c["product"]["id"], "name": c["product"]["name"], "score": c["score"], "method": c["method"],
                        "signals": c["signals"], "verified": c["compatibility"]["verified"], "explanation": c["explanation"]}
                       for c in result["candidates"][:5]],
        "rejected": result["rejected"][:5],
    }


def orchestrate(extracted, mode, customer_id, text, customer, products, policy, context: dict[str, Any] | None = None):
    context = context or {}
    trace: list[dict[str, Any]] = []

    def step(node: str, started: float, summary: str, status: str = "completed"):
        trace.append({"node": node, "status": status, "duration_ms": round((time.perf_counter() - started) * 1000, 2), "summary": summary})

    t = time.perf_counter()
    lines = extracted.items
    issues = list(extracted.issues)
    questions = list(extracted.questions)
    if not lines:
        issues.append("No complete product lines extracted")
    step("extraction", t, f"{len(lines)} lines, {len(extracted.issues)} issues, mode={mode}")

    t = time.perf_counter()
    items, unmatched, matching = [], 0, []
    semantic = context.get("semantic")
    for line in lines:
        result = hybrid_search(line.description, line.unit, products, semantic, line.specifications or None)
        matching.append(match_summary(line, result))
        product = next((c["product"] for c in result["candidates"] if c["product"]["id"] == result["selected"]), None)
        if not product:
            unmatched += 1
            issues.append(f"Clarify product: {line.description} ({result['reason']})")
            names = [c["product"]["name"] for c in result["candidates"][:2]]
            questions.append(f"We could not uniquely identify '{line.description}'. "
                             + (f"Did you mean {' or '.join(repr(n) for n in names)}?" if names else "Can you provide a part number or full specification?"))
            continue
        items.append((line, product))
    methods = sorted({x["candidates"][0]["method"] for x in matching if x["selected"] and x["candidates"]})
    step("catalog_resolution", t, f"{len(items)} matched, {unmatched} need clarification; signals: {', '.join(methods) or 'none'}")

    t = time.perf_counter()
    priced = [price(p, line.quantity, customer, policy) for line, p in items]
    step("pricing", t, f"{len(priced)} lines priced")

    t = time.perf_counter()
    stock = {p["id"]: p["stock"] for p in products}
    by_sku = {p["id"]: p for p in products}
    alternatives: dict[str, list[dict[str, Any]]] = {}
    for sku in sorted({i["sku"] for i in priced}):
        needed = sum(i["quantity"] for i in priced if i["sku"] == sku)
        if needed > stock.get(sku, 0):
            issues.append(f"Insufficient stock: {sku}")
            questions.append(f"Only {stock.get(sku, 0)} available for {sku}; can you accept a partial or later delivery?")
            line = next(line for line, p in items if p["id"] == sku)
            # Proposals only: never substituted automatically, and only products meeting every stated requirement.
            alternatives[sku] = compatible_alternatives(by_sku[sku], line.description, line.specifications or {}, products, min_stock=needed)
    step("inventory_validation", t, "stock checked")

    if context.get("duplicate_of"):
        d = context["duplicate_of"]
        issues.append(f"Possible duplicate of RFQ {d.get('quote_number') or d['rfq_id']} received {d['received_at'][:10]}; confirm before quoting")

    t = time.perf_counter()
    total = sum(i["total"] for i in priced)
    cost = sum(i["cost"] for i in priced)
    status = "clarification" if issues else "approval" if requires_approval(priced, total, policy) else "review"
    step("approval_routing", t, f"status={status}")

    intelligence = {
        "questions": list(dict.fromkeys(questions)),
        "warnings": list(extracted.warnings),
        "delivery": extracted.delivery.model_dump() if extracted.delivery else None,
        "customer_identification": context.get("customer_identification"),
        "injection_flags": list(extracted.injection_flags),
        "confidence": extracted.confidence,
        "duplicate_of": context.get("duplicate_of"),
        "llm": extracted.meta.get("llm"),
        "matching": matching,
        "alternatives": alternatives,
    }
    return dict(customer=customer_id, text=text, items=priced, issues=issues, extraction_mode=mode,
                extracted_lines=[line.model_dump() for line in lines], total=total, cost=cost, status=status,
                agent_trace=trace, intelligence=intelligence)
