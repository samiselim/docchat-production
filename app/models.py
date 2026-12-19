"""ORM models."""

from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.embeddings import EMBEDDING_DIM

# Document ownership. Every document belongs to exactly one scope; authorization and retrieval
# always filter on it. Pre-existing rows become OWNER_ADMIN (private) via the column default.
OWNER_ADMIN = "admin"
OWNER_GUEST = "guest"
OWNER_DEMO = "demo"
OWNER_TYPES = (OWNER_ADMIN, OWNER_GUEST, OWNER_DEMO)


class GuestSession(Base):
    """Server-side state of one anonymous guest session.

    `id` is the SHA-256 of the random token held in the visitor's signed cookie, so a database
    leak does not reveal usable session tokens. Rows are deleted by the cleanup job after expiry;
    documents (and their chunks) cascade with them.
    """

    __tablename__ = "guest_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ip_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    questions_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    uploads_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    demo_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    documents: Mapped[list["Document"]] = relationship(
        back_populates="guest_session", cascade="all, delete-orphan", passive_deletes=True
    )


class GuestQuotaCounter(Base):
    """Daily abuse-prevention counters (per hashed IP and global). Pruned after two days."""

    __tablename__ = "guest_quota_counters"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    scope: Mapped[str] = mapped_column(String(80), primary_key=True)  # "global" | "ip:<hmac>"
    counter: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "owner_type IN ('admin', 'guest', 'demo') "
            "AND (owner_type = 'guest') = (guest_session_id IS NOT NULL)",
            name="ck_documents_owner",
        ),
        # De-duplication is per owner scope, never global: a guest uploading the same file as the
        # admin must get their own copy, not a reference to the admin's document.
        Index(
            "ux_documents_owner_sha256",
            "owner_type",
            "guest_session_id",
            "sha256",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    num_pages: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    owner_type: Mapped[str] = mapped_column(
        String(16), default=OWNER_ADMIN, server_default=OWNER_ADMIN, index=True
    )
    guest_session_id: Mapped[str | None] = mapped_column(
        ForeignKey("guest_sessions.id", ondelete="CASCADE"), nullable=True, index=True
    )

    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )
    guest_session: Mapped[GuestSession | None] = relationship(back_populates="documents")


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    page: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))

    document: Mapped[Document] = relationship(back_populates="chunks")
