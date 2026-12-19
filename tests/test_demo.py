"""Built-in demo document: idempotent init, no LLM use, shared read-only access, quotas."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.demo import DEMO_FILENAME, ensure_demo_document
from app.main import create_app
from app.models import Chunk, Document


@pytest.fixture
def guest_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", True)


@pytest.fixture
def no_llm(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("demo initialization must not call the LLM")

    monkeypatch.setattr("app.llm.MockClient.generate", boom)
    monkeypatch.setattr("app.llm.GeminiClient.generate", boom)


@pytest.fixture
def new_guest(db_session, guest_mode):
    clients = []

    def make():
        c = TestClient(create_app())
        c.__enter__()
        assert c.post("/guest/start", follow_redirects=False).status_code == 303
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)


def demo_count(db):
    return db.scalar(
        select(func.count()).select_from(Document).where(Document.owner_type == "demo")
    )


def test_init_is_idempotent_and_uses_no_llm(db_session, no_llm):
    doc_id, created = ensure_demo_document()
    assert created is True
    again_id, again_created = ensure_demo_document()
    assert (again_id, again_created) == (doc_id, False)
    assert demo_count(db_session) == 1
    chunks = db_session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.document_id == doc_id)
    )
    assert chunks >= 15


def test_concurrent_init_creates_one_document(db_session, no_llm):
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: ensure_demo_document(), range(4)))
    assert len({doc_id for doc_id, _ in results}) == 1
    assert [created for _, created in results].count(True) == 1
    assert demo_count(db_session) == 1


def test_superseded_demo_version_replaced_admin_untouched(db_session, pdf_factory, client):
    db_session.add(
        Document(filename="old.pdf", sha256="f" * 64, size_bytes=1, num_pages=1, owner_type="demo")
    )
    db_session.commit()
    client.post(
        "/api/documents", files={"file": ("a.pdf", pdf_factory(["admin"]), "application/pdf")}
    )
    ensure_demo_document()
    names = sorted(db_session.scalars(select(Document.filename)).all())
    assert names == sorted([DEMO_FILENAME, "a.pdf"])


def test_startup_initializes_demo_when_guest_mode_enabled(db_session, guest_mode, no_llm):
    with TestClient(create_app()):
        pass
    assert demo_count(db_session) == 1


def test_startup_skips_demo_when_guest_mode_disabled(db_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", False)
    with TestClient(create_app()):
        pass
    assert demo_count(db_session) == 0


def test_guest_opt_in_shows_shared_read_only_demo(new_guest, db_session):
    a, b = new_guest(), new_guest()
    assert DEMO_FILENAME not in a.get("/").text  # not visible until requested
    r = a.post("/guest/demo", headers={"HX-Request": "true"})
    assert r.status_code == 204 and r.headers["hx-refresh"] == "true"
    page = a.get("/").text
    assert DEMO_FILENAME in page and "read-only" in page
    assert DEMO_FILENAME not in b.get("/").text  # opt-in is per session

    demo_id = db_session.scalar(select(Document.id).where(Document.owner_type == "demo"))
    assert a.delete(f"/ui/documents/{demo_id}").status_code == 404
    assert demo_count(db_session) == 1


def test_demo_questions_use_demo_and_consume_quota(new_guest, monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_max_questions", 2)
    g = new_guest()
    g.post("/guest/demo")
    r = g.post(
        "/ui/chat", data={"question": "What is the difference between Deployment and StatefulSet?"}
    )
    assert r.status_code == 200 and DEMO_FILENAME in r.text
    assert g.get("/guest/session").json()["questions_remaining"] == 1


def test_admin_never_sees_or_deletes_demo(client, db_session):
    ensure_demo_document()
    assert client.get("/api/documents").json() == []
    demo_id = db_session.scalar(select(Document.id).where(Document.owner_type == "demo"))
    assert client.delete(f"/api/documents/{demo_id}").status_code == 404
    assert demo_count(db_session) == 1


def test_demo_route_respects_flags(new_guest, monkeypatch):
    g = new_guest()
    monkeypatch.setattr(get_settings(), "guest_demo_enabled", False)
    assert g.post("/guest/demo").status_code == 404
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", False)
    assert g.post("/guest/demo").status_code == 404


def test_demo_survives_guest_cleanup(new_guest, db_session):
    from app.cleanup import cleanup_expired

    g = new_guest()
    g.post("/guest/demo")
    g.post("/guest/end")
    cleanup_expired()
    assert demo_count(db_session) == 1
