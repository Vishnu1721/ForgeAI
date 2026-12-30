"""SQLAlchemy engine, sessions, transactions and portable column types.

PostgreSQL (with pgvector) is the primary database. SQLite stays available for lightweight local
development and the automated test suite; on SQLite every transaction starts with BEGIN IMMEDIATE
so writers are serialized (the same guarantee the original prototype relied on).
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Float, JSON, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import TypeDecorator

from forgeai.config import get_settings

EMBEDDING_DIMENSIONS = 256


class Base(DeclarativeBase):
    pass


class EmbeddingVector(TypeDecorator):
    """pgvector `vector(n)` on PostgreSQL; JSON array elsewhere (SQLite tests)."""

    impl = JSON
    cache_ok = True

    class comparator_factory(TypeDecorator.Comparator):
        """Expose pgvector's cosine distance operator (PostgreSQL only)."""

        def cosine_distance(self, other):
            from sqlalchemy import type_coerce

            return self.op("<=>", return_type=Float)(type_coerce(other, self.type))

    def __init__(self, dimensions: int = EMBEDDING_DIMENSIONS):
        super().__init__()
        self.dimensions = dimensions

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(self.dimensions))
        return dialect.type_descriptor(JSON())

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return [float(x) for x in value]


_engine: Engine | None = None
_SessionLocal: sessionmaker | None = None


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):
        # Let SQLAlchemy own transaction boundaries, then issue BEGIN IMMEDIATE ourselves.
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=20000")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _on_begin(conn):
        conn.exec_driver_sql("BEGIN IMMEDIATE")


def make_engine(url: str | None = None) -> Engine:
    settings = get_settings()
    url = url or settings.sqlalchemy_url
    if url.startswith("sqlite"):
        engine = create_engine(url, echo=settings.db_echo, connect_args={"check_same_thread": False, "timeout": 20})
        _configure_sqlite(engine)
    else:
        engine = create_engine(
            url,
            echo=settings.db_echo,
            pool_pre_ping=True,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
    return engine


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        _engine = make_engine()
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, autoflush=False)
    return _engine


def reset_engine() -> None:
    """Dispose the current engine (used by tests that switch databases)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


@contextmanager
def session_scope() -> Iterator[Session]:
    """One unit of work: commit on success, roll back on any exception."""
    get_engine()
    assert _SessionLocal is not None
    session: Session = _SessionLocal()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def is_postgres(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"
