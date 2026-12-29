"""ForgeAI FastAPI application factory."""
from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from forgeai.api import catalog, ops, quotes
from forgeai.config import ROOT, get_settings


def _production_guard() -> None:
    if get_settings().is_production:
        secrets = [os.getenv(k, "") for k in ("SALES_TOKEN", "MANAGER_TOKEN", "OTHER_TOKEN")]
        if any(len(k) < 32 or k in ("demo-sales", "demo-manager", "other-sales") for k in secrets) or len(set(secrets)) != 3:
            raise RuntimeError("Production requires three distinct strong tokens")


def create_app() -> FastAPI:
    _production_guard()
    app = FastAPI(title="ForgeAI", version="2.0.0", description="Agentic industrial sales automation API. Money values are integer USD cents.")
    app.include_router(ops.router)
    app.include_router(quotes.router)
    app.include_router(catalog.router)
    # Legacy single-file UI, kept until the Next.js frontend is accepted.
    app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="ui")
    return app


app = create_app()
