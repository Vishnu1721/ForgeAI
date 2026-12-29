# Pricing engine

`forgeai/pricing.py` is a deterministic engine. No AI model sets prices: the LLM extracts quantities and the engine prices them.

## Money

* All money is **integer cents** (`BigInteger` columns, `*_cents`), and arithmetic uses `Decimal`.
* Each waterfall step is rounded **half-up to whole cents**, so the step deltas add up exactly to the net unit price.
  Line total = unit price × quantity (exact, no second rounding).
* Margin is stored in basis points (`quote_lines.margin_bp`) and reported as a percent with 2 decimals.
* A property test prices 500 random lines and checks these invariants.

## Waterfall (per unit)

| Step | Rule |
|---|---|
| List price | Catalog `list_price_cents` when set; otherwise cost-plus at the policy target margin (`cost / (1 − target)`) |
| Customer tier | Discount-tier percentage (Bronze 5 %, Silver 10 %, …) |
| Volume tier | Highest tier whose minimum quantity the line reaches (`volume_tiers`); falls back to the legacy single break |
| Discount cap | Combined discount is limited to `max_discount_percent`; capping routes the quote to approval |
| Contract | A customer contract valid on the pricing date replaces the computed price (validity windows honoured; expired and future contracts are ignored) |
| Manual override | A human-entered unit price with a reason (only through a revision). An override below the computed price routes the quote to manager approval |

Every line stores its waterfall, method (`cost_plus`, `list`, `contract`, `override`), effective discount, floor price
(the minimum-margin price) and pricing date in `quote_lines.pricing`. Roles without `cost:read` never receive cost,
margin, floor price or policy margins: the API strips these fields, and the cost-plus step is labelled without its margin.

## Approval rules

A quote goes to manager approval when any line's margin is below the minimum margin, the discount cap was applied, a
manual override lowers the price, or the total exceeds `approval_total`. The four-eyes rule still applies: the person
who created a quote or revision cannot approve it at manager level.

## Validity

Quote validity is `validity_days` from the policy, shortened to the earliest expiry of any contract used on the quote.

## Policy versioning

Each save of `POST /api/pricing/policy` appends an immutable row to `pricing_policy_versions` and returns `version`.
Quotes store the version they were priced with (`pricing_snapshot.policy_version`, exposed as
`pricing_policy_version`). `GET /api/pricing/policy/versions` lists the history.

## Cost changes, stale quotes and revisions

1. **Detection.** `POST /api/products/{sku}/cost` records price history and flags every open quote that uses the
   SKU (`intelligence.pricing_alert`). Sent quotes get an informational alert, because the price already sent stays
   binding until it expires.
2. **Protection.** Sending re-prices the quote with current costs, policy and contracts (recorded overrides are kept).
   Any difference, or an expired validity, returns 409 "Price changed; create new quote".
3. **Check.** `GET /api/quotes/{id}/price-check` shows per-line quoted vs current unit price, and quoted vs current
   policy version.
4. **Revision.** `POST /api/quotes/{id}/revise {overrides?, note?}` works on review, approval, approved and expired
   quotes. It creates version N+1 (`parent_quote_id`, new number) re-priced today. The old version becomes `superseded`
   and its pending approvals close. The new version always goes back to `review`, or to `approval` when the rules above
   apply, so it is **reapproved** before it can be sent.
5. **History.** `GET /api/quotes/{id}/versions` returns the revision chain. `GET /api/pricing/history?sku=&customer=`
   returns quoted prices, plus cost changes for roles with `cost:read`.

`POST /api/pricing/simulate` returns the waterfall for any customer, SKU, quantity and date without saving anything.

## UI

* **Quote detail:** price waterfall per line, a stale-price banner with **Revise quotation**, and version history.
* **Pricing intelligence:** policy form (volume tiers, discount cap, validity), a price simulator and the policy history.

## Data model (migration 0004)

* `products.list_price_cents` (nullable).
* `pricing_policy_versions` (tenant, version unique). Existing policies are backfilled as version 1.
