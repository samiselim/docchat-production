"""Data isolation: guest <-> guest, guest <-> admin, retrieval and RAG context, authorization."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.access import ADMIN, Principal
from app.config import get_settings
from app.embeddings import get_embedder
from app.llm import LLMResponse
from app.main import create_app
from app.models import Chunk, Document, GuestSession
from app.retrieval import search


@pytest.fixture
def guest_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "guest_mode_enabled", True)


@pytest.fixture
def new_guest(db_session, guest_mode):
    clients = []

    def make():
        c = TestClient(create_app())
        c.__enter__()
        assert c.post("/guest/start", follow_redirects=False).status_code == 303
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)


class CapturingLLM:
    provider, model = "fake", "fake-1"

    def __init__(self):
        self.prompts = []

    def generate(self, system, prompt, max_tokens=1024):
        self.prompts.append(prompt)
        return LLMResponse("answer [S1]", self.provider, self.model, 10, 2, 0.01)


@pytest.fixture
def llm(monkeypatch):
    fake = CapturingLLM()
    monkeypatch.setattr("app.rag.get_llm", lambda: fake)
    return fake


def ui_upload(client, pdf, name="doc.pdf"):
    r = client.post("/ui/upload", files={"file": (name, pdf, "application/pdf")})
    assert r.status_code == 200, r.text
    return r


def doc_ids(db, **filters):
    """IDs of private documents (the shared demo, created at startup, is excluded)."""
    stmt = select(Document.id).where(Document.owner_type != "demo")
    for k, v in filters.items():
        stmt = stmt.where(getattr(Document, k) == v)
    return list(db.scalars(stmt))


def test_guest_sees_only_own_documents(new_guest, client, db_session, pdf_factory):
    a, b = new_guest(), new_guest()
    ui_upload(client, pdf_factory(["admin secret roadmap"]), "admin.pdf")
    ui_upload(a, pdf_factory(["alpha guest notes"]), "a.pdf")
    ui_upload(b, pdf_factory(["bravo guest notes"]), "b.pdf")

    assert "a.pdf" in a.get("/").text
    page_a = a.get("/ui/documents").text
    assert "a.pdf" in page_a and "b.pdf" not in page_a and "admin.pdf" not in page_a
    page_b = b.get("/").text
    assert "b.pdf" in page_b and "a.pdf" not in page_b and "admin.pdf" not in page_b
    # Admin workspace and API stay admin-only (guest uploads are not admin data).
    assert [d["filename"] for d in client.get("/api/documents").json()] == ["admin.pdf"]
    assert "a.pdf" not in client.get("/").text


def test_same_file_is_not_deduplicated_across_owners(new_guest, client, db_session, pdf_factory):
    pdf = pdf_factory(["identical content everywhere"])
    ui_upload(client, pdf, "shared.pdf")
    g = new_guest()
    r = ui_upload(g, pdf, "shared.pdf")
    assert "Indexed shared.pdf" in r.text  # own copy, not "already uploaded"
    assert len(doc_ids(db_session)) == 2


def test_guest_cannot_delete_foreign_documents(new_guest, client, db_session, pdf_factory):
    a, b = new_guest(), new_guest()
    ui_upload(client, pdf_factory(["admin doc"]), "admin.pdf")
    ui_upload(a, pdf_factory(["alpha doc"]), "a.pdf")
    admin_id = doc_ids(db_session, owner_type="admin")[0]
    a_id = doc_ids(db_session, owner_type="guest")[0]
    assert b.delete(f"/ui/documents/{a_id}").status_code == 404
    assert b.delete(f"/ui/documents/{admin_id}").status_code == 404
    assert b.delete("/ui/documents/999999").status_code == 404  # same answer: no oracle
    assert len(doc_ids(db_session)) == 2
    assert a.delete(f"/ui/documents/{a_id}").status_code == 200  # owner can
    assert doc_ids(db_session) == [admin_id]


def test_admin_cannot_delete_guest_documents_via_api(new_guest, client, db_session, pdf_factory):
    g = new_guest()
    ui_upload(g, pdf_factory(["guest doc"]))
    gid = doc_ids(db_session, owner_type="guest")[0]
    assert client.delete(f"/api/documents/{gid}").status_code == 404


def test_rag_context_contains_only_own_chunks(new_guest, client, db_session, pdf_factory, llm):
    a, b = new_guest(), new_guest()
    ui_upload(client, pdf_factory(["kubernetes admin confidential salary table"]), "admin.pdf")
    ui_upload(a, pdf_factory(["kubernetes alpha schedules pods"]), "a.pdf")
    ui_upload(b, pdf_factory(["kubernetes bravo private diary"]), "b.pdf")

    r = a.post("/ui/chat", data={"question": "kubernetes"})
    assert r.status_code == 200 and "a.pdf" in r.text
    prompt = llm.prompts[-1]
    assert "alpha" in prompt
    assert "bravo" not in prompt and "salary" not in prompt and "admin.pdf" not in prompt

    client.post("/api/chat", json={"question": "kubernetes"})
    assert "alpha" not in llm.prompts[-1] and "bravo" not in llm.prompts[-1]


def test_guest_question_on_foreign_content_finds_nothing(new_guest, client, pdf_factory, llm):
    ui_upload(client, pdf_factory(["terraform state lives in the admin bucket"]), "admin.pdf")
    g = new_guest()
    r = g.post("/ui/chat", data={"question": "where does terraform state live"})
    assert "couldn" in r.text  # NO_CONTEXT_ANSWER
    assert llm.prompts == []  # nothing retrieved => LLM never called


def test_filtered_retrieval_with_many_foreign_neighbours(db_session, guest_mode):
    """A guest's single chunk is found even when the admin owns 300 closer neighbours.

    Isolation comes from the WHERE clause. (Whether Postgres uses the HNSW index or the
    document_id index here is a planner decision; hnsw.iterative_scan covers the HNSW case.)
    """
    emb = get_embedder()
    db_session.add(
        GuestSession(id="g" * 64, ip_hash="h", expires_at=text("now() + interval '1 hour'"))
    )
    admin_doc = Document(filename="admin.pdf", sha256="1" * 64, size_bytes=1, num_pages=1)
    vec = emb.embed_documents(["kubernetes pods kubernetes pods"])[0]
    admin_doc.chunks = [
        Chunk(ordinal=i, page=1, content=f"kubernetes pods {i}", embedding=vec) for i in range(300)
    ]
    guest_doc = Document(
        filename="mine.pdf",
        sha256="2" * 64,
        size_bytes=1,
        num_pages=1,
        owner_type="guest",
        guest_session_id="g" * 64,
    )
    guest_doc.chunks = [
        Chunk(ordinal=0, page=1, content="pods", embedding=emb.embed_documents(["kubernetes"])[0])
    ]
    db_session.add_all([admin_doc, guest_doc])
    db_session.commit()

    hits = search(db_session, "kubernetes pods", top_k=5, principal=Principal("guest", "g" * 64))
    assert [h.filename for h in hits] == ["mine.pdf"]
    admin_hits = search(db_session, "kubernetes pods", top_k=5, principal=ADMIN)
    assert {h.filename for h in admin_hits} == {"admin.pdf"}


def test_expired_guest_is_redirected(new_guest, db_session):
    g = new_guest()
    db_session.execute(text("UPDATE guest_sessions SET expires_at = now() - interval '1 second'"))
    db_session.commit()
    r = g.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?expired=1"
    r = g.post("/ui/chat", data={"question": "x"}, headers={"HX-Request": "true"})
    assert r.status_code == 401  # cookie token already dropped => plain re-login
    assert "has expired" in g.get("/login?expired=1").text


def test_guest_principal_cannot_reach_admin_api(new_guest):
    g = new_guest()
    for method, path in [
        ("get", "/api/documents"),
        ("post", "/api/search"),
        ("delete", "/api/documents/1"),
    ]:
        assert getattr(g, method)(path).status_code == 401
