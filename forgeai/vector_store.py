"""Semantic retrieval over stored product embeddings.

PostgreSQL: pgvector cosine distance (`<=>`) served by the HNSW index. SQLite: cosine similarity in Python over the
stored JSON vectors (small catalogs only). Products without a stored vector fall back to on-the-fly embedding.
"""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import select

from forgeai import models as m
from forgeai.embeddings import Embedder, cosine


class DbSemantic:
    def __init__(self, session_factory: Callable, tid: int, embedder: Embedder, fallback: Any = None):
        self.session_factory, self.tid, self.embedder, self.fallback = session_factory, tid, embedder, fallback

    def scores(self, query: str, skus: list[str], k: int) -> dict[str, float]:
        qv = self.embedder.embed([query])[0]
        base = (select(m.Product.sku, m.ProductEmbedding.embedding).join(m.Product, m.Product.id == m.ProductEmbedding.product_id)
                .where(m.ProductEmbedding.tenant_id == self.tid, m.Product.tenant_id == self.tid, m.Product.active.is_(True),
                       m.ProductEmbedding.model == self.embedder.model, m.ProductEmbedding.version == self.embedder.version))
        with self.session_factory() as session:
            if session.get_bind().dialect.name == "postgresql":
                distance = m.ProductEmbedding.embedding.cosine_distance(qv)
                top = session.execute(select(m.Product.sku, distance).join(m.Product, m.Product.id == m.ProductEmbedding.product_id)
                                      .where(m.ProductEmbedding.tenant_id == self.tid, m.Product.tenant_id == self.tid,
                                             m.Product.active.is_(True), m.ProductEmbedding.model == self.embedder.model,
                                             m.ProductEmbedding.version == self.embedder.version)
                                      .order_by(distance).limit(k)).all()
                out = {sku: 1.0 - float(d) for sku, d in top}
                rest = [x for x in skus if x not in out]
                if rest:
                    out |= {sku: 1.0 - float(d) for sku, d in session.execute(
                        select(m.Product.sku, distance).join(m.Product, m.Product.id == m.ProductEmbedding.product_id)
                        .where(m.ProductEmbedding.tenant_id == self.tid, m.ProductEmbedding.model == self.embedder.model,
                               m.ProductEmbedding.version == self.embedder.version, m.Product.sku.in_(rest))).all()}
            else:
                allv = {sku: cosine(qv, list(v)) for sku, v in session.execute(base).all()}
                out = dict(sorted(allv.items(), key=lambda x: x[1], reverse=True)[:k])
                out |= {sku: allv[sku] for sku in skus if sku in allv}
        if not out and self.fallback is not None:  # index not built yet
            return self.fallback.scores(query, skus, k)
        return out
