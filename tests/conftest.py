"""Test configuration: an isolated SQLite database, minimal seed data and no API credentials."""
import os
import tempfile

os.environ.setdefault("FORGE_DB", os.path.join(tempfile.mkdtemp(prefix="forgeai-test-"), "forge.db"))
os.environ.setdefault("FORGE_SEED", "minimal")
# The whole suite logs in from one test client address; per-email limits and lockout are still exercised.
os.environ.setdefault("FORGE_LOGIN_RATE_PER_IP", "100000")
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("GROQ_API_KEY", None)
os.environ.pop("FORGE_LLM_PROVIDER", None)
os.environ.pop("DATABASE_URL", None) if not os.getenv("FORGE_TEST_DATABASE_URL") else os.environ.update(DATABASE_URL=os.environ["FORGE_TEST_DATABASE_URL"])
os.environ.pop("REDIS_URL", None) if not os.getenv("FORGE_TEST_REDIS_URL") else os.environ.update(REDIS_URL=os.environ["FORGE_TEST_REDIS_URL"])

if os.getenv("FORGE_TEST_DATABASE_URL"):
    # PostgreSQL integration run: start from an empty schema so the suite is repeatable.
    from sqlalchemy import create_engine, text

    from forgeai.config import get_settings

    _engine = create_engine(get_settings().sqlalchemy_url)
    with _engine.begin() as _conn:
        _conn.execute(text("DROP SCHEMA public CASCADE"))
        _conn.execute(text("CREATE SCHEMA public"))
    _engine.dispose()
