"""Adapters that map the mock ERP/CRM APIs to ForgeAI's model.

``MockERPAdapter`` and ``MockCRMAdapter`` talk to the local stand-in services in ``mock_services/``. They are not
connectors for any commercial product. A real ERP or CRM would get its own adapter with the same methods.
"""
from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator

from forgeai.integrations.resilience import CircuitBreaker, IntegrationError, ResilientClient

UOM = {"KG": "kg", "KGS": "kg", "L": "L", "LTR": "L", "M": "m", "MTR": "m", "EA": "ea", "PC": "ea"}


def to_cents(system: str, amount: Any) -> int | None:
    if amount is None:
        return None
    try:
        cents = Decimal(str(amount)) * 100
    except InvalidOperation as exc:
        raise IntegrationError(system, "protocol", f"invalid amount {amount!r}") from exc
    if cents != cents.to_integral_value() or cents < 0:
        raise IntegrationError(system, "protocol", f"amount {amount!r} is not a whole number of cents")
    return int(cents)


def from_cents(cents: int) -> str:
    return f"{Decimal(cents) / 100:.2f}"


class MockERPAdapter:
    system = "erp"
    provider = "mock-erp"
    label = "ForgeAI mock ERP service (local stand-in)"

    def __init__(self, http: ResilientClient):
        self.http = http

    def health(self) -> dict[str, Any]:
        return self.http.request("GET", "/health", use_breaker=False, retry=False)

    def items(self, since: str | None = None, page_size: int = 200) -> Iterator[dict[str, Any]]:
        token: int | None = 0
        while token is not None:
            page = self.http.request("GET", "/v1/items", params={"updated_since": since, "page_token": token, "limit": page_size}
                                     if since else {"page_token": token, "limit": page_size})
            for raw in page.get("items", []):
                yield self._item(raw)
            token = page.get("next_page_token")

    def _item(self, raw: dict[str, Any]) -> dict[str, Any]:
        try:
            uom = str(raw["uom"]).upper()
            return {"sku": raw["item_number"], "name": raw["description"], "unit": UOM.get(uom, uom.lower()),
                    "cost_cents": to_cents(self.system, raw["standard_cost"]["amount"]),
                    "list_price_cents": to_cents(self.system, (raw.get("list_price") or {}).get("amount")),
                    "category": raw.get("category"), "specs": raw.get("attributes") or {}, "active": bool(raw.get("active", True)),
                    "updated_at": raw["updated_at"]}
        except (KeyError, TypeError) as exc:
            raise IntegrationError(self.system, "protocol", f"malformed item: missing {exc}") from exc

    def stock(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for row in self.http.request("GET", "/v1/stock").get("stock", []):
            entry = out.setdefault(row["item_number"], {"on_hand": 0, "allocated": 0, "warehouses": 0})
            entry["on_hand"] += int(row["on_hand"])
            entry["allocated"] += int(row["allocated"])
            entry["warehouses"] += 1
        for entry in out.values():
            entry["available"] = max(0, entry["on_hand"] - entry["allocated"])
        return out

    def create_sales_order(self, order: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        body = {"external_ref": order["id"], "external_number": order.get("number"), "customer_account": order["customer"],
                "lines": [{"item_number": x["sku"], "quantity": x["quantity"], "unit_price": from_cents(x["unit_price_cents"])} for x in order["lines"]],
                "total": from_cents(order["total_cents"])}
        result = self.http.request("POST", "/v1/sales-orders", json=body, idempotency_key=idempotency_key)
        return {"number": result["order_number"], "replayed": bool(result.get("replayed")), "status": result.get("status")}

    def orders(self) -> list[dict[str, Any]]:
        return [{"number": o["order_number"], "external_ref": o["external_ref"], "total_cents": to_cents(self.system, o["total"]),
                 "customer": o["customer_account"], "status": o.get("status"), "shipped_at": o.get("shipped_at"),
                 "delivered_at": o.get("delivered_at")}
                for o in self.http.request("GET", "/v1/sales-orders").get("orders", [])]


class MockCRMAdapter:
    system = "crm"
    provider = "mock-crm"
    label = "ForgeAI mock CRM service (local stand-in)"

    def __init__(self, http: ResilientClient):
        self.http = http

    def health(self) -> dict[str, Any]:
        return self.http.request("GET", "/health", use_breaker=False, retry=False)

    def accounts(self, since: str | None = None, page_size: int = 100) -> Iterator[dict[str, Any]]:
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"limit": page_size}
            if since:
                params["modified_since"] = since
            if cursor:
                params["cursor"] = cursor
            page = self.http.request("GET", "/v1/accounts", params=params)
            for raw in page.get("data", []):
                yield self._account(raw)
            cursor = page.get("cursor")
            if not cursor:
                return

    def _account(self, raw: dict[str, Any]) -> dict[str, Any]:
        try:
            return {"crm_id": raw["account_id"], "code": raw.get("external_code") or raw["account_id"], "name": raw["name"],
                    "email": raw.get("primary_email"), "domain": raw.get("domain"), "segment": raw.get("industry_segment"),
                    "region": raw.get("territory"), "tier": raw.get("tier"), "active": raw.get("status", "active") == "active",
                    "contacts": [{"name": c["name"], "email": c["email"], "role": c.get("title")} for c in raw.get("contacts", [])],
                    "modified_at": raw["modified_at"]}
        except (KeyError, TypeError) as exc:
            raise IntegrationError(self.system, "protocol", f"malformed account: missing {exc}") from exc

    def log_activity(self, account_code: str, kind: str, subject: str, reference: str, amount_cents: int | None, idempotency_key: str) -> dict:
        body = {"account_external_code": account_code, "type": kind, "subject": subject, "reference": reference,
                "amount": from_cents(amount_cents) if amount_cents is not None else None}
        return self.http.request("POST", "/v1/activities", json=body, idempotency_key=idempotency_key)


# ---------------------------------------------------------------- configuration

_breakers: dict[str, CircuitBreaker] = {}
_overrides: dict[str, Any] = {}
_adapters: dict[str, Any] = {}


def breaker(system: str) -> CircuitBreaker:
    if system not in _breakers:
        _breakers[system] = CircuitBreaker(system, threshold=int(os.getenv("FORGE_BREAKER_THRESHOLD", "5")),
                                           reset_seconds=float(os.getenv("FORGE_BREAKER_RESET_SECONDS", "30")))
    return _breakers[system]


def configure(system: str, *, base_url: str | None = None, api_key: str | None = None, client: Any = None, **kwargs: Any) -> None:
    """Test/ops override: point a system at a URL or an injected client (e.g. TestClient(mock_app)). ``None`` clears."""
    if base_url is None and client is None:
        _overrides.pop(system, None)
    else:
        _overrides[system] = {"base_url": base_url, "api_key": api_key, "client": client, **kwargs}
    _breakers.pop(system, None)
    _adapters.pop(system, None)


def settings(system: str) -> dict[str, Any] | None:
    if system in _overrides:
        return _overrides[system]
    url = os.getenv(f"FORGE_{system.upper()}_URL", "").strip()
    if not url:
        return None
    return {"base_url": url, "api_key": os.getenv(f"FORGE_{system.upper()}_API_KEY", "")}


def adapter(system: str):
    """The configured adapter, or None when the system isn't configured (ForgeAI's own database is then authoritative)."""
    cfg = settings(system)
    if cfg is None:
        return None
    if system not in _adapters:  # one pooled HTTP client per system
        _adapters[system] = _build(system, cfg)
    return _adapters[system]


def _build(system: str, cfg: dict[str, Any]):
    key = cfg.get("api_key") or ""
    headers = {"Authorization": f"Bearer {key}"} if system == "erp" else {"X-API-Key": key}
    http = ResilientClient(system, cfg.get("base_url") or "http://testserver", headers, breaker(system), client=cfg.get("client"),
                           timeout=float(cfg.get("timeout", os.getenv("FORGE_INTEGRATION_TIMEOUT", "5"))),
                           retries=int(cfg.get("retries", os.getenv("FORGE_INTEGRATION_RETRIES", "2"))),
                           backoff=float(cfg.get("backoff", 0.2)), sleep=cfg.get("sleep") or __import__("time").sleep)
    return MockERPAdapter(http) if system == "erp" else MockCRMAdapter(http)


def integration_tenant(system: str) -> str:
    """ForgeAI tenant that the external system feeds (one tenant per configured system)."""
    return (_overrides.get(system) or {}).get("tenant") or os.getenv("FORGE_INTEGRATION_TENANT", "demo")
