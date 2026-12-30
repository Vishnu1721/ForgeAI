"""Deterministic pricing engine with an explainable price waterfall.

All money is integer cents. Arithmetic uses ``Decimal``, and each waterfall step is rounded half-up to whole cents,
so the step deltas add up exactly to the final unit price. Line total = unit price × quantity (exact).

Waterfall (per unit):
    list price          catalog list price, or cost-plus at the target margin
  − customer tier       percentage discount from the customer's tier
  − volume tier         highest matching quantity tier from the policy
  = (discount cap)      combined discount limited to ``max_discount_percent``
  → contract            a valid customer contract price replaces the computed net (validity windows honoured)
  → manual override     human-entered unit price with a reason (recorded; routes to approval when it lowers the price)

Margins are reported as percent (2 decimals) and basis points. A line needs approval when its margin is below the
minimum margin, when a manual override lowers the price, or when the discount was capped.
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

CENT = Decimal("1")


class VolumeTier(BaseModel):
    min_quantity: int = Field(gt=0, le=10_000_000)
    discount_percent: Decimal = Field(ge=0, le=50, max_digits=5, decimal_places=2)


class PricingPolicy(BaseModel):
    target_margin: int = Field(default=30, ge=1, le=90)
    minimum_margin: int = Field(default=20, ge=0, le=90)
    # Legacy single volume break; used when volume_tiers is empty.
    volume_threshold: int = Field(default=1000, gt=0)
    volume_discount: int = Field(default=5, ge=0, le=50)
    approval_total: int = Field(default=2000000, gt=0)
    volume_tiers: list[VolumeTier] = Field(default_factory=list, max_length=12)
    max_discount_percent: int = Field(default=40, ge=0, le=90)
    validity_days: int = Field(default=30, ge=1, le=365)

    @field_validator("volume_tiers")
    @classmethod
    def tiers_sorted_unique(cls, tiers: list[VolumeTier]) -> list[VolumeTier]:
        qty = [t.min_quantity for t in tiers]
        if len(set(qty)) != len(qty):
            raise ValueError("Volume tier quantities must be unique")
        ordered = sorted(tiers, key=lambda t: t.min_quantity)
        if any(b.discount_percent < a.discount_percent for a, b in zip(ordered, ordered[1:])):
            raise ValueError("Volume tier discounts must not decrease as quantity increases")
        return ordered

    @model_validator(mode="after")
    def margins_consistent(self):
        if self.minimum_margin > self.target_margin:
            raise ValueError("Minimum margin exceeds target margin")
        return self

    def tiers(self) -> list[VolumeTier]:
        return self.volume_tiers or [VolumeTier(min_quantity=self.volume_threshold, discount_percent=Decimal(self.volume_discount))]


def _cents(value: Decimal) -> int:
    return int(value.quantize(CENT, rounding=ROUND_HALF_UP))


def _pct(value: Decimal | int) -> Decimal:
    return Decimal(value) / Decimal(100)


def cost_plus(unit_cost: int, margin_percent: int | Decimal) -> int:
    return _cents(Decimal(unit_cost) / (1 - _pct(margin_percent)))


def _contract(customer: dict[str, Any], sku: str, on: date) -> dict[str, Any] | None:
    detail = (customer.get("contracts") or {}).get(sku)
    if detail:
        valid_from = date.fromisoformat(detail["valid_from"]) if detail.get("valid_from") else None
        valid_to = date.fromisoformat(detail["valid_to"]) if detail.get("valid_to") else None
        if (valid_from is None or valid_from <= on) and (valid_to is None or valid_to >= on):
            return detail
        return None
    legacy = (customer.get("contract") or {}).get(sku)
    if legacy is not None:
        if not isinstance(legacy, int) or legacy <= 0:
            raise ValueError("Invalid contract price")
        return {"unit_price": legacy}
    return None


def price(product: dict[str, Any], qty: int, customer: dict[str, Any], policy: PricingPolicy | None = None, on: date | None = None,
          override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Price one line. Returns the legacy keys (sku, name, quantity, unit, cost, total, margin, pricing) plus
    ``unit_price``, ``margin_bp``, ``waterfall`` and ``approval_reasons``."""
    policy = policy or PricingPolicy()
    on = on or date.today()
    if not isinstance(qty, int) or qty <= 0:
        raise ValueError("Quantity must be a positive integer")
    unit_cost = int(product["cost"])
    steps: list[dict[str, Any]] = []
    reasons: list[str] = []

    def step(kind: str, label: str, unit: int, detail: str = "") -> int:
        previous = steps[-1]["unit_cents"] if steps else unit
        steps.append({"step": kind, "label": label, "unit_cents": unit, "delta_cents": unit - previous, "detail": detail})
        return unit

    list_price = product.get("list_price")
    unit = step("list", "List price", int(list_price) if list_price else cost_plus(unit_cost, policy.target_margin),
                "catalog list price" if list_price else "policy list price (cost-plus)")
    list_unit = unit

    tier_pct = Decimal(customer.get("discount") or 0)
    if not 0 <= tier_pct < 100:
        raise ValueError("Invalid customer discount")
    volume = next((t for t in reversed(policy.tiers()) if qty >= t.min_quantity), None)
    volume_pct = volume.discount_percent if volume else Decimal(0)
    combined = 1 - (1 - _pct(tier_pct)) * (1 - _pct(volume_pct))
    capped = combined > _pct(policy.max_discount_percent)
    if tier_pct:
        unit = step("tier_discount", f"{customer.get('discount_tier') or 'Customer'} tier −{format(tier_pct.normalize(), 'f')}%",
                    _cents(Decimal(list_unit) * (1 - _pct(tier_pct))))
    if volume_pct:
        unit = step("volume_discount", f"Volume ≥{volume.min_quantity:,} −{format(volume_pct.normalize(), 'f')}%",
                    _cents(Decimal(unit) * (1 - _pct(volume_pct))))
    if capped:
        unit = step("discount_cap", f"Discount capped at {policy.max_discount_percent}%",
                    _cents(Decimal(list_unit) * (1 - _pct(policy.max_discount_percent))), "combined discount exceeded policy maximum")
        reasons.append(f"Combined discount exceeded the {policy.max_discount_percent}% cap")
    net_unit = unit

    contract = _contract(customer, product["id"], on)
    method = "cost_plus" if not list_price else "list"
    if contract is not None:
        unit = step("contract", "Contract price", int(contract["unit_price"]),
                    " ".join(x for x in (contract.get("reference") or "", f"valid to {contract['valid_to']}" if contract.get("valid_to") else "") if x))
        method = "contract"

    if override is not None:
        new_unit = int(override["unit_price"])
        if new_unit <= 0:
            raise ValueError("Override price must be positive")
        unit = step("override", "Manual override", new_unit, f"{override.get('reason', '').strip()} ({override.get('by') or 'user'})")
        method = "override"
        if new_unit < (int(contract["unit_price"]) if contract else net_unit):
            reasons.append(f"Manual price override below the computed price ({override.get('reason', '').strip() or 'no reason'})")

    total = unit * qty
    cost = unit_cost * qty
    margin_bp = int(((Decimal(total - cost) / Decimal(total)) * 10000).quantize(CENT, rounding=ROUND_HALF_UP)) if total else -10000
    margin = round(margin_bp / 100, 2)
    floor_unit = cost_plus(unit_cost, policy.minimum_margin) if policy.minimum_margin < 100 else None
    if margin < policy.minimum_margin:
        reasons.append(f"Margin {margin}% below minimum {policy.minimum_margin}%")
    discount_percent = float(round((1 - Decimal(unit) / Decimal(list_unit)) * 100, 2)) if list_unit else 0.0
    return dict(
        sku=product["id"], name=product["name"], quantity=qty, unit=product["unit"], unit_price=unit, cost=cost, total=total,
        margin=margin, margin_bp=margin_bp, waterfall=steps, approval_reasons=reasons,
        pricing=dict(method=method, discount_percent=0 if method == "contract" else float(round(Decimal(tier_pct) + Decimal(volume_pct), 2)),
                     effective_discount_percent=discount_percent, list_unit_price=list_unit, floor_unit_price=floor_unit,
                     target_margin=policy.target_margin, minimum_margin=policy.minimum_margin, approval_required=bool(reasons),
                     priced_on=on.isoformat(), contract=contract.get("reference") if contract else None,
                     contract_valid_to=contract.get("valid_to") if contract else None,
                     override={"unit_price": override["unit_price"], "reason": override.get("reason"), "by": override.get("by")} if override else None,
                     waterfall=steps),
    )


def requires_approval(items: list[dict[str, Any]], total: int, policy: PricingPolicy) -> bool:
    return total > policy.approval_total or any(i["margin"] < policy.minimum_margin or i.get("approval_reasons") for i in items)


def approval_reasons(items: list[dict[str, Any]], total: int, policy: PricingPolicy) -> list[str]:
    reasons = [f"{i['sku']}: {r}" for i in items for r in i.get("approval_reasons", [])]
    reasons += [f"{i['sku']} margin {i['margin']}% below minimum {policy.minimum_margin}%" for i in items
                if i["margin"] < policy.minimum_margin and not i.get("approval_reasons")]
    if total > policy.approval_total:
        reasons.append(f"Total {total} exceeds approval threshold {policy.approval_total}")
    return list(dict.fromkeys(reasons))


def validity_end(on: date, policy: PricingPolicy, items: list[dict[str, Any]]) -> date:
    """Quote validity: policy days, shortened to the earliest contract expiry used on any line."""
    from datetime import timedelta

    end = on + timedelta(days=policy.validity_days)
    for i in items:
        valid_to = (i.get("pricing") or {}).get("contract_valid_to")
        if valid_to:
            end = min(end, date.fromisoformat(valid_to))
    return end
