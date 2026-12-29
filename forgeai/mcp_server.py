"""Local stdio MCP server exposing read-only business tools.

The tenant is fixed by the operator through FORGE_MCP_TENANT, never by tool arguments.
"""
import os

from mcp.server.fastmcp import FastMCP

from forgeai import services as s
from forgeai.api.deps import ensure_ready
from forgeai.db import session_scope
from forgeai.search import hybrid_search, make_semantic
from forgeai.pricing import price

server = FastMCP("ForgeAI")
TENANT = os.environ.get("FORGE_MCP_TENANT", "demo")


@server.tool()
def search_catalog(description: str, unit: str):
    """Find compatible catalog products; suggestions require verification."""
    ensure_ready()
    with session_scope() as session:
        tid = s.tenant_id(session, TENANT)
        products = s.catalog(session, tid)
    result = hybrid_search(description, unit, products, make_semantic(products, session_scope, tid), limit=5)
    return s.visible(result, False)


@server.tool()
def inventory(sku: str):
    """Read stock for an exact SKU."""
    ensure_ready()
    with session_scope() as session:
        p = s.product_dict(s.get_product(session, s.tenant_id(session, TENANT), sku))
    return {"sku": sku, "stock": p["stock"], "unit": p["unit"]}


@server.tool()
def estimate_price(sku: str, customer_id: str, quantity: int):
    """Estimate price without creating or approving a quote."""
    if not 0 < quantity <= 1000000:
        raise ValueError("Invalid quantity")
    ensure_ready()
    with session_scope() as session:
        tid = s.tenant_id(session, TENANT)
        return price(s.product_dict(s.get_product(session, tid, sku)), quantity, s.customer_dict(s.get_customer(session, tid, customer_id)),
                     s.pricing_policy(session, tid))


if __name__ == "__main__":
    server.run(transport="stdio")
