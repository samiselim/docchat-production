"""Built-in, shared, read-only demo document for guests.

- The PDF ships inside the image (app/demo/). It is indexed once with the local embedding model
  (no LLM call, no API credits) and stored as owner_type='demo'. Every guest who clicks
  "Try Sample Document" reuses the same chunks and embeddings.
- Initialization is idempotent and safe across workers: an advisory lock serializes it, and the
  document is keyed by the PDF's SHA-256, so it is only re-indexed when the bundled file changes
  (older demo versions are then removed). Admin and guest data are never touched.
- Guests can read it but never modify or delete it (see app.access.writable). Questions about it
  still consume the guest's question quota.

Manual initialization (optional; startup does this when guest mode is enabled):
    docker compose -f docker-compose.prod.yml exec app python -m app.demo
"""

import logging
from pathlib import Path

from sqlalchemy import delete, select, text

from app.access import DEMO
from app.db import get_engine, get_sessionmaker
from app.documents import ingest_pdf
from app.ingest import sha256
from app.models import OWNER_DEMO, Document

log = logging.getLogger(__name__)

DEMO_PDF = Path(__file__).parent / "demo" / "introduction-to-kubernetes-and-devops.pdf"
DEMO_FILENAME = "Introduction to Kubernetes and DevOps.pdf"
_LOCK_NS, _LOCK_KEY = 0x6463_6773, 2_000_000

SUGGESTED_QUESTIONS = [
    "What is Kubernetes?",
    "Explain the Kubernetes architecture.",
    "What is the difference between Deployment and StatefulSet?",
    "How does a CI/CD pipeline work?",
    "Summarize this document in five bullet points.",
    "Explain this document in Arabic.",
]


def demo_document_id() -> int | None:
    with get_sessionmaker()() as db:
        return db.scalar(select(Document.id).where(Document.owner_type == OWNER_DEMO).limit(1))


def ensure_demo_document() -> tuple[int, bool]:
    """Make sure the current bundled demo PDF is indexed. Returns (document_id, created)."""
    data = DEMO_PDF.read_bytes()
    digest = sha256(data)
    with get_engine().connect() as lock_conn, lock_conn.begin():
        lock_conn.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :k)"), {"ns": _LOCK_NS, "k": _LOCK_KEY}
        )
        with get_sessionmaker()() as db:
            doc, created = ingest_pdf(db, DEMO_FILENAME, data, principal=DEMO)
            # Drop superseded demo versions (only ever owner_type='demo').
            db.execute(
                delete(Document).where(Document.owner_type == OWNER_DEMO, Document.sha256 != digest)
            )
            db.commit()
            if created:
                log.info("demo document indexed", extra={"chunks": len(doc.chunks)})
            return doc.id, created


if __name__ == "__main__":
    doc_id, created = ensure_demo_document()
    print(f"demo document id={doc_id} ({'indexed now' if created else 'already present'})")
