from app.llm import LLMRateLimitError


def test_index_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "htmx.min.js" in r.text and "No documents yet" in r.text


def test_static_assets(client):
    assert client.get("/static/htmx.min.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_ui_upload_list_delete(client, pdf_factory):
    r = client.post(
        "/ui/upload", files={"file": ("x.pdf", pdf_factory(["hello"]), "application/pdf")}
    )
    assert r.status_code == 200 and "Indexed x.pdf" in r.text
    r = client.post(
        "/ui/upload", files={"file": ("x.pdf", pdf_factory(["hello"]), "application/pdf")}
    )
    assert "already uploaded" in r.text
    doc_id = client.get("/api/documents").json()[0]["id"]
    r = client.delete(f"/ui/documents/{doc_id}")
    assert "No documents yet" in r.text


def test_ui_upload_error_renders_inline(client):
    r = client.post("/ui/upload", files={"file": ("x.txt", b"hi", "text/plain")})
    # Real 4xx status; the HTML fragment is still swapped in by static/app.js (htmx:beforeSwap).
    assert r.status_code == 415 and "flash error" in r.text
    assert r.headers["content-type"].startswith("text/html")


def test_ui_chat_renders_answer_and_sources(client, pdf_factory):
    client.post(
        "/ui/upload",
        files={"file": ("k.pdf", pdf_factory(["kubernetes runs pods"]), "application/pdf")},
    )
    r = client.post("/ui/chat", data={"question": "what runs pods?"})
    assert r.status_code == 200
    assert "what runs pods?" in r.text and "k.pdf" in r.text and "page 1" in r.text


def test_ui_chat_escapes_html(client):
    r = client.post("/ui/chat", data={"question": "<script>alert(1)</script>"})
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_ui_chat_rate_limit_message(client, pdf_factory, monkeypatch):
    class Limited:
        provider, model = "x", "y"

        def generate(self, *a, **k):
            raise LLMRateLimitError()

    monkeypatch.setattr("app.rag.get_llm", lambda: Limited())
    client.post(
        "/ui/upload",
        files={"file": ("k.pdf", pdf_factory(["kubernetes runs pods"]), "application/pdf")},
    )
    r = client.post("/ui/chat", data={"question": "kubernetes pods"})
    assert "rate-limiting" in r.text
