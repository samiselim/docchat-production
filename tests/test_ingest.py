import pytest

from app.ingest import InvalidDocument, Page, chunk_pages, chunk_text, extract_pages


def test_extract_pages(pdf_factory):
    pages = extract_pages(pdf_factory(["Hello page one.", "Second page here."]))
    assert [p.number for p in pages] == [1, 2]
    assert "Hello page one" in pages[0].text
    assert "Second page" in pages[1].text


def test_rejects_non_pdf():
    with pytest.raises(InvalidDocument, match="not a PDF"):
        extract_pages(b"GIF89a....")


def test_rejects_corrupt_pdf():
    with pytest.raises(InvalidDocument):
        extract_pages(b"%PDF-1.4 garbage that is not a pdf")


def test_chunk_text_respects_size_and_overlap():
    text = " ".join(f"Sentence number {i} talks about topic {i % 7}." for i in range(300))
    chunks = chunk_text(text, size=500, overlap=100)
    assert len(chunks) > 5
    assert all(len(c) <= 500 for c in chunks)
    # Overlap: the start of each chunk appears at the end of the previous one.
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        assert nxt[:30] in prev


def test_chunk_text_short_text_single_chunk():
    assert chunk_text("tiny", size=100, overlap=10) == ["tiny"]


def test_chunk_text_invalid_overlap():
    with pytest.raises(ValueError):
        chunk_text("x", size=10, overlap=10)


def test_chunk_pages_tracks_page_numbers():
    pages = [Page(1, "a " * 800), Page(2, ""), Page(3, "final words")]
    chunks = chunk_pages(pages, size=500, overlap=50)
    assert {c.page for c in chunks} == {1, 3}
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert chunks[-1].content == "final words"
