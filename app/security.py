"""Single-admin authentication.

- Browser: POST /login with ADMIN_PASSWORD -> signed, HttpOnly, SameSite=Lax session cookie.
- API/automation: `Authorization: Bearer <ADMIN_PASSWORD>`.
- If ADMIN_PASSWORD is empty, auth is disabled (local dev only; production refuses to start).
- Guests (app/guest.py) get their own server-side session and are never treated as admin.
- CSRF: the cookie is SameSite=Lax, and OriginCheckMiddleware rejects state-changing requests
  whose Origin header names another host.
"""

import hmac
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Receive, Scope, Send

from app import guest as guest_mod
from app.config import get_settings
from app.db import get_session
from app.ratelimit import rate_limit

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
router = APIRouter(include_in_schema=False)


class NotAuthenticated(Exception):
    """Raised by auth dependencies; turned into 401 (API) or a redirect to /login (UI)."""

    def __init__(self, ui: bool, expired: bool = False) -> None:
        self.ui = ui
        self.expired = expired


def auth_enabled() -> bool:
    return bool(get_settings().admin_password.get_secret_value())


def _password_ok(candidate: str) -> bool:
    expected = get_settings().admin_password.get_secret_value()
    return hmac.compare_digest(candidate.encode(), expected.encode())


def is_authenticated(request: Request) -> bool:
    if not auth_enabled():
        return True
    if request.session.get("auth") is True:
        return True
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    return scheme.lower() == "bearer" and bool(token) and _password_ok(token)


def require_api_auth(request: Request) -> None:
    if not is_authenticated(request):
        raise NotAuthenticated(ui=False)


def require_ui_auth(request: Request) -> None:
    if not is_authenticated(request):
        raise NotAuthenticated(ui=True)


def not_authenticated_handler(request: Request, exc: NotAuthenticated) -> Response:
    if exc.ui:
        target = "/login?expired=1" if exc.expired else "/login"
        if request.headers.get("hx-request"):
            # HTMX follows HX-Redirect with a full page navigation.
            return Response(status_code=401, headers={"HX-Redirect": target})
        return RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)
    return Response(
        '{"detail":"Not authenticated"}',
        status_code=401,
        media_type="application/json",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _login_ctx(request: Request, error: str | None = None, guest_error: str | None = None) -> dict:
    s = get_settings()
    return {
        "error": error,
        "guest_error": guest_error,
        "guest_enabled": guest_mod.guest_enabled(),
        "guest_ttl": s.guest_session_ttl_minutes,
        "guest_limits": {
            "questions": s.guest_max_questions,
            "documents": s.guest_max_documents,
            "upload_mb": s.guest_max_upload_mb,
            "pages": s.guest_max_pages,
        },
        "expired": request.query_params.get("expired") == "1",
        "ended": request.query_params.get("ended") == "1",
    }


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request, "login.html", _login_ctx(request))


@router.post(
    "/login",
    response_class=HTMLResponse,
    dependencies=[Depends(rate_limit("login", "login_rate_limit"))],
)
def login(
    request: Request, password: str = Form(max_length=256), db: Session = Depends(get_session)
):
    if auth_enabled() and _password_ok(password):
        # Fresh session: drops any guest token (and ends that guest session server-side).
        guest_mod.end_session(db, request.session.get(guest_mod.SESSION_KEY))
        request.session.clear()
        request.session["auth"] = True
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request, "login.html", _login_ctx(request, "Wrong password."), status_code=401
    )


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_session)):
    guest_mod.end_session(db, request.session.get(guest_mod.SESSION_KEY))
    request.session.clear()
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


class OriginCheckMiddleware:
    """CSRF defence in depth for cookie-authenticated, state-changing requests.

    Browsers send an Origin header on cross-site POST/DELETE (fetch, XHR and form posts). If it
    names a different host than the request's Host header, the request is refused. Non-browser
    clients (curl, Bearer API calls) send no Origin and are unaffected.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS:
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            origin = headers.get("origin")
            if origin is not None and (
                origin == "null" or urlsplit(origin).netloc != headers.get("host")
            ):
                response = Response(
                    '{"detail":"Cross-site request refused."}',
                    status_code=403,
                    media_type="application/json",
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
