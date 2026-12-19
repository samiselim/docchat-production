"""PDF validation, text extraction and chunking."""

import hashlib
import io
import logging
import re
import time
from dataclasses import dataclass, field

from pypdf import PdfReader

PDF_MAGIC = b"%PDF-"

log = logging.getLogger(__name__)

NO_TEXT_MESSAGE = (
    "We couldn't read any text from this PDF. It may be scanned or image-only; text "
    "recognition (OCR) isn't supported. Upload a PDF with selectable text."
)


class InvalidDocument(ValueError):
    """An upload that cannot be indexed. The message is user-facing (shown as-is, HTTP 422)."""


class NoTextFound(InvalidDocument):
    """No page yielded any text: scanned/image-only PDFs, or every page failed to extract."""


@dataclass(frozen=True)
class Page:
    number: int  # 1-based
    text: str


@dataclass(frozen=True)
class TextChunk:
    ordinal: int
    page: int
    content: str


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class ExtractedPdf:
    pages: list[Page]
    # 1-based numbers of pages whose text could not be extracted (pypdf parsing limits or
    # malformed content). They are indexed as empty pages and reported to the user.
    skipped_pages: list[int] = field(default_factory=list)


def read_pdf(
    data: bytes, *, max_pages: int | None = None, time_budget_s: float | None = None
) -> ExtractedPdf:
    """Extract normalized text per page.

    Raises InvalidDocument (user-facing message) for non-PDF, encrypted, unreadable, too-long or
    too-slow files. The page count is checked *before* any text is extracted, so an oversized
    document costs no parsing time. A page that pypdf cannot parse (for example a vector drawing
    whose content stream exceeds pypdf's anti-DoS token budget) is skipped, not fatal.
    """
    if not data.startswith(PDF_MAGIC):
        raise InvalidDocument("This file is not a PDF. Upload a .pdf file.")
    try:
        reader = PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
        count = 0 if encrypted else len(reader.pages)
    except Exception as exc:  # pypdf raises many exception types on malformed input
        log.info("unreadable pdf", extra={"error": type(exc).__name__})
        raise InvalidDocument(
            "This PDF could not be read. It may be damaged; try re-exporting it and upload again."
        ) from exc
    if encrypted:
        raise InvalidDocument(
            "Password-protected PDFs are not supported. Remove the password and upload again."
        )
    if max_pages is not None and count > max_pages:
        raise InvalidDocument(f"This PDF has {count} pages; the limit is {max_pages} pages.")

    deadline = time.monotonic() + time_budget_s if time_budget_s else None
    pages: list[Page] = []
    skipped: list[int] = []
    for i in range(count):
        if deadline is not None and time.monotonic() > deadline:
            raise InvalidDocument(
                f"This PDF took too long to process (more than {time_budget_s:g} seconds). "
                "Try a smaller or simpler document."
            )
        try:
            text = reader.pages[i].extract_text() or ""
        except Exception as exc:  # per-page failures must not fail the whole document
            log.warning("pdf page skipped", extra={"page": i + 1, "error": type(exc).__name__})
            skipped.append(i + 1)
            text = ""
        pages.append(Page(number=i + 1, text=_normalize(text)))
    return ExtractedPdf(pages=pages, skipped_pages=skipped)


def extract_pages(data: bytes) -> list[Page]:
    """Backwards-compatible wrapper: text per page, no limits."""
    return read_pdf(data).pages


def describe_pages(numbers: list[int], limit: int = 10) -> str:
    """'3', '3 and 7', '3, 7 and 99', '1, 2, ... and 5 more'."""
    shown = [str(n) for n in numbers[:limit]]
    rest = len(numbers) - len(shown)
    if rest:
        return f"{', '.join(shown)} and {rest} more"
    if len(shown) == 1:
        return shown[0]
    return f"{', '.join(shown[:-1])} and {shown[-1]}"


def _normalize(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_SEPARATORS = ["\n\n", "\n", ". ", " "]


def _split(text: str, size: int, separators: list[str]) -> list[str]:
    """Recursively split text on the coarsest separator that yields pieces <= size."""
    if len(text) <= size:
        return [text]
    if not separators:
        return [text[i : i + size] for i in range(0, len(text), size)]
    sep, rest = separators[0], separators[1:]
    parts = text.split(sep)
    if len(parts) == 1:
        return _split(text, size, rest)
    pieces: list[str] = []
    for i, part in enumerate(parts):
        piece = part + (sep if i < len(parts) - 1 else "")
        if len(piece) > size:
            pieces.extend(_split(piece, size, rest))
        elif piece:
            pieces.append(piece)
    return pieces


def chunk_text(text: str, size: int = 1000, overlap: int = 150) -> list[str]:
    """Greedy-merge split pieces up to `size` chars, carrying `overlap` chars of context forward."""
    if overlap >= size:
        raise ValueError("overlap must be smaller than size")
    chunks: list[str] = []
    current = ""
    for piece in _split(text, size - overlap, _SEPARATORS):
        if current and len(current) + len(piece) > size:
            chunks.append(current.strip())
            current = current[-overlap:] if overlap else ""
        current += piece
    if current.strip():
        chunks.append(current.strip())
    return chunks


def chunk_pages(pages: list[Page], size: int = 1000, overlap: int = 150) -> list[TextChunk]:
    """Chunk each page independently so every chunk has an exact page number for citations."""
    out: list[TextChunk] = []
    for page in pages:
        for content in chunk_text(page.text, size, overlap):
            out.append(TextChunk(ordinal=len(out), page=page.number, content=content))
    return out
