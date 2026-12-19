import json
import logging

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.observability import JsonFormatter, request_id_var
from app.ratelimit import SlidingWindowLimiter, parse_rate

# ---------------------------------------------------------------- auth


def test_api_requires_auth(anon_client):
    r = anon_client.get("/api/documents")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_api_bearer_token(anon_client):
    ok = anon_client.get("/api/documents", headers={"Authorization": "Bearer test-password"})
    assert ok.status_code == 200
    bad = anon_client.get("/api/documents", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401


def test_ui_redirects_to_login(anon_client):
    r = anon_client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_htmx_request_gets_hx_redirect(anon_client):
    r = anon_client.post("/ui/chat", data={"question": "x"}, headers={"HX-Request": "true"})
    assert r.status_code == 401 and r.headers["hx-redirect"] == "/login"


def test_wrong_password(anon_client):
    r = anon_client.post("/login", data={"password": "wrong"})
    assert r.status_code == 401 and "Wrong password" in r.text


def test_login_logout_cycle(client):
    assert client.get("/", follow_redirects=False).status_code == 200
    client.post("/logout", follow_redirects=False)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_login_is_rate_limited(anon_client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "login_rate_limit", "3/minute")
    codes = [anon_client.post("/login", data={"password": "x"}).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_ops_endpoints_are_public(anon_client):
    assert anon_client.get("/healthz").status_code == 200
    assert anon_client.get("/readyz").status_code == 200
    assert anon_client.get("/metrics").status_code == 200


# ---------------------------------------------------------------- rate limiting


def test_parse_rate():
    assert parse_rate("60/minute") == (60, 60)
    assert parse_rate("5 / second") == (5, 1)
    with pytest.raises(ValueError):
        parse_rate("lots")


def test_sliding_window_limiter():
    lim = SlidingWindowLimiter()
    assert [lim.hit("k", 2, 60)[0] for _ in range(3)] == [True, True, False]
    allowed, retry = lim.hit("k", 2, 60)
    assert not allowed and 1 <= retry <= 61
    assert lim.hit("other", 2, 60)[0]


def test_chat_rate_limit_returns_429(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "rate_limit", "2/minute")
    codes = [client.post("/api/chat", json={"question": "q"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# ---------------------------------------------------------------- limits, headers, readiness


def test_oversized_body_rejected_early(client):
    r = client.post(
        "/api/documents",
        content=b"x",
        headers={"content-length": str(50 * 1024 * 1024), "content-type": "application/pdf"},
    )
    assert r.status_code == 413


def test_security_headers_and_request_id(client):
    r = client.get("/healthz", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/healthz").headers["x-request-id"]


def test_readyz_reports_migration_state(client):
    body = client.get("/readyz").json()
    assert body["database"] is True
    assert body["migration"]["current"] == body["migration"]["expected"]


def test_readyz_fails_when_schema_behind(client, monkeypatch):
    monkeypatch.setattr("app.db.migration_current", lambda: "0001")
    r = client.get("/readyz")
    assert r.status_code == 503 and r.json()["migration"]["state"] == "behind"


def test_readyz_fails_when_never_migrated(client, monkeypatch):
    monkeypatch.setattr("app.db.migration_current", lambda: None)
    assert client.get("/readyz").status_code == 503


def test_readyz_ok_when_schema_ahead_after_rollback(client, monkeypatch):
    monkeypatch.setattr("app.db.migration_current", lambda: "9999_from_newer_release")
    r = client.get("/readyz")
    assert r.status_code == 200 and r.json()["migration"]["state"] == "ahead"


def test_metrics_exposed(client, pdf_factory):
    client.post(
        "/api/documents", files={"file": ("m.pdf", pdf_factory(["metrics"]), "application/pdf")}
    )
    client.post("/api/chat", json={"question": "metrics"})
    text = client.get("/metrics").text
    assert 'http_requests_total{method="POST",route="/api/chat",status="200"}' in text
    assert "http_request_duration_seconds_bucket" in text
    assert "llm_tokens_total" in text and "llm_request_duration_seconds" in text
    assert "documents_ingested_total" in text


# ---------------------------------------------------------------- config & logging


def test_production_requires_secrets():
    with pytest.raises(ValidationError, match="ADMIN_PASSWORD"):
        Settings(environment="production", admin_password="", session_secret="x" * 40)
    with pytest.raises(ValidationError, match="SESSION_SECRET"):
        Settings(environment="production", admin_password="a" * 16, session_secret="short")
    Settings(environment="production", admin_password="a" * 16, session_secret="s" * 40)


def test_json_log_formatter_includes_extras_and_request_id():
    token = request_id_var.set("rid-1")
    try:
        record = logging.makeLogRecord(
            {"name": "t", "levelname": "INFO", "msg": "hello", "document_id": 7}
        )
        out = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert out["msg"] == "hello" and out["document_id"] == 7 and out["request_id"] == "rid-1"
    assert out["level"] == "info" and "ts" in out
