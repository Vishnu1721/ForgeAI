"""ForgeAI FastAPI application factory with security middleware."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from forgeai.api import agent, analytics_api, assistant_api, auth, catalog, documents, integrations, ops, pricing, quotes
from forgeai.config import ROOT, get_settings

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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from forgeai.mcp_server import http_app

    async with http_app.lifespan():
        yield


def create_app() -> FastAPI:
    production_guard()
    app = FastAPI(title="ForgeAI", version="2.1.0", description="Agentic industrial sales automation API. Money values are integer USD cents.",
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

    origins = cors_origins()
    if origins:  # same-origin (via the Next.js proxy) needs no CORS; only listed origins are allowed
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True, allow_methods=["GET", "POST", "PATCH", "DELETE"],
                           allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"], expose_headers=["X-Total-Count"])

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
    return app


app = create_app()
