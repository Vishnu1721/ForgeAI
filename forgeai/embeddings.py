"""Product embeddings: a pluggable embedder plus incremental, versioned indexing into ``product_embeddings``.

Embedders
* ``local`` (default, no credentials): deterministic signed feature hashing of synonym-expanded word unigrams and
  bigrams plus character trigrams, L2-normalized, 256 dimensions. This is a lexical-semantic model: synonyms and
  spelling variants land near each other, but it is **not** a neural language model.
* ``openai``: ``text-embedding-3-small`` with ``dimensions=256``, used when ``FORGE_EMBEDDINGS=openai`` and
  ``OPENAI_API_KEY`` are set. Failures fall back to lexical retrieval; quoting never blocks on embeddings.

Vectors are stored with the model name and version. A re-index only touches products whose content hash or model
changed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import urllib.request
from functools import lru_cache
from typing import Any, Protocol

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai.db import EMBEDDING_DIMENSIONS

log = logging.getLogger("forgeai.embeddings")

# Industrial-procurement synonyms and spelling variants (applied to queries and documents alike).
SYNONYMS: dict[str, str] = {
    "nacl": "sodium chloride", "salt": "sodium chloride", "rock salt": "sodium chloride",
    "caustic soda": "sodium hydroxide", "lye": "sodium hydroxide", "naoh": "sodium hydroxide", "koh": "potassium hydroxide",
    "caustic potash": "potassium hydroxide", "soda ash": "sodium carbonate", "washing soda": "sodium carbonate",
    "baking soda": "sodium bicarbonate", "bicarb": "sodium bicarbonate", "epsom salt": "magnesium sulfate",
    "glauber salt": "sodium sulfate", "potash": "potassium chloride", "chalk": "calcium carbonate", "limestone": "calcium carbonate",
    "tio2": "titanium dioxide", "zno": "zinc oxide", "cacl2": "calcium chloride",
    "ethyl alcohol": "ethanol", "etoh": "ethanol", "dimethyl ketone": "acetone", "propanone": "acetone",
    "ss": "stainless", "inox": "stainless", "stainless steel": "stainless", "aluminium": "aluminum", "alu": "aluminum",
    "galv": "galvanized", "hdg": "hot-dip galvanized", "zinc coated": "zinc plated", "zp": "zinc plated",
    "plate": "sheet", "rod": "bar", "cable": "cable", "wire rope": "wire rope",
    "nut": "nut", "nuts": "nut", "bolts": "bolt", "screws": "screw", "washers": "washer", "gaskets": "gasket", "o ring": "o-ring",
    "oring": "o-ring", "o-rings": "o-ring", "orings": "o-ring", "gloves": "gloves", "glove": "gloves", "safety glasses": "safety goggles",
    "goggles": "safety goggles", "ear muffs": "hearing protection earmuffs", "earmuffs": "hearing protection earmuffs",
    "hi vis": "high-visibility", "hi-vis": "high-visibility", "hivis": "high-visibility", "helmet": "hard hat",
    "polyethylene": "pe", "high density polyethylene": "hdpe", "low density polyethylene": "ldpe", "polypropylene": "polypropylene",
    "pp": "polypropylene", "nylon": "nylon", "pa6": "nylon 6", "pellet": "pellets", "granules": "pellets", "resin": "resin",
    "hydraulic fluid": "hydraulic oil", "coolant": "cutting fluid", "lube": "lubricant", "grease": "lubricant",
    "tube": "pipe", "tubing": "pipe", "viton": "viton", "fkm": "viton", "nbr": "nitrile", "teflon": "ptfe",
    "aluminum": "aluminum", "copper": "copper", "brass": "brass", "carbon steel": "carbon steel",
}
_SYN_PATTERNS = sorted(SYNONYMS, key=len, reverse=True)
_SYN_RE = re.compile(r"\b(" + "|".join(re.escape(s) for s in _SYN_PATTERNS) + r")\b")
STOPWORDS = {"of", "the", "a", "an", "and", "for", "with", "in", "to", "on", "at", "per", "please", "need", "needed", "pcs", "kg", "l", "m", "x",
             "grade", "type", "vg", "size", "quality"}


def normalize_text(text: str, mode: str = "both") -> str:
    """Lowercase, unify separators and apply synonyms.

    ``mode="both"`` keeps the original wording and appends the canonical term (documents, embeddings);
    ``mode="replace"`` substitutes the canonical term (queries).
    """
    t = text.casefold().replace("_", " ")
    t = re.sub(r"(?<=\d)\s+(mm2|mm|%)", r"\1", t)
    t = re.sub(r"\b(dn|m)\s+(\d{1,4})\b", r"\1\2", t)
    if mode == "replace":
        expanded = _SYN_RE.sub(lambda mt: SYNONYMS[mt[1]], t)
    else:
        expanded = _SYN_RE.sub(lambda mt: f"{mt[1]} {SYNONYMS[mt[1]]}" if SYNONYMS[mt[1]] != mt[1] else mt[1], t)
    return " ".join(re.findall(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*%?", expanded))


def tokens(text: str, mode: str = "both") -> list[str]:
    return [t for t in normalize_text(text, mode).split() if t not in STOPWORDS]


def product_text(p: dict[str, Any]) -> str:
    specs = p.get("specs") or {}
    implied = "stainless" if str(specs.get("material", "")).upper().rstrip("L") in ("304", "316") else ""
    values = " ".join(f"{v}" for v in specs.values())
    return " ".join(x for x in (p.get("name"), p.get("category"), p.get("description"), values, implied) if x)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Embedder(Protocol):
    model: str
    version: str
    dimensions: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _l2(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n else v


class LocalHashEmbedder:
    model = "local-hash"
    version = "v1"

    def __init__(self, dimensions: int = EMBEDDING_DIMENSIONS):
        self.dimensions = dimensions

    def _features(self, text: str) -> list[tuple[str, float]]:
        words = tokens(text)
        feats: list[tuple[str, float]] = [("w:" + w, 1.0) for w in words]
        feats += [("b:" + a + "_" + b, 0.5) for a, b in zip(words, words[1:])]
        for w in words:
            padded = f"#{w}#"
            feats += [("c:" + padded[i:i + 3], 0.25) for i in range(len(padded) - 2)]
        return feats

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(_embed_cached(t, self.dimensions)) for t in texts]


@lru_cache(maxsize=20000)
def _embed_cached(text: str, dimensions: int) -> tuple[float, ...]:
    v = [0.0] * dimensions
    for feat, weight in LocalHashEmbedder(dimensions)._features(text):
        h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "big")
        v[h % dimensions] += weight if (h >> 63) & 1 else -weight
    return tuple(_l2(v))


class OpenAIEmbedder:
    version = "v1"

    def __init__(self, api_key: str, model: str = "text-embedding-3-small", dimensions: int = EMBEDDING_DIMENSIONS, timeout: float = 15.0):
        self.api_key, self.model, self.dimensions, self.timeout = api_key, model, dimensions, timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), 100):
            batch = texts[i:i + 100]
            payload = json.dumps({"model": self.model, "input": batch, "dimensions": self.dimensions}).encode()
            req = urllib.request.Request("https://api.openai.com/v1/embeddings", payload,
                                         {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                data = sorted(json.load(response)["data"], key=lambda x: x["index"])
            if len(data) != len(batch):
                raise ValueError("Embedding count mismatch")
            out += [_l2([float(x) for x in d["embedding"]]) for d in data]
        return out


_override: Embedder | None = None


def set_embedder(embedder: Embedder | None) -> None:
    global _override
    _override = embedder


def get_embedder() -> Embedder:
    if _override is not None:
        return _override
    if os.getenv("FORGE_EMBEDDINGS", "local") == "openai" and os.getenv("OPENAI_API_KEY"):
        return OpenAIEmbedder(os.environ["OPENAI_API_KEY"], os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"))
    return LocalHashEmbedder()


def cosine(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


# ---------------------------------------------------------------- indexing

def index_tenant(session: Session, tid: int, embedder: Embedder | None = None) -> dict[str, int]:
    """Embed new or changed active products of a tenant. Returns counts. Idempotent."""
    embedder = embedder or get_embedder()
    products = session.scalars(select(m.Product).where(m.Product.tenant_id == tid, m.Product.active.is_(True))).unique().all()
    existing = {(e.product_id): e for e in session.scalars(select(m.ProductEmbedding).where(
        m.ProductEmbedding.tenant_id == tid, m.ProductEmbedding.model == embedder.model, m.ProductEmbedding.version == embedder.version))}
    todo = []
    for p in products:
        text = product_text({"name": p.name, "category": p.category.name if p.category else None, "description": p.description, "specs": p.specs})
        h = content_hash(text)
        current = existing.get(p.id)
        if current is None or current.content_hash != h:
            todo.append((p, text, h, current))
    if todo:
        vectors = embedder.embed([t for _, t, _, _ in todo])
        for (p, _, h, current), vector in zip(todo, vectors):
            if current is None:
                session.add(m.ProductEmbedding(tenant_id=tid, product_id=p.id, model=embedder.model, version=embedder.version,
                                               content_hash=h, embedding=vector))
            else:
                current.content_hash, current.embedding = h, vector
    # Remove vectors from other model versions for this tenant (keeps the index small and consistent).
    stale = session.execute(delete(m.ProductEmbedding).where(m.ProductEmbedding.tenant_id == tid,
                                                             (m.ProductEmbedding.model != embedder.model) | (m.ProductEmbedding.version != embedder.version)))
    session.flush()
    return {"products": len(products), "embedded": len(todo), "removed": stale.rowcount or 0}


def index_all(session: Session, embedder: Embedder | None = None) -> dict[str, dict[str, int]]:
    result = {}
    for tenant in session.scalars(select(m.Tenant)):
        try:
            result[tenant.slug] = index_tenant(session, tenant.id, embedder)
        except Exception as exc:  # never block startup on embeddings
            log.warning("embedding index failed for tenant %s: %s", tenant.slug, type(exc).__name__)
    return result
