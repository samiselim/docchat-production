"""PDF validation, text extraction and chunking."""

import hashlib
import io
import re
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.errors import PdfReadError

PDF_MAGIC = b"%PDF-"


class InvalidDocument(ValueError):
    """Raised when an upload is not a readable PDF."""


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


def extract_pages(data: bytes) -> list[Page]:
    """Extract normalized text per page. Raises InvalidDocument for non-PDF or unreadable files."""
    if not data.startswith(PDF_MAGIC):
        raise InvalidDocument("File is not a PDF (bad magic bytes).")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise InvalidDocument("Encrypted PDFs are not supported.")
        pages = [
            Page(number=i + 1, text=_normalize(page.extract_text() or ""))
            for i, page in enumerate(reader.pages)
        ]
    except PdfReadError as exc:
        raise InvalidDocument(f"Could not read PDF: {exc}") from exc
    return pages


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
