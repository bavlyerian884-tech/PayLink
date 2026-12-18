import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

import app.db.session as db_session
from app.db.base import Base
from app.db.models import User


def test_request_dependency_yields_and_closes_session(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    class TrackedSession(Session):
        was_closed = False

        def close(self):
            self.was_closed = True
            super().close()

    factory = sessionmaker(bind=engine, class_=TrackedSession, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", factory)

    generator = db_session.get_db()
    session = next(generator)
    assert session.is_active
    generator.close()
    assert session.was_closed
    engine.dispose()


def test_session_scope_commits_successful_work(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db_session, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))

    with db_session.session_scope() as session:
        session.add(User(full_name="Committed", phone="01000000009"))

    with db_session.SessionLocal() as check:
        assert check.scalar(select(User).where(User.phone == "01000000009")) is not None
    engine.dispose()


def test_session_scope_rolls_back_failed_work(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db_session, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))

    with pytest.raises(RuntimeError), db_session.session_scope() as session:
        session.add(User(full_name="Rolled Back", phone="01000000010"))
        raise RuntimeError("force rollback")

    with db_session.SessionLocal() as check:
        assert check.scalar(select(User).where(User.phone == "01000000010")) is None
    engine.dispose()


def test_database_url_is_built_from_environment_without_exposing_credentials(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_USER", "paylink user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ss/word")
    monkeypatch.setenv("POSTGRES_DB", "paylink_db")
    monkeypatch.setenv("POSTGRES_HOST", "db-host")
    monkeypatch.setenv("POSTGRES_PORT", "5433")

    assert db_session.get_database_url() == (
        "postgresql+psycopg2://paylink+user:p%40ss%2Fword@db-host:5433/paylink_db"
    )


def test_database_url_normalizes_postgres_scheme(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@localhost/paylink")
    assert db_session.get_database_url() == "postgresql+psycopg2://user:pass@localhost/paylink"
