"""Temporal workflow and activity definitions for quote fulfillment.

Workflow id ``quote-fulfillment-<quote id>`` makes starts idempotent: a second start attaches to the running
execution. Activities wrap the idempotent steps in ``activities.py``; business errors become non-retryable
``ApplicationError``s, and transient errors are retried by the policy below.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from forgeai.fulfillment import activities as steps

TASK_QUEUE = "forgeai-fulfillment"
NON_RETRYABLE = ["InvalidState", "StaleQuote", "Expired", "InsufficientInventory", "OrderConflict"]
RETRY = RetryPolicy(initial_interval=timedelta(seconds=1), backoff_coefficient=2.0, maximum_interval=timedelta(seconds=30),
                    maximum_attempts=6, non_retryable_error_types=NON_RETRYABLE)


def workflow_id(quote_id: str) -> str:
    return f"quote-fulfillment-{quote_id}"


def _activity(name: str):
    @activity.defn(name=name)
    def run(inp: dict[str, Any]) -> dict[str, Any]:
        try:
            return getattr(steps, name)(inp)  # resolved per call (keeps steps patchable for fault-injection tests)
        except steps.BusinessError as exc:
            raise ApplicationError(exc.message, type=exc.kind, non_retryable=True) from None

    return run


ACTIVITIES = [_activity(name) for name in steps.STEPS]


@workflow.defn(name="QuoteFulfillment")
class QuoteFulfillmentWorkflow:
    def __init__(self) -> None:
        self.decision: dict[str, Any] | None = None
        self.state = "starting"
        self.error: dict[str, str] | None = None
        self.order: dict[str, Any] | None = None
        self.history: list[str] = []

    @workflow.signal
    def customer_decision(self, decision: dict[str, Any]) -> None:
        # Only the first valid decision counts; duplicate or late signals are ignored.
        if self.decision is None and decision.get("decision") in ("accept", "reject"):
            self.decision = decision

    @workflow.query
    def status(self) -> dict[str, Any]:
        return {"state": self.state, "error": self.error, "order": self.order, "decision": self.decision, "history": list(self.history)}

    def _move(self, state: str) -> None:
        self.state = state
        self.history.append(state)

    async def _step(self, name: str, inp: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return await workflow.execute_activity(name, inp, start_to_close_timeout=timedelta(seconds=30), retry_policy=RETRY)
        except ActivityError as exc:
            cause = exc.cause
            kind = getattr(cause, "type", None) or type(cause).__name__
            self.error = {"kind": kind, "message": str(getattr(cause, "message", None) or cause)}
            self._move("failed")
            await workflow.execute_activity("mark_failed_activity", {**inp, "error": f"{kind}: {self.error['message']}"},
                                            start_to_close_timeout=timedelta(seconds=30), retry_policy=RetryPolicy(maximum_attempts=3))
            return None

    async def _deliver(self, sent: dict[str, Any] | None) -> None:
        """Email delivery (added after v1 workflows existed, hence the patch marker). A delivery failure doesn't fail
        the fulfillment: the message stays in the outbox for the dispatcher."""
        if not sent or not sent.get("message_id") or not workflow.patched("email-delivery-v1"):
            return
        try:
            await workflow.execute_activity("deliver_message", {"message_id": sent["message_id"]}, start_to_close_timeout=timedelta(seconds=60),
                                            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=4))
        except ActivityError:
            workflow.logger.warning("email delivery deferred to the dispatcher")

    @workflow.run
    async def run(self, inp: dict[str, Any]) -> dict[str, Any]:
        self._move("sending")
        sent = await self._step("send_quotation", inp)
        if sent is None:
            return self.status()
        await self._deliver(sent)
        self._move("awaiting_customer")
        try:
            await workflow.wait_condition(lambda: self.decision is not None, timeout=timedelta(seconds=max(1, int(inp["valid_seconds"]))))
        except asyncio.TimeoutError:
            await self._step("expire_quote", inp)
            self._move("expired")
            return self.status()
        decided = {**inp, "actor": self.decision.get("actor"), "role": self.decision.get("role")}
        if self.decision["decision"] == "reject":
            if await self._step("record_rejection", decided) is not None:
                self._move("rejected")
            return self.status()
        self._move("ordering")
        order = await self._step("convert_to_order", decided)
        if order is None:
            if self.error and self.error.get("kind") == "Expired":
                await self._step("expire_quote", inp)
                self._move("expired")
            return self.status()
        self.order = order
        self._move("confirming")
        confirmation = await self._step("send_order_confirmation", decided)
        if confirmation is None:
            return self.status()
        await self._deliver(confirmation)
        self._move("completed")
        return self.status()


@activity.defn(name="mark_failed_activity")
def mark_failed_activity(inp: dict[str, Any]) -> None:
    steps.mark_failed(inp, inp.get("error", "failed"))


ACTIVITIES.append(mark_failed_activity)
