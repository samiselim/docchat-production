"""Vector similarity search over chunk embeddings (pgvector cosine distance, HNSW index)."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.embeddings import get_embedder
from app.models import Chunk, Document
from app.observability import RETRIEVAL_LATENCY


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: int
    document_id: int
    filename: str
    page: int
    content: str
    score: float  # cosine similarity in [-1, 1]; higher is more relevant


def search(
    session: Session,
    query: str,
    top_k: int = 5,
    document_ids: list[int] | None = None,
    min_score: float = 0.0,
) -> list[RetrievedChunk]:
    """Return the top_k chunks most similar to `query`, optionally scoped to some documents."""
    with RETRIEVAL_LATENCY.time():
        return _search(session, query, top_k, document_ids, min_score)


def _search(session, query, top_k, document_ids, min_score) -> list[RetrievedChunk]:
    qvec = get_embedder().embed_query(query)
    distance = Chunk.embedding.cosine_distance(qvec).label("distance")
    stmt = (
        select(Chunk.id, Chunk.document_id, Document.filename, Chunk.page, Chunk.content, distance)
        .join(Document, Document.id == Chunk.document_id)
        .order_by(distance)
        .limit(top_k)
    )
    if document_ids:
        stmt = stmt.where(Chunk.document_id.in_(document_ids))
    results = [
        RetrievedChunk(
            chunk_id=r.id,
            document_id=r.document_id,
            filename=r.filename,
            page=r.page,
            content=r.content,
            score=1.0 - float(r.distance),
        )
        for r in session.execute(stmt)
    ]
    return [r for r in results if r.score >= min_score]
