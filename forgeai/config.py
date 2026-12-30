"""Runtime configuration from environment variables (never hardcode secrets)."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", extra="ignore", case_sensitive=False)

    forge_env: str = Field("development", description="development | test | production")
    # DATABASE_URL wins; otherwise a local SQLite file (FORGE_DB) is used for lightweight development/tests.
    database_url: str | None = None
    forge_db: str = str(ROOT / "forgeai.db")
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_echo: bool = False
    # Apply Alembic migrations on startup (convenient locally; disable when migrations run as a deploy step).
    forge_auto_migrate: bool = True
    # Seed profile applied to an empty database: none | minimal | demo
    forge_seed: str = "minimal"
    redis_url: str | None = None
    cache_ttl_seconds: int = 300

    forge_llm_provider: str = "openai"
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_url:
            url = self.database_url
            # Normalise common URL spellings to the psycopg 3 driver.
            if url.startswith("postgres://"):
                url = "postgresql://" + url[len("postgres://"):]
            if url.startswith("postgresql://"):
                url = "postgresql+psycopg://" + url[len("postgresql://"):]
            return url
        return f"sqlite:///{self.forge_db}"

    @property
    def is_production(self) -> bool:
        return self.forge_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()


def env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
