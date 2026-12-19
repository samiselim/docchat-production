"""Physical deletion of expired guest data.

Access is denied the moment a session expires or ends (checked on every request); this job
removes the data afterwards:
- guest_sessions rows that ended or expired, with their documents and chunks/embeddings
  (FK ON DELETE CASCADE) in one transaction;
- daily quota counters older than yesterday (the only data kept after a session is gone).

Safety:
- A transaction-scoped advisory lock ensures one cleaner at a time across workers/replicas;
  a concurrent run simply reports `skipped`.
- Sessions are selected FOR UPDATE SKIP LOCKED: a guest upload in progress holds a key-share
  lock on its session row (app.guest.lock_active), so it is skipped and cleaned next run.
- Only owner_type='guest' documents are ever deleted. Admin and demo documents have no
  guest_session_id and cannot match.
- Idempotent: re-running deletes nothing new. Nothing about contents is logged.
"""

import asyncio
import logging
from dataclasses import dataclass

from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.db import get_engine
from app.observability import (
    GUEST_CLEANUP_DELETED,
    GUEST_CLEANUP_RUNS,
    GUEST_SESSIONS_ACTIVE,
    GUEST_SESSIONS_ENDED,
)

log = logging.getLogger(__name__)

_LOCK_NS, _LOCK_KEY = 0x6463_6773, 1_000_000  # distinct from the processing-slot keys
BATCH = 500
INITIAL_DELAY_S = 60


@dataclass(frozen=True)
class CleanupResult:
    sessions: int = 0
    expired: int = 0  # subset of `sessions` that timed out (vs. ended by the visitor)
    documents: int = 0
    counters: int = 0
    skipped: bool = False


def cleanup_expired(session_id: str | None = None) -> CleanupResult:
    """Delete ended/expired guest sessions (or just `session_id` if given, once it has ended)."""
    with get_engine().begin() as conn:
        got = conn.execute(
            text("SELECT pg_try_advisory_xact_lock(:ns, :k)"), {"ns": _LOCK_NS, "k": _LOCK_KEY}
        ).scalar()
        if not got:
            GUEST_CLEANUP_RUNS.labels("skipped").inc()
            return CleanupResult(skipped=True)
        rows = conn.execute(
            text(
                "SELECT id, ended_at IS NULL AS timed_out FROM guest_sessions "
                "WHERE (ended_at IS NOT NULL OR expires_at <= now()) "
                "AND (CAST(:sid AS text) IS NULL OR id = CAST(:sid AS text)) "
                "ORDER BY expires_at LIMIT :batch FOR UPDATE SKIP LOCKED"
            ),
            {"sid": session_id, "batch": BATCH},
        ).all()
        ids = [r[0] for r in rows]
        expired = sum(1 for r in rows if r[1])
        documents = 0
        if ids:
            documents = conn.execute(
                text(
                    "DELETE FROM documents WHERE owner_type = 'guest' "
                    "AND guest_session_id = ANY(:ids)"
                ),
                {"ids": list(ids)},
            ).rowcount
            conn.execute(
                text("DELETE FROM guest_sessions WHERE id = ANY(:ids)"), {"ids": list(ids)}
            )
        counters = conn.execute(
            text("DELETE FROM guest_quota_counters WHERE day < CURRENT_DATE - 1")
        ).rowcount
        GUEST_SESSIONS_ACTIVE.set(
            conn.execute(
                text(
                    "SELECT count(*) FROM guest_sessions "
                    "WHERE ended_at IS NULL AND expires_at > now()"
                )
            ).scalar_one()
        )
    result = CleanupResult(
        sessions=len(ids), expired=expired, documents=documents, counters=counters
    )
    GUEST_CLEANUP_RUNS.labels("success").inc()
    GUEST_CLEANUP_DELETED.labels("sessions").inc(result.sessions)
    GUEST_CLEANUP_DELETED.labels("documents").inc(result.documents)
    GUEST_SESSIONS_ENDED.labels("expired").inc(result.expired)
    if result.sessions or result.counters:
        log.info(
            "guest cleanup",
            extra={
                "sessions": result.sessions,
                "documents": result.documents,
                "counters": counters,
            },
        )
    return result


async def cleanup_loop(interval_s: int) -> None:
    """Runs inside the app process; harmless to run in every worker thanks to the lock."""
    await asyncio.sleep(min(INITIAL_DELAY_S, interval_s))
    while True:
        try:
            await run_in_threadpool(cleanup_expired)
        except Exception:
            GUEST_CLEANUP_RUNS.labels("failure").inc()
            log.exception("guest cleanup failed; will retry next interval")
        await asyncio.sleep(interval_s)
