"""Helpers shared by the LangGraph nodes (see forgeai/graph.py)."""
from __future__ import annotations

from typing import Any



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
