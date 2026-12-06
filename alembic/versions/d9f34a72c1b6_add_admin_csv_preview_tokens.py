"""Add persistent single-use administrator CSV preview tokens."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9f34a72c1b6"
down_revision: str | None = "be801b690825"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "admin_csv_preview_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("administrator_user_id", sa.Uuid(), nullable=False),
        sa.Column("csv_sha256", sa.String(length=64), nullable=False),
        sa.Column("canonical_mapping", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["administrator_user_id"],
            ["users.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_admin_csv_preview_tokens_token_digest",
        "admin_csv_preview_tokens",
        ["token_digest"],
        unique=True,
    )
    op.create_index(
        "ix_admin_csv_preview_tokens_administrator_user_id",
        "admin_csv_preview_tokens",
        ["administrator_user_id"],
    )
    op.create_index(
        "ix_admin_csv_preview_tokens_expires_at",
        "admin_csv_preview_tokens",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_admin_csv_preview_tokens_expires_at",
        table_name="admin_csv_preview_tokens",
    )
    op.drop_index(
        "ix_admin_csv_preview_tokens_administrator_user_id",
        table_name="admin_csv_preview_tokens",
    )
    op.drop_index(
        "ix_admin_csv_preview_tokens_token_digest",
        table_name="admin_csv_preview_tokens",
    )
    op.drop_table("admin_csv_preview_tokens")
