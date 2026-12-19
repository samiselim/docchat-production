"""Single-admin authentication.

- Browser: POST /login with ADMIN_PASSWORD -> signed, HttpOnly, SameSite=Lax session cookie.
- API/automation: `Authorization: Bearer <ADMIN_PASSWORD>`.
- If ADMIN_PASSWORD is empty, auth is disabled (local dev only; production refuses to start).
"""

import hmac
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from app.ratelimit import rate_limit

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
router = APIRouter(include_in_schema=False)


class NotAuthenticated(Exception):
    """Raised by auth dependencies; turned into 401 (API) or a redirect to /login (UI)."""

    def __init__(self, ui: bool) -> None:
        self.ui = ui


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
        if request.headers.get("hx-request"):
            # HTMX follows HX-Redirect with a full page navigation.
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return Response(
        '{"detail":"Not authenticated"}',
        status_code=401,
        media_type="application/json",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request, "login.html", {"error": None})


@router.post(
    "/login",
    response_class=HTMLResponse,
    dependencies=[Depends(rate_limit("login", "login_rate_limit"))],
)
def login(request: Request, password: str = Form(max_length=256)):
    if auth_enabled() and _password_ok(password):
        request.session.clear()
        request.session["auth"] = True
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request, "login.html", {"error": "Wrong password."}, status_code=401
    )


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
