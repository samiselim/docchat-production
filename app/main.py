"""FastAPI application entrypoint."""

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from app import db
from app.api import router as api_router
from app.cleanup import cleanup_loop
from app.config import get_settings
from app.demo import ensure_demo_document
from app.embeddings import get_embedder
from app.guest import router as guest_router
from app.llm import get_llm
from app.observability import (
    GUEST_QUOTA_REJECTIONS,
    RequestContextMiddleware,
    configure_logging,
)
from app.quota import QuotaExceeded
from app.security import (
    NotAuthenticated,
    OriginCheckMiddleware,
    auth_enabled,
    not_authenticated_handler,
    require_api_auth,
)
from app.security import router as auth_router
from app.ui import router as ui_router

log = logging.getLogger("docchat")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Load the embedding model once at startup so the first upload/query isn't slow.
    get_embedder()
    llm = get_llm()
    log.info(
        "startup",
        extra={
            "environment": settings.environment,
            "llm_provider": llm.provider,
            "llm_model": llm.model,
            "auth": auth_enabled(),
        },
    )
    if not auth_enabled():
        log.warning("ADMIN_PASSWORD not set: authentication is DISABLED (local dev only)")
    if settings.guest_mode_enabled and settings.guest_demo_enabled:
        try:  # local embeddings only: no LLM call, no API credits
            await run_in_threadpool(ensure_demo_document)
        except Exception:
            log.exception("demo document initialization failed; guests can still upload PDFs")
    # Always runs (even with guest mode off) so leftover expired guest data is still purged.
    cleaner = asyncio.create_task(cleanup_loop(settings.guest_cleanup_interval_minutes * 60))
    yield
    cleaner.cancel()
    log.info("shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
    )

    session_secret = settings.session_secret.get_secret_value() or secrets.token_urlsafe(32)
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret,
        session_cookie="docchat_session",
        max_age=settings.session_max_age_s,
        same_site="lax",
        https_only=settings.is_production,
    )
    app.add_middleware(OriginCheckMiddleware)
    # Added last => outermost: sees every request, including auth failures.
    app.add_middleware(
        RequestContextMiddleware,
        max_body_bytes=(settings.max_upload_mb + 1) * 1024 * 1024,
    )
    app.add_exception_handler(NotAuthenticated, not_authenticated_handler)
    app.add_exception_handler(QuotaExceeded, quota_exceeded_handler)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        """Liveness: the process is up. Never touches dependencies."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"])
    def readyz() -> JSONResponse:
        """Readiness: DB reachable and schema not behind this build (pending migrations = 503)."""
        db_ok = db.ping()
        current, head = db.migration_current(), db.migration_head()
        state = db.schema_state(current) if db_ok else "unknown"
        ok = db_ok and state in {"current", "ahead"}
        return JSONResponse(
            {
                "status": "ok" if ok else "unavailable",
                "database": db_ok,
                "migration": {"current": current, "expected": head, "state": state},
                "version": _version(),
            },
            status_code=200 if ok else 503,
        )

    @app.get("/metrics", tags=["ops"], include_in_schema=False)
    def metrics() -> Response:
        """Prometheus scrape endpoint. Not routed publicly by Traefik in production."""
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(auth_router)
    app.include_router(guest_router)
    app.include_router(api_router, dependencies=[Depends(require_api_auth)])
    app.include_router(ui_router)
    return app


def quota_exceeded_handler(request, exc: QuotaExceeded) -> JSONResponse:
    GUEST_QUOTA_REJECTIONS.labels(exc.limit).inc()
    log.info("guest quota rejection", extra={"limit": exc.limit})
    # HTMX surfaces `detail` as a toast (static/app.js); API-style clients get the same JSON.
    return JSONResponse({"detail": exc.message, "limit": exc.limit}, status_code=429)


def _version() -> str:
    import os

    return os.environ.get("GIT_SHA", "dev")


app = create_app()
