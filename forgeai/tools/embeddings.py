"""Build or refresh the product embedding index.

    python -m forgeai.tools.embeddings              # all tenants, incremental
    python -m forgeai.tools.embeddings --tenant demo --query "caustic soda food grade" --unit kg
"""
from __future__ import annotations

import argparse
import json

from forgeai import services as s
from forgeai.db import session_scope
from forgeai.embeddings import get_embedder, index_all, index_tenant
from forgeai.search import hybrid_search, make_semantic


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tenant")
    ap.add_argument("--query")
    ap.add_argument("--unit", default="kg")
    args = ap.parse_args()
    embedder = get_embedder()
    with session_scope() as session:
        if args.tenant:
            tid = s.tenant_id(session, args.tenant)
            print(json.dumps({args.tenant: index_tenant(session, tid, embedder), "model": embedder.model}))
        else:
            print(json.dumps({**index_all(session, embedder), "model": embedder.model}))
    if args.query and args.tenant:
        with session_scope() as session:
            tid = s.tenant_id(session, args.tenant)
            products = s.catalog(session, tid)
        result = hybrid_search(args.query, args.unit, products, make_semantic(products, session_scope, tid))
        for c in result["candidates"][:5]:
            print(f"{c['score']:.3f} {c['product']['id']:10} {c['product']['name']:40} {c['explanation']}")
        print(result["decision"], "-", result["reason"])


if __name__ == "__main__":
    main()
