"""ForgeAI FastAPI application factory with security middleware."""
from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from forgeai.api import agent, analytics_api, assistant_api, auth, catalog, documents, integrations, ops, pricing, quotes
from forgeai import __version__
from forgeai.config import ROOT, get_settings
from forgeai.observability import context as obs_context
from forgeai.observability import metrics, tracing
from forgeai.observability.logs import configure_logging

access_log = logging.getLogger("forgeai.http")

MAX_BODY_BYTES = 3 * 1024 * 1024  # uploads are limited to 2 MiB; allow multipart overhead


def cors_origins() -> list[str]:
    return [o.strip() for o in os.getenv("FORGE_CORS_ORIGINS", "").split(",") if o.strip()]


def production_guard() -> None:
    """Refuse to start in production with insecure configuration."""
    if not get_settings().is_production:
        return
    problems = []
    if len(os.getenv("JWT_SECRET", "")) < 32:
        problems.append("JWT_SECRET must be set to at least 32 random characters")
    if os.getenv("FORGE_DEMO_AUTH", "").lower() in {"1", "true", "yes"}:
        problems.append("FORGE_DEMO_AUTH must not be enabled in production")
    if "*" in cors_origins():
        problems.append("FORGE_CORS_ORIGINS must list explicit origins, not *")
    if any(o.startswith("http://") and "localhost" not in o for o in cors_origins()):
        problems.append("FORGE_CORS_ORIGINS must use https in production")
    if problems:
        raise RuntimeError("Insecure production configuration: " + "; ".join(problems))


def route_template(request: Request) -> str:
    """The matched route template (bounded metric label); mounts collapse to their prefix."""
    route = request.scope.get("route")
    path = getattr(route, "path_format", None) or getattr(route, "path", None)
    if path:
        return path
    raw = request.url.path
    if raw.startswith("/mcp"):
        return "/mcp"
    return "/api/unmatched" if raw.startswith("/api/") else "/static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from forgeai.mcp_server import http_app

    async with http_app.lifespan():
        yield


def create_app() -> FastAPI:
    production_guard()
    configure_logging()
    tracing.setup_tracing()
    app = FastAPI(title="ForgeAI", version=__version__, description="Agentic industrial sales automation API. Money values are integer USD cents.",
                  docs_url=None if get_settings().is_production and os.getenv("FORGE_PUBLIC_DOCS") != "true" else "/docs", lifespan=lifespan)

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
            return JSONResponse({"detail": "Request body too large"}, status_code=413)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        if get_settings().is_production:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.middleware("http")
    async def observability_middleware(request: Request, call_next):
        """Correlation id, access log, HTTP metrics. Runs inside the OpenTelemetry server span."""
        rid = obs_context.accept_request_id(request.headers.get(obs_context.REQUEST_ID_HEADER))
        with obs_context.scope(request_id=rid):
            tracing.trace.get_current_span().set_attribute("forgeai.request_id", rid)
            started = time.perf_counter()
            metrics.HTTP_IN_FLIGHT.inc()
            status = 500
            try:
                response = await call_next(request)
                status = response.status_code
            finally:
                metrics.HTTP_IN_FLIGHT.dec()
                elapsed = time.perf_counter() - started
                route = route_template(request)
                if route not in ("/healthz", "/readyz", "/metrics"):
                    metrics.HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
                    metrics.HTTP_LATENCY.labels(request.method, route).observe(elapsed)
                    access_log.log(logging.WARNING if status >= 500 else logging.INFO, "request completed",
                                   extra={"method": request.method, "route": route, "status": status, "duration_ms": round(elapsed * 1000, 1)})
            response.headers[obs_context.REQUEST_ID_HEADER] = rid
            trace_id = tracing.current_trace_id()
            if trace_id:
                response.headers["X-Trace-ID"] = trace_id
            return response

    origins = cors_origins()
    if origins:  # same-origin (via the Next.js proxy) needs no CORS; only listed origins are allowed
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True, allow_methods=["GET", "POST", "PATCH", "DELETE"],
                           allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"], expose_headers=["X-Total-Count", "X-Request-ID", "X-Trace-ID"])

    app.include_router(ops.router)
    app.include_router(auth.router)
    app.include_router(documents.router)  # before quotes (more specific /quotes/{id}/... paths)
    app.include_router(pricing.router)  # before quotes: /quotes/{id}/revise must not hit the action route
    app.include_router(quotes.router)
    app.include_router(catalog.router)
    app.include_router(agent.router)
    app.include_router(integrations.router)
    app.include_router(analytics_api.router)
    app.include_router(assistant_api.router)
    from forgeai.mcp_server import http_app

    # Model Context Protocol (streamable HTTP, bearer-authenticated, stateless JSON responses).
    app.mount("/mcp", http_app, name="mcp")
    # Legacy single-file UI, kept until the Next.js frontend is accepted.
    app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="ui")
    tracing.instrument_app(app)  # outermost: the server span wraps the middleware above
    return app


app = create_app()
