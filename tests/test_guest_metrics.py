"""Guest metrics: present, correctly labelled, and free of sensitive/high-cardinality values."""

import re

import pytest
from sqlalchemy import select, text

from app.cleanup import cleanup_expired
from app.config import get_settings
from app.models import GuestSession


@pytest.fixture
def guest_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", True)


def metric(body: str, name: str, labels: str = "") -> float:
    pattern = rf"^{re.escape(name)}{re.escape(labels)} ([0-9.e+]+)$"
    m = re.search(pattern, body, re.M)
    return float(m.group(1)) if m else 0.0


def scrape(client) -> str:
    return client.get("/metrics").text


def test_guest_lifecycle_metrics(anon_client, db_session, pdf_factory, guest_mode, monkeypatch):
    before = scrape(anon_client)
    anon_client.post("/guest/start")
    anon_client.post("/guest/demo")
    anon_client.post(
        "/ui/upload", files={"file": ("a.pdf", pdf_factory(["pods"]), "application/pdf")}
    )
    anon_client.post("/ui/upload", files={"file": ("bad.pdf", b"nope", "application/pdf")})
    anon_client.post("/ui/chat", data={"question": "pods"})
    monkeypatch.setattr(get_settings(), "guest_max_questions", 1)
    anon_client.post("/ui/chat", data={"question": "again"})
    after = scrape(anon_client)

    def delta(name, labels=""):
        return metric(after, name, labels) - metric(before, name, labels)

    assert delta("guest_sessions_created_total") == 1
    assert delta("guest_demo_activations_total") == 1
    assert delta("guest_uploads_total", '{result="indexed"}') == 1
    assert delta("guest_uploads_total", '{result="rejected"}') == 1
    assert delta("guest_questions_total", '{demo="yes"}') == 1
    assert delta("guest_quota_rejections_total", '{limit="session_questions"}') == 1
    assert delta("guest_llm_tokens_total", '{direction="input"}') > 0
    assert metric(after, "guest_sessions_active") >= 1

    anon_client.post("/guest/end")
    assert metric(scrape(anon_client), "guest_sessions_ended_total", '{reason="logout"}') >= 1


def test_cleanup_metrics(anon_client, db_session, guest_mode):
    anon_client.post("/guest/start")
    db_session.execute(text("UPDATE guest_sessions SET expires_at = now() - interval '1 minute'"))
    db_session.commit()
    before = scrape(anon_client)
    cleanup_expired()
    after = scrape(anon_client)
    assert metric(after, "guest_cleanup_runs_total", '{result="success"}') == (
        metric(before, "guest_cleanup_runs_total", '{result="success"}') + 1
    )
    assert metric(after, "guest_sessions_ended_total", '{reason="expired"}') == (
        metric(before, "guest_sessions_ended_total", '{reason="expired"}') + 1
    )
    assert metric(after, "guest_cleanup_deleted_total", '{kind="sessions"}') >= 1


def test_metrics_contain_no_sensitive_values(anon_client, db_session, pdf_factory, guest_mode):
    anon_client.post("/guest/start")
    secret_name = "TopSecretFileName.pdf"
    anon_client.post(
        "/ui/upload", files={"file": (secret_name, pdf_factory(["classified"]), "application/pdf")}
    )
    anon_client.post("/ui/chat", data={"question": "what is the launch code"})
    body = scrape(anon_client)
    session_id = db_session.scalar(select(GuestSession.id))
    ip_hash = db_session.scalar(select(GuestSession.ip_hash))
    for value in (session_id, ip_hash, secret_name, "classified", "launch code", "testclient"):
        assert value not in body
    guest_lines = [line for line in body.splitlines() if line.startswith("guest_")]
    allowed = {"limit", "result", "reason", "kind", "direction", "demo"}
    for line in guest_lines:
        for label in re.findall(r"(\w+)=\"", line):
            assert label in allowed, line
