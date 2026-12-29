"""Sales analytics: bookings vs recognized revenue, backlog, funnel, cycle times, win rate and breakdowns.

Definitions (also returned by the API so the UI can show them):

* **Booked**: order value when the order is created (customer acceptance). Gross; cancellations are reported separately.
* **Recognized**: order value when the order is **delivered** (control transfers at delivery). A simplified,
  single-performance-obligation policy for a demo: no partial deliveries, returns, rebates or taxes.
* **Backlog**: booked but neither recognized nor cancelled at the end of a period.
  Roll-forward invariant: backlog_end = backlog_start + booked − cancelled − recognized (checked by tests).
* **Win rate**: ordered ÷ (ordered + rejected + expired) among quotes created in the range.
* **Weighted pipeline**: open quote value × illustrative stage weights (not a forecast model).

All money is integer cents; periods are UTC calendar months, ISO weeks or days.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from forgeai import models as m

STAGE_WEIGHTS = {"review": 0.1, "approval": 0.2, "approved": 0.4, "sent": 0.5}
OPEN = tuple(STAGE_WEIGHTS)
DEFINITIONS = {
    "booked": "Order value at order creation (customer acceptance), before cancellations.",
    "recognized": "Order value when the order is delivered (simplified point-in-time recognition).",
    "backlog": "Booked orders not yet delivered or cancelled at period end.",
    "win_rate": "Ordered ÷ (ordered + rejected + expired) for quotes created in the range.",
    "weighted_pipeline": "Open quote value × illustrative stage weights " + ", ".join(f"{k} {int(v * 100)}%" for k, v in STAGE_WEIGHTS.items()) + ".",
}


def summarize(quotes):
    """Legacy summary over quote dicts (kept for /api/analytics/summary)."""
    counts = Counter(q["status"] for q in quotes)
    won = [q for q in quotes if q["status"] == "ordered"]
    revenue = sum(q["total"] for q in won)
    cost = sum(q["cost"] for q in won)
    closed = counts["ordered"] + counts["rejected"]
    return {"quotes": len(quotes), "status_counts": dict(counts), "booked_order_value": revenue, "gross_profit": revenue - cost,
            "gross_margin_percent": round(100 * (revenue - cost) / revenue, 2) if revenue else None,
            "closed_quote_conversion_percent": round(100 * len(won) / closed, 2) if closed else None,
            "open_pipeline": sum(q["total"] for q in quotes if q["status"] in {"review", "approval", "approved", "sent"}),
            "clarification_count": counts["clarification"]}


# ---------------------------------------------------------------- periods

def _utc(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def period_key(d: datetime, granularity: str) -> str:
    if granularity == "day":
        return d.date().isoformat()
    if granularity == "week":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    return f"{d.year}-{d.month:02d}"


def periods(start: date, end: date, granularity: str) -> list[tuple[str, datetime, datetime]]:
    """[(key, start inclusive, end exclusive)] covering [start, end]."""
    out = []
    if granularity == "day":
        cur = start
        while cur <= end:
            out.append((cur.isoformat(), cur, cur + timedelta(days=1)))
            cur += timedelta(days=1)
    elif granularity == "week":
        cur = start - timedelta(days=start.weekday())
        while cur <= end:
            y, w, _ = cur.isocalendar()
            out.append((f"{y}-W{w:02d}", cur, cur + timedelta(days=7)))
            cur += timedelta(days=7)
    else:
        cur = date(start.year, start.month, 1)
        while cur <= end:
            nxt = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
            out.append((f"{cur.year}-{cur.month:02d}", cur, nxt))
            cur = nxt
    return [(k, datetime.combine(a, time.min, timezone.utc), datetime.combine(b, time.min, timezone.utc)) for k, a, b in out]


# ---------------------------------------------------------------- data

def _orders(session: Session, tid: int, customer_ids: set[int] | None) -> list[dict[str, Any]]:
    stmt = select(m.Order).where(m.Order.tenant_id == tid)
    rows = []
    for o in session.scalars(stmt):
        if customer_ids is not None and o.customer_id not in customer_ids:
            continue
        rows.append({"id": o.id, "number": o.number, "customer_id": o.customer_id, "quote_id": o.quote_id, "total": o.total_cents,
                     "cost": o.cost_cents, "status": o.status, "created": _utc(o.created_at), "shipped": _utc(o.shipped_at),
                     "delivered": _utc(o.delivered_at), "cancelled": _utc(o.cancelled_at)})
    return rows


def _customers(session: Session, tid: int, customer: str | None, segment: str | None, region: str | None) -> tuple[dict[int, m.Customer], set[int] | None]:
    all_customers = {c.id: c for c in session.scalars(select(m.Customer).where(m.Customer.tenant_id == tid))}
    if not (customer or segment or region):
        return all_customers, None
    keep = {cid for cid, c in all_customers.items() if (not customer or c.code == customer) and (not segment or c.segment == segment)
            and (not region or c.region == region)}
    return all_customers, keep


def _between(d: datetime | None, a: datetime, b: datetime) -> bool:
    return d is not None and a <= d < b


def _quantiles(values: Iterable[float]) -> dict[str, Any]:
    v = sorted(values)
    if not v:
        return {"n": 0, "median_hours": None, "p90_hours": None}
    p90 = v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))]
    return {"n": len(v), "median_hours": round(statistics.median(v), 1), "p90_hours": round(p90, 1)}


# ---------------------------------------------------------------- overview

def overview(session: Session, tid: int, start: date, end: date, granularity: str = "month", customer: str | None = None,
             segment: str | None = None, region: str | None = None, include_cost: bool = False) -> dict[str, Any]:
    customers, keep = _customers(session, tid, customer, segment, region)
    orders = _orders(session, tid, keep)
    lo = datetime.combine(start, time.min, timezone.utc)
    hi = datetime.combine(end + timedelta(days=1), time.min, timezone.utc)

    def backlog_at(t: datetime) -> int:
        return sum(o["total"] for o in orders if o["created"] < t and not (o["delivered"] and o["delivered"] < t)
                   and not (o["cancelled"] and o["cancelled"] < t))

    series = []
    for key, a, b in periods(start, end, granularity):
        a, b = max(a, lo), min(b, hi)
        row = {"period": key,
               "booked": sum(o["total"] for o in orders if _between(o["created"], a, b)),
               "booked_count": sum(1 for o in orders if _between(o["created"], a, b)),
               "cancelled": sum(o["total"] for o in orders if _between(o["cancelled"], a, b)),
               "recognized": sum(o["total"] for o in orders if _between(o["delivered"], a, b)),
               "recognized_count": sum(1 for o in orders if _between(o["delivered"], a, b)),
               "backlog_start": backlog_at(a), "backlog_end": backlog_at(b)}
        if include_cost:
            row["recognized_gross_profit"] = sum(o["total"] - o["cost"] for o in orders if _between(o["delivered"], a, b))
        series.append(row)
    totals = {k: sum(r[k] for r in series) for k in ("booked", "booked_count", "cancelled", "recognized", "recognized_count")}
    totals.update(backlog_start=backlog_at(lo), backlog_end=backlog_at(hi), net_booked=totals["booked"] - totals["cancelled"])
    now = datetime.now(timezone.utc)
    totals["backlog_now"] = backlog_at(now + timedelta(seconds=1))
    if include_cost:
        rec = [o for o in orders if _between(o["delivered"], lo, hi)]
        gp = sum(o["total"] - o["cost"] for o in rec)
        totals["recognized_gross_profit"] = gp
        totals["recognized_gross_margin_percent"] = round(100 * gp / totals["recognized"], 2) if totals["recognized"] else None

    # Quotes created in the range (cohort) for funnel, win rate, cycle times and pipeline.
    quotes = [q for q in session.scalars(select(m.Quote).where(m.Quote.tenant_id == tid)).unique()
              if (keep is None or q.customer_id in keep)]
    cohort = [q for q in quotes if _between(_utc(q.created_at), lo, hi)]
    order_by_quote = {o["quote_id"]: o for o in orders}
    funnel = [
        {"stage": "Quotes drafted", "count": len(cohort)},
        {"stage": "Approved", "count": sum(1 for q in cohort if q.approved_at)},
        {"stage": "Sent", "count": sum(1 for q in cohort if q.sent_at)},
        {"stage": "Ordered", "count": sum(1 for q in cohort if q.id in order_by_quote)},
        {"stage": "Delivered", "count": sum(1 for q in cohort if (order_by_quote.get(q.id) or {}).get("delivered"))},
    ]
    for i, row in enumerate(funnel):
        row["conversion_percent"] = round(100 * row["count"] / funnel[i - 1]["count"], 1) if i and funnel[i - 1]["count"] else None
    decided = Counter(q.status for q in cohort if q.status in ("ordered", "rejected", "expired"))
    win_rate = round(100 * decided["ordered"] / sum(decided.values()), 1) if decided else None

    def hours(a: datetime | None, b: datetime | None) -> float | None:
        a, b = _utc(a), _utc(b)
        return (b - a).total_seconds() / 3600 if a and b and b >= a else None

    cycle = {
        "draft_to_approval": _quantiles(h for q in cohort if (h := hours(q.created_at, q.approved_at)) is not None),
        "approval_to_sent": _quantiles(h for q in cohort if (h := hours(q.approved_at, q.sent_at)) is not None),
        "sent_to_order": _quantiles(h for q in cohort if q.id in order_by_quote and (h := hours(q.sent_at, order_by_quote[q.id]["created"])) is not None),
        "order_to_delivery": _quantiles(h for o in orders if _between(o["created"], lo, hi) and (h := hours(o["created"], o["delivered"])) is not None),
    }
    open_quotes = [q for q in quotes if q.status in OPEN]
    pipeline = {"open_value": sum(q.total_cents for q in open_quotes), "open_count": len(open_quotes),
                "weighted_value": int(sum(q.total_cents * STAGE_WEIGHTS[q.status] for q in open_quotes)),
                "by_stage": [{"stage": st, "count": sum(1 for q in open_quotes if q.status == st),
                              "value": sum(q.total_cents for q in open_quotes if q.status == st), "weight": w} for st, w in STAGE_WEIGHTS.items()]}

    by_customer: dict[int, dict[str, int]] = defaultdict(lambda: {"booked": 0, "recognized": 0})
    for o in orders:
        if _between(o["created"], lo, hi):
            by_customer[o["customer_id"]]["booked"] += o["total"]
        if _between(o["delivered"], lo, hi):
            by_customer[o["customer_id"]]["recognized"] += o["total"]
    top_customers = sorted(({"customer": customers[cid].code, "name": customers[cid].name, "segment": customers[cid].segment,
                             "region": customers[cid].region, **v} for cid, v in by_customer.items()), key=lambda r: -r["booked"])[:10]
    segments: dict[str, dict[str, int]] = defaultdict(lambda: {"booked": 0, "recognized": 0})
    for row in by_customer.items():
        cid, v = row
        for key in ("booked", "recognized"):
            segments[customers[cid].segment or "Unassigned"][key] += v[key]

    lines = session.execute(select(m.QuoteLine.sku, m.QuoteLine.name, m.QuoteLine.total_cents, m.QuoteLine.quote_id, m.QuoteLine.pricing)
                            .where(m.QuoteLine.tenant_id == tid, m.QuoteLine.quote_id.in_([o["quote_id"] for o in orders if _between(o["created"], lo, hi)]))).all()
    products: dict[str, dict[str, Any]] = {}
    discounts = []
    for sku, name, total, _, pricing in lines:
        row = products.setdefault(sku, {"sku": sku, "name": name, "booked": 0, "lines": 0})
        row["booked"] += total
        row["lines"] += 1
        if isinstance(pricing, dict) and pricing.get("effective_discount_percent") is not None:
            discounts.append(float(pricing["effective_discount_percent"]))

    return {
        "range": {"from": start.isoformat(), "to": end.isoformat(), "granularity": granularity,
                  "filters": {"customer": customer, "segment": segment, "region": region}},
        "revenue": {"series": series, "totals": totals},
        "funnel": funnel,
        "win_rate_percent": win_rate,
        "decided": dict(decided),
        "cycle_times": cycle,
        "pipeline": pipeline,
        "top_customers": top_customers,
        "segments": sorted(({"segment": k, **v} for k, v in segments.items()), key=lambda r: -r["booked"]),
        "top_products": sorted(products.values(), key=lambda r: -r["booked"])[:10],
        "average_effective_discount_percent": round(statistics.mean(discounts), 2) if discounts else None,
        "definitions": DEFINITIONS,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
