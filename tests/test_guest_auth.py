"""Guest authentication: feature flag, session lifecycle, admin separation, CSRF."""

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text

from app.config import Settings, get_settings
from app.guest import active_session, create_session, hash_token
from app.models import GuestSession


@pytest.fixture
def guest_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", True)


def start_guest(client):
    r = client.post("/guest/start", follow_redirects=False)
    assert r.status_code == 303, r.text
    return r


# ---------------------------------------------------------------- feature flag


def test_guest_mode_defaults_to_disabled(monkeypatch):
    monkeypatch.delenv("GUEST_MODE_ENABLED", raising=False)
    assert Settings(_env_file=None).guest_mode_enabled is False


def test_guest_mode_disabled(anon_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", False)
    assert anon_client.post("/guest/start", follow_redirects=False).status_code == 404
    assert anon_client.get("/guest/session").status_code == 404
    assert "Continue as Guest" not in anon_client.get("/login").text


def test_guest_cookie_ignored_when_mode_disabled(anon_client, db_session, monkeypatch, guest_mode):
    start_guest(anon_client)
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", False)
    assert anon_client.get("/", follow_redirects=False).status_code == 303
    token_rows = db_session.scalars(select(GuestSession)).all()
    assert len(token_rows) == 1  # data kept; access simply refused


def test_settings_validation():
    with pytest.raises(ValidationError, match="requires ADMIN_PASSWORD"):
        Settings(guest_mode_enabled=True, admin_password="")
    with pytest.raises(ValidationError):
        Settings(guest_session_ttl_minutes=1)
    with pytest.raises(ValidationError):
        Settings(guest_session_ttl_minutes=100000)


# ---------------------------------------------------------------- lifecycle


def test_start_creates_server_side_session(anon_client, db_session, guest_mode):
    assert "Continue as Guest" in anon_client.get("/login").text
    r = start_guest(anon_client)
    assert r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    status = anon_client.get("/guest/session").json()
    assert status["active"] is True and 29 * 60 < status["seconds_left"] <= 30 * 60
    rows = db_session.scalars(select(GuestSession)).all()
    assert len(rows) == 1 and len(rows[0].id) == 64 and rows[0].ip_hash != "testclient"


def test_token_is_stored_hashed(db_session, guest_mode):
    token, guest = create_session(db_session, "203.0.113.7")
    assert guest.id == hash_token(token) != token
    assert len(token) >= 43  # 256 bits, urlsafe
    assert active_session(db_session, token).id == guest.id
    assert active_session(db_session, "forged-token") is None


def test_expired_session_denied_immediately(anon_client, db_session, guest_mode):
    start_guest(anon_client)
    db_session.execute(text("UPDATE guest_sessions SET expires_at = now() - interval '1 second'"))
    db_session.commit()
    assert anon_client.get("/guest/session").status_code == 401


def test_end_session(anon_client, db_session, guest_mode):
    start_guest(anon_client)
    r = anon_client.post("/guest/end", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?ended=1"
    assert anon_client.get("/guest/session").status_code == 401
    # Ending a session denies access immediately and purges its row right away (cleanup job).
    assert db_session.scalars(select(GuestSession)).all() == []
    assert "Guest session ended" in anon_client.get("/login?ended=1").text


def test_restarting_rotates_token_and_ends_previous(anon_client, db_session, guest_mode):
    start_guest(anon_client)
    start_guest(anon_client)
    rows = db_session.scalars(select(GuestSession).order_by(GuestSession.created_at)).all()
    assert len(rows) == 2 and rows[0].id != rows[1].id
    assert rows[0].ended_at is not None and rows[1].ended_at is None


# ---------------------------------------------------------------- admin separation


def test_guest_cannot_use_admin_api(anon_client, guest_mode):
    start_guest(anon_client)
    assert anon_client.get("/api/documents").status_code == 401
    assert anon_client.post("/api/chat", json={"question": "x"}).status_code == 401


def test_admin_login_ends_guest_session(anon_client, db_session, guest_mode):
    start_guest(anon_client)
    r = anon_client.post("/login", data={"password": "test-password"}, follow_redirects=False)
    assert r.status_code == 303
    assert db_session.scalar(select(GuestSession.ended_at)) is not None
    assert anon_client.get("/api/documents").status_code == 200


def test_admin_flow_unchanged_with_guest_mode(client, guest_mode):
    assert client.get("/", follow_redirects=False).status_code == 200
    assert client.get("/api/documents").status_code == 200
    client.post("/logout", follow_redirects=False)
    assert client.get("/", follow_redirects=False).status_code == 303


# ---------------------------------------------------------------- CSRF


def test_cross_site_post_refused(anon_client, guest_mode):
    evil = {"Origin": "https://evil.example"}
    assert anon_client.post("/guest/start", headers=evil).status_code == 403
    assert anon_client.post("/login", data={"password": "x"}, headers=evil).status_code == 403
    assert (
        anon_client.post("/login", data={"password": "x"}, headers={"Origin": "null"}).status_code
        == 403
    )


def test_same_origin_post_allowed(anon_client, guest_mode):
    r = anon_client.post(
        "/guest/start", headers={"Origin": "http://testserver"}, follow_redirects=False
    )
    assert r.status_code == 303
