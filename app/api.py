"""JSON API routes."""

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.access import ADMIN
from app.config import get_settings
from app.db import get_session
from app.documents import delete_document, ingest_pdf, list_documents, skipped_pages
from app.ingest import InvalidDocument
from app.llm import LLMError, LLMRateLimitError
from app.models import Chunk
from app.rag import answer_question
from app.ratelimit import rate_limit
from app.retrieval import search

router = APIRouter(prefix="/api")

ALLOWED_CONTENT_TYPES = {"application/pdf", "application/x-pdf", "application/octet-stream"}


class DocumentOut(BaseModel):
    id: int
    filename: str
    num_pages: int
    num_chunks: int
    size_bytes: int
    skipped_pages: list[int] = []


async def read_upload(file: UploadFile, max_mb: int | None = None) -> bytes:
    """Read an upload, enforcing type and size limits without buffering unbounded data."""
    max_mb = max_mb or get_settings().max_upload_mb
    max_bytes = max_mb * 1024 * 1024
    if file.content_type not in ALLOWED_CONTENT_TYPES or not (
        (file.filename or "").lower().endswith(".pdf")
    ):
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Only PDF files (.pdf) can be uploaded."
        )
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        size = file.size if file.size is not None else len(data)
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"This file is {size / 1024 / 1024:.1f} MB; the upload limit is {max_mb} MB.",
        )
    return data


def _chunk_counts(session: Session) -> dict[int, int]:
    rows = session.execute(select(Chunk.document_id, func.count()).group_by(Chunk.document_id))
    return {doc_id: n for doc_id, n in rows}


@router.post(
    "/documents",
    response_model=DocumentOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("upload", "rate_limit"))],
)
async def upload_document(file: UploadFile, session: Session = Depends(get_session)):
    data = await read_upload(file)
    try:
        # Parsing/embedding is CPU-bound: keep it off the event loop.
        doc, _created = await run_in_threadpool(
            ingest_pdf, session, file.filename or "document.pdf", data, principal=ADMIN
        )
    except InvalidDocument as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return DocumentOut(
        id=doc.id,
        filename=doc.filename,
        num_pages=doc.num_pages,
        num_chunks=len(doc.chunks),
        size_bytes=doc.size_bytes,
        skipped_pages=skipped_pages(doc),
    )


@router.get("/documents", response_model=list[DocumentOut])
def get_documents(session: Session = Depends(get_session)):
    counts = _chunk_counts(session)
    return [
        DocumentOut(
            id=d.id,
            filename=d.filename,
            num_pages=d.num_pages,
            num_chunks=counts.get(d.id, 0),
            size_bytes=d.size_bytes,
        )
        for d in list_documents(session, principal=ADMIN)
    ]


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_document(document_id: int, session: Session = Depends(get_session)):
    if not delete_document(session, document_id, principal=ADMIN):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found.")


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)
    document_ids: list[int] | None = None


class SearchHit(BaseModel):
    chunk_id: int
    document_id: int
    filename: str
    page: int
    score: float
    content: str


@router.post(
    "/search",
    response_model=list[SearchHit],
    dependencies=[Depends(rate_limit("search", "rate_limit"))],
)
def search_chunks(body: SearchIn, session: Session = Depends(get_session)):
    hits = search(
        session,
        body.query,
        body.top_k,
        body.document_ids,
        get_settings().min_score,
        principal=ADMIN,
    )
    return [SearchHit(**h.__dict__) for h in hits]


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    document_ids: list[int] | None = None


class CitationOut(BaseModel):
    n: int
    document_id: int
    filename: str
    page: int
    score: float
    snippet: str
    cited: bool


class ChatOut(BaseModel):
    answer: str
    citations: list[CitationOut]
    provider: str
    model: str
    input_tokens: int
    output_tokens: int


@router.post(
    "/chat", response_model=ChatOut, dependencies=[Depends(rate_limit("chat", "rate_limit"))]
)
def chat(body: ChatIn, session: Session = Depends(get_session)):
    try:
        result = answer_question(session, body.question, body.document_ids, principal=ADMIN)
    except LLMRateLimitError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, exc.user_message, headers={"Retry-After": "60"}
        ) from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.user_message) from exc
    return ChatOut(
        answer=result.answer,
        citations=[CitationOut(**c.__dict__) for c in result.citations],
        provider=result.provider,
        model=result.model,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
    )
