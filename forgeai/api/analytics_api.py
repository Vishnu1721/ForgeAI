"""Analytics (bookings vs recognized revenue, funnel, cycle times) and order fulfilment transitions."""
from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, Field

from forgeai import analytics, cache
from forgeai import orders as order_ops
from forgeai import services as s
from forgeai.api.deps import Principal, can_view_cost, require
from forgeai.db import session_scope

router = APIRouter(prefix="/api")
MAX_DAYS = 3 * 366


def _range(start: date | None, end: date | None, granularity: str) -> tuple[date, date]:
    end = end or date.today()
    start = start or (end - timedelta(days=179))
    if start > end:
        raise HTTPException(422, "from must be on or before to")
    if (end - start).days > MAX_DAYS:
        raise HTTPException(422, "Range is limited to 3 years")
    if granularity == "day" and (end - start).days > 400:
        raise HTTPException(422, "Daily granularity is limited to 400 days")
    return start, end


def _cached_overview(p: Principal, start: date, end: date, granularity: str, customer: str | None, segment: str | None, region: str | None) -> dict:
    include_cost = can_view_cost(p)
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
    key = cache.tenant_key(tid, "analytics-overview", start.isoformat(), end.isoformat(), granularity, customer or "", segment or "", region or "",
                           str(include_cost), date.today().isoformat())

    def compute():
        with session_scope() as session:
            return analytics.overview(session, tid, start, end, granularity, customer, segment, region, include_cost)

    return cache.cached(key, compute, ttl=60)


@router.get("/analytics/overview")
def overview(p: Principal = Depends(require("quote:read")), start: date | None = Query(None, alias="from"), end: date | None = Query(None, alias="to"),
             granularity: Literal["day", "week", "month"] = "month", customer: str | None = Query(None, max_length=40),
             segment: str | None = Query(None, max_length=60), region: str | None = Query(None, max_length=60)):
    start, end = _range(start, end, granularity)
    return _cached_overview(p, start, end, granularity, customer, segment, region)


@router.get("/analytics/revenue.csv")
def revenue_csv(p: Principal = Depends(require("quote:read")), start: date | None = Query(None, alias="from"), end: date | None = Query(None, alias="to"),
                granularity: Literal["day", "week", "month"] = "month", customer: str | None = Query(None, max_length=40),
                segment: str | None = Query(None, max_length=60), region: str | None = Query(None, max_length=60)):
    start, end = _range(start, end, granularity)
    data = _cached_overview(p, start, end, granularity, customer, segment, region)
    buf = io.StringIO()
    fields = ["period", "booked", "booked_count", "cancelled", "recognized", "recognized_count", "backlog_start", "backlog_end"]
    if can_view_cost(p):
        fields.append("recognized_gross_profit")
    writer = csv.writer(buf)
    writer.writerow([f if f.endswith(("count", "period")) else f"{f}_usd" for f in fields])
    for row in data["revenue"]["series"]:
        writer.writerow([row[f] if f in ("period",) or f.endswith("count") else f"{row[f] / 100:.2f}" for f in fields])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="revenue-{start}-{end}-{granularity}.csv"'})


class Transition(BaseModel):
    reason: str | None = Field(None, max_length=300)


@router.post("/orders/{order_id}/{action}")
def order_transition(body: Transition | None = None, action: str = Path(..., pattern="^(ship|deliver|cancel)$"),
                     order_id: str = Path(..., min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$"), p: Principal = Depends(require("order:fulfil"))):
    with session_scope() as session:
        tid = s.tenant_id(session, p.tenant)
        try:
            result = order_ops.transition(session, tid, order_id, action, p.actor, p.role, reason=body.reason if body else None)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except order_ops.OrderTransitionError as exc:
            raise HTTPException(409, str(exc)) from exc
        cache.bump(tid)
        return {**result["order"], "changed": result["changed"]}
