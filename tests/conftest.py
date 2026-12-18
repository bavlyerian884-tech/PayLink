"""Shared fixtures: an API client backed by an isolated in-memory SQLite database."""

import os

os.environ.setdefault("PAYLINK_JWT_SECRET", "test-only-secret-value-with-more-than-32-chars")
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import db_session
from app.db.base import Base
from app.main import app


@pytest.fixture
def client():
    engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session=sessionmaker(bind=engine,autoflush=False,expire_on_commit=False)
    app.state.TestSession = Session
    def override():
        db=Session()
        try: yield db
        finally: db.close()
    app.dependency_overrides[db_session]=override
    with TestClient(app) as c: yield c
    app.dependency_overrides.clear(); Base.metadata.drop_all(engine); engine.dispose()
