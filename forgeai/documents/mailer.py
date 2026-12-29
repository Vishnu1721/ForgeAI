"""Approval-gated email delivery from the outbox. Local capture (Mailpit) only; never real email.

Modes (``FORGE_EMAIL_MODE``):

* ``simulated`` (default): messages stay in the outbox with status ``simulated``; nothing leaves the process.
* ``smtp``: messages are delivered over SMTP **only** to hosts in ``FORGE_SMTP_ALLOWED_HOSTS``
  (default ``localhost,127.0.0.1,::1,mailpit``), i.e. a local capture server such as Mailpit. Any other host is refused
  and the message is marked ``blocked``. There is no mode for real email providers.

Delivery claims a message atomically (``queued``/``failed`` → ``sending``), so concurrent dispatchers can't send it
twice. Before sending, it re-checks the gate: a quotation email needs a human approval on the quote and the quote must
be sent; an order confirmation needs the order. A crash between SMTP acceptance and the status update can cause a
duplicate (at-least-once); the deterministic ``Message-ID`` lets the receiver deduplicate.
"""
from __future__ import annotations

import argparse
import logging
import os
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from sqlalchemy import or_, select, update

from forgeai import models as m
from forgeai.db import session_scope

log = logging.getLogger("forgeai.email")
MAX_ATTEMPTS = 5
STALE_SENDING = timedelta(minutes=5)


class EmailBlocked(Exception):
    pass


def settings() -> dict[str, Any]:
    allowed = {h.strip().lower() for h in os.getenv("FORGE_SMTP_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,mailpit").split(",") if h.strip()}
    return {"mode": os.getenv("FORGE_EMAIL_MODE", "simulated").strip().lower(), "host": os.getenv("FORGE_SMTP_HOST", "localhost").strip(),
            "port": int(os.getenv("FORGE_SMTP_PORT", "1025")), "username": os.getenv("FORGE_SMTP_USERNAME") or None,
            "password": os.getenv("FORGE_SMTP_PASSWORD") or None, "from": os.getenv("FORGE_EMAIL_FROM", "sales@forgeai.local"),
            "from_name": os.getenv("FORGE_EMAIL_FROM_NAME", "ForgeAI Sales"), "timeout": float(os.getenv("FORGE_SMTP_TIMEOUT", "10")),
            "allowed_hosts": sorted(allowed)}


def delivery_mode() -> str:
    cfg = settings()
    return "smtp" if cfg["mode"] == "smtp" else "simulated"


def initial_status() -> str:
    return "queued" if delivery_mode() == "smtp" else "simulated"


def public_status() -> dict[str, Any]:
    cfg = settings()
    safe = cfg["host"].lower() in cfg["allowed_hosts"]
    return {"mode": delivery_mode(), "host": cfg["host"] if delivery_mode() == "smtp" else None, "port": cfg["port"] if delivery_mode() == "smtp" else None,
            "allowed_hosts": cfg["allowed_hosts"], "host_allowed": safe, "from": cfg["from"],
            "note": "Local capture only (e.g. Mailpit). Real email delivery is not supported."}


def _gate(session, msg: m.OutboxMessage) -> str | None:
    """Return a reason when the message must not be sent."""
    if (msg.kind or ("order_confirmation" if msg.idempotency_key.startswith("order-confirm:") else "quotation")) == "order_confirmation":
        if not msg.quote_id or session.scalar(select(m.Order.id).where(m.Order.quote_id == msg.quote_id)) is None:
            return "no order for this confirmation"
        return None
    q = session.get(m.Quote, msg.quote_id) if msg.quote_id else None
    if q is None or q.approved_by is None:
        return "quotation has no recorded human approval"
    if q.status not in ("sent", "ordered", "expired", "rejected"):
        return f"quotation is {q.status}"
    return None


def _build(msg: m.OutboxMessage, doc: m.Document | None, cfg: dict[str, Any]) -> EmailMessage:
    email = EmailMessage()
    email["From"] = formataddr((cfg["from_name"], cfg["from"]))
    email["To"] = msg.recipient
    email["Subject"] = msg.subject
    email["Message-ID"] = f"<{msg.id}@forgeai.local>"
    email["X-ForgeAI-Outbox-Id"] = msg.id
    email.set_content(msg.body)
    if msg.body_html:
        email.add_alternative(msg.body_html, subtype="html")
    if doc is not None:
        email.add_attachment(doc.content, maintype="application", subtype="pdf", filename=doc.filename)
    return email


def deliver(message_id: str) -> dict[str, Any]:
    """Deliver one outbox message. Returns {status, duplicate?, error?}. Never raises for SMTP errors. Traced and counted."""
    from forgeai.observability import metrics, tracing

    with tracing.span("email.deliver", **{"forgeai.outbox_id": message_id, "forgeai.email_mode": delivery_mode()}) as span:
        result = _deliver(message_id)
        status = "duplicate" if result.get("duplicate") else result["status"]
        span.set_attribute("forgeai.status", status)
        if status in ("failed", "dead", "blocked"):
            tracing.set_error(span, status)
        metrics.EMAIL.labels(status).inc()
        return result


def _deliver(message_id: str) -> dict[str, Any]:
    cfg = settings()
    if delivery_mode() != "smtp":
        return {"status": "simulated"}
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        claimed = session.execute(
            update(m.OutboxMessage)
            .where(m.OutboxMessage.id == message_id,
                   or_(m.OutboxMessage.status.in_(("queued", "failed")),
                       (m.OutboxMessage.status == "sending") & (m.OutboxMessage.next_attempt_at < now - STALE_SENDING)))
            .values(status="sending", attempts=m.OutboxMessage.attempts + 1, next_attempt_at=now)
            .execution_options(synchronize_session=False)
        ).rowcount
        msg = session.get(m.OutboxMessage, message_id)
        if msg is None:
            return {"status": "missing"}
        if not claimed:
            return {"status": msg.status, "duplicate": True}
        reason = _gate(session, msg)
        if reason is None and cfg["host"].lower() not in cfg["allowed_hosts"]:
            reason = f"SMTP host {cfg['host']!r} is not an allowed local capture host"
        if reason is not None:
            msg.status, msg.last_error = "blocked", reason
            log.warning("email %s blocked: %s", msg.id, reason)
            return {"status": "blocked", "error": reason}
        doc = session.get(m.Document, msg.document_id) if msg.document_id else None
        email = _build(msg, doc, cfg)
        attempts = msg.attempts
    try:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=cfg["timeout"]) as smtp:
            if cfg["username"] and cfg["password"]:
                smtp.starttls()
                smtp.login(cfg["username"], cfg["password"])
            smtp.send_message(email)
        error = None
    except (OSError, smtplib.SMTPException) as exc:
        error = f"{type(exc).__name__}: {str(exc)[:200]}"
    with session_scope() as session:
        msg = session.get(m.OutboxMessage, message_id)
        if error is None:
            msg.status, msg.delivery, msg.sent_at, msg.last_error = "sent", "smtp", datetime.now(timezone.utc), None
            msg.provider_message_id = email["Message-ID"]
            log.info("email %s delivered via SMTP %s:%s", msg.id, cfg["host"], cfg["port"])
            return {"status": "sent"}
        final = attempts >= MAX_ATTEMPTS
        msg.status, msg.last_error = ("dead" if final else "failed"), error
        msg.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=min(900, 30 * 2 ** (attempts - 1)))
        log.warning("email %s delivery attempt %d failed: %s", msg.id, attempts, error)
        return {"status": msg.status, "error": error}


def dispatch_pending(limit: int = 50, tenant_id: int | None = None) -> list[dict[str, Any]]:
    """Deliver queued messages and retry failed ones whose backoff has elapsed (optionally for one tenant)."""
    if delivery_mode() != "smtp":
        return []
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        stmt = select(m.OutboxMessage.id).where(
            or_(m.OutboxMessage.status == "queued",
                (m.OutboxMessage.status == "failed") & (m.OutboxMessage.next_attempt_at <= now)))
        if tenant_id is not None:
            stmt = stmt.where(m.OutboxMessage.tenant_id == tenant_id)
        ids = session.scalars(stmt.order_by(m.OutboxMessage.created_at).limit(limit)).all()
    return [{"id": i, **deliver(i)} for i in ids]


def main() -> None:  # pragma: no cover - CLI
    parser = argparse.ArgumentParser(description="ForgeAI outbox dispatcher (local SMTP capture only)")
    parser.add_argument("--every", type=int, default=0)
    args = parser.parse_args()
    from forgeai.observability.logs import configure_logging
    from forgeai.observability.tracing import setup_tracing

    configure_logging()
    setup_tracing("forgeai-mailer")
    from forgeai.api.deps import ensure_ready

    ensure_ready()
    while True:
        for r in dispatch_pending():
            log.info("outbox %s -> %s", r["id"], r["status"])
        if not args.every:
            return
        time.sleep(args.every)


if __name__ == "__main__":  # pragma: no cover
    main()
