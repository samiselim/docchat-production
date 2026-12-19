from app.access import ADMIN
from app.retrieval import search


def _upload(client, pdf, name):
    r = client.post("/api/documents", files={"file": (name, pdf, "application/pdf")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_search_ranks_relevant_chunk_first(client, db_session, pdf_factory):
    _upload(
        client,
        pdf_factory(
            [
                "Terraform stores infrastructure state in a remote backend.",
                "Bananas and apples are fruit sold at the market.",
                "Prometheus scrapes metrics endpoints every fifteen seconds.",
            ]
        ),
        "mixed.pdf",
    )
    hits = search(db_session, "Where does terraform store state?", top_k=3, principal=ADMIN)
    assert hits[0].page == 1
    assert "Terraform" in hits[0].content
    assert hits[0].filename == "mixed.pdf"
    assert hits == sorted(hits, key=lambda h: h.score, reverse=True)


def test_search_top_k_and_document_scope(client, db_session, pdf_factory):
    a = _upload(client, pdf_factory(["grafana dashboards"] * 4), "a.pdf")
    b = _upload(client, pdf_factory(["grafana alerts"]), "b.pdf")
    assert len(search(db_session, "grafana", top_k=2, principal=ADMIN)) == 2
    scoped = search(db_session, "grafana", top_k=10, document_ids=[b], principal=ADMIN)
    assert {h.document_id for h in scoped} == {b}
    assert a != b


def test_search_min_score_filters_noise(client, db_session, pdf_factory):
    _upload(client, pdf_factory(["kubernetes pods"]), "k.pdf")
    assert search(db_session, "zebra savanna", top_k=5, min_score=0.5, principal=ADMIN) == []


def test_search_endpoint(client, pdf_factory):
    _upload(client, pdf_factory(["pgvector enables similarity search in postgres"]), "p.pdf")
    r = client.post("/api/search", json={"query": "similarity search postgres", "top_k": 1})
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 1 and body[0]["page"] == 1 and body[0]["score"] > 0.2
    assert client.post("/api/search", json={"query": ""}).status_code == 422
