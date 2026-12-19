"""Guest quotas: per-session, per-IP, global, concurrency, refunds; admin unaffected."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import quota
from app.config import get_settings
from app.db import get_sessionmaker
from app.guest import create_session
from app.llm import LLMRateLimitError, LLMResponse
from app.main import create_app
from app.models import Document, GuestSession


@pytest.fixture
def settings(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "guest_mode_enabled", True)

    def set_(**kw):
        for k, v in kw.items():
            monkeypatch.setattr(s, k, v)

    return set_


@pytest.fixture
def new_guest(db_session, settings):
    clients = []

    def make(expect=303):
        c = TestClient(create_app())
        c.__enter__()
        r = c.post("/guest/start", follow_redirects=False)
        assert r.status_code == expect, r.text
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)


class FakeLLM:
    provider, model = "fake", "fake-1"

    def __init__(self, exc=None):
        self.exc, self.max_tokens = exc, []

    def generate(self, system, prompt, max_tokens=1024):
        self.max_tokens.append(max_tokens)
        if self.exc:
            raise self.exc
        return LLMResponse("ok [S1]", self.provider, self.model, 5, 1, 0.01)


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr("app.rag.get_llm", lambda: fake)
    return fake


def upload(c, pdf, name="d.pdf"):
    return c.post("/ui/upload", files={"file": (name, pdf, "application/pdf")})


def ask(c, q="kubernetes pods"):
    return c.post("/ui/chat", data={"question": q})


# ---------------------------------------------------------------- questions


def test_question_limit_per_session(new_guest, settings, pdf_factory, llm):
    settings(guest_max_questions=2)
    g = new_guest()
    upload(g, pdf_factory(["kubernetes pods"]))
    assert ask(g).status_code == 200
    assert ask(g).status_code == 200
    r = ask(g)
    assert r.status_code == 429
    assert "used all 2 questions" in r.json()["detail"] and r.json()["limit"] == "session_questions"
    g.get("/")  # a refresh does not reset the server-side counter
    assert ask(g).status_code == 429
    assert g.get("/guest/session").json()["questions_remaining"] == 0


def test_question_refunded_on_llm_failure(new_guest, pdf_factory, monkeypatch, settings):
    settings(guest_max_questions=1)
    monkeypatch.setattr("app.rag.get_llm", lambda: FakeLLM(exc=LLMRateLimitError()))
    g = new_guest()
    upload(g, pdf_factory(["kubernetes pods"]))
    r = ask(g)
    assert r.status_code == 200 and "rate-limiting" in r.text
    assert g.get("/guest/session").json()["questions_remaining"] == 1


def test_global_daily_question_limit(new_guest, settings, pdf_factory, llm):
    settings(guest_global_daily_questions=3, guest_max_questions=10)
    a, b = new_guest(), new_guest()
    for c in (a, b):
        upload(c, pdf_factory(["kubernetes pods"]))
    assert [ask(a).status_code, ask(a).status_code, ask(b).status_code] == [200, 200, 200]
    r = ask(b)
    assert r.status_code == 429 and r.json()["limit"] == "global_questions"
    assert b.get("/guest/session").json()["questions_remaining"] == 9  # session refunded
    # New guest sessions are refused while global capacity is exhausted.
    r = new_guest(expect=429)
    assert r is not None


def test_guest_llm_output_tokens_are_capped(new_guest, settings, pdf_factory, llm, client):
    settings(guest_max_output_tokens=256)
    g = new_guest()
    upload(g, pdf_factory(["kubernetes pods"]))
    ask(g)
    upload(client, pdf_factory(["kubernetes pods admin"]))
    client.post("/ui/chat", data={"question": "kubernetes pods"})
    assert llm.max_tokens == [256, get_settings().llm_max_output_tokens]


# ---------------------------------------------------------------- uploads


def test_upload_limit_and_refunds(new_guest, settings, pdf_factory, db_session):
    settings(guest_max_documents=1)
    g = new_guest()
    assert "not a PDF" in upload(g, b"not a pdf at all").text
    assert g.get("/guest/session").json()["uploads_remaining"] == 1  # invalid file refunded
    pdf = pdf_factory(["first"])
    assert "Indexed" in upload(g, pdf).text
    r = upload(g, pdf_factory(["second"]))
    assert r.status_code == 429 and r.json()["limit"] == "session_uploads"
    # deleting does not give the upload back (prevents churn abuse)
    doc_id = db_session.scalar(select(Document.id))
    g.delete(f"/ui/documents/{doc_id}")
    assert upload(g, pdf_factory(["third"])).status_code == 429


def test_duplicate_upload_is_refunded(new_guest, settings, pdf_factory):
    settings(guest_max_documents=2)
    g = new_guest()
    pdf = pdf_factory(["same"])
    upload(g, pdf)
    assert "already uploaded" in upload(g, pdf).text
    assert g.get("/guest/session").json()["uploads_remaining"] == 1


def test_guest_size_page_and_chunk_caps(new_guest, settings, pdf_factory):
    settings(guest_max_upload_mb=1, guest_max_pages=2, guest_max_chunks=1, guest_max_documents=10)
    g = new_guest()
    r = upload(g, b"%PDF-" + b"0" * (1024 * 1024 + 10))
    assert r.status_code == 413 and "the upload limit is 1 MB" in r.text
    r = upload(g, pdf_factory(["p1", "p2", "p3"]))
    assert "the limit is 2" in r.text
    r = upload(g, pdf_factory(["page one", "page two"]))  # 2 chunks > cap of 1
    assert "too much text" in r.text
    assert g.get("/guest/session").json()["uploads_remaining"] == 10  # all refunded


def test_admin_unaffected_by_guest_limits(client, settings, pdf_factory, llm):
    settings(guest_max_questions=1, guest_max_documents=1, guest_max_upload_mb=1)
    for i in range(3):
        r = client.post(
            "/ui/upload", files={"file": (f"{i}.pdf", pdf_factory([f"doc {i}"]), "application/pdf")}
        )
        assert "Indexed" in r.text
    assert all(
        client.post("/ui/chat", data={"question": "doc"}).status_code == 200 for _ in range(3)
    )


# ---------------------------------------------------------------- per-IP


def test_sessions_per_ip_per_day(new_guest, settings):
    settings(guest_max_sessions_per_ip_per_day=2)
    new_guest()
    new_guest()
    c = TestClient(create_app())
    r = c.post("/guest/start", follow_redirects=False)
    assert r.status_code == 429 and "limit of 2 guest sessions" in r.text
    # Restarting from the same browser also counts (no reset by re-clicking).


def test_ip_is_stored_hashed(new_guest, db_session):
    new_guest()
    ip_hash = db_session.scalar(select(GuestSession.ip_hash))
    scopes = db_session.scalars(text("SELECT scope FROM guest_quota_counters")).all()
    assert "testclient" not in ip_hash and all("testclient" not in s for s in scopes)


# ---------------------------------------------------------------- concurrency


def test_concurrent_question_reservations_never_overshoot(db_session, settings):
    settings(guest_max_questions=10, guest_global_daily_questions=1000)
    _, guest = create_session(db_session, "198.51.100.1")
    maker = get_sessionmaker()
    barrier = threading.Barrier(25)

    def attempt(_):
        with maker() as db:
            barrier.wait()
            try:
                quota.reserve_question(db, guest.id)
                return True
            except quota.QuotaExceeded:
                return False

    with ThreadPoolExecutor(25) as pool:
        results = list(pool.map(attempt, range(25)))
    assert results.count(True) == 10
    db_session.expire_all()
    assert db_session.get(GuestSession, guest.id).questions_used == 10
    assert quota.counter_value(db_session, quota.GLOBAL_SCOPE, "questions") == 10


def test_concurrent_global_counter_is_atomic(db_session):
    maker = get_sessionmaker()
    barrier = threading.Barrier(30)

    def attempt(_):
        with maker() as db:
            barrier.wait()
            return quota.bump_counter(db, "global", "probe", 7)

    with ThreadPoolExecutor(30) as pool:
        assert list(pool.map(attempt, range(30))).count(True) == 7
    assert quota.counter_value(db_session, "global", "probe") == 7


def test_processing_slots_are_bounded(settings):
    settings(guest_max_concurrent_processing=2)
    with quota.processing_slot(), quota.processing_slot():
        with pytest.raises(quota.QuotaExceeded) as exc, quota.processing_slot():
            pass
        assert exc.value.limit == "processing"
    with quota.processing_slot():  # released after use
        pass


def test_expired_session_cannot_reserve(db_session, settings):
    _, guest = create_session(db_session, "198.51.100.2")
    db_session.execute(text("UPDATE guest_sessions SET expires_at = now() - interval '1 second'"))
    db_session.commit()
    with pytest.raises(quota.QuotaExceeded):
        quota.reserve_question(db_session, guest.id)


def test_quota_settings_validation():
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError, match="GUEST_MAX_UPLOAD_MB"):
        Settings(max_upload_mb=5, guest_max_upload_mb=10)
    for bad in ({"guest_max_questions": 0}, {"guest_max_concurrent_processing": 0}):
        with pytest.raises(ValidationError):
            Settings(**bad)
