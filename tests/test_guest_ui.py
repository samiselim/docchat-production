"""Server-rendered guest experience (HTMX fragments, no JS test runner in this repo)."""

import json
import re

import pytest

from app.config import get_settings
from app.demo import SUGGESTED_QUESTIONS


@pytest.fixture
def guest_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", True)


@pytest.fixture
def guest(anon_client, guest_mode):
    assert anon_client.post("/guest/start", follow_redirects=False).status_code == 303
    return anon_client


def test_login_offers_both_options_with_limits_and_privacy(anon_client, guest_mode):
    html = anon_client.get("/login").text
    assert "Continue as Guest" in html and "Sign In" in html
    assert "No registration required" in html
    assert "10 questions per session" in html and "2 PDF uploads (max 5 MB" in html
    assert "Session lasts 30 minutes" in html
    assert "Privacy notice" in html and "confidential" in html and "backups" in html


def test_login_without_guest_mode_is_unchanged(anon_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", False)
    html = anon_client.get("/login").text
    assert "Continue as Guest" not in html and "Privacy notice" not in html
    assert "Sign In" in html and 'name="password"' in html


def test_guest_workspace_indicators(guest):
    html = guest.get("/").text
    assert "Guest Mode" in html
    assert "<strong>10</strong> of 10 questions remaining" in html
    assert "<strong>2</strong> of 2 uploads remaining" in html
    assert re.search(r'data-expires-in="1[78]\d\d"', html)  # ~30 minutes, in seconds
    assert "End Session" in html and "Try Sample Document" in html
    assert "Privacy notice" in html
    assert "max 5 MB" in html  # guest upload cap shown, not the admin's
    assert "Log out" not in html


def test_admin_workspace_has_no_guest_elements(client, guest_mode):
    html = client.get("/").text
    for marker in (
        "Guest Mode",
        "End Session",
        "Try Sample Document",
        "Privacy notice",
        "guest-status",
    ):
        assert marker not in html
    assert "Log out" in html


def test_chat_response_updates_status_out_of_band(guest, pdf_factory):
    guest.post(
        "/ui/upload", files={"file": ("k.pdf", pdf_factory(["kubernetes pods"]), "application/pdf")}
    )
    html = guest.post("/ui/chat", data={"question": "kubernetes pods"}).text
    assert 'id="guest-status"' in html and 'hx-swap-oob="true"' in html
    assert "<strong>9</strong> of 10 questions remaining" in html
    assert "<strong>1</strong> of 2 uploads remaining" in html


def test_upload_response_updates_status_out_of_band(guest, pdf_factory):
    html = guest.post(
        "/ui/upload", files={"file": ("k.pdf", pdf_factory(["text"]), "application/pdf")}
    ).text
    assert "Indexed k.pdf" in html and 'hx-swap-oob="true"' in html
    assert "<strong>1</strong> of 2 uploads remaining" in html


def test_sample_document_and_suggested_questions(guest):
    assert "Try asking about the sample document" not in guest.get("/").text
    guest.post("/guest/demo")
    html = guest.get("/").text
    assert "Try Sample Document" not in html  # already enabled
    assert "Introduction to Kubernetes and DevOps.pdf" in html and "read-only" in html
    vals = re.findall(r"hx-vals='([^']*)'", html)
    assert [json.loads(v)["question"] for v in vals] == SUGGESTED_QUESTIONS


def test_arabic_and_markup_render_safely(guest, pdf_factory):
    q = "اشرح هذا المستند <b>بالعربية</b>"
    html = guest.post("/ui/chat", data={"question": q}).text
    assert 'dir="auto"' in html
    assert "<b>" not in html and "&lt;b&gt;" in html


def test_limit_reached_message_is_friendly_json_for_toast(guest, pdf_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_max_questions", 1)
    guest.post("/ui/chat", data={"question": "a"})
    r = guest.post("/ui/chat", data={"question": "b"}, headers={"HX-Request": "true"})
    assert r.status_code == 429 and "used all 1 questions" in r.json()["detail"]


def test_ended_and_expired_messages(anon_client, guest_mode):
    assert "Your uploads have been deleted" in anon_client.get("/login?ended=1").text
    assert "has expired" in anon_client.get("/login?expired=1").text


def test_static_countdown_script_present(anon_client):
    js = anon_client.get("/static/app.js").text
    assert "data-expires-in" in js and "/login?expired=1" in js
