"""Upload failure handling with realistic files (see tests/pdf_samples.py).

Every expected failure returns a clear 4xx whose message names the actual limit; a 500 must only
ever mean a real bug. Guest uploads that are not indexed never count against the upload quota.
"""

import html
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.ingest import InvalidDocument, read_pdf
from app.main import create_app
from tests.pdf_samples import MB, complex_page_pdf, image_only_pdf, many_pages_pdf, pad_to

PDF = "application/pdf"


def upload(c, data: bytes, name: str = "doc.pdf"):
    return c.post("/ui/upload", files={"file": (name, data, PDF)})


@pytest.fixture(scope="module")
def complex_pdf() -> bytes:
    return complex_page_pdf()  # ~2 MB: also exercises Starlette spooling the upload to /tmp


@pytest.fixture(scope="module")
def five_mb_pdf() -> bytes:
    # Same shape as the production failure: ~5 MB, one drawing page pypdf cannot parse.
    return pad_to(complex_page_pdf(), int(4.85 * MB))


@pytest.fixture
def guest_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", True)


@pytest.fixture
def guest(db_session, guest_mode):
    with TestClient(create_app()) as c:
        assert c.post("/guest/start", follow_redirects=False).status_code == 303
        yield c


def uploads_left(c) -> int:
    return c.get("/guest/session").json()["uploads_remaining"]


# ------------------------------------------------------------------ the production bug
def test_complex_page_is_skipped_and_reported_not_500(client, complex_pdf):
    assert len(complex_pdf) > MB
    r = upload(client, complex_pdf, "garage.pdf")
    assert r.status_code == 200, r.text
    assert "Indexed garage.pdf: 3 pages." in r.text
    assert "Page 2 was skipped: too complex to extract text from" in r.text


def test_5mb_pdf_with_complex_page_admin(client, five_mb_pdf):
    assert 4.5 * MB < len(five_mb_pdf) < 5 * MB
    r = upload(client, five_mb_pdf, "code.pdf")
    assert r.status_code == 200, r.text
    assert "Indexed code.pdf: 4 pages." in r.text and "Page 2 was skipped" in r.text


def test_5mb_pdf_with_complex_page_guest(guest, five_mb_pdf):
    r = upload(guest, five_mb_pdf, "code.pdf")
    assert r.status_code == 200, r.text
    assert "Page 2 was skipped" in r.text
    assert uploads_left(guest) == 1


def test_api_reports_skipped_pages(client, complex_pdf):
    r = client.post("/api/documents", files={"file": ("g.pdf", complex_pdf, PDF)})
    assert r.status_code == 201, r.text
    assert r.json()["skipped_pages"] == [2] and r.json()["num_pages"] == 3


# ------------------------------------------------------------------ expected 4xx failures
def test_too_large_admin(client):
    big = pad_to(complex_page_pdf(lines=10), int(10.4 * MB))
    r = upload(client, big)
    assert r.status_code == 413
    assert "the upload limit is 10 MB" in r.text and "This file is 10." in r.text


def test_too_large_guest_is_refunded(guest):
    big = pad_to(complex_page_pdf(lines=10), int(5.3 * MB))
    r = upload(guest, big)
    assert r.status_code == 413 and "the upload limit is 5 MB" in r.text
    assert r.headers["content-type"].startswith("text/html")  # swapped into the panel by app.js
    assert uploads_left(guest) == 2


def test_page_limit_guest_checked_before_extraction(guest, monkeypatch):
    def no_extraction(*a, **k):
        raise AssertionError("text must not be extracted from an over-limit PDF")

    monkeypatch.setattr("pypdf._page.PageObject.extract_text", no_extraction)
    r = upload(guest, many_pages_pdf(25))
    assert r.status_code == 422
    assert "This PDF has 25 pages; the limit is 20 pages." in r.text
    assert uploads_left(guest) == 2


def test_page_limit_admin(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_pages", 20)
    r = upload(client, many_pages_pdf(21))
    assert r.status_code == 422 and "has 21 pages; the limit is 20 pages" in r.text


def test_scanned_pdf_guest_is_refunded(guest):
    r = upload(guest, image_only_pdf(), "scan.pdf")
    assert r.status_code == 422
    text = html.unescape(r.text)
    assert "couldn't read any text from this PDF" in text and "scanned or image-only" in text
    assert uploads_left(guest) == 2


def test_scanned_pdf_api(client):
    r = client.post("/api/documents", files={"file": ("scan.pdf", image_only_pdf(), PDF)})
    assert r.status_code == 422 and "scanned or image-only" in r.json()["detail"]


def test_all_pages_failing_guest_is_refunded(guest):
    only_drawing = complex_page_pdf(text_pages=("x",), complex_index=0)
    r = upload(guest, only_drawing)
    assert r.status_code == 422
    assert "couldn't read text from any page" in html.unescape(r.text)
    assert uploads_left(guest) == 2


def test_too_much_text_guest(guest, monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_max_chunks", 1)
    r = upload(guest, many_pages_pdf(3))
    assert r.status_code == 422
    assert "too much text to index (3 text sections; the limit is 1)" in r.text
    assert uploads_left(guest) == 2


def test_not_a_pdf(client):
    r = client.post("/ui/upload", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 415 and "Only PDF files (.pdf) can be uploaded." in r.text


def test_damaged_pdf(client):
    r = upload(client, b"%PDF-1.7\n" + b"\x00garbage" * 100)
    assert r.status_code == 422 and "could not be read" in r.text


def test_guest_upload_quota_is_429_with_limit(guest, pdf_factory):
    assert upload(guest, pdf_factory(["one"]), "a.pdf").status_code == 200
    assert upload(guest, pdf_factory(["two"]), "b.pdf").status_code == 200
    r = upload(guest, pdf_factory(["three"]), "c.pdf")
    assert r.status_code == 429
    assert r.json()["detail"] == "You have used all 2 document uploads for this guest session."


def test_extraction_time_budget():
    with pytest.raises(InvalidDocument, match="took too long to process"):
        read_pdf(many_pages_pdf(3), time_budget_s=1e-9)


# ------------------------------------------------------------------ opt-in: the real file
REAL_PDF = os.environ.get("DOCCHAT_REAL_PDF")


@pytest.mark.skipif(not REAL_PDF, reason="set DOCCHAT_REAL_PDF=/path/to/file.pdf to run")
def test_real_failing_pdf_admin_and_guest(client, guest_mode):
    data = Path(REAL_PDF).read_bytes()
    r = upload(client, data, "real.pdf")
    assert r.status_code == 200, r.text
    assert "was skipped" in r.text  # the drawing page(s) pypdf cannot parse
    with TestClient(create_app()) as g:
        g.post("/guest/start", follow_redirects=False)
        r = upload(g, data, "real.pdf")
        assert r.status_code == 422 and "the limit is 20 pages" in r.text
        assert uploads_left(g) == 2
