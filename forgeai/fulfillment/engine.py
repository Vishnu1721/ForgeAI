"""Fulfillment engines. Temporal is used when ``TEMPORAL_ADDRESS`` is set; otherwise an inline engine runs the same
idempotent steps synchronously, so the app works without extra infrastructure.

Both engines return a status dict: ``{"state", "error", "order", "engine"}``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from datetime import datetime, time as dtime, timezone
from typing import Any, Callable

from forgeai.fulfillment import activities as steps

log = logging.getLogger("forgeai.fulfillment")
TERMINAL = {"completed", "rejected", "expired", "failed"}


def valid_seconds(valid_until) -> int:
    if valid_until is None:
        return 30 * 86400
    end = datetime.combine(valid_until, dtime(23, 59, 59), tzinfo=timezone.utc)
    return int((end - datetime.now(timezone.utc)).total_seconds())  # <= 0 once the validity has passed


class EngineUnavailable(RuntimeError):
    pass


# ---------------------------------------------------------------- inline

class InlineEngine:
    """Runs steps in-process with bounded retries for transient errors (mirrors the Temporal retry policy)."""

    name = "inline"

    def __init__(self, attempts: int = 4, base_delay: float = 0.05):
        self.attempts, self.base_delay = attempts, base_delay

    def _run(self, step: Callable[[dict], dict], inp: dict[str, Any]) -> tuple[dict | None, dict | None]:
        for attempt in range(1, self.attempts + 1):
            try:
                result = step(inp)
                # A duplicate on the first attempt means another request already did this work (a real conflict);
                # a duplicate on a retry is our own earlier commit whose acknowledgement was lost (success).
                if isinstance(result, dict) and result.get("duplicate") and attempt == 1 and step.__name__ == "convert_to_order":
                    return None, {"kind": "OrderConflict", "message": "Order already exists for this quote"}
                return result, None
            except steps.BusinessError as exc:
                return None, {"kind": exc.kind, "message": exc.message}
            except Exception as exc:  # transient: retry with backoff
                if attempt == self.attempts:
                    return None, {"kind": type(exc).__name__, "message": "Transient failure after retries"}
                log.warning("inline step %s attempt %s failed: %s", step.__name__, attempt, type(exc).__name__)
                time.sleep(self.base_delay * 2 ** (attempt - 1))
        return None, {"kind": "Unknown", "message": "unreachable"}

    def _fail(self, inp, error) -> dict[str, Any]:
        if error["kind"] not in ("InvalidState", "OrderConflict"):
            steps.mark_failed(inp, f"{error['kind']}: {error['message']}")
        return {"state": "failed", "error": error, "order": None, "engine": self.name}

    def _deliver(self, result: dict | None) -> None:
        """Best effort: a delivery failure never undoes the business step; the dispatcher retries later."""
        if result and result.get("message_id"):
            _, error = self._run(steps.deliver_message, {"message_id": result["message_id"]})
            if error:
                log.warning("email delivery deferred to the dispatcher: %s", error["kind"])

    def start(self, inp: dict[str, Any]) -> dict[str, Any]:
        inp = {**inp, "engine": self.name}
        sent, error = self._run(steps.send_quotation, inp)
        if error:
            return self._fail(inp, error)
        self._deliver(sent)
        return {"state": "awaiting_customer", "error": None, "order": None, "engine": self.name}

    def decide(self, inp: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
        inp = {**inp, "engine": self.name, "actor": decision.get("actor"), "role": decision.get("role")}
        if inp.get("valid_seconds", 1) <= 0:
            steps.expire_quote(inp)
            return {"state": "expired", "error": {"kind": "Expired", "message": "Quotation expired before acceptance"}, "order": None, "engine": self.name}
        if decision["decision"] == "reject":
            _, error = self._run(steps.record_rejection, inp)
            return self._fail(inp, error) if error else {"state": "rejected", "error": None, "order": None, "engine": self.name}
        order, error = self._run(steps.convert_to_order, inp)
        if error and error["kind"] == "Expired":
            steps.expire_quote(inp)
            return {"state": "expired", "error": error, "order": None, "engine": self.name}
        if error:
            return self._fail(inp, error)
        confirmation, error = self._run(steps.send_order_confirmation, inp)
        if error:
            return self._fail(inp, error)
        self._deliver(confirmation)
        return {"state": "completed", "error": None, "order": order, "engine": self.name}


# ---------------------------------------------------------------- temporal

class _LoopThread:
    """A private asyncio loop so sync request handlers can call the async Temporal client."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="temporal-bridge", daemon=True)
        self.thread.start()

    def run(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)


class TemporalEngine:
    name = "temporal"

    def __init__(self, address: str, namespace: str = "default", wait_seconds: float = 20.0):
        self.address, self.namespace, self.wait_seconds = address, namespace, wait_seconds
        self._bridge = _LoopThread()
        self._client = None

    async def _get_client(self):
        if self._client is None:
            from temporalio.client import Client

            from forgeai.observability.tracing import temporal_interceptors

            self._client = await Client.connect(self.address, namespace=self.namespace, interceptors=temporal_interceptors())
        return self._client

    async def _wait(self, handle, done: Callable[[dict], bool]) -> dict[str, Any]:
        from forgeai.fulfillment.temporal_defs import QuoteFulfillmentWorkflow

        deadline = time.monotonic() + self.wait_seconds
        status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            status = await handle.query(QuoteFulfillmentWorkflow.status)
            if done(status):
                break
            await asyncio.sleep(0.1)
        return {**status, "engine": self.name}

    async def _start(self, inp: dict[str, Any]) -> dict[str, Any]:
        from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

        from forgeai.fulfillment.temporal_defs import TASK_QUEUE, QuoteFulfillmentWorkflow, workflow_id

        client = await self._get_client()
        handle = await client.start_workflow(QuoteFulfillmentWorkflow.run, {**inp, "engine": self.name}, id=workflow_id(inp["quote_id"]),
                                             task_queue=TASK_QUEUE, id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                                             id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
        return await self._wait(handle, lambda st: st.get("state") not in (None, "starting", "sending"))

    async def _decide(self, inp: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any] | None:
        from temporalio.service import RPCError

        from forgeai.fulfillment.temporal_defs import QuoteFulfillmentWorkflow, workflow_id

        client = await self._get_client()
        handle = client.get_workflow_handle(workflow_id(inp["quote_id"]))
        decision = {**decision, "request_id": uuid.uuid4().hex}
        try:
            await handle.signal(QuoteFulfillmentWorkflow.customer_decision, decision)
        except RPCError:
            return None  # no running workflow (e.g. sent before Temporal was enabled)
        status = await self._wait(handle, lambda st: st.get("state") in TERMINAL)
        winner = (status.get("decision") or {}).get("request_id")
        if winner and winner != decision["request_id"]:  # a concurrent decision was applied first
            return {**status, "state": "failed", "error": {"kind": "OrderConflict", "message": "Customer decision already recorded"}}
        return status

    def start(self, inp: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._bridge.run(self._start(inp), self.wait_seconds + 15)
        except Exception as exc:
            if isinstance(exc, (OSError, RuntimeError)) or "connect" in str(exc).lower():
                raise EngineUnavailable(f"Temporal unavailable: {type(exc).__name__}") from exc
            raise

    def decide(self, inp: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
        result = self._bridge.run(self._decide(inp, decision), self.wait_seconds + 15)
        if result is None:  # fall back to the inline engine; steps are idempotent either way
            return InlineEngine().decide(inp, decision)
        return result


_engine: InlineEngine | TemporalEngine | None = None
_engine_key: str | None = None
_override = None
_lock = threading.Lock()


def get_engine():
    global _engine, _engine_key
    if _override is not None:
        return _override
    address = os.getenv("TEMPORAL_ADDRESS", "")
    choice = os.getenv("FORGE_WORKFLOW_ENGINE", "temporal" if address else "inline")
    key = f"{choice}|{address}"
    with _lock:
        if _engine is None or _engine_key != key:
            _engine = TemporalEngine(address, os.getenv("TEMPORAL_NAMESPACE", "default")) if choice == "temporal" and address else InlineEngine()
            _engine_key = key
        return _engine


def set_engine(engine) -> None:
    """Testing hook: force a specific engine (None restores environment-based selection)."""
    global _override
    _override = engine
