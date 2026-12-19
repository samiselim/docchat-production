"""Migration 0003 compatibility: existing data stays private and admin-owned; downgrade is safe."""

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import get_engine

VEC = "[" + ",".join(["0.1"] * 384) + "]"


@pytest.fixture
def alembic_cfg(db_session):
    db_session.close()
    cfg = Config("alembic.ini")
    yield cfg
    command.upgrade(cfg, "head")  # always leave the shared test DB at head


def _insert_doc(conn, sha, extra_cols="", extra_vals=""):
    doc_id = conn.execute(
        text(
            "INSERT INTO documents (filename, sha256, size_bytes, num_pages"
            f"{extra_cols}) VALUES ('f.pdf', :sha, 10, 1{extra_vals}) RETURNING id"
        ),
        {"sha": sha},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO chunks (document_id, ordinal, page, content, embedding) "
            "VALUES (:d, 0, 1, 'kept', CAST(:v AS vector))"
        ),
        {"d": doc_id, "v": VEC},
    )
    return doc_id


def test_upgrade_keeps_existing_documents_private_to_admin(alembic_cfg):
    command.downgrade(alembic_cfg, "0002")
    with get_engine().begin() as conn:
        doc_id = _insert_doc(conn, "a" * 64)
    command.upgrade(alembic_cfg, "0003")
    with get_engine().connect() as conn:
        row = conn.execute(
            text("SELECT owner_type, guest_session_id FROM documents WHERE id = :i"), {"i": doc_id}
        ).one()
        chunks = conn.scalar(
            text("SELECT count(*) FROM chunks WHERE document_id = :i"), {"i": doc_id}
        )
    assert tuple(row) == ("admin", None)
    assert chunks == 1


def test_downgrade_keeps_admin_data_and_drops_guest_data(alembic_cfg):
    with get_engine().begin() as conn:
        conn.execute(
            text(
                "INSERT INTO guest_sessions (id, ip_hash, expires_at) "
                "VALUES ('s1', 'h', now() + interval '1 hour')"
            )
        )
        admin_id = _insert_doc(conn, "b" * 64)
        _insert_doc(conn, "b" * 64, ", owner_type, guest_session_id", ", 'guest', 's1'")
    command.downgrade(alembic_cfg, "0002")
    with get_engine().connect() as conn:
        ids = conn.scalars(text("SELECT id FROM documents")).all()
        tables = conn.scalars(
            text("SELECT tablename FROM pg_tables WHERE tablename LIKE 'guest%'")
        ).all()
    assert ids == [admin_id]
    assert tables == []
    command.upgrade(alembic_cfg, "head")
    with get_engine().connect() as conn:
        assert conn.scalar(text("SELECT owner_type FROM documents")) == "admin"


def test_ownership_constraints(db_session):
    conn = db_session.connection()
    conn.execute(
        text(
            "INSERT INTO guest_sessions (id, ip_hash, expires_at) "
            "VALUES ('s1', 'h', now() + interval '1 hour'), ('s2', 'h', now() + interval '1 hour')"
        )
    )
    sha = "c" * 64
    _insert_doc(conn, sha)  # admin
    _insert_doc(conn, sha, ", owner_type, guest_session_id", ", 'guest', 's1'")  # same file, guest
    _insert_doc(conn, sha, ", owner_type, guest_session_id", ", 'guest', 's2'")  # other guest
    db_session.commit()

    bad = [
        ("", ""),  # second admin copy: NULLS NOT DISTINCT keeps admin dedupe
        (", owner_type, guest_session_id", ", 'guest', 's1'"),  # same guest twice
        (", owner_type", ", 'guest'"),  # guest doc without session
        (", owner_type, guest_session_id", ", 'admin', 's1'"),  # admin doc bound to a session
        (", owner_type", ", 'public'"),  # unknown owner type
    ]
    for cols, vals in bad:
        with pytest.raises(IntegrityError):
            _insert_doc(
                db_session.connection(),
                sha if "guest" in vals or not vals else "d" * 64,
                cols,
                vals,
            )
        db_session.rollback()


def test_deleting_guest_session_cascades_to_documents_and_chunks(db_session):
    conn = db_session.connection()
    conn.execute(
        text("INSERT INTO guest_sessions (id, ip_hash, expires_at) VALUES ('s1', 'h', now())")
    )
    _insert_doc(conn, "e" * 64, ", owner_type, guest_session_id", ", 'guest', 's1'")
    conn.execute(text("DELETE FROM guest_sessions WHERE id = 's1'"))
    assert conn.scalar(text("SELECT count(*) FROM documents")) == 0
    assert conn.scalar(text("SELECT count(*) FROM chunks")) == 0
