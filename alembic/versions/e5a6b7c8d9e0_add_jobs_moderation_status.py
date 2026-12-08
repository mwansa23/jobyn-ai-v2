"""Add editorial moderation status to jobs.

Adds ``jobs.moderation_status`` (``pending``/``approved``/``rejected``) with
``server_default='approved'`` so every existing vacancy retains its current
publicly-visible behaviour, plus an explicit backfill UPDATE for clarity and
the ``ix_jobs_moderation_status`` index (admin vacancy lists will filter by
moderation state, and the future public gate will filter approved jobs).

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
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.add_column(
            sa.Column(
                "moderation_status",
                sa.String(length=32),
                nullable=False,
                server_default="approved",
                comment="Editorial moderation state: pending/approved/rejected",
            )
        )

    # Explicit backfill: existing rows become 'approved' (the server_default
    # already fills them during ADD COLUMN, but the UPDATE makes the intent
    # auditable and is idempotent).
    op.execute("UPDATE jobs SET moderation_status = 'approved'")

    op.create_index("ix_jobs_moderation_status", "jobs", ["moderation_status"])


def downgrade() -> None:
    op.drop_index("ix_jobs_moderation_status", table_name="jobs")

    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("moderation_status")
