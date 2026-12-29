"""Shared helpers for the mock enterprise services (independent of the forgeai package).

These services are local stand-ins with their own API shapes. They are not SAP, NetSuite, Salesforce, Dynamics or any
other vendor product and do not emulate any vendor's API.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import random
import secrets
import threading
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field


def load_dataset(name: str, fallback: dict[str, Any]) -> dict[str, Any]:
    """Dataset from MOCK_<NAME>_DATA, else mock_services/data/<name>.json (generated from the demo seed), else the
    small built-in fallback."""
    path = os.getenv(f"MOCK_{name.upper()}_DATA") or os.path.join(os.path.dirname(__file__), "data", f"{name}.json")
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return fallback


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Fault(BaseModel):
    """Fault injection for resilience testing: error (HTTP 503), slow (delay), flaky (random 503), drop (commit then 503)."""

    mode: str = Field("none", pattern="^(none|error|slow|flaky|drop)$")
    rate: float = Field(1.0, ge=0, le=1)
    delay_ms: int = Field(0, ge=0, le=60_000)
    remaining: int | None = Field(None, ge=0, description="Apply to the next N requests only")


class Store:
    """In-memory state with an optional JSON file for persistence across restarts (MOCK_STATE_DIR)."""

    def __init__(self, name: str, initial: dict[str, Any]):
        self.name, self.lock = name, threading.RLock()
        self.initial = copy.deepcopy(initial)
        directory = os.getenv("MOCK_STATE_DIR")
        self.path = os.path.join(directory, f"{name}.json") if directory else None
        self.data = copy.deepcopy(initial)
        if self.path and os.path.exists(self.path):
            with open(self.path) as fh:
                self.data = json.load(fh)
        self.fault = Fault()
        self.rnd = random.Random(7)
        self.requests = 0

    def save(self) -> None:
        if self.path:
            tmp = self.path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(self.data, fh)
            os.replace(tmp, self.path)

    def reset(self) -> None:
        with self.lock:
            self.data = copy.deepcopy(self.initial)
            self.fault = Fault()
            self.save()

    def take_fault(self) -> Fault | None:
        with self.lock:
            f = self.fault
            if f.mode == "none":
                return None
            if f.remaining is not None:
                if f.remaining <= 0:
                    self.fault = Fault()
                    return None
                f.remaining -= 1
            if f.mode in ("flaky", "drop") and self.rnd.random() > f.rate:
                return None
            return f


async def fault_before(store: Store) -> Fault | None:
    """Apply error/slow/flaky faults. Returns a pending 'drop' fault for :func:`fault_after`."""
    f = store.take_fault()
    if f is None:
        return None
    if f.mode == "drop":
        return f
    if f.mode == "slow":
        await asyncio.sleep(f.delay_ms / 1000)
        return None
    raise HTTPException(503, f"{store.name} unavailable (injected fault)")


def fault_after(store: Store, pending: Fault | None) -> None:
    """'drop': the work is committed but the client never sees the response (tests idempotent retries)."""
    if pending is not None:
        raise HTTPException(503, f"{store.name} connection dropped after commit (injected fault)")


def check_secret(provided: str | None, expected: str) -> None:
    if not provided or not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(401, "Invalid credentials")


def body_hash(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
