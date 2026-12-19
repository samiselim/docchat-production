"""Shared fixtures. DB tests use an isolated `<db>_test` database migrated with Alembic.

If Postgres is unreachable, DB tests are skipped locally but FAIL when REQUIRE_DB=1 (CI).
"""

import os

# Configure the app for tests *before* any app module reads settings.
_BASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://docchat:docchat@localhost:5432/docchat_test"
)
os.environ["DATABASE_URL"] = _BASE_URL
os.environ.setdefault("LLM_PROVIDER", "mock")
os.environ.setdefault("EMBEDDING_PROVIDER", "fake")
os.environ.setdefault("ADMIN_PASSWORD", "test-password")
os.environ.setdefault("SESSION_SECRET", "test-secret-test-secret-test-secret")
os.environ.setdefault("RATE_LIMIT", "1000/minute")

import pytest  # noqa: E402
from fpdf import FPDF  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402


def make_pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for body in pages:
        pdf.add_page()
        pdf.multi_cell(0, 6, body)
    return bytes(pdf.output())


@pytest.fixture
def pdf_factory():
    return make_pdf


def _ensure_database(url: str) -> None:
    u = make_url(url)
    admin = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": u.database})
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{u.database}"'))
    admin.dispose()


@pytest.fixture(scope="session")
def migrated_db():
    try:
        _ensure_database(_BASE_URL)
    except Exception as exc:  # pragma: no cover - environment dependent
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail(f"Database required but unreachable: {exc}")
        pytest.skip(f"Postgres not reachable ({exc.__class__.__name__}); run `make db`.")
    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture
def db_session(migrated_db):
    from app.db import get_engine, get_sessionmaker

    with get_engine().begin() as conn:
        conn.execute(
            text(
                "TRUNCATE documents, guest_sessions, guest_quota_counters RESTART IDENTITY CASCADE"
            )
        )
    with get_sessionmaker()() as session:
        yield session


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    from app.ratelimit import limiter

    limiter.reset()
    yield


@pytest.fixture
def anon_client(db_session):
    """Unauthenticated client."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def client(anon_client):
    """Client logged in as admin via the real /login flow (session cookie)."""
    r = anon_client.post("/login", data={"password": "test-password"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return anon_client
