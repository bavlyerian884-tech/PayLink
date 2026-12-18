"""Database URL, engine and request-scoped session management."""

import os
from collections.abc import Generator, Iterator
from contextlib import contextmanager

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()


def get_database_url() -> str:
    """Read the connection URL from the environment; never embed credentials."""
    direct_url = os.getenv("DATABASE_URL")
    if direct_url:
        # Accept Heroku-style URLs while keeping psycopg2 as the installed driver.
        if direct_url.startswith("postgres://"):
            return direct_url.replace("postgres://", "postgresql+psycopg2://", 1)
        if direct_url.startswith("postgresql://"):
            return direct_url.replace("postgresql://", "postgresql+psycopg2://", 1)
        return direct_url

    required = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        raise RuntimeError(
            "DATABASE_URL or all of POSTGRES_USER, POSTGRES_PASSWORD and "
            f"POSTGRES_DB must be configured (missing: {', '.join(missing)})"
        )

    from urllib.parse import quote_plus

    user = quote_plus(os.environ["POSTGRES_USER"])
    password = quote_plus(os.environ["POSTGRES_PASSWORD"])
    database = quote_plus(os.environ["POSTGRES_DB"])
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{database}"


def create_database_engine(database_url: str | None = None, **kwargs) -> Engine:
    """Create an engine. SQLite in-memory engines are supported for isolated tests."""
    url = database_url or get_database_url()
    if url.startswith("sqlite"):
        kwargs.setdefault("connect_args", {"check_same_thread": False})
    else:
        kwargs.setdefault("pool_pre_ping", True)
        # A payment request keeps its connection while the biller answers (up to the 10 s
        # timeout). Keep pool size + overflow >= the API's --limit-concurrency, otherwise queued
        # requests can hold every connection while all threads wait for one (see docs/testing).
        kwargs.setdefault("pool_size", int(os.getenv("PAYLINK_DB_POOL_SIZE", "20")))
        kwargs.setdefault("max_overflow", int(os.getenv("PAYLINK_DB_MAX_OVERFLOW", "20")))
        kwargs.setdefault("pool_timeout", int(os.getenv("PAYLINK_DB_POOL_TIMEOUT", "30")))
    return create_engine(url, **kwargs)


engine = create_database_engine() if (
    os.getenv("DATABASE_URL") or all(os.getenv(k) for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"))
) else None
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False) if engine else None


def get_db() -> Generator[Session, None, None]:
    """Yield one session and always close it; suitable for FastAPI dependency injection."""
    if SessionLocal is None:
        raise RuntimeError("Database is not configured; set DATABASE_URL or POSTGRES_* variables")
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session for background jobs and non-request application code."""
    if SessionLocal is None:
        raise RuntimeError("Database is not configured; set DATABASE_URL or POSTGRES_* variables")
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
