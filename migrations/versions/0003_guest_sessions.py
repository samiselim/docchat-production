"""guest sessions, quota counters and document ownership

Revision ID: 0003
Revises: 0002

Additive and backward compatible:
- New tables `guest_sessions` and `guest_quota_counters`.
- New `documents.owner_type` (NOT NULL, default 'admin': every existing document stays private
  to the administrator) and nullable `documents.guest_session_id` (FK, ON DELETE CASCADE).
- The global unique index on `documents.sha256` becomes unique per owner scope, so identical
  files uploaded by different owners never share a row. Adding a column with a constant
  default is metadata-only in Postgres 11+, so no table rewrite.

The previous release keeps working on this schema: it never sets the new columns (the default
applies) and `/readyz` reports `state: ahead`.

Downgrade removes guest and demo documents (temporary or reproducible data) so the global
sha256 uniqueness can be restored; administrator documents are kept.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guest_sessions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("ip_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("questions_used", sa.Integer(), server_default="0", nullable=False),
        sa.Column("uploads_used", sa.Integer(), server_default="0", nullable=False),
        sa.Column("demo_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_index("ix_guest_sessions_expires_at", "guest_sessions", ["expires_at"])

    op.create_table(
        "guest_quota_counters",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("scope", sa.String(length=80), nullable=False),
        sa.Column("counter", sa.String(length=32), nullable=False),
        sa.Column("value", sa.Integer(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("day", "scope", "counter"),
    )

    op.add_column(
        "documents",
        sa.Column("owner_type", sa.String(length=16), server_default="admin", nullable=False),
    )
    op.add_column(
        "documents",
        sa.Column(
            "guest_session_id",
            sa.String(length=64),
            sa.ForeignKey("guest_sessions.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_documents_owner",
        "documents",
        "owner_type IN ('admin', 'guest', 'demo') "
        "AND (owner_type = 'guest') = (guest_session_id IS NOT NULL)",
    )
    op.create_index("ix_documents_owner_type", "documents", ["owner_type"])
    op.create_index("ix_documents_guest_session_id", "documents", ["guest_session_id"])

    op.drop_index("ix_documents_sha256", table_name="documents")
    op.create_index(
        "ux_documents_owner_sha256",
        "documents",
        ["owner_type", "guest_session_id", "sha256"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    # Guest documents are temporary and demo documents are re-created from the bundled PDF;
    # removing them is required to restore global sha256 uniqueness. Admin data is untouched.
    op.execute("DELETE FROM documents WHERE owner_type <> 'admin'")
    op.drop_index("ux_documents_owner_sha256", table_name="documents")
    op.create_index("ix_documents_sha256", "documents", ["sha256"], unique=True)
    op.drop_index("ix_documents_guest_session_id", table_name="documents")
    op.drop_index("ix_documents_owner_type", table_name="documents")
    op.drop_constraint("ck_documents_owner", "documents", type_="check")
    op.drop_column("documents", "guest_session_id")
    op.drop_column("documents", "owner_type")
    op.drop_table("guest_quota_counters")
    op.drop_index("ix_guest_sessions_expires_at", table_name="guest_sessions")
    op.drop_table("guest_sessions")
