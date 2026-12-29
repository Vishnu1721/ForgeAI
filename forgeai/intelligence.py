"""Customer identification and duplicate RFQ detection."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from forgeai import models as m
from forgeai.extraction import CustomerRef

DUPLICATE_WINDOW_DAYS = 30
_SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|co|corp|corporation|company|gmbh|plc)\b\.?", re.I)


def _norm_company(name: str) -> str:
    return " ".join(_SUFFIX.sub(" ", name.casefold()).replace(",", " ").replace(".", " ").split())


def identify_customer(ref: CustomerRef | None, sender: str | None, customers: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match the extracted customer reference / sender against CRM accounts.

    Returns {"code", "name", "method", "confidence", "evidence"}, {"ambiguous": [...]} or None.
    """
    emails = [e for e in (sender, ref.email if ref else None) if e]
    for email in emails:
        domain = email.rsplit("@", 1)[-1].lower()
        hits = [c for c in customers if c.get("email_domain") and c["email_domain"].lower() == domain]
        if len(hits) == 1:
            return {"code": hits[0]["code"], "name": hits[0]["name"], "method": "email_domain", "confidence": 0.95, "evidence": email}
    if ref and ref.name:
        target = _norm_company(ref.name)
        exact = [c for c in customers if _norm_company(c["name"]) == target or c["code"].casefold() == ref.name.casefold()]
        if len(exact) == 1:
            return {"code": exact[0]["code"], "name": exact[0]["name"], "method": "name", "confidence": 0.9, "evidence": ref.evidence}
        scored = sorted(((SequenceMatcher(None, target, _norm_company(c["name"])).ratio(), c) for c in customers), key=lambda x: x[0], reverse=True)
        if scored and scored[0][0] >= 0.85:
            if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
                return {"ambiguous": [{"code": c["code"], "name": c["name"], "score": round(s, 3)} for s, c in scored[:3]], "evidence": ref.evidence}
            c = scored[0][1]
            return {"code": c["code"], "name": c["name"], "method": "fuzzy_name", "confidence": round(0.75 * scored[0][0], 3), "evidence": ref.evidence}
    return None


def customer_directory(session: Session, tid: int) -> list[dict[str, Any]]:
    rows = session.execute(select(m.Customer.code, m.Customer.name, m.Customer.email_domain).where(m.Customer.tenant_id == tid, m.Customer.active.is_(True))).all()
    return [{"code": c, "name": n, "email_domain": d} for c, n, d in rows]


def find_duplicate(session: Session, tid: int, content_hash: str, source_id: str, customer_id: int | None = None) -> dict[str, Any] | None:
    """An RFQ with identical normalized content received recently under a different source id."""
    since = datetime.now(timezone.utc) - timedelta(days=DUPLICATE_WINDOW_DAYS)
    stmt = (select(m.Rfq, m.Quote.number, m.Quote.status).outerjoin(m.Quote, m.Quote.rfq_id == m.Rfq.id)
            .where(m.Rfq.tenant_id == tid, m.Rfq.content_hash == content_hash, m.Rfq.source_id != source_id, m.Rfq.created_at >= since)
            .order_by(m.Rfq.created_at.desc()))
    if customer_id is not None:
        stmt = stmt.where(m.Rfq.customer_id == customer_id)
    row = session.execute(stmt).first()
    if row is None:
        return None
    rfq, number, status = row
    created = rfq.created_at if rfq.created_at.tzinfo else rfq.created_at.replace(tzinfo=timezone.utc)
    return {"rfq_id": rfq.id, "quote_number": number, "status": status, "received_at": created.isoformat()}
