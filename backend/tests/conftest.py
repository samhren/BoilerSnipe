"""Test configuration.

The app reads settings at import time and `Settings` requires SECRET_KEY, so the
environment has to be in place before anything under `app.` is imported. Tests
never touch the network.

The database is a throwaway SQLite *file* rather than `sqlite://`: an in-memory
database is per-connection, and FastAPI's TestClient serves sync endpoints from
a worker thread with its own connection, which would see an empty database.
"""

import os
import sys
import tempfile
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))

_DB_DIR = tempfile.mkdtemp(prefix="boilersnipe-tests-")
os.environ["SECRET_KEY"] = os.environ.get("SECRET_KEY") or "test-secret-key"
# TEST_DATABASE_URL runs the suite against another database, e.g. a
# throwaway PostgreSQL matching production. Never point it at real data.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_DB_DIR}/test.db"
# Tests must not inherit a developer's real alerting or term override.
for _name in ("ALERT_EMAIL", "HEALTHCHECK_PING_URL", "CURRENT_TERM_CODE", "CURRENT_TERM_NAME", "RESEND_API_KEY"):
    os.environ.pop(_name, None)

import pytest


@pytest.fixture
def db_session():
    """A real SQLite session on the same engine the app and workers use."""
    from sqlalchemy.orm import close_all_sessions

    from app.database import Base, engine, SessionLocal
    from app import models  # noqa: F401 - registers the tables

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        # Snipers and scrapers under test open their own sessions. Close them
        # all, or PostgreSQL's DROP TABLE waits forever on their locks.
        close_all_sessions()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def reset_sniper_state():
    """Backoff and rotation live at module scope, so tests must not inherit them."""
    from workers.sniper import runtime_state

    runtime_state.reset()
    yield
    runtime_state.reset()


@pytest.fixture
def sent_emails(monkeypatch):
    """Capture outbound email instead of calling Resend."""
    sent = []

    def fake_send(to_email, subject, html_content):
        sent.append((to_email, subject, html_content))
        return True, None

    monkeypatch.setattr("workers.notifier.send_email_notification", fake_send, raising=True)
    return sent


@pytest.fixture
def resolved_terms(db_session):
    """Persist the real 2026-12-10 term list: Spring 2027 current, Fall 2026 open."""
    from app.terms import parse_terms, persist_terms
    from tests.fakes import load_json

    state, _ = persist_terms(db_session, parse_terms(load_json("terms.json")))
    return state
