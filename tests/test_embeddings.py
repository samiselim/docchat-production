import math
import os

import pytest

from app.embeddings import EMBEDDING_DIM, FakeEmbedder


def _cos(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    )


def test_fake_embedder_is_deterministic_and_normalized():
    e = FakeEmbedder()
    a = e.embed_query("kubernetes pods")
    assert a == e.embed_query("kubernetes pods")
    assert len(a) == EMBEDDING_DIM
    assert math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-6)


def test_fake_embedder_similarity_ranks_related_text_higher():
    e = FakeEmbedder()
    q = e.embed_query("how does terraform manage state")
    related, unrelated = e.embed_documents(
        ["terraform keeps state in a state file", "bananas are yellow fruit"]
    )
    assert _cos(q, related) > _cos(q, unrelated)


@pytest.mark.skipif(os.environ.get("RUN_SLOW") != "1", reason="set RUN_SLOW=1 to load real model")
def test_fastembed_real_model():
    from app.embeddings import FastEmbedEmbedder

    e = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", os.environ.get("EMBEDDING_CACHE_DIR"))
    q = e.embed_query("What database stores the vectors?")
    docs = e.embed_documents(["Postgres with pgvector stores embeddings.", "The cat sat."])
    assert len(q) == EMBEDDING_DIM
    assert _cos(q, docs[0]) > _cos(q, docs[1])


def test_ingest_stores_embeddings(client, db_session, pdf_factory):
    from sqlalchemy import select

    from app.models import Chunk

    r = client.post(
        "/api/documents", files={"file": ("a.pdf", pdf_factory(["alpha beta"]), "application/pdf")}
    )
    assert r.status_code == 201
    doc_id = r.json()["id"]
    chunk = db_session.scalars(select(Chunk).where(Chunk.document_id == doc_id)).one()
    assert len(chunk.embedding) == EMBEDDING_DIM
