"""Add editorial moderation status to jobs.

Adds ``jobs.moderation_status`` (``pending``/``approved``/``rejected``) with
``server_default='approved'`` so every existing vacancy retains its current
publicly-visible behaviour, plus an explicit backfill UPDATE for clarity and
the ``ix_jobs_moderation_status`` index (admin vacancy lists will filter by
moderation state, and the future public gate will filter approved jobs).  A
database-level CHECK constraint ``ck_jobs_moderation_status`` enforces the
three allowed values at the PostgreSQL layer, complementing the ORM enum.

Revision ID: e5a6b7c8d9e0
Revises: d9f34a72c1b6
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5a6b7c8d9e0"
down_revision: str | None = "d9f34a72c1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column(
            "moderation_status",
            sa.String(length=32),
            nullable=False,
            server_default="approved",
            comment="Editorial moderation state: pending/approved/rejected",
        ),
    )

    # Explicit backfill: existing rows become 'approved' (the server_default
    # already fills them during ADD COLUMN, but the UPDATE makes the intent
    # auditable and is idempotent).
    op.execute("UPDATE jobs SET moderation_status = 'approved'")

    op.create_index("ix_jobs_moderation_status", "jobs", ["moderation_status"])

    # Database-level guard: reject any value outside the three allowed states.
    # Adds defence-in-depth beyond the ORM/application-layer enum validation.
    op.execute(
        "ALTER TABLE jobs ADD CONSTRAINT ck_jobs_moderation_status "
        "CHECK (moderation_status IN ('pending', 'approved', 'rejected'))"
    )


def downgrade() -> None:
    # Drop the CHECK constraint first; the column it references must still exist.
    op.execute(
        "ALTER TABLE jobs DROP CONSTRAINT ck_jobs_moderation_status"
    )
    op.drop_index("ix_jobs_moderation_status", table_name="jobs")
    op.drop_column("jobs", "moderation_status")
