def _upload(client, data: bytes, name="doc.pdf", ctype="application/pdf"):
    return client.post("/api/documents", files={"file": (name, data, ctype)})


def test_upload_list_delete(client, pdf_factory):
    pdf = pdf_factory(["Kubernetes schedules pods onto nodes.", "Terraform manages state."])
    r = _upload(client, pdf)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["num_pages"] == 2
    assert body["num_chunks"] == 2

    docs = client.get("/api/documents").json()
    assert [d["id"] for d in docs] == [body["id"]]
    assert docs[0]["num_chunks"] == 2

    assert client.delete(f"/api/documents/{body['id']}").status_code == 204
    assert client.get("/api/documents").json() == []
    assert client.delete(f"/api/documents/{body['id']}").status_code == 404


def test_duplicate_upload_is_deduplicated(client, pdf_factory):
    pdf = pdf_factory(["same content"])
    a = _upload(client, pdf).json()
    b = _upload(client, pdf).json()
    assert a["id"] == b["id"]
    assert len(client.get("/api/documents").json()) == 1


def test_rejects_wrong_type(client):
    r = _upload(client, b"hello", name="notes.txt", ctype="text/plain")
    assert r.status_code == 415


def test_rejects_fake_pdf(client):
    r = _upload(client, b"MZ\x90\x00 not a pdf", name="evil.pdf")
    assert r.status_code == 422


def test_rejects_oversize(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    r = _upload(client, b"%PDF-" + b"0" * (1024 * 1024 + 10))
    assert r.status_code == 413


def test_rejects_pdf_without_text(client, pdf_factory):
    r = _upload(client, pdf_factory([""]))
    assert r.status_code == 422
    assert "scanned or image-only" in r.json()["detail"]
