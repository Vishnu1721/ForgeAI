"""Phase 11: quotation PDFs, templates, previews and approval-gated SMTP delivery (local capture only).

A real SMTP server (aiosmtpd) on a free local port stands in for Mailpit.
"""
import email
import io
import socket
import threading
import uuid
from datetime import datetime, timedelta, timezone
from email import policy

import pytest
from aiosmtpd.controller import Controller
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import func, select

from app import app
from forgeai import models as m
from forgeai.db import session_scope
from forgeai.documents import mailer
from forgeai.documents import service as docs
from forgeai.fulfillment import engine as engine_mod
from forgeai.fulfillment.engine import InlineEngine

client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}


def pdf_text(content: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


def quote(qty=5, text="Sodium chloride industrial grade", unit="kg", approve=True):
    q = client.post("/api/rfq", json={"customer": "C1", "text": f"{qty} {unit} of {text}", "source_id": uuid.uuid4().hex, "allow_duplicate": True},
                    headers=SALES).json()
    assert q["status"] == "review", q
    if approve:
        assert client.post(f"/api/quotes/{q['id']}/approve", headers=SALES).json()["status"] == "approved"
    return q


class Sink:
    def __init__(self):
        self.messages = []

    async def handle_DATA(self, server, session, envelope):
        self.messages.append(email.message_from_bytes(envelope.content, policy=policy.default))
        return "250 OK"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def inline():
    engine_mod.set_engine(InlineEngine(base_delay=0.001))
    yield
    engine_mod.set_engine(None)


@pytest.fixture
def smtp(monkeypatch, inline):
    sink, port = Sink(), free_port()
    sink.port = port
    controller = Controller(sink, hostname="127.0.0.1", port=port)
    controller.start()
    monkeypatch.setenv("FORGE_EMAIL_MODE", "smtp")
    monkeypatch.setenv("FORGE_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("FORGE_SMTP_PORT", str(port))
    monkeypatch.setenv("FORGE_SMTP_TIMEOUT", "3")
    yield sink
    controller.stop()


def outbox_for(qid):
    with session_scope() as session:
        return [(x.kind, x.status, x.attempts, x.last_error, x.id) for x in
                session.scalars(select(m.OutboxMessage).where(m.OutboxMessage.quote_id == qid).order_by(m.OutboxMessage.created_at))]


# ---------------------------------------------------------------- PDFs and previews

def test_pdf_draft_watermark_content_and_determinism():
    draft = quote(approve=False)
    r = client.get(f"/api/quotes/{draft['id']}/pdf", headers=SALES)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.headers["x-document-stored"] == "false"
    text = pdf_text(r.content)
    assert "DRAFT - NOT APPROVED" in text and draft["number"] in text and "Acme Manufacturing" in text and "SKU-001" in text
    assert client.get(f"/api/quotes/{draft['id']}/pdf", headers=SALES).content == r.content  # deterministic bytes
    client.post(f"/api/quotes/{draft['id']}/approve", headers=SALES)
    approved = pdf_text(client.get(f"/api/quotes/{draft['id']}/pdf", headers=SALES).content)
    assert "DRAFT" not in approved and "Approved by demo-sales" in approved
    assert "cost" not in approved.lower()  # internal cost never appears on customer documents
    assert client.get(f"/api/quotes/{draft['id']}/pdf", headers={"Authorization": "Bearer other-sales"}).status_code == 404


def test_simulated_send_stores_immutable_pdf_and_email(inline):
    q = quote(qty=12)
    preview = client.get(f"/api/quotes/{q['id']}/email", headers=SALES).json()
    assert preview["draft"] is False and preview["sent"] is False and q["number"] in preview["subject"]
    assert "<td" in preview["body_html"] and preview["attachment"]["filename"] == f"{q['number']}-v1.pdf"
    assert client.post(f"/api/quotes/{q['id']}/send", headers=SALES).status_code == 200
    assert outbox_for(q["id"])[0][:2] == ("quotation", "simulated")
    stored = client.get(f"/api/quotes/{q['id']}/pdf", headers=SALES)
    assert stored.headers["x-document-stored"] == "true"
    documents = client.get(f"/api/quotes/{q['id']}/documents", headers=SALES).json()
    assert documents[0]["sha256"] == stored.headers["x-document-sha256"] and documents[0]["kind"] == "quotation"
    sent = client.get(f"/api/quotes/{q['id']}/email", headers=SALES).json()
    assert sent["sent"] is True and sent["attachment"]["sha256"] == documents[0]["sha256"]
    # Later branding changes don't alter what was sent.
    client.put("/api/templates/branding", json={"content": {"name": "Renamed Supply Co"}}, headers=MANAGER)
    try:
        assert client.get(f"/api/quotes/{q['id']}/pdf", headers=SALES).content == stored.content
        assert "Renamed Supply Co" in pdf_text(client.get(f"/api/quotes/{quote(approve=False)['id']}/pdf", headers=SALES).content)
    finally:
        client.delete("/api/templates/branding", headers=MANAGER)
    assert client.get(f"/api/documents/{documents[0]['id']}", headers=SALES).content == stored.content
    assert client.get(f"/api/documents/{documents[0]['id']}", headers={"Authorization": "Bearer other-sales"}).status_code == 404


# ---------------------------------------------------------------- templates

def test_templates_are_validated_sandboxed_and_versioned():
    assert client.put("/api/templates/quotation_email", json={"content": {"subject": "Hi"}}, headers=SALES).status_code == 403
    for bad in ("{{ quote.nonexistent }}", "{{ ''.__class__.__mro__[1].__subclasses__() }}", "{% for %}"):
        r = client.put("/api/templates/quotation_email", json={"content": {"body_text": bad}}, headers=MANAGER)
        assert r.status_code == 422 and "Template error" in r.json()["detail"], bad
    assert client.put("/api/templates/branding", json={"content": {"accent": "red;}"}}, headers=MANAGER).status_code == 422
    saved = client.put("/api/templates/quotation_email",
                       json={"content": {"subject": "Offer {{ quote.number }}\r\nBcc: attacker@example.com", "body_html": "<p>{{ customer.name }}</p>"}},
                       headers=MANAGER).json()
    try:
        assert saved["version"] >= 1 and saved["customized"]
        q = quote(approve=False)
        preview = client.post("/api/templates/quotation_email/preview", json={"content": {"body_html": "<b>{{ customer.name }}</b> {{ '<script>' }}"},
                                                                              "quote_id": q["id"]}, headers=SALES).json()
        assert preview["body_html"] == "<b>Acme Manufacturing</b> &lt;script&gt;"  # auto-escaped
        subject = client.get(f"/api/quotes/{q['id']}/email", headers=SALES).json()["subject"]
        assert "\n" not in subject and "\r" not in subject and subject.startswith(f"Offer {q['number']}")  # no header injection
        branding = client.post("/api/templates/branding/preview", json={"content": {"name": "Preview Co"}}, headers=SALES)
        assert branding.headers["content-type"] == "application/pdf" and "Preview Co" in pdf_text(branding.content)
        audit = client.get("/api/audit", params={"q": "template_change"}, headers=MANAGER).json()
        assert any(a["action"] == "template_change" for a in audit)
    finally:
        reset = client.delete("/api/templates/quotation_email", headers=MANAGER).json()
        assert reset["customized"] is False


# ---------------------------------------------------------------- SMTP delivery (local capture)

def test_smtp_delivery_of_quotation_and_confirmation(smtp):
    q = quote(qty=8)
    assert client.post(f"/api/quotes/{q['id']}/send", headers=SALES).status_code == 200
    assert len(smtp.messages) == 1
    msg = smtp.messages[0]
    assert msg["To"] == "purchasing@acme-manufacturing.example" and q["number"] in msg["Subject"] and msg["Message-ID"].endswith("@forgeai.local>")
    parts = {p.get_content_type(): p for p in msg.walk()}
    assert {"text/plain", "text/html", "application/pdf"} <= set(parts)
    attachment = parts["application/pdf"]
    assert attachment.get_filename() == f"{q['number']}-v1.pdf"
    assert attachment.get_content() == client.get(f"/api/quotes/{q['id']}/pdf", headers=SALES).content  # exactly the stored PDF
    assert outbox_for(q["id"])[0][1:3] == ("sent", 1)
    accepted = client.post(f"/api/quotes/{q['id']}/accept", headers=SALES).json()
    assert accepted["status"] == "ordered" and len(smtp.messages) == 2
    confirmation = smtp.messages[1]
    assert accepted["fulfillment"]["order"]["number"] in confirmation["Subject"]
    assert any(p.get_filename() == f"{accepted['fulfillment']['order']['number']}.pdf" for p in confirmation.walk())
    # Re-delivering is a no-op: the message was already claimed and sent.
    for _, _, _, _, message_id in outbox_for(q["id"]):
        assert mailer.deliver(message_id)["duplicate"] is True
    assert len(smtp.messages) == 2


def test_concurrent_dispatchers_send_once(smtp):
    q = quote(qty=4)
    with session_scope() as session:  # queue a message without delivering it
        tid = session.scalar(select(m.Tenant.id).where(m.Tenant.slug == "demo"))
        qrow = session.get(m.Quote, q["id"])
        qrow.status = "sent"
        msg = m.OutboxMessage(id=uuid.uuid4().hex[:24], tenant_id=tid, quote_id=q["id"], customer_id=qrow.customer_id, recipient="x@y.example",
                              subject="s", body="b", kind="quotation", status="queued", delivery="smtp", idempotency_key=f"test:{uuid.uuid4().hex}")
        session.add(msg)
        message_id = msg.id
    results = []
    threads = [threading.Thread(target=lambda: results.append(mailer.deliver(message_id))) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Losers report the message's current status with duplicate=True (it may already be "sent"); exactly one claims it.
    winners = [r for r in results if not r.get("duplicate")]
    assert len(winners) == 1 and winners[0]["status"] == "sent", results
    assert len(smtp.messages) == 1


def test_smtp_outage_is_retried_without_failing_the_send(smtp, monkeypatch):
    monkeypatch.setenv("FORGE_SMTP_PORT", str(free_port()))  # nothing listening
    q = quote(qty=9)
    sent = client.post(f"/api/quotes/{q['id']}/send", headers=SALES)
    assert sent.status_code == 200 and sent.json()["status"] == "sent"  # the business step succeeded
    kind, status, attempts, error, message_id = outbox_for(q["id"])[0]
    assert status == "failed" and attempts >= 1 and "ConnectionRefusedError" in error
    assert len(smtp.messages) == 0
    monkeypatch.undo()
    monkeypatch.setenv("FORGE_EMAIL_MODE", "smtp")
    monkeypatch.setenv("FORGE_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("FORGE_SMTP_PORT", str(smtp.port))
    assert client.post(f"/api/outbox/{message_id}/retry", headers=SALES).status_code == 403
    retried = client.post(f"/api/outbox/{message_id}/retry", headers=MANAGER).json()
    assert retried["status"] == "sent" and len(smtp.messages) == 1
    assert client.post(f"/api/outbox/{message_id}/retry", headers=MANAGER).status_code == 409


def test_non_local_smtp_hosts_are_refused(smtp, monkeypatch):
    monkeypatch.setenv("FORGE_SMTP_HOST", "smtp.gmail.com")
    status = client.get("/api/email/status", headers=SALES).json()
    assert status["mode"] == "smtp" and status["host_allowed"] is False and "password" not in repr(status).lower()
    q = quote(qty=3)
    assert client.post(f"/api/quotes/{q['id']}/send", headers=SALES).status_code == 200
    _, status, _, error, _ = outbox_for(q["id"])[0]
    assert status == "blocked" and "not an allowed local capture host" in error and not smtp.messages


def test_unapproved_quotation_email_is_blocked(smtp):
    q = quote(qty=2, approve=False)
    with session_scope() as session:
        tid = session.scalar(select(m.Tenant.id).where(m.Tenant.slug == "demo"))
        qrow = session.get(m.Quote, q["id"])
        msg = m.OutboxMessage(id=uuid.uuid4().hex[:24], tenant_id=tid, quote_id=q["id"], customer_id=qrow.customer_id, recipient="x@y.example",
                              subject="s", body="b", kind="quotation", status="queued", delivery="smtp", idempotency_key=f"test:{uuid.uuid4().hex}")
        session.add(msg)
        message_id = msg.id
    result = mailer.deliver(message_id)
    assert result["status"] == "blocked" and "approval" in result["error"] and not smtp.messages


def test_simulated_mode_never_opens_a_connection(inline, monkeypatch):
    monkeypatch.delenv("FORGE_EMAIL_MODE", raising=False)

    def boom(*a, **k):
        raise AssertionError("SMTP must not be used in simulated mode")

    monkeypatch.setattr(mailer.smtplib, "SMTP", boom)
    q = quote(qty=6)
    assert client.post(f"/api/quotes/{q['id']}/send", headers=SALES).status_code == 200
    assert outbox_for(q["id"])[0][1] == "simulated"
    assert client.post("/api/outbox/dispatch", headers=MANAGER).json() == {"mode": "simulated", "results": []}
    with session_scope() as session:
        assert session.scalar(select(func.count()).select_from(m.Document).where(m.Document.quote_id == q["id"])) == 1
    assert docs.money(123456) == "$1,234.56"


def test_customer_documents_include_requested_delivery_and_explicit_utc(inline):
    assert docs.utc_date(datetime(2026, 12, 29, 21, tzinfo=timezone(timedelta(hours=-6)))) == "2026-12-30"
    assert docs.utc_date(datetime(2026, 12, 30, 3)) == "2026-12-30"
    q = client.post("/api/rfq", json={"customer": "C1", "text": "5 kg of Sodium chloride industrial grade\nDelivery to Plant 2 by 2027-03-15. Incoterms DAP.",
                                     "source_id": uuid.uuid4().hex, "allow_duplicate": True}, headers=SALES).json()
    assert q["status"] == "review", q
    draft = client.get(f"/api/quotes/{q['id']}/pdf", headers=SALES)
    for value in ("Requested date", "2027-03-15", "Plant 2", "DAP", "Date (UTC)"):
        assert value in pdf_text(draft.content), value
    assert client.post(f"/api/quotes/{q['id']}/approve", headers=SALES).status_code == 200
    assert client.post(f"/api/quotes/{q['id']}/send", headers=SALES).status_code == 200
    sent = client.get(f"/api/quotes/{q['id']}/pdf", headers=SALES)
    assert sent.headers["x-document-stored"] == "true"
    assert "Plant 2" in pdf_text(sent.content) and "(UTC)" in pdf_text(sent.content)
    assert client.post(f"/api/quotes/{q['id']}/accept", headers=SALES).status_code == 200
    records = client.get(f"/api/quotes/{q['id']}/documents", headers=SALES).json()
    confirmation = next(x for x in records if x["kind"] == "order_confirmation")
    text = pdf_text(client.get(f"/api/documents/{confirmation['id']}", headers=SALES).content)
    assert "Plant 2" in text and "2027-03-15" in text and "DAP" in text and "Order date (UTC)" in text
    assert client.get(f"/api/quotes/{q['id']}/pdf", headers=SALES).content == sent.content
