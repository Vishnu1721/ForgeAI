"""Structured logging with correlation fields and secret redaction.

``FORGE_LOG_FORMAT=json`` (default in production) emits one JSON object per line:

    {"ts": "...", "level": "INFO", "logger": "forgeai.http", "msg": "request completed", "request_id": "...",
     "trace_id": "...", "span_id": "...", "tenant": "demo", "actor": "demo-sales", "method": "GET", "route": "/api/quotes", ...}

``text`` (default otherwise) is human-readable with the same correlation fields appended.

Redaction is applied to every record before formatting, in both formats:
* keys that look sensitive (password, secret, token, authorization, api key, cookie, credential) are replaced;
* values matching bearer tokens, JWTs, OpenAI/GitHub-style keys, PEM keys or URL passwords are masked.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any

from forgeai.observability import context

REDACTED = "[REDACTED]"
SENSITIVE_KEY = re.compile(r"pass(word|wd)?|secret|token|authorization|api[_-]?key|cookie|credential|private[_-]?key|session", re.I)
SAFE_KEYS = {"token_type", "prompt_tokens", "completion_tokens", "total_tokens", "tokens"}
PATTERNS = [
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}"), r"\1 " + REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), REDACTED),  # JWT
    (re.compile(r"\b(sk|rk|pk)-[A-Za-z0-9_-]{16,}\b"), REDACTED),  # OpenAI-style keys
    (re.compile(r"\b(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{16,}\b"), REDACTED),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), REDACTED),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|token)=([^\s&;,]+)"), r"\1=" + REDACTED),
    (re.compile(r"(\w+://[^:/\s@]+:)[^@\s/]+@"), r"\1" + REDACTED + "@"),  # scheme://user:password@host
]
STANDARD_ATTRS = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime", "taskName"}


def redact_text(text: str) -> str:
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any, key: str | None = None, depth: int = 0) -> Any:
    if key is not None and key not in SAFE_KEYS and SENSITIVE_KEY.search(key):
        return REDACTED
    if depth > 6:
        return "…"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v, str(k), depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, None, depth + 1) for v in value]
    return value


def _trace_ids() -> dict[str, str]:
    try:
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            return {"trace_id": format(ctx.trace_id, "032x"), "span_id": format(ctx.span_id, "016x")}
    except Exception:  # pragma: no cover - tracing is optional
        pass
    return {}


class CorrelationFilter(logging.Filter):
    """Attach correlation fields and redact the message and extras. Installed on handlers, so it covers every logger."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # bad format args: keep the raw template rather than dropping the record
            message = str(record.msg)
        record.msg, record.args = redact_text(message), None
        for key, value in list(vars(record).items()):
            if key not in STANDARD_ATTRS and not key.startswith("_"):
                setattr(record, key, redact(value, key))
        for key, value in {**context.current(), **_trace_ids()}.items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
                               "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for key, value in vars(record).items():
            if key not in STANDARD_ATTRS and not key.startswith("_") and key not in out:
                out[key] = value
        if record.exc_info:
            out["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            out["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(out, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    FIELDS = ("request_id", "trace_id", "tenant", "actor")

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        fields = [k for k in vars(record) if k not in STANDARD_ATTRS and not k.startswith("_") and k not in self.FIELDS and k != "span_id"]
        extras = " ".join(f"{k}={getattr(record, k)}" for k in (*fields, *self.FIELDS) if getattr(record, k, None) not in (None, ""))
        text = f"{base} [{extras}]" if extras else base
        return redact_text(text) if record.exc_info else text


_configured = False


def configure_logging(force: bool = False) -> None:
    """Install one stderr handler on the root logger (idempotent)."""
    global _configured
    if _configured and not force:
        return
    production = os.getenv("FORGE_ENV", "development").lower() == "production"
    fmt = os.getenv("FORGE_LOG_FORMAT", "json" if production else "text").lower()
    handler = logging.StreamHandler(sys.stderr)  # stdout stays clean for CLI output
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handler.addFilter(CorrelationFilter())
    handler.set_name("forgeai")
    root = logging.getLogger()
    for h in list(root.handlers):
        if h.get_name() == "forgeai":
            root.removeHandler(h)
    root.addHandler(handler)
    root.setLevel(os.getenv("FORGE_LOG_LEVEL", "INFO").upper())
    # Our middleware logs each request with route templates and correlation ids; uvicorn's access log would duplicate
    # it with raw paths. Chatty libraries stay at WARNING.
    for name in ("uvicorn.access", "httpx", "httpcore", "mcp.server.lowlevel.server", "temporalio.activity", "temporalio.workflow"):
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    _configured = True
