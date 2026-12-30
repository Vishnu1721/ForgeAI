"""OpenTelemetry tracing.

* Enabled by default (``FORGE_OTEL_ENABLED=false`` turns it off). Without an exporter, spans are still created so log
  lines carry trace and span ids. With ``OTEL_EXPORTER_OTLP_ENDPOINT`` (e.g. ``http://jaeger:4318``), spans are exported over
  OTLP/HTTP in batches. ``FORGE_OTEL_CONSOLE=true`` prints spans for debugging.
* Auto-instrumented: FastAPI server spans (health and metrics excluded), outbound httpx (ERP/CRM), SQLAlchemy.
* Manual spans: RFQ workflow and graph nodes, LLM calls, MCP tools, integration requests, email delivery, assistant turns.
  Temporal workflows and activities are traced via the Temporal SDK interceptor.
* Privacy: span attributes carry ids, counts, statuses and timings only, never request text, prompts, emails, prices
  or credentials. SQL spans contain statements with bind placeholders, not values.
"""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace import Status, StatusCode

log = logging.getLogger("forgeai.tracing")
EXCLUDED_URLS = "healthz,readyz,metrics"
_provider: TracerProvider | None = None
_instrumented_libs = False


def enabled() -> bool:
    return os.getenv("FORGE_OTEL_ENABLED", "true").lower() not in ("0", "false", "no", "off")


def setup_tracing(service: str = "forgeai-api") -> TracerProvider | None:
    """Install the global tracer provider once per process."""
    global _provider
    if _provider is not None or not enabled():
        return _provider
    from forgeai import __version__

    resource = Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", service), "service.version": __version__,
                                "deployment.environment": os.getenv("FORGE_ENV", "development")})
    provider = TracerProvider(resource=resource)
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    if endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))  # reads the standard OTEL_* variables
        log.info("tracing: exporting OTLP to %s", endpoint)
    if os.getenv("FORGE_OTEL_CONSOLE", "").lower() in ("1", "true", "yes"):
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    _provider = trace.get_tracer_provider()  # type: ignore[assignment]
    _instrument_libraries()
    return _provider


def _instrument_libraries() -> None:
    global _instrumented_libs
    if _instrumented_libs:
        return
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
    except Exception as exc:  # pragma: no cover
        log.warning("httpx instrumentation unavailable: %s", exc)
    if os.getenv("FORGE_OTEL_SQL", "true").lower() not in ("0", "false", "no", "off"):
        try:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

            SQLAlchemyInstrumentor().instrument(enable_commenter=False)
        except Exception as exc:  # pragma: no cover
            log.warning("SQLAlchemy instrumentation unavailable: %s", exc)
    _instrumented_libs = True


def instrument_app(app) -> None:
    if not enabled():
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls=EXCLUDED_URLS, exclude_spans=["receive", "send"])


def provider() -> TracerProvider | None:
    return _provider


tracer = trace.get_tracer("forgeai")


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[trace.Span]:
    """A child span with scalar attributes; exceptions are recorded and re-raised."""
    with tracer.start_as_current_span(name, record_exception=True, set_status_on_exception=True) as s:
        for key, value in attributes.items():
            if value is not None and isinstance(value, (str, bool, int, float)):
                s.set_attribute(key, value)
        yield s


def set_error(s: trace.Span, description: str) -> None:
    s.set_status(Status(StatusCode.ERROR, description[:200]))


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def temporal_interceptors() -> list:
    """Temporal SDK tracing interceptor (propagates trace context into workflows and activities)."""
    if not enabled():
        return []
    try:
        from temporalio.contrib.opentelemetry import TracingInterceptor

        return [TracingInterceptor()]
    except Exception as exc:  # pragma: no cover
        log.warning("Temporal tracing unavailable: %s", exc)
        return []
