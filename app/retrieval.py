"""Vector similarity search over chunk embeddings (pgvector cosine distance, HNSW index)."""

import logging
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.access import Principal, readable
from app.embeddings import get_embedder
from app.models import Chunk, Document
from app.observability import RETRIEVAL_LATENCY

log = logging.getLogger(__name__)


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
    *,
    principal: Principal,
) -> list[RetrievedChunk]:
    """Return the top_k chunks most similar to `query` among documents `principal` may read."""
    with RETRIEVAL_LATENCY.time():
        return _search(session, query, top_k, document_ids, min_score, principal)


def _enable_filtered_ann(session: Session) -> None:
    """Let the HNSW scan keep going until enough rows pass the ownership filter.

    Without this, pgvector returns the top `ef_search` neighbours and *then* filters, which can
    starve a small scope (one guest's document) when other owners have many similar chunks.
    Isolation never depends on this setting: the WHERE clause below always applies.
    """
    try:
        with session.begin_nested():
            session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    except DBAPIError:  # pgvector < 0.8: fall back to the default scan
        log.warning("hnsw.iterative_scan unavailable; filtered recall may be lower")


def _search(session, query, top_k, document_ids, min_score, principal) -> list[RetrievedChunk]:
    qvec = get_embedder().embed_query(query)
    distance = Chunk.embedding.cosine_distance(qvec).label("distance")
    _enable_filtered_ann(session)
    stmt = (
        select(Chunk.id, Chunk.document_id, Document.filename, Chunk.page, Chunk.content, distance)
        .join(Document, Document.id == Chunk.document_id)
        .where(readable(principal))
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
    # relaxed_order may return near-neighbours slightly out of order; restore strict ranking.
    results.sort(key=lambda r: r.score, reverse=True)
    return [r for r in results if r.score >= min_score]
