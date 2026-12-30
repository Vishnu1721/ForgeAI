"""Per-request correlation context (request id, tenant, actor) shared by logs, audit entries and spans.

A single mutable dict lives in a ContextVar set by the HTTP middleware. FastAPI runs sync dependencies and endpoints in
worker threads with a *copy* of the context; the copy still references the same dict, so a tenant bound during
authentication is visible to logs emitted later in the request.
"""
from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

REQUEST_ID_HEADER = "X-Request-ID"
_VALID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_ctx: ContextVar[dict[str, Any] | None] = ContextVar("forgeai_ctx", default=None)


def new_request_id() -> str:
    return uuid.uuid4().hex


def accept_request_id(value: str | None) -> str:
    """Use a caller-supplied id only if it is safe to log and echo (no spaces/control characters, bounded length)."""
    return value if value and _VALID.fullmatch(value) else new_request_id()


@contextmanager
def scope(**values: Any) -> Iterator[dict[str, Any]]:
    """Start a fresh correlation scope (an HTTP request, a CLI job, a worker task)."""
    data = {k: v for k, v in values.items() if v is not None}
    token = _ctx.set(data)
    try:
        yield data
    finally:
        _ctx.reset(token)


def bind(**values: Any) -> None:
    data = _ctx.get()
    if data is not None:
        data.update({k: v for k, v in values.items() if v is not None})


def current() -> dict[str, Any]:
    return dict(_ctx.get() or {})


def request_id() -> str | None:
    return (_ctx.get() or {}).get("request_id")
