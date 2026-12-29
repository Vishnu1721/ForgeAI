"""Phase 8: post-approval fulfillment with Temporal (real dev server + time-skipping server) and the inline engine.

Invariants checked in every path: exactly one quotation email, one order, one confirmation and one inventory
deduction per quote, whatever the retries, duplicate signals or repeated API calls.
"""
import asyncio
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import app
from forgeai import models as m
from forgeai.api.deps import ensure_ready
from forgeai.db import session_scope
from forgeai.fulfillment import activities as steps
from forgeai.fulfillment import engine as engine_mod
from forgeai.fulfillment.engine import InlineEngine, TemporalEngine

client = TestClient(app)
SALES = {"Authorization": "Bearer demo-sales"}
MANAGER = {"Authorization": "Bearer demo-manager"}


def approved_quote(qty=7, sku_text="Sodium chloride industrial grade", unit="kg"):
    q = client.post("/api/rfq", json={"customer": "C1", "text": f"{qty} {unit} of {sku_text}", "source_id": uuid.uuid4().hex, "allow_duplicate": True},
                    headers=SALES).json()
    assert q["status"] == "review", q
    approved = client.post(f"/api/quotes/{q['id']}/approve", headers=SALES).json()
    assert approved["status"] == "approved"
    return q["id"]


def counts(quote_id):
    with session_scope() as session:
        outbox = session.scalar(select(func.count()).select_from(m.OutboxMessage).where(m.OutboxMessage.quote_id == quote_id))
        orders = session.scalar(select(func.count()).select_from(m.Order).where(m.Order.quote_id == quote_id))
        q = session.get(m.Quote, quote_id)
        on_hand = session.get(m.Inventory, q.lines[0].product_id).on_hand
        return outbox, orders, on_hand, q.status


@pytest.fixture
def inline():
    engine_mod.set_engine(InlineEngine(base_delay=0.001))
    yield
    engine_mod.set_engine(None)


# ---------------------------------------------------------------- inline engine

def test_inline_send_accept_is_idempotent(inline):
    qid = approved_quote()
    _, _, stock_before, _ = counts(qid)
    sent = client.post(f"/api/quotes/{qid}/send", headers=SALES).json()
    assert sent["status"] == "sent" and sent["fulfillment"]["engine"] == "inline"
    assert client.post(f"/api/quotes/{qid}/send", headers=SALES).status_code == 409
    accepted = client.post(f"/api/quotes/{qid}/accept", headers=SALES).json()
    assert accepted["status"] == "ordered" and accepted["fulfillment"]["order"]["number"].startswith("SO")
    assert client.post(f"/api/quotes/{qid}/accept", headers=SALES).status_code == 409
    # Replaying the steps directly (as a retry would) changes nothing.
    inp = {"tenant": "demo", "quote_id": qid, "actor": "demo-sales"}
    assert steps.send_quotation(inp)["duplicate"] and steps.convert_to_order(inp)["duplicate"] and steps.send_order_confirmation(inp)["duplicate"]
    outbox, orders, stock_after, status = counts(qid)
    assert (outbox, orders, stock_before - stock_after, status) == (2, 1, 7, "ordered")
    wf = client.get(f"/api/workflows/{steps.run_id_for(qid)}", headers=SALES).json()
    assert wf["kind"] == "quote_fulfillment" and wf["status"] == "completed"


def test_inline_retries_transient_failures_without_duplicates(inline, monkeypatch):
    qid = approved_quote()
    client.post(f"/api/quotes/{qid}/send", headers=SALES)
    real, calls = steps.convert_to_order, {"n": 0}

    def flaky(inp):
        calls["n"] += 1
        result = real(inp)
        if calls["n"] == 1:
            raise ConnectionError("connection reset after commit")  # the worst case: work committed, ack lost
        return result

    monkeypatch.setattr(steps, "convert_to_order", flaky)
    accepted = client.post(f"/api/quotes/{qid}/accept", headers=SALES).json()
    assert accepted["status"] == "ordered" and calls["n"] == 2
    outbox, orders, _, _ = counts(qid)
    assert (outbox, orders) == (2, 1)


def test_inline_business_errors_are_not_retried(inline, monkeypatch):
    qid = approved_quote(qty=9000)  # more than on hand
    with session_scope() as session:
        q = session.get(m.Quote, qid)
        session.get(m.Inventory, q.lines[0].product_id).on_hand = 5
    client.post(f"/api/quotes/{qid}/send", headers=SALES)
    calls = {"n": 0}
    real = steps.convert_to_order
    monkeypatch.setattr(steps, "convert_to_order", lambda inp: calls.__setitem__("n", calls["n"] + 1) or real(inp))
    r = client.post(f"/api/quotes/{qid}/accept", headers=SALES)
    assert r.status_code == 409 and "Insufficient inventory" in r.json()["detail"] and calls["n"] == 1
    outbox, orders, on_hand, status = counts(qid)
    assert (orders, on_hand, status) == (0, 5, "sent")
    with session_scope() as session:
        session.get(m.Inventory, session.get(m.Quote, qid).lines[0].product_id).on_hand = 10000


def test_inline_customer_rejection_and_stale_price(inline):
    qid = approved_quote()
    client.post(f"/api/quotes/{qid}/send", headers=SALES)
    assert client.post(f"/api/quotes/{qid}/reject", headers=SALES).json()["status"] == "rejected"
    assert counts(qid)[1] == 0
    stale = approved_quote(qty=8, sku_text="Ethanol 99%", unit="L")
    sku_cost = client.get("/api/products", headers=MANAGER).json()
    product = next(x for x in sku_cost if x["id"] == "SKU-002")
    client.post("/api/products/SKU-002/cost", json={"cost": product["cost"] + 7}, headers=MANAGER)
    r = client.post(f"/api/quotes/{stale}/send", headers=SALES)
    assert r.status_code == 409 and "Price changed" in r.json()["detail"]
    client.post("/api/products/SKU-002/cost", json={"cost": product["cost"]}, headers=MANAGER)


def test_inline_expired_quote_cannot_be_accepted(inline):
    qid = approved_quote()
    client.post(f"/api/quotes/{qid}/send", headers=SALES)
    with session_scope() as session:
        session.get(m.Quote, qid).valid_until = date.today() - timedelta(days=1)
    r = client.post(f"/api/quotes/{qid}/accept", headers=SALES)
    assert r.status_code == 409 and "expired" in r.json()["detail"].lower()
    assert counts(qid)[1] == 0 and counts(qid)[3] == "expired"


# ---------------------------------------------------------------- Temporal: real local dev server + in-process worker

class TemporalHarness:
    """Starts the Temporal dev server (downloaded by the SDK) and a worker on a private event loop."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.executor = ThreadPoolExecutor(max_workers=4)

    def run(self, coro, timeout=120):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _start(self, time_skipping=False):
        from temporalio.testing import WorkflowEnvironment

        from forgeai.fulfillment.worker import build_worker

        self.env = await (WorkflowEnvironment.start_time_skipping() if time_skipping else WorkflowEnvironment.start_local())
        self.worker = build_worker(self.env.client, self.executor)
        self.worker_task = asyncio.ensure_future(self.worker.run())

    async def _stop(self):
        await self.worker.shutdown()
        await self.env.shutdown()

    def start(self, time_skipping=False):
        try:
            self.run(self._start(time_skipping))
        except Exception as exc:  # pragma: no cover - environment without the dev server binary
            pytest.skip(f"Temporal test server unavailable: {exc}")
        return self

    def stop(self):
        self.run(self._stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.executor.shutdown(wait=False)


@pytest.fixture(scope="module")
def temporal():
    ensure_ready()
    harness = TemporalHarness().start()
    address = harness.env.client.service_client.config.target_host
    engine = TemporalEngine(address, wait_seconds=30)
    engine_mod.set_engine(engine)
    yield harness
    engine_mod.set_engine(None)
    harness.stop()


def _history(harness, qid):
    from forgeai.fulfillment.temporal_defs import QuoteFulfillmentWorkflow, workflow_id

    handle = harness.env.client.get_workflow_handle(workflow_id(qid))
    return harness.run(handle.query(QuoteFulfillmentWorkflow.status))


def test_temporal_end_to_end_with_duplicate_signals(temporal):
    qid = approved_quote()
    _, _, stock_before, _ = counts(qid)
    sent = client.post(f"/api/quotes/{qid}/send", headers=SALES).json()
    assert sent["status"] == "sent" and sent["fulfillment"]["engine"] == "temporal"
    # Starting again attaches to the same execution (USE_EXISTING) and sends nothing new.
    engine_mod.get_engine().start({"tenant": "demo", "quote_id": qid, "actor": "demo-sales", "role": "sales", "valid_seconds": 3600})
    accepted = client.post(f"/api/quotes/{qid}/accept", headers=SALES).json()
    assert accepted["status"] == "ordered" and accepted["fulfillment"]["state"] == "completed"
    # A duplicate customer decision signal is ignored by the workflow.
    from forgeai.fulfillment.temporal_defs import QuoteFulfillmentWorkflow, workflow_id

    handle = temporal.env.client.get_workflow_handle(workflow_id(qid))
    with pytest.raises(Exception):
        temporal.run(handle.signal(QuoteFulfillmentWorkflow.customer_decision, {"decision": "accept", "actor": "x"}))  # workflow already closed
    status = _history(temporal, qid)
    assert status["history"] == ["sending", "awaiting_customer", "ordering", "confirming", "completed"]
    outbox, orders, stock_after, _ = counts(qid)
    assert (outbox, orders, stock_before - stock_after) == (2, 1, 7)


def test_temporal_retries_activity_after_commit_without_duplicates(temporal, monkeypatch):
    qid = approved_quote()
    client.post(f"/api/quotes/{qid}/send", headers=SALES)
    real, calls = steps.convert_to_order, {"n": 0}

    def flaky(inp):
        calls["n"] += 1
        result = real(inp)
        if calls["n"] == 1:
            raise ConnectionError("lost acknowledgement")
        return result

    monkeypatch.setattr(steps, "convert_to_order", flaky)
    accepted = client.post(f"/api/quotes/{qid}/accept", headers=SALES).json()
    assert accepted["status"] == "ordered" and calls["n"] == 2
    assert counts(qid)[:2] == (2, 1)


def test_temporal_non_retryable_business_error(temporal):
    qid = approved_quote()
    client.post(f"/api/quotes/{qid}/send", headers=SALES)
    with session_scope() as session:
        product_id = session.get(m.Quote, qid).lines[0].product_id
        inv = session.get(m.Inventory, product_id)
        saved, inv.on_hand = inv.on_hand, 3
    r = client.post(f"/api/quotes/{qid}/accept", headers=SALES)
    assert r.status_code == 409 and "Insufficient inventory" in r.json()["detail"]
    assert _history(temporal, qid)["error"]["kind"] == "InsufficientInventory"
    assert counts(qid)[1] == 0
    with session_scope() as session:
        session.get(m.Inventory, product_id).on_hand = saved
    wf = client.get(f"/api/workflows/{steps.run_id_for(qid)}", headers=SALES).json()
    assert wf["status"] == "failed" and "InsufficientInventory" in wf["last_error"]


def test_temporal_customer_rejection_signal(temporal):
    qid = approved_quote()
    client.post(f"/api/quotes/{qid}/send", headers=SALES)
    assert client.post(f"/api/quotes/{qid}/reject", headers=SALES).json()["status"] == "rejected"
    assert _history(temporal, qid)["history"][-1] == "rejected"


def test_temporal_quote_expires_with_time_skipping():
    ensure_ready()
    previous = engine_mod._override  # restore whatever engine an enclosing fixture installed
    harness = TemporalHarness().start(time_skipping=True)
    try:
        engine_mod.set_engine(InlineEngine())
        qid = approved_quote()
        client.post(f"/api/quotes/{qid}/send", headers=SALES)  # sent by the inline engine; the workflow below resumes from 'sent'
        from forgeai.fulfillment.temporal_defs import TASK_QUEUE, QuoteFulfillmentWorkflow, workflow_id

        async def run():
            handle = await harness.env.client.start_workflow(
                QuoteFulfillmentWorkflow.run, {"tenant": "demo", "quote_id": qid, "actor": "demo-sales", "role": "sales",
                                               "valid_seconds": 30 * 86400, "engine": "temporal"},
                id=workflow_id(qid) + "-ts", task_queue=TASK_QUEUE)
            return await handle.result()  # 30 days pass instantly on the time-skipping server

        result = harness.run(run())
        assert result["history"] == ["sending", "awaiting_customer", "expired"]
        assert counts(qid)[3] == "expired" and counts(qid)[0] == 1  # no second quotation email
    finally:
        engine_mod.set_engine(previous)
        harness.stop()


def test_temporal_concurrent_acceptance_has_one_winner(temporal):
    qid = approved_quote()
    _, _, stock_before, _ = counts(qid)
    assert client.post(f"/api/quotes/{qid}/send", headers=SALES).json()["fulfillment"]["engine"] == "temporal"
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = sorted(pool.map(lambda _: client.post(f"/api/quotes/{qid}/accept", headers=SALES).status_code, range(4)))
    assert codes.count(200) == 1 and set(codes) <= {200, 409}
    outbox, orders, stock_after, status = counts(qid)
    assert (outbox, orders, stock_before - stock_after, status) == (2, 1, 7, "ordered")


def test_temporal_delivers_quotation_and_confirmation_emails(temporal, monkeypatch):
    from aiosmtpd.controller import Controller

    from tests.test_documents import Sink, free_port

    sink, port = Sink(), free_port()
    controller = Controller(sink, hostname="127.0.0.1", port=port)
    controller.start()
    monkeypatch.setenv("FORGE_EMAIL_MODE", "smtp")
    monkeypatch.setenv("FORGE_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("FORGE_SMTP_PORT", str(port))
    try:
        qid = approved_quote()
        client.post(f"/api/quotes/{qid}/send", headers=SALES)
        accepted = client.post(f"/api/quotes/{qid}/accept", headers=SALES).json()
        assert accepted["fulfillment"]["engine"] == "temporal" and _history(temporal, qid)["history"][-1] == "completed"
        subjects = [x["Subject"] for x in sink.messages]
        assert len(subjects) == 2 and subjects[1].startswith("Order confirmation")
        with session_scope() as session:
            statuses = {x.status for x in session.scalars(select(m.OutboxMessage).where(m.OutboxMessage.quote_id == qid))}
        assert statuses == {"sent"}
    finally:
        controller.stop()
