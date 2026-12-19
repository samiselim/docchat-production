"""Guest quotas, enforced atomically in Postgres (no Redis needed).

- Per-session counters live on the guest_sessions row and are reserved with a single conditional
  UPDATE ... RETURNING: concurrent requests serialize on the row lock, so the limit can never be
  overshot, and refreshing the page cannot reset it (state is server-side).
- Per-IP (hashed) and global daily counters use INSERT ... ON CONFLICT DO UPDATE ... WHERE value
  < limit RETURNING, which is atomic across workers and replicas.
- Concurrent guest PDF processing is capped with transaction-scoped advisory locks (one lock per
  slot), released automatically even if the worker dies.

Reservations are refunded when the guarded work fails for reasons that are not the visitor's
consumption (invalid file, duplicate, LLM provider error).
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine

GLOBAL_SCOPE = "global"
_PROCESSING_LOCK_NS = 0x6463_6773  # advisory lock namespace ("dcgs")


class QuotaExceeded(Exception):
    """A guest limit was hit. `limit` is a low-cardinality label; `message` is user-facing."""

    def __init__(self, limit: str, message: str) -> None:
        super().__init__(message)
        self.limit = limit
        self.message = message


# ---------------------------------------------------------------- daily counters
def bump_counter(db: Session, scope: str, counter: str, limit: int) -> bool:
    row = db.execute(
        text(
            "INSERT INTO guest_quota_counters (day, scope, counter, value) "
            "VALUES (CURRENT_DATE, :scope, :counter, 1) "
            "ON CONFLICT (day, scope, counter) DO UPDATE "
            "SET value = guest_quota_counters.value + 1 "
            "WHERE guest_quota_counters.value < :limit "
            "RETURNING value"
        ),
        {"scope": scope, "counter": counter, "limit": limit},
    ).first()
    db.commit()
    return row is not None


def release_counter(db: Session, scope: str, counter: str) -> None:
    db.execute(
        text(
            "UPDATE guest_quota_counters SET value = greatest(value - 1, 0) "
            "WHERE day = CURRENT_DATE AND scope = :scope AND counter = :counter"
        ),
        {"scope": scope, "counter": counter},
    )
    db.commit()


def counter_value(db: Session, scope: str, counter: str) -> int:
    return int(
        db.scalar(
            text(
                "SELECT value FROM guest_quota_counters "
                "WHERE day = CURRENT_DATE AND scope = :scope AND counter = :counter"
            ),
            {"scope": scope, "counter": counter},
        )
        or 0
    )


# ---------------------------------------------------------------- per-session counters
_SESSION_COLUMNS = {"questions_used", "uploads_used"}


def _reserve_session(db: Session, guest_id: str, column: str, limit: int) -> bool:
    assert column in _SESSION_COLUMNS
    row = db.execute(
        text(
            f"UPDATE guest_sessions SET {column} = {column} + 1 "  # noqa: S608 (whitelisted)
            f"WHERE id = :id AND {column} < :limit "
            "AND ended_at IS NULL AND expires_at > now() RETURNING id"
        ),
        {"id": guest_id, "limit": limit},
    ).first()
    db.commit()
    return row is not None


def _release_session(db: Session, guest_id: str, column: str) -> None:
    assert column in _SESSION_COLUMNS
    db.execute(
        text(
            f"UPDATE guest_sessions SET {column} = greatest({column} - 1, 0) "  # noqa: S608
            "WHERE id = :id"
        ),
        {"id": guest_id},
    )
    db.commit()


# ---------------------------------------------------------------- public API
def check_new_session(db: Session, ip_hash: str) -> None:
    s = get_settings()
    if counter_value(db, GLOBAL_SCOPE, "questions") >= s.guest_global_daily_questions:
        raise QuotaExceeded(
            "global_questions",
            f"Guest capacity for today ({s.guest_global_daily_questions} questions across all "
            "visitors) has been reached. Please come back tomorrow.",
        )
    if not bump_counter(db, f"ip:{ip_hash[:64]}", "sessions", s.guest_max_sessions_per_ip_per_day):
        raise QuotaExceeded(
            "ip_sessions",
            f"You have reached today's limit of {s.guest_max_sessions_per_ip_per_day} guest "
            "sessions from your network. Please try again tomorrow.",
        )


def reserve_question(db: Session, guest_id: str) -> None:
    s = get_settings()
    if not _reserve_session(db, guest_id, "questions_used", s.guest_max_questions):
        raise QuotaExceeded(
            "session_questions",
            f"You have used all {s.guest_max_questions} questions for this guest session.",
        )
    if not bump_counter(db, GLOBAL_SCOPE, "questions", s.guest_global_daily_questions):
        _release_session(db, guest_id, "questions_used")
        raise QuotaExceeded(
            "global_questions",
            f"Guest capacity for today ({s.guest_global_daily_questions} questions across all "
            "visitors) has been reached. Please come back tomorrow.",
        )


def release_question(db: Session, guest_id: str) -> None:
    _release_session(db, guest_id, "questions_used")
    release_counter(db, GLOBAL_SCOPE, "questions")


def reserve_upload(db: Session, guest_id: str) -> None:
    s = get_settings()
    if not _reserve_session(db, guest_id, "uploads_used", s.guest_max_documents):
        raise QuotaExceeded(
            "session_uploads",
            f"You have used all {s.guest_max_documents} document uploads for this guest session.",
        )


def release_upload(db: Session, guest_id: str) -> None:
    _release_session(db, guest_id, "uploads_used")


@contextmanager
def processing_slot() -> Iterator[None]:
    """Hold one of GUEST_MAX_CONCURRENT_PROCESSING slots for the duration of a guest ingest."""
    slots = get_settings().guest_max_concurrent_processing
    conn = get_engine().connect()
    trans = conn.begin()
    try:
        acquired = any(
            conn.execute(
                text("SELECT pg_try_advisory_xact_lock(:ns, :slot)"),
                {"ns": _PROCESSING_LOCK_NS, "slot": slot},
            ).scalar()
            for slot in range(slots)
        )
        if not acquired:
            raise QuotaExceeded(
                "processing",
                f"Guest document processing is busy ({slots} documents are already being "
                "processed). Please try again in a minute.",
            )
        yield
    finally:
        trans.rollback()  # releases the advisory lock
        conn.close()
