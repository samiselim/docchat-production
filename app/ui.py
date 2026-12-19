"""Server-rendered HTMX UI. Routes return HTML fragments. Expected upload failures render the
friendly message inline with their real 4xx status (static/app.js swaps 4xx HTML fragments).

Every route resolves a Principal (admin or live guest session) and passes it to the data layer,
which applies the ownership filters in SQL (app/access.py).
"""

from functools import partial
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import guest as guest_mod
from app import quota
from app.access import Principal, ui_principal
from app.api import _chunk_counts, read_upload
from app.config import get_settings
from app.db import get_session
from app.demo import SUGGESTED_QUESTIONS
from app.documents import delete_document, ingest_pdf, list_documents, skipped_pages
from app.ingest import InvalidDocument, describe_pages
from app.llm import LLMError, LLMRateLimitError, get_llm
from app.models import GuestSession
from app.observability import GUEST_LLM_ERRORS, GUEST_LLM_TOKENS, GUEST_QUESTIONS, GUEST_UPLOADS
from app.rag import answer_question
from app.ratelimit import rate_limit
from app.security import auth_enabled

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
router = APIRouter(include_in_schema=False)


def _guest_ctx(session: Session, principal: Principal) -> dict:
    """Live quota/expiry numbers for the guest status bar (re-read: counters change in SQL)."""
    if not principal.is_guest:
        return {}
    guest = session.get(GuestSession, principal.guest_id, populate_existing=True)
    return {"guest": guest_mod.usage(session, guest)} if guest else {}


def _upload_message(doc, created: bool) -> str:
    if not created:
        return f"{doc.filename} was already uploaded."
    message = f"Indexed {doc.filename}: {doc.num_pages} pages."
    skipped = skipped_pages(doc)
    if skipped:
        one = len(skipped) == 1
        message += (
            f" {'Page' if one else 'Pages'} {describe_pages(skipped)} {'was' if one else 'were'}"
            " skipped: too complex to extract text from (for example a detailed drawing)."
        )
    return message


def _documents_ctx(session: Session, principal: Principal) -> dict:
    counts = _chunk_counts(session)
    docs = list_documents(session, principal=principal)
    return {"documents": docs, "counts": counts, "is_guest": principal.is_guest}


@router.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(ui_principal),
):
    llm = get_llm()
    ctx = (
        _documents_ctx(session, principal)
        | {
            "provider": llm.provider,
            "model": llm.model,
            "max_upload_mb": get_settings().max_upload_mb,
            "auth_enabled": auth_enabled(),
            "demo_available": get_settings().guest_demo_enabled,
            "demo_enabled": principal.demo_enabled,
            "suggestions": SUGGESTED_QUESTIONS if principal.demo_enabled else [],
        }
        | _guest_ctx(session, principal)
    )
    if principal.is_guest:
        ctx["max_upload_mb"] = get_settings().guest_max_upload_mb
    return templates.TemplateResponse(request, "index.html", ctx)


@router.get("/ui/documents", response_class=HTMLResponse)
def documents_partial(
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(ui_principal),
):
    return templates.TemplateResponse(
        request, "partials/documents.html", _documents_ctx(session, principal)
    )


@router.post(
    "/ui/upload",
    response_class=HTMLResponse,
    dependencies=[Depends(rate_limit("upload", "rate_limit"))],
)
async def upload(
    request: Request,
    file: UploadFile,
    session: Session = Depends(get_session),
    principal: Principal = Depends(ui_principal),
):
    if principal.is_guest:
        return await _guest_upload(request, file, session, principal)
    error, message, code = None, None, 200
    try:
        data = await read_upload(file)
        doc, created = await run_in_threadpool(
            partial(ingest_pdf, principal=principal),
            session,
            file.filename or "document.pdf",
            data,
        )
        message = _upload_message(doc, created)
    except HTTPException as exc:
        error, code = exc.detail, exc.status_code
    except InvalidDocument as exc:
        error, code = str(exc), 422
    ctx = _documents_ctx(session, principal) | {"error": error, "message": message}
    return templates.TemplateResponse(request, "partials/documents.html", ctx, status_code=code)


async def _guest_upload(request, file, session, principal):
    """Guest upload: quota reserved first (429 when exhausted), refunded unless a new document
    was actually stored; size, page and chunk caps are the stricter guest values."""
    s = get_settings()
    quota.reserve_upload(session, principal.guest_id)  # raises QuotaExceeded -> 429
    error, message, created, code = None, None, False, 200
    try:
        data = await read_upload(file, max_mb=s.guest_max_upload_mb)
        with quota.processing_slot():  # raises QuotaExceeded -> 429 when busy
            if not guest_mod.lock_active(session, principal.guest_id):
                raise HTTPException(401, "Your guest session has expired.")
            doc, created = await run_in_threadpool(
                partial(
                    ingest_pdf,
                    principal=principal,
                    max_pages=s.guest_max_pages,
                    max_chunks=s.guest_max_chunks,
                ),
                session,
                file.filename or "document.pdf",
                data,
            )
        message = _upload_message(doc, created)
    except HTTPException as exc:
        error, code = exc.detail, exc.status_code
    except InvalidDocument as exc:
        error, code = str(exc), 422
    finally:
        GUEST_UPLOADS.labels(
            "indexed" if created else ("duplicate" if message and not error else "rejected")
        ).inc()
        if not created:
            session.rollback()
            quota.release_upload(session, principal.guest_id)
    ctx = _documents_ctx(session, principal) | {"error": error, "message": message}
    ctx |= _guest_ctx(session, principal) | {"oob_status": True}
    return templates.TemplateResponse(request, "partials/documents.html", ctx, status_code=code)


@router.delete("/ui/documents/{document_id}", response_class=HTMLResponse)
def remove(
    request: Request,
    document_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(ui_principal),
):
    if not delete_document(session, document_id, principal=principal):
        # Same answer for "does not exist" and "not yours": no existence oracle.
        raise HTTPException(404, "Document not found.")
    return templates.TemplateResponse(
        request, "partials/documents.html", _documents_ctx(session, principal)
    )


@router.post(
    "/ui/chat",
    response_class=HTMLResponse,
    dependencies=[Depends(rate_limit("chat", "rate_limit"))],
)
def chat(
    request: Request,
    question: str = Form(min_length=1, max_length=2000),
    session: Session = Depends(get_session),
    principal: Principal = Depends(ui_principal),
):
    max_tokens = None
    if principal.is_guest:
        quota.reserve_question(session, principal.guest_id)  # raises QuotaExceeded -> 429
        max_tokens = get_settings().guest_max_output_tokens
        GUEST_QUESTIONS.labels("yes" if principal.demo_enabled else "no").inc()
    try:
        result = answer_question(
            session, question, principal=principal, max_output_tokens=max_tokens
        )
        ctx = {"question": question, "result": result, "error": None}
        if principal.is_guest:
            GUEST_LLM_TOKENS.labels("input").inc(result.input_tokens)
            GUEST_LLM_TOKENS.labels("output").inc(result.output_tokens)
    except LLMError as exc:
        if principal.is_guest:  # provider failure is not the visitor's consumption
            GUEST_LLM_ERRORS.labels(
                "rate_limited" if isinstance(exc, LLMRateLimitError) else "error"
            ).inc()
            session.rollback()
            quota.release_question(session, principal.guest_id)
        ctx = {"question": question, "result": None, "error": exc.user_message}
    ctx |= _guest_ctx(session, principal)
    return templates.TemplateResponse(request, "partials/message.html", ctx)
