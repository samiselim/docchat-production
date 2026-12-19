"""Server-rendered HTMX UI. Routes return HTML fragments; errors render inline (HTTP 200)."""

from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api import _chunk_counts, read_upload
from app.config import get_settings
from app.db import get_session
from app.documents import delete_document, ingest_pdf, list_documents
from app.ingest import InvalidDocument
from app.llm import LLMError, get_llm
from app.rag import answer_question

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
router = APIRouter(include_in_schema=False)


def _documents_ctx(session: Session) -> dict:
    counts = _chunk_counts(session)
    docs = list_documents(session)
    return {"documents": docs, "counts": counts}


@router.get("/", response_class=HTMLResponse)
def index(request: Request, session: Session = Depends(get_session)):
    llm = get_llm()
    ctx = _documents_ctx(session) | {
        "provider": llm.provider,
        "model": llm.model,
        "max_upload_mb": get_settings().max_upload_mb,
    }
    return templates.TemplateResponse(request, "index.html", ctx)


@router.get("/ui/documents", response_class=HTMLResponse)
def documents_partial(request: Request, session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "partials/documents.html", _documents_ctx(session))


@router.post("/ui/upload", response_class=HTMLResponse)
async def upload(request: Request, file: UploadFile, session: Session = Depends(get_session)):
    error = None
    try:
        data = await read_upload(file)
        doc, created = await run_in_threadpool(
            ingest_pdf, session, file.filename or "document.pdf", data
        )
        message = (
            f"Indexed {doc.filename}: {doc.num_pages} pages."
            if created
            else f"{doc.filename} was already uploaded."
        )
    except HTTPException as exc:
        error = exc.detail
    except InvalidDocument as exc:
        error = str(exc)
    ctx = _documents_ctx(session) | {"error": error, "message": None if error else message}
    response = templates.TemplateResponse(request, "partials/documents.html", ctx)
    return response


@router.delete("/ui/documents/{document_id}", response_class=HTMLResponse)
def remove(request: Request, document_id: int, session: Session = Depends(get_session)):
    delete_document(session, document_id)
    return templates.TemplateResponse(request, "partials/documents.html", _documents_ctx(session))


@router.post("/ui/chat", response_class=HTMLResponse)
def chat(
    request: Request,
    question: str = Form(min_length=1, max_length=2000),
    session: Session = Depends(get_session),
):
    try:
        result = answer_question(session, question)
        ctx = {"question": question, "result": result, "error": None}
    except LLMError as exc:
        ctx = {"question": question, "result": None, "error": exc.user_message}
    return templates.TemplateResponse(request, "partials/message.html", ctx)
