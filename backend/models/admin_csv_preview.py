"""Persistence model for single-use administrator CSV preview tokens."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database.base_class import Base
from backend.models.mixins import UUIDPrimaryKeyMixin


class AdminCsvPreviewToken(UUIDPrimaryKeyMixin, Base):
    """Bind one CSV preview approval to an administrator and exact input."""

    __tablename__ = "admin_csv_preview_tokens"

    token_digest: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    administrator_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    csv_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_mapping: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
