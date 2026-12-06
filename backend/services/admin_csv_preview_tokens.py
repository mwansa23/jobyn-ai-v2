"""Issue and atomically consume single-use administrator CSV preview tokens."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import DateTime, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.admin_csv_preview import AdminCsvPreviewToken

PREVIEW_TOKEN_TTL = timedelta(minutes=15)


class PreviewTokenError(ValueError):
    """Raised when a preview token is invalid for the current import."""


def canonicalize_mapping(mapping: dict[str, str]) -> str:
    return json.dumps(mapping, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _database_clock(session: AsyncSession):
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        return func.clock_timestamp()
    if dialect == "sqlite":
        return func.strftime(
            "%Y-%m-%d %H:%M:%f000",
            "now",
            type_=DateTime(timezone=False),
        )
    raise RuntimeError(
        f"Unsupported database dialect for CSV preview tokens: {dialect}"
    )


async def _database_now(session: AsyncSession) -> datetime:
    result = await session.execute(select(_database_clock(session)))
    value = result.scalar_one()
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise TypeError("The database clock did not return a timestamp.")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def issue_preview_token(
    session: AsyncSession,
    *,
    administrator_user_id: UUID,
    csv_sha256: str,
    column_mapping: dict[str, str],
) -> tuple[str, datetime]:
    token = secrets.token_urlsafe(32)
    created_at = await _database_now(session)
    expires_at = created_at + PREVIEW_TOKEN_TTL
    session.add(
        AdminCsvPreviewToken(
            token_digest=_token_digest(token),
            administrator_user_id=administrator_user_id,
            csv_sha256=csv_sha256,
            canonical_mapping=canonicalize_mapping(column_mapping),
            created_at=created_at,
            expires_at=expires_at,
        )
    )
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return token, expires_at


async def consume_preview_token(
    session: AsyncSession,
    *,
    token: str,
    administrator_user_id: UUID,
    csv_sha256: str,
    column_mapping: dict[str, str],
) -> None:
    token_digest = _token_digest(token)
    result = await session.execute(
        select(AdminCsvPreviewToken).where(
            AdminCsvPreviewToken.token_digest == token_digest,
            AdminCsvPreviewToken.administrator_user_id == administrator_user_id,
            AdminCsvPreviewToken.consumed_at.is_(None),
            AdminCsvPreviewToken.expires_at > _database_clock(session),
        )
    )
    preview = result.scalar_one_or_none()
    if preview is None:
        await session.rollback()
        raise PreviewTokenError

    if not (
        hmac.compare_digest(preview.csv_sha256, csv_sha256)
        and hmac.compare_digest(
            preview.canonical_mapping,
            canonicalize_mapping(column_mapping),
        )
    ):
        await session.rollback()
        raise PreviewTokenError

    consumed = await session.execute(
        update(AdminCsvPreviewToken)
        .where(
            AdminCsvPreviewToken.token_digest == token_digest,
            AdminCsvPreviewToken.administrator_user_id == administrator_user_id,
            AdminCsvPreviewToken.consumed_at.is_(None),
            AdminCsvPreviewToken.expires_at > _database_clock(session),
        )
        .values(consumed_at=_database_clock(session))
        .returning(AdminCsvPreviewToken.id)
    )
    consumed_id = consumed.scalar_one_or_none()
    if consumed_id is None:
        await session.rollback()
        raise PreviewTokenError

    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise
