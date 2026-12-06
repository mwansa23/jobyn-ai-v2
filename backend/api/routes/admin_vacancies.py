"""Administrator-only vacancy listing endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, require_admin
from backend.models.job import Job
from backend.models.user import User
from backend.schemas.job import JobListResponse, JobRead

router = APIRouter(prefix="/admin/jobs", tags=["Admin Vacancies"])


@router.get(
    "",
    response_model=JobListResponse,
    summary="List vacancies for administrator management",
)
async def list_admin_vacancies(
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
    q: Annotated[str | None, Query(max_length=255)] = None,
    is_active: bool | None = None,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> JobListResponse:
    """List non-archived jobs, including inactive jobs hidden from public discovery."""
    filters = [Job.deleted_at.is_(None)]
    search = (q or "").strip()
    if search:
        pattern = f"%{search}%"
        filters.append(or_(Job.title.ilike(pattern), Job.company_name.ilike(pattern)))
    if is_active is not None:
        filters.append(Job.is_active.is_(is_active))

    total_result = await session.execute(
        select(func.count(Job.id)).where(*filters)
    )
    jobs_result = await session.execute(
        select(Job)
        .where(*filters)
        .order_by(Job.created_at.desc(), Job.id)
        .offset(offset)
        .limit(limit)
    )
    jobs = jobs_result.scalars().all()

    return JobListResponse(
        items=[JobRead.model_validate(job) for job in jobs],
        total=total_result.scalar_one() or 0,
        offset=offset,
        limit=limit,
    )


@router.get(
    "/{job_id}",
    response_model=JobRead,
    summary="Get a vacancy for administrator review",
)
async def get_admin_vacancy(
    job_id: uuid.UUID,
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> JobRead:
    result = await session.execute(
        select(Job).where(Job.id == job_id, Job.deleted_at.is_(None))
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vacancy not found.",
        )
    return JobRead.model_validate(job)
