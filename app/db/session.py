from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def get_database_url() -> str:
    """Resolve required DATABASE_URL from environment."""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable is required.")
    return database_url


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy engine for PostgreSQL using psycopg v3."""
    url = database_url if database_url is not None else get_database_url()
    return create_engine(url, pool_pre_ping=True)


def create_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Create a configured SQLAlchemy Session factory."""
    bound_engine = engine if engine is not None else create_db_engine()
    return sessionmaker(bind=bound_engine, expire_on_commit=False, autoflush=False)


def get_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Yield a transactional session and close it cleanly."""
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
