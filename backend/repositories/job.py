"""Data access for job-domain models.

Follows the exact same patterns as ``backend/repositories/resume.py`` and
``backend/repositories/user.py``: all queries go through ``BaseRepository``
helpers; repositories only flush, never commit.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.models.job import Job, MatchResult
from backend.repositories.base import BaseRepository


class JobRepository(BaseRepository[Job]):
    """CRUD for :class:`Job` records."""

    async def get_active_jobs(self, *, offset: int = 0, limit: int = 100) -> list[Job]:
        """Return a page of active, approved, non-soft-deleted jobs ordered by newest first.

        Used by the user-facing discovery endpoints (recent list, AI and
        deterministic matching), so the moderation visibility gate applies
        here: pending/rejected vacancies are never surfaced to users.
        """
        from backend.models.enums import ModerationStatus

        stmt = (
            self._apply_soft_delete_filter(
                select(Job).where(
                    Job.is_active.is_(True),
                    Job.moderation_status == ModerationStatus.APPROVED,
                )
            )
            .order_by(Job.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_id(self, job_id: uuid.UUID) -> Job | None:
        """Fetch a non-soft-deleted job by primary key."""
        return await self.get(job_id)

    async def get_by_external_url(self, external_url: str) -> Job | None:
        """Return a job matching the given external URL, or None.

        Used for deduplication during ingestion — if a job with this URL
        already exists (active or soft-deleted), skip it.
        """
        from sqlalchemy import select as _select

        stmt = _select(Job).where(Job.external_url == external_url).limit(1)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(self, **values) -> Job:  # type: ignore[override]
        """Insert a new job record."""
        return await super().create(**values)


class MatchResultRepository(BaseRepository[MatchResult]):
    """CRUD for :class:`MatchResult` records."""

    async def create(self, **values) -> MatchResult:  # type: ignore[override]
        """Insert a new match result record."""
        return await super().create(**values)

    async def get_user_matches(
        self,
        user_id: uuid.UUID,
        *,
        offset: int = 0,
        limit: int = 50,
        matcher_type: str | None = None,
    ) -> list[MatchResult]:
        """Return match results for a user, newest first.

        The ``job`` relationship is eagerly loaded via ``selectinload`` so that
        the route layer can read ``match.job.title`` etc. without triggering
        lazy-load errors on the async session.  This adds one IN-query for the
        batch of jobs rather than one query per match (no N+1).
        """
        stmt = (
            select(MatchResult)
            .options(selectinload(MatchResult.job))
            .where(MatchResult.user_id == user_id)
        )
        if matcher_type is not None:
            stmt = stmt.where(MatchResult.matcher_type == matcher_type)
        stmt = (
            stmt.order_by(MatchResult.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_latest_match_results(
        self,
        user_id: uuid.UUID,
        resume_id: uuid.UUID,
    ) -> list[MatchResult]:
        """Return all match results for a specific user+resume pair, newest first."""
        stmt = (
            select(MatchResult)
            .where(
                MatchResult.user_id == user_id,
                MatchResult.resume_id == resume_id,
            )
            .order_by(MatchResult.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
