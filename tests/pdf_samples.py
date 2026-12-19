"""Synthetic PDFs that reproduce real-world upload failures. Generated in code: no third-party
documents are committed to this (public) repository.

- complex_page_pdf: a vector-drawing page whose content stream exceeds pypdf's per-stream token
  budget (2,000,000), which makes `page.extract_text()` raise LimitReachedError. This is what a
  real 131-page, 5 MB building-code PDF hit in production (one technical drawing page).
- image_only_pdf: pages that carry only an image, like a scanned document (no text layer).
- text_pdf: plain text pages (many pages for page-limit tests).
- pad_to: adds incompressible image data so a PDF reaches a target size (> 1 MB spools the
  upload to /tmp; ~5 MB matches the real file and the guest upload limit).
"""

import io
import random

from fpdf import FPDF
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

MB = 1024 * 1024


def _noise_png(width: int, height: int, seed: int) -> io.BytesIO:
    rnd = random.Random(seed)  # noqa: S311 - test data, not crypto
    img = Image.frombytes("RGB", (width, height), rnd.randbytes(width * height * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    buf.seek(0)
    return buf


def text_pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for body in pages:
        pdf.add_page()
        pdf.multi_cell(0, 6, body)
    return bytes(pdf.output())


def many_pages_pdf(n: int) -> bytes:
    return text_pdf([f"Page {i + 1}. Parking garage ventilation requirements." for i in range(n)])


def image_only_pdf(pages: int = 2, size: int = 600) -> bytes:
    """Like a scan: every page is one picture, there is no text layer at all."""
    pdf = FPDF()
    for i in range(pages):
        pdf.add_page()
        pdf.image(_noise_png(size, size, seed=i), x=10, y=10, w=190)
    return bytes(pdf.output())


def _with_complex_page(base: bytes, index: int, lines: int) -> bytes:
    # A technical drawing: hundreds of thousands of line segments in one content stream.
    # 7 tokens per segment ("x y m x y l S"), so 400k segments = 2.8M tokens > pypdf's 2M budget.
    ops = b"".join(
        b"%d %d m %d %d l S\n" % (i % 500, i % 800, (i * 7) % 500, (i * 3) % 800)
        for i in range(lines)
    )
    ops += b"BT /F1 9 Tf 40 40 Td (Figure 4-2: ramp layout) Tj ET\n"
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(base)))
    stream = DecodedStreamObject()
    stream.set_data(ops)
    writer.pages[index][NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def complex_page_pdf(
    text_pages: tuple[str, ...] = (
        "Section 4. Ramps shall have a maximum slope of 15 percent.",
        "(drawing page)",
        "Section 5. Ventilation shall provide six air changes per hour.",
    ),
    complex_index: int = 1,
    lines: int = 400_000,
) -> bytes:
    """Text pages with one page (0-based `complex_index`) that pypdf cannot extract."""
    return _with_complex_page(text_pdf(list(text_pages)), complex_index, lines)


def pad_to(pdf_bytes: bytes, target_bytes: int) -> bytes:
    """Append an image-only page of incompressible pixels until the file is ~target_bytes."""
    missing = target_bytes - len(pdf_bytes)
    if missing <= 0:
        return pdf_bytes
    side = max(16, int((missing / 3) ** 0.5))
    pad = FPDF()
    pad.add_page()
    pad.image(_noise_png(side, side, seed=99), x=10, y=10, w=190)
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_bytes)))
    writer.append(PdfReader(io.BytesIO(bytes(pad.output()))))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
