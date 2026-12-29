"""Backward-compatible matching API on top of the hybrid search engine (see forgeai/search.py)."""
from __future__ import annotations

from typing import Any

from forgeai.search import InMemorySemantic, SemanticIndex, hybrid_search


def search(description: str, unit: str, products: list[dict[str, Any]], semantic: SemanticIndex | None = None,
           requested_specs: dict[str, str] | None = None) -> dict[str, Any]:
    return hybrid_search(description, unit, products, semantic if semantic is not None else InMemorySemantic(products), requested_specs)


def rank(description: str, unit: str, products: list[dict[str, Any]], semantic: SemanticIndex | None = None) -> list[dict[str, Any]]:
    """Compatible candidates (unit and spec checked), best first."""
    return search(description, unit, products, semantic)["candidates"]


def resolve(description: str, unit: str, products: list[dict[str, Any]], semantic: SemanticIndex | None = None,
            requested_specs: dict[str, str] | None = None):
    """Return (product or None, top candidates). A product is returned only when selection is unambiguous and verified."""
    result = search(description, unit, products, semantic, requested_specs)
    product = next((c["product"] for c in result["candidates"] if c["product"]["id"] == result["selected"]), None)
    return product, result["candidates"][:5]
