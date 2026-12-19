"""Expired guest data cleanup: scope, idempotency, locking, restore safety."""

import base64
import json
import os

import pytest
from itsdangerous import TimestampSigner
from sqlalchemy import select, text

from app.access import Principal
from app.cleanup import _LOCK_KEY, _LOCK_NS, cleanup_expired
from app.config import get_settings
from app.db import get_engine, get_sessionmaker
from app.guest import create_session, lock_active
from app.models import Chunk, Document, GuestSession

VEC = [0.1] * 384


@pytest.fixture
def guest_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", True)


def add_doc(db, owner_type="admin", guest_id=None, sha="0"):
    doc = Document(
        filename=f"{owner_type}.pdf",
        sha256=sha * 64,
        size_bytes=1,
        num_pages=1,
        owner_type=owner_type,
        guest_session_id=guest_id,
    )
    doc.chunks = [Chunk(ordinal=0, page=1, content="c", embedding=VEC)]
    db.add(doc)
    db.commit()
    return doc.id


def expire(db, guest_id):
    db.execute(
        text("UPDATE guest_sessions SET expires_at = now() - interval '1 minute' WHERE id = :i"),
        {"i": guest_id},
    )
    db.commit()


def counts(db):
    """Row counts excluding the shared demo document (created at startup in guest mode)."""
    not_demo = "document_id IN (SELECT id FROM documents WHERE owner_type <> 'demo')"
    return {
        "sessions": db.scalar(text("SELECT count(*) FROM guest_sessions")),
        "documents": db.scalar(text("SELECT count(*) FROM documents WHERE owner_type <> 'demo'")),
        "chunks": db.scalar(text(f"SELECT count(*) FROM chunks WHERE {not_demo}")),  # noqa: S608
    }


def test_removes_only_expired_guest_data(db_session, guest_mode):
    _, live = create_session(db_session, "198.51.100.1")
    _, dead = create_session(db_session, "198.51.100.2")
    add_doc(db_session, "admin", sha="a")
    add_doc(db_session, "demo", sha="d")
    add_doc(db_session, "guest", live.id, sha="1")
    add_doc(db_session, "guest", dead.id, sha="2")
    expire(db_session, dead.id)

    result = cleanup_expired()
    assert (result.sessions, result.documents, result.skipped) == (1, 1, False)
    owners = sorted(db_session.scalars(select(Document.owner_type)).all())
    assert owners == ["admin", "demo", "guest"]
    assert counts(db_session) == {"sessions": 1, "documents": 2, "chunks": 2}  # + demo kept


def test_cleanup_is_idempotent(db_session, guest_mode):
    _, g = create_session(db_session, "198.51.100.3")
    add_doc(db_session, "guest", g.id)
    expire(db_session, g.id)
    assert cleanup_expired().sessions == 1
    again = cleanup_expired()
    assert (again.sessions, again.documents) == (0, 0)


def test_ended_sessions_are_cleaned(db_session, guest_mode):
    _, g = create_session(db_session, "198.51.100.4")
    db_session.execute(text("UPDATE guest_sessions SET ended_at = now()"))
    db_session.commit()
    assert cleanup_expired().sessions == 1


def test_concurrent_cleaner_is_skipped(db_session, guest_mode):
    with get_engine().begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :k)"), {"ns": _LOCK_NS, "k": _LOCK_KEY}
        )
        assert cleanup_expired().skipped is True
    assert cleanup_expired().skipped is False


def test_session_with_upload_in_progress_is_not_deleted(db_session, guest_mode):
    _, g = create_session(db_session, "198.51.100.5")
    with get_sessionmaker()() as uploading:
        assert lock_active(uploading, g.id)  # what the upload path does before ingesting
        expire(db_session, g.id)
        assert cleanup_expired().sessions == 0  # skipped while locked
        uploading.rollback()
    assert cleanup_expired().sessions == 1


def test_lock_active_refuses_expired_sessions(db_session, guest_mode):
    _, g = create_session(db_session, "198.51.100.6")
    expire(db_session, g.id)
    assert lock_active(db_session, g.id) is False


def test_old_quota_counters_pruned_recent_kept(db_session, guest_mode):
    db_session.execute(
        text(
            "INSERT INTO guest_quota_counters (day, scope, counter, value) VALUES "
            "(CURRENT_DATE, 'global', 'questions', 5), "
            "(CURRENT_DATE - 1, 'global', 'questions', 9), "
            "(CURRENT_DATE - 3, 'global', 'questions', 7)"
        )
    )
    db_session.commit()
    assert cleanup_expired().counters == 1
    assert db_session.scalar(text("SELECT count(*) FROM guest_quota_counters")) == 2


def test_end_session_purges_immediately(anon_client, db_session, pdf_factory, guest_mode):
    assert anon_client.post("/guest/start", follow_redirects=False).status_code == 303
    anon_client.post(
        "/ui/upload", files={"file": ("g.pdf", pdf_factory(["guest text"]), "application/pdf")}
    )
    add_doc(db_session, "admin", sha="a")
    assert counts(db_session)["documents"] == 2
    anon_client.post("/guest/end", follow_redirects=False)
    assert counts(db_session) == {"sessions": 0, "documents": 1, "chunks": 1}


def _signed_session_cookie(data: dict) -> str:
    """Build the exact cookie Starlette's SessionMiddleware would issue for `data`."""
    payload = base64.b64encode(json.dumps(data).encode())
    return TimestampSigner(os.environ["SESSION_SECRET"]).sign(payload).decode()


def test_restored_expired_data_is_never_accessible(anon_client, db_session, guest_mode):
    """Simulates restoring an old backup that still holds a guest session and its document,
    with the visitor still presenting the original (validly signed) cookie."""
    token, g = create_session(db_session, "198.51.100.7")
    doc_id = add_doc(db_session, "guest", g.id)
    expire(db_session, g.id)  # the restored session's TTL has passed

    anon_client.cookies.set("docchat_session", _signed_session_cookie({"guest": token}))
    r = anon_client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?expired=1"
    assert anon_client.get("/guest/session").status_code == 401

    assert cleanup_expired().documents == 1
    assert db_session.get(Document, doc_id) is None
    assert db_session.scalars(select(GuestSession)).all() == []


def test_forged_cookie_for_live_session_works_only_with_real_token(
    anon_client, db_session, guest_mode
):
    token, g = create_session(db_session, "198.51.100.8")
    anon_client.cookies.set("docchat_session", _signed_session_cookie({"guest": "made-up"}))
    assert anon_client.get("/", follow_redirects=False).status_code == 303
    anon_client.cookies.set("docchat_session", _signed_session_cookie({"guest": token}))
    assert anon_client.get("/", follow_redirects=False).status_code == 200
    assert Principal.for_guest(g).is_guest


def test_upload_lock_does_not_block_quota_updates(db_session, guest_mode):
    """Regression: the processing lock must be FOR KEY SHARE, not an update lock, or a guest
    asking a question while their PDF is processing would block on the session row."""
    from app import quota

    _, g = create_session(db_session, "198.51.100.9")
    with get_sessionmaker()() as uploading:
        assert lock_active(uploading, g.id)
        db_session.execute(text("SET lock_timeout = '2s'"))
        quota.reserve_question(db_session, g.id)  # would raise LockNotAvailable if blocked
        uploading.rollback()
    db_session.expire_all()
    assert db_session.get(GuestSession, g.id).questions_used == 1
