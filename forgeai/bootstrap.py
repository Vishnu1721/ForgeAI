"""Database initialisation: Alembic migrations and seed data for an empty database."""
from __future__ import annotations

import logging

from alembic import command
from alembic.config import Config
from sqlalchemy import select

from forgeai.config import ROOT, get_settings
from forgeai.db import get_engine, session_scope

log = logging.getLogger("forgeai.bootstrap")


def alembic_config(url: str | None = None) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", (url or get_settings().sqlalchemy_url).replace("%", "%%"))
    return cfg


def migrate(url: str | None = None) -> None:
    command.upgrade(alembic_config(url), "head")


def init_database() -> None:
    settings = get_settings()
    get_engine()
    if settings.forge_auto_migrate:
        migrate()
    profile = settings.forge_seed.lower()
    if profile == "none":
        index_embeddings()
        return
    from forgeai import models as m
    from forgeai.seed import seed

    with session_scope() as session:
        empty = session.scalar(select(m.Tenant.id).limit(1)) is None
    if empty:
        log.info("Seeding empty database with profile %s", profile)
        seed(profile)
    else:
        from forgeai.seed import seed_users

        with session_scope() as session:  # databases created before users existed
            if session.scalar(select(m.User.id).limit(1)) is None:
                seed_users(session)
    index_embeddings()


def index_embeddings() -> None:
    """Embed new/changed products (content-hash incremental). Best effort: search falls back to lexical signals."""
    import os

    if os.getenv("FORGE_EMBED_ON_STARTUP", "true").lower() in ("0", "false", "no"):
        return
    from forgeai.embeddings import index_all

    try:
        with session_scope() as session:
            stats = index_all(session)
        log.info("Embedding index: %s", stats)
    except Exception as exc:
        log.warning("Embedding indexing skipped: %s", type(exc).__name__)
