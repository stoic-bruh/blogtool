from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import create_db_engine, create_session_factory

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ALEMBIC_INI_PATH = PROJECT_ROOT / "alembic.ini"


def _resolve_test_database_url() -> str:
    env_url = os.environ.get("DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not env_url:
        raise RuntimeError("DATABASE_URL or TEST_DATABASE_URL must be set to run database tests.")
    return env_url


def _safe_url_label(raw_url: str) -> str:
    return make_url(raw_url).render_as_string(hide_password=True)


@pytest.fixture(scope="session")
def db_url() -> str:
    """Return configured Postgres URL for integration tests."""
    return _resolve_test_database_url()


@pytest.fixture(scope="session")
def db_engine(db_url: str) -> Generator[Engine, None, None]:
    """Create engine and verify Postgres connectivity for DB tests."""
    engine = create_db_engine(db_url)
    redacted_url = _safe_url_label(db_url)
    is_ci = bool(os.environ.get("CI"))
    allow_skip = os.environ.get("ALLOW_DB_SKIP") == "1" and not is_ci
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        if allow_skip:
            pytest.skip(f"Postgres unavailable at {redacted_url}: {exc}")
        raise RuntimeError(f"Postgres unreachable at {redacted_url}: {exc}") from exc
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Generator[Session, None, None]:
    """Provide a database session rolled back after each test."""
    connection = db_engine.connect()
    transaction = connection.begin()
    factory: sessionmaker[Session] = create_session_factory(db_engine)
    session = factory(bind=connection)
    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


@pytest.fixture
def migration_env(db_url: str) -> dict[str, str]:
    """Return environment mapping with DATABASE_URL set for subprocess Alembic runs."""
    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    return env
