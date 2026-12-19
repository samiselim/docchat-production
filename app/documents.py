"""Document ingestion service: validate -> extract -> chunk -> persist."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import Principal, owner_fields, readable, writable
from app.config import get_settings
from app.embeddings import get_embedder
from app.ingest import (
    NO_TEXT_MESSAGE,
    InvalidDocument,
    NoTextFound,
    chunk_pages,
    read_pdf,
    sha256,
)
from app.models import Chunk, Document
from app.observability import CHUNKS_INGESTED, DOCS_INGESTED, INGEST_LATENCY

log = logging.getLogger(__name__)


def ingest_pdf(
    session: Session,
    filename: str,
    data: bytes,
    *,
    principal: Principal,
    max_pages: int | None = None,
    max_chunks: int | None = None,
) -> tuple[Document, bool]:
    """Ingest a PDF for `principal`. Returns (document, created).

    Identical files are de-duplicated by hash *within the principal's own scope only*: the same
    file uploaded by someone else is never returned.
    """
    digest = sha256(data)
    owner = owner_fields(principal)
    existing = session.scalar(
        select(Document).where(
            Document.sha256 == digest,
            Document.owner_type == owner["owner_type"],
            Document.guest_session_id.is_(None)
            if owner["guest_session_id"] is None
            else Document.guest_session_id == owner["guest_session_id"],
        )
    )
    if existing:
        return existing, False

    with INGEST_LATENCY.time():
        doc = _build_document(filename, digest, data, max_pages, max_chunks)
    doc.owner_type = owner["owner_type"]
    doc.guest_session_id = owner["guest_session_id"]
    session.add(doc)
    session.commit()
    DOCS_INGESTED.inc()
    CHUNKS_INGESTED.inc(len(doc.chunks))
    log.info(
        "document ingested",
        extra={"document_id": doc.id, "pages": doc.num_pages, "chunks": len(doc.chunks)},
    )
    return doc, True


def _build_document(
    filename: str,
    digest: str,
    data: bytes,
    max_pages: int | None = None,
    max_chunks: int | None = None,
) -> Document:
    settings = get_settings()
    max_pages = max_pages or settings.max_pages
    max_chunks = max_chunks or settings.max_chunks
    pdf = read_pdf(data, max_pages=max_pages, time_budget_s=settings.pdf_extract_timeout_s)
    text_chunks = chunk_pages(pdf.pages, settings.chunk_size, settings.chunk_overlap)
    if not text_chunks:
        if pdf.skipped_pages and len(pdf.skipped_pages) == len(pdf.pages):
            raise NoTextFound(
                "We couldn't read text from any page of this PDF (the pages are too complex to "
                "extract text from, or it is scanned/image-only). Upload a PDF with selectable "
                "text."
            )
        raise NoTextFound(NO_TEXT_MESSAGE)
    # Checked before embedding: embedding is the expensive step.
    if len(text_chunks) > max_chunks:
        raise InvalidDocument(
            f"This PDF has too much text to index ({len(text_chunks)} text sections; the limit "
            f"is {max_chunks}). Try a shorter document."
        )

    doc = Document(
        filename=filename[:255],
        sha256=digest,
        size_bytes=len(data),
        num_pages=len(pdf.pages),
    )
    vectors = get_embedder().embed_documents([c.content for c in text_chunks])
    doc.chunks = [
        Chunk(ordinal=c.ordinal, page=c.page, content=c.content, embedding=v)
        for c, v in zip(text_chunks, vectors, strict=True)
    ]
    doc.skipped_pages = pdf.skipped_pages  # transient (not a column): reported to the uploader
    return doc


def skipped_pages(doc: Document) -> list[int]:
    """Pages skipped during *this* ingest (empty for duplicates and documents loaded from DB)."""
    return list(getattr(doc, "skipped_pages", []) or [])


def list_documents(session: Session, *, principal: Principal) -> list[Document]:
    stmt = select(Document).where(readable(principal)).order_by(Document.created_at.desc())
    return list(session.scalars(stmt))


def delete_document(session: Session, document_id: int, *, principal: Principal) -> bool:
    """Delete if the principal owns it. Unknown and foreign IDs look identical (False -> 404)."""
    doc = session.scalar(select(Document).where(Document.id == document_id, writable(principal)))
    if not doc:
        return False
    session.delete(doc)
    session.commit()
    return True
