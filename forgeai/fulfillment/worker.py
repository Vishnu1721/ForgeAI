"""Temporal worker for quote fulfillment.

    TEMPORAL_ADDRESS=localhost:7233 python -m forgeai.fulfillment.worker
"""
from __future__ import annotations

import asyncio
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from forgeai.api.deps import ensure_ready
from forgeai.fulfillment.temporal_defs import ACTIVITIES, TASK_QUEUE, QuoteFulfillmentWorkflow

log = logging.getLogger("forgeai.worker")


def build_worker(client: Client, executor: ThreadPoolExecutor) -> Worker:
    return Worker(client, task_queue=TASK_QUEUE, workflows=[QuoteFulfillmentWorkflow], activities=ACTIVITIES, activity_executor=executor,
                  max_concurrent_activities=8)


async def main() -> None:
    from forgeai.observability.logs import configure_logging
    from forgeai.observability.tracing import setup_tracing, temporal_interceptors

    configure_logging()
    setup_tracing("forgeai-worker")
    ensure_ready()
    address = os.getenv("TEMPORAL_ADDRESS", "localhost:7233")
    client = await Client.connect(address, namespace=os.getenv("TEMPORAL_NAMESPACE", "default"), interceptors=temporal_interceptors())
    with ThreadPoolExecutor(max_workers=8) as executor:
        log.info("fulfillment worker polling %s on %s", TASK_QUEUE, address)
        await build_worker(client, executor).run()


if __name__ == "__main__":
    asyncio.run(main())
