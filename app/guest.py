"""Guest mode: anonymous, temporary, server-side sessions.

Flow: POST /guest/start -> a 256-bit random token goes into the existing signed, HttpOnly session
cookie; only its SHA-256 is stored in `guest_sessions`. Every request re-validates the row
(not ended, `expires_at > now()` evaluated by Postgres), so expiry is enforced on the backend
even if the cookie lives on. Guests never hold the admin flag and cannot call /api/*.
"""

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.cleanup import cleanup_expired
from app.config import get_settings
from app.db import get_session
from app.models import GuestSession
from app.observability import (
    GUEST_DEMO_ACTIVATIONS,
    GUEST_QUOTA_REJECTIONS,
    GUEST_SESSIONS_ACTIVE,
    GUEST_SESSIONS_CREATED,
    GUEST_SESSIONS_ENDED,
)
from app.quota import QuotaExceeded, check_new_session
from app.ratelimit import rate_limit

log = logging.getLogger(__name__)

SESSION_KEY = "guest"  # key in the signed session cookie holding the raw token
router = APIRouter(prefix="/guest", include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def guest_enabled() -> bool:
    return get_settings().guest_mode_enabled


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_ip(ip: str) -> str:
    """Keyed hash so raw client IPs are never stored."""
    key = get_settings().session_secret.get_secret_value() or "docchat-local-dev"
    return hmac.new(key.encode(), ip.encode(), hashlib.sha256).hexdigest()


def client_ip(request: Request) -> str:
    # request.client is set by uvicorn's proxy-headers handling. In production the app port is
    # reachable only through Traefik, which replaces client-supplied X-Forwarded-For headers.
    return request.client.host if request.client else "unknown"


def create_session(db: Session, ip: str) -> tuple[str, GuestSession]:
    token = secrets.token_urlsafe(32)
    ttl = timedelta(minutes=get_settings().guest_session_ttl_minutes)
    guest = GuestSession(id=hash_token(token), ip_hash=hash_ip(ip), expires_at=func.now() + ttl)
    db.add(guest)
    db.commit()
    db.refresh(guest)
    return token, guest


def active_session(db: Session, token: str | None) -> GuestSession | None:
    if not token or not guest_enabled():
        return None
    return db.scalar(
        select(GuestSession).where(
            GuestSession.id == hash_token(token),
            GuestSession.ended_at.is_(None),
            GuestSession.expires_at > func.now(),
        )
    )


def end_session(db: Session, token: str | None) -> bool:
    """Mark a session ended (access is denied immediately). Returns True if it was active."""
    if not token:
        return False
    result = db.execute(
        update(GuestSession)
        .where(GuestSession.id == hash_token(token), GuestSession.ended_at.is_(None))
        .values(ended_at=func.now())
    )
    db.commit()
    if result.rowcount > 0:
        GUEST_SESSIONS_ENDED.labels("logout").inc()
        _refresh_active(db)
        return True
    return False


def _refresh_active(db: Session) -> None:
    GUEST_SESSIONS_ACTIVE.set(
        db.scalar(
            select(func.count())
            .select_from(GuestSession)
            .where(GuestSession.ended_at.is_(None), GuestSession.expires_at > func.now())
        )
    )


def lock_active(db: Session, guest_id: str) -> bool:
    """Key-share lock the session row for the current transaction if it is still active.

    Held while a guest upload is processed so the cleanup job (FOR UPDATE SKIP LOCKED) cannot
    delete the session underneath it.
    """
    row = db.execute(
        select(GuestSession.id)
        .where(
            GuestSession.id == guest_id,
            GuestSession.ended_at.is_(None),
            GuestSession.expires_at > func.now(),
        )
        .with_for_update(read=True, key_share=True)  # FOR KEY SHARE
    ).first()
    return row is not None


def seconds_left(db: Session, guest: GuestSession) -> int:
    remaining = db.scalar(select(func.extract("epoch", guest.expires_at - func.now())))
    return max(0, int(remaining or 0))


def require_guest_mode() -> None:
    if not guest_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")


@router.post(
    "/start",
    dependencies=[
        Depends(require_guest_mode),
        Depends(rate_limit("guest-start", "login_rate_limit")),
    ],
)
def start(request: Request, db: Session = Depends(get_session)):
    # Session fixation protection: drop any previous identity (admin flag or older guest token)
    # before issuing a brand-new server-generated token.
    end_session(db, request.session.get(SESSION_KEY))
    request.session.clear()
    ip = client_ip(request)
    try:
        check_new_session(db, hash_ip(ip))
    except QuotaExceeded as exc:
        GUEST_QUOTA_REJECTIONS.labels(exc.limit).inc()
        from app.security import _login_ctx  # local import: security imports this module

        ctx = _login_ctx(request, guest_error=exc.message)
        return templates.TemplateResponse(request, "login.html", ctx, status_code=429)
    token, _ = create_session(db, ip)
    request.session[SESSION_KEY] = token
    GUEST_SESSIONS_CREATED.inc()
    _refresh_active(db)
    log.info("guest session started")
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/end")
async def end(request: Request, db: Session = Depends(get_session)):
    token = request.session.get(SESSION_KEY)
    request.session.clear()
    if token:
        await run_in_threadpool(end_session, db, token)
        # Purge right away (best effort); the periodic job retries anything still in use.
        try:
            await run_in_threadpool(cleanup_expired, hash_token(token))
        except Exception:
            log.exception("immediate guest cleanup failed; periodic job will retry")
    return RedirectResponse("/login?ended=1", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/demo", dependencies=[Depends(require_guest_mode)])
async def try_demo(request: Request, db: Session = Depends(get_session)):
    """Opt this guest session into the shared, read-only sample document."""
    from app.demo import demo_document_id, ensure_demo_document

    guest = active_session(db, request.session.get(SESSION_KEY))
    if guest is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Your guest session has expired.")
    if not get_settings().guest_demo_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The sample document is not available.")
    if demo_document_id() is None:  # normally created at startup
        try:
            await run_in_threadpool(ensure_demo_document)
        except Exception as exc:
            log.exception("demo document initialization failed")
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The sample document is temporarily unavailable. Please upload a PDF instead.",
            ) from exc
    result = db.execute(
        update(GuestSession)
        .where(GuestSession.id == guest.id, GuestSession.demo_enabled.is_(False))
        .values(demo_enabled=True)
    )
    db.commit()
    if result.rowcount:
        GUEST_DEMO_ACTIVATIONS.inc()
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Refresh": "true"})
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/session", dependencies=[Depends(require_guest_mode)])
def session_status(request: Request, db: Session = Depends(get_session)):
    guest = active_session(db, request.session.get(SESSION_KEY))
    if guest is None:
        return JSONResponse({"active": False}, status_code=status.HTTP_401_UNAUTHORIZED)
    return {"active": True, **usage(db, guest)}


def usage(db: Session, guest: GuestSession) -> dict:
    s = get_settings()
    return {
        "seconds_left": seconds_left(db, guest),
        "questions_remaining": max(0, s.guest_max_questions - guest.questions_used),
        "questions_limit": s.guest_max_questions,
        "uploads_remaining": max(0, s.guest_max_documents - guest.uploads_used),
        "uploads_limit": s.guest_max_documents,
    }
