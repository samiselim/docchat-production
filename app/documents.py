"""Document ingestion service: validate -> extract -> chunk -> persist."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.embeddings import get_embedder
from app.ingest import InvalidDocument, chunk_pages, extract_pages, sha256
from app.models import Chunk, Document

log = logging.getLogger(__name__)


def ingest_pdf(session: Session, filename: str, data: bytes) -> tuple[Document, bool]:
    """Ingest a PDF. Returns (document, created). Identical files are de-duplicated by hash."""
    settings = get_settings()
    digest = sha256(data)
    existing = session.scalar(select(Document).where(Document.sha256 == digest))
    if existing:
        return existing, False

    pages = extract_pages(data)
    if len(pages) > settings.max_pages:
        raise InvalidDocument(f"PDF has {len(pages)} pages; the limit is {settings.max_pages}.")
    text_chunks = chunk_pages(pages, settings.chunk_size, settings.chunk_overlap)
    if not text_chunks:
        raise InvalidDocument("No extractable text found (scanned PDFs need OCR, not supported).")

    doc = Document(
        filename=filename[:255],
        sha256=digest,
        size_bytes=len(data),
        num_pages=len(pages),
    )
    vectors = get_embedder().embed_documents([c.content for c in text_chunks])
    doc.chunks = [
        Chunk(ordinal=c.ordinal, page=c.page, content=c.content, embedding=v)
        for c, v in zip(text_chunks, vectors, strict=True)
    ]
    session.add(doc)
    session.commit()
    log.info(
        "document ingested",
        extra={"document_id": doc.id, "pages": len(pages), "chunks": len(text_chunks)},
    )
    return doc, True


def list_documents(session: Session) -> list[Document]:
    return list(session.scalars(select(Document).order_by(Document.created_at.desc())))


def delete_document(session: Session, document_id: int) -> bool:
    doc = session.get(Document, document_id)
    if not doc:
        return False
    session.delete(doc)
    session.commit()
    return True
