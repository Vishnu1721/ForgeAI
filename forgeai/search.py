"""Explainable hybrid product search: SKU, keyword (IDF-weighted), fuzzy, and semantic (pgvector) signals.

Selection rules (deterministic, never delegated to a model):
* Units must match exactly. A product sold in a different unit is *rejected*, never converted or substituted.
* Every technical specification stated in the request must be satisfied. A conflicting value (99% vs 95%, M10 vs
  M12, 2mm vs 3mm) rejects the product. A value the catalog can't confirm makes it *unverified*.
* A product with a critical attribute the request didn't state (e.g. concentration, size, finish) is an *assumption*.
  It can be suggested but never auto-selected.
* Auto-selection requires a fully verified candidate, a high score, and a clear lead over the runner-up.
  Everything else becomes a clarification with the top candidates and the reasons.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from difflib import SequenceMatcher, get_close_matches
from typing import Any, Callable, Protocol

from forgeai.embeddings import Embedder, LocalHashEmbedder, content_hash, cosine, normalize_text, product_text, tokens
from forgeai.extraction import specifications as parse_specs

AUTO_SELECT_SCORE = 0.72
AUTO_SELECT_MARGIN = 0.08
# A fully verified, clearly leading candidate may be selected at a lower absolute score (synonyms, abbreviations).
CLEAR_LEAD_SCORE = 0.58
CLEAR_LEAD_MARGIN = 0.15
CANDIDATE_FLOOR = 0.35
WEIGHTS = {"keyword": 0.45, "fuzzy": 0.25, "semantic": 0.30}
UNIT_ALIASES = {"liter": "l", "liters": "l", "litre": "l", "litres": "l", "ltr": "l", "pc": "pcs", "piece": "pcs", "pieces": "pcs", "ea": "pcs", "each": "pcs"}
SKU_RE = re.compile(r"\b([a-z]{2,5})[\s\-_]?(\d{2,6})\b", re.I)
NUMERIC_SPECS = {"concentration_pct", "cross_section_mm2", "dimension_mm", "iso_vg"}


def canonical_unit(unit: str) -> str:
    u = unit.strip().casefold()
    return UNIT_ALIASES.get(u, u)


def norm_sku(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.casefold())


# ---------------------------------------------------------------- specifications

def product_specs(p: dict[str, Any]) -> dict[str, str]:
    """Normalize stored product specs plus explicit specs in the product name into the request vocabulary."""
    out = {k: str(v) for k, v in parse_specs(p.get("name", "")).items()}
    for k, v in (p.get("specs") or {}).items():
        v = str(v)
        if k in ("thickness_mm", "diameter_mm"):
            out["dimension_mm"] = v
        elif k == "size" and v.upper().startswith("DN"):
            out["nominal_size"] = v.upper().replace(" ", "")
        elif k == "material" and v.casefold() in ("copper", "aluminum", "brass", "steel"):
            out["base_material"] = v.casefold()
        elif k == "finish":
            out["finish"] = v.casefold()
            if m := re.search(r"\b(304|316)\b", v):
                out["material"] = m[1]
        elif k == "grade":
            out["grade"] = {"usp": "usp"}.get(v.casefold(), v.casefold())
        else:
            out.setdefault(k, v)
    return out


def _same(key: str, a: str, b: str) -> bool:
    if key in NUMERIC_SPECS or key == "dimension_mm":
        try:
            fa = [float(x) for x in str(a).split("x")]
            fb = [float(x) for x in str(b).split("x")]
            return fa == fb or (len(fa) > 1 and fb[0] in fa) or (len(fb) > 1 and fa[0] in fb)
        except ValueError:
            pass
    return str(a).casefold().replace(" ", "") == str(b).casefold().replace(" ", "")


def compatibility(requested: dict[str, str], query: str, p: dict[str, Any]) -> dict[str, Any]:
    """Compare requested specs with a product. Returns matched / conflicts / unverified / assumed lists."""
    pspecs = product_specs(p)
    ptext = normalize_text(product_text(p))
    qtext = normalize_text(query)
    matched, conflicts, unverified, assumed = [], [], [], []
    for key, value in requested.items():
        if key in pspecs:
            (matched if _same(key, value, pspecs[key]) else conflicts).append(
                {"spec": key, "requested": value, "catalog": pspecs[key]})
        elif normalize_text(str(value)) and re.search(rf"\b{re.escape(normalize_text(str(value)))}\b", ptext):
            matched.append({"spec": key, "requested": value, "catalog": value})
        else:
            unverified.append({"spec": key, "requested": value})
    for key, value in pspecs.items():
        if key in requested or key == "base_material":
            continue
        v = normalize_text(str(value))
        stated = bool(v) and all(re.search(rf"\b{re.escape(part)}\b", qtext) for part in v.split())
        if not stated and key in ("dimension_mm", "cross_section_mm2", "concentration_pct") and "x" not in str(value):
            num = str(value).rstrip("0").rstrip(".") if "." in str(value) else str(value)
            stated = bool(re.search(rf"(?<![\d.]){re.escape(num)}(?:\.0+)?(?:mm2|mm|%)?\b", qtext))
        if not stated:
            assumed.append({"spec": key, "catalog": str(value)})
    return {"matched": matched, "conflicts": conflicts, "unverified": unverified, "assumed": assumed,
            "verified": not conflicts and not unverified and not assumed}


# ---------------------------------------------------------------- lexical signals

class _Corpus:
    def __init__(self, products: list[dict[str, Any]]):
        self.docs = {p["id"]: tokens(product_text(p)) for p in products}
        self.names = {p["id"]: tokens(p["name"]) for p in products}
        df = Counter(t for toks in self.docs.values() for t in set(toks))
        n = max(len(self.docs), 1)
        self.idf = {t: math.log(1 + n / c) for t, c in df.items()}
        self.default_idf = math.log(1 + n)
        self.vocab = sorted(df)

    def correct(self, words: list[str]) -> tuple[list[str], dict[str, str]]:
        """Spell-correct query words that are not in the catalog vocabulary (conservative: cutoff 0.8, 4+ letters)."""
        out, fixes = [], {}
        known = set(self.vocab)
        for w in words:
            if w in known or len(w) < 4 or not w.isalpha():
                out.append(w)
                continue
            match = get_close_matches(w, self.vocab, n=1, cutoff=0.8)
            if match:
                fixes[w] = match[0]
            out.append(match[0] if match else w)
        return out, fixes

    def keyword(self, q: list[str], sku: str) -> float:
        """IDF-weighted F1 between query tokens and product name/document tokens (absolute 0..1)."""
        if not q:
            return 0.0
        doc, name = set(self.docs[sku]), set(self.names[sku])
        w = lambda t: self.idf.get(t, self.default_idf)  # noqa: E731
        qs = set(q)
        recall = sum(w(t) for t in qs if t in doc) / sum(w(t) for t in qs)
        precision = sum(w(t) for t in name if t in qs) / (sum(w(t) for t in name) or 1)
        return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def fuzzy(query: str, name: str) -> float:
    """Typo-tolerant similarity: max of whole-string ratio and token-aligned ratio."""
    q, n = normalize_text(query), normalize_text(name)
    whole = SequenceMatcher(None, q, n).ratio()
    qt, nt = q.split(), n.split()
    if not qt or not nt:
        return whole
    best = [max(SequenceMatcher(None, a, b).ratio() for b in nt) for a in qt]
    aligned = sum(x for x in best if x >= 0.75) / max(len(qt), len(nt))
    return max(whole, aligned)


# ---------------------------------------------------------------- semantic signal

class SemanticIndex(Protocol):
    def scores(self, query: str, skus: list[str], k: int) -> dict[str, float]: ...


class InMemorySemantic:
    """Computes product vectors on the fly (cached by content hash). Used without a database and in tests."""

    _cache: dict[tuple[str, str], list[float]] = {}

    def __init__(self, products: list[dict[str, Any]], embedder: Embedder | None = None):
        self.products = {p["id"]: p for p in products}
        self.embedder = embedder or LocalHashEmbedder()

    def scores(self, query: str, skus: list[str], k: int) -> dict[str, float]:
        qv = self.embedder.embed([query])[0]
        out = {}
        missing = []
        for sku in self.products:
            key = (self.embedder.model, content_hash(product_text(self.products[sku])))
            if key not in self._cache:
                missing.append((sku, key))
        if missing:
            vectors = self.embedder.embed([product_text(self.products[s]) for s, _ in missing])
            for (_, key), v in zip(missing, vectors):
                self._cache[key] = v
        for sku, p in self.products.items():
            out[sku] = cosine(qv, self._cache[(self.embedder.model, content_hash(product_text(p)))])
        top = dict(sorted(out.items(), key=lambda x: x[1], reverse=True)[:k])
        return {**top, **{s: out[s] for s in skus if s in out}}


# ---------------------------------------------------------------- hybrid search

def _explain(c: dict[str, Any]) -> list[str]:
    s = c["signals"]
    lines = []
    if s.get("sku"):
        lines.append("Exact SKU match")
    elif s.get("exact_name"):
        lines.append("Exact product name match")
    else:
        lines.append(f"Keyword {s['keyword']:.2f}, fuzzy {s['fuzzy']:.2f}, semantic {s['semantic']:.2f}"
                     + (f" (semantic rank {s['semantic_rank']})" if s.get("semantic_rank") else ""))
    comp = c["compatibility"]
    for x in comp["matched"]:
        lines.append(f"Spec {x['spec']} = {x['requested']} confirmed")
    for x in comp["unverified"]:
        lines.append(f"Term '{x['requested']}' not found in product data" if x["spec"] == "term"
                     else f"Spec {x['spec']} = {x['requested']} not confirmed by catalog data")
    for x in comp["assumed"]:
        lines.append(f"Request does not state {x['spec']} (catalog: {x['catalog']})")
    return lines


def hybrid_search(query: str, unit: str, products: list[dict[str, Any]], semantic: SemanticIndex | None = None,
                  requested_specs: dict[str, str] | None = None, limit: int = 10) -> dict[str, Any]:
    """Rank catalog products for a request line. Returns candidates, rejections and a selection decision."""
    unit_c = canonical_unit(unit)
    requested = {k: str(v) for k, v in (requested_specs if requested_specs is not None else parse_specs(query)).items()}
    corpus = _Corpus(products) if products else None
    replaced = normalize_text(query, "replace")
    corrections: dict[str, str] = {}
    if corpus:
        words, corrections = corpus.correct(replaced.split())
        replaced = " ".join(words)
    qtokens = tokens(replaced, "replace")
    qnorm = replaced

    # SKU signal (exact identifier anywhere in the query)
    sku_hits = {p["id"] for p in products if norm_sku(p["id"]) and any(norm_sku(a + b) == norm_sku(p["id"]) for a, b in SKU_RE.findall(query))}
    sku_hits |= {p["id"] for p in products if norm_sku(query) == norm_sku(p["id"])}
    sku_only = bool(SKU_RE.fullmatch(query.strip())) or bool(re.fullmatch(r"[a-z]{2,5}[\s\-_]?\d{2,6}", query.strip(), re.I))

    sem_scores: dict[str, float] = {}
    sem_rank: dict[str, int] = {}
    semantic_status = "disabled"
    if semantic is not None and not sku_only and products:
        try:
            lexical_pool = [p["id"] for p in products if corpus.keyword(qtokens, p["id"]) > 0 or fuzzy(replaced, p["name"]) >= 0.6]
            sem_scores = semantic.scores(replaced, lexical_pool[:200], k=50)
            sem_rank = {sku: i + 1 for i, (sku, _) in enumerate(sorted(sem_scores.items(), key=lambda x: x[1], reverse=True))}
            semantic_status = "ok"
        except Exception as exc:  # semantic retrieval is best effort
            semantic_status = f"unavailable ({type(exc).__name__})"

    scored = []
    for p in products:
        sku = p["id"]
        exact_name = qnorm == normalize_text(p["name"], "replace")
        kw = corpus.keyword(qtokens, sku) if corpus else 0.0
        fz = fuzzy(replaced, p["name"])
        sem = max(0.0, sem_scores.get(sku, 0.0))
        if sku in sku_hits or exact_name:
            score = 1.0
        elif sku_only:
            continue
        else:
            weights = WEIGHTS if sem_scores else {"keyword": 0.6, "fuzzy": 0.4, "semantic": 0.0}
            score = weights["keyword"] * kw + weights["fuzzy"] * fz + weights["semantic"] * sem
        if score < CANDIDATE_FLOOR and sku not in sem_rank:
            continue
        signals = {"sku": sku in sku_hits, "exact_name": exact_name, "keyword": round(kw, 4), "fuzzy": round(fz, 4),
                   "semantic": round(sem, 4), "semantic_rank": sem_rank.get(sku)}
        scored.append({"product": p, "score": round(score, 4), "signals": signals})
    scored.sort(key=lambda c: (c["score"], c["signals"]["semantic"]), reverse=True)

    candidates, rejected = [], []
    for c in scored[:60]:
        p = c["product"]
        if c["score"] < CANDIDATE_FLOOR:
            continue
        if canonical_unit(p["unit"]) != unit_c:
            rejected.append({"sku": p["id"], "name": p["name"], "score": c["score"],
                             "reason": f"Unit mismatch: requested {unit_c}, catalog sells per {canonical_unit(p['unit'])}"})
            continue
        comp = compatibility(requested, replaced, p)
        if not c["signals"]["sku"]:
            doc = set(corpus.docs[p["id"]])
            for term in dict.fromkeys(t for t in qtokens if t not in doc and not any(ch.isdigit() for ch in t)):
                comp["unverified"].append({"spec": "term", "requested": term})
            comp["verified"] = not comp["conflicts"] and not comp["unverified"] and not comp["assumed"]
        if c["signals"]["sku"] and not comp["conflicts"]:
            # An explicit part number identifies the exact product; its attributes are not assumptions.
            comp = {**comp, "assumed": [], "verified": not comp["unverified"]}
        c["compatibility"] = comp
        if comp["conflicts"]:
            rejected.append({"sku": p["id"], "name": p["name"], "score": c["score"], "reason": "Specification conflict: " + ", ".join(
                f"{x['spec']} requested {x['requested']} vs catalog {x['catalog']}" for x in comp["conflicts"])})
            continue
        c["method"] = "sku" if c["signals"]["sku"] else "exact" if c["signals"]["exact_name"] else "hybrid" if sem_scores else "lexical"
        c["explanation"] = _explain(c)
        candidates.append(c)

    decision, reason, selected = "clarify", "No compatible catalog product", None
    if candidates:
        top = candidates[0]
        runner = candidates[1]["score"] if len(candidates) > 1 else 0.0
        if not top["compatibility"]["verified"]:
            comp = top["compatibility"]
            parts = [f"'{x['requested']}' not found in product data" if x["spec"] == "term" else f"{x['spec']} {x['requested']} not confirmed"
                     for x in comp["unverified"]] + \
                    [f"{x['spec']} not specified (closest: {x['catalog']})" for x in comp["assumed"]]
            reason = "Needs specification: " + "; ".join(parts)
        elif top["score"] - runner < AUTO_SELECT_MARGIN and candidates[1]["compatibility"]["verified"]:
            reason = f"Ambiguous: {top['product']['name']} vs {candidates[1]['product']['name']}"
        elif top["score"] < AUTO_SELECT_SCORE and not (top["score"] >= CLEAR_LEAD_SCORE and top["score"] - runner >= CLEAR_LEAD_MARGIN):
            reason = f"Best match score {top['score']:.2f} is below {AUTO_SELECT_SCORE}"
        else:
            decision, reason, selected = "selected", "; ".join(top["explanation"][:2]), top
    confidence = 0.0
    if selected:
        runner = candidates[1]["score"] if len(candidates) > 1 else 0.0
        confidence = round(min(1.0, selected["score"]) * (0.7 + 0.3 * min(1.0, (selected["score"] - runner) / 0.3)), 4) if selected["score"] < 1 else 1.0
    return {"query": query, "unit": unit_c, "requested_specs": requested, "decision": decision, "reason": reason,
            "selected": selected["product"]["id"] if selected else None, "confidence": confidence,
            "candidates": candidates[:limit], "rejected": rejected[:limit], "semantic": semantic_status,
            "normalized_query": replaced, "corrections": corrections}


def compatible_alternatives(product: dict[str, Any], query: str, requested: dict[str, str], products: list[dict[str, Any]],
                            min_stock: int = 1) -> list[dict[str, Any]]:
    """Products that satisfy every stated requirement of the request, in the same category and unit.

    These are *proposals* for a human to confirm with the customer; they are never substituted automatically.
    """
    out = []
    for p in products:
        if p["id"] == product["id"] or p.get("category") != product.get("category") or canonical_unit(p["unit"]) != canonical_unit(product["unit"]):
            continue
        if p.get("stock", 0) < min_stock:
            continue
        comp = compatibility(requested, query, p)
        if comp["conflicts"] or comp["unverified"]:
            continue
        ps, alt = product_specs(product), product_specs(p)
        differences = [f"{k}: {ps[k]} → {alt[k]}" for k in ps if k in alt and not _same(k, ps[k], alt[k])]
        out.append({"sku": p["id"], "name": p["name"], "stock": p.get("stock", 0), "differences": differences,
                    "requires_approval": True, "note": "Proposed alternative; requires customer confirmation and manager approval"})
    return out[:5]


def make_semantic(products: list[dict[str, Any]], session_factory: Callable | None = None, tid: int | None = None) -> SemanticIndex:
    from forgeai.embeddings import get_embedder

    embedder = get_embedder()
    if session_factory is not None and tid is not None:
        from forgeai.vector_store import DbSemantic

        return DbSemantic(session_factory, tid, embedder, fallback=InMemorySemantic(products, embedder))
    return InMemorySemantic(products, embedder)
