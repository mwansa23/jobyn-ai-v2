"""Administrator-only vacancy listing and management endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, require_admin
from backend.models.enums import ModerationStatus
from backend.models.job import Job
from backend.models.user import User
from backend.repositories.job import JobRepository
from backend.schemas.job import JobListResponse, JobRead, JobUpdate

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
    moderation_status: (
        Literal["pending", "approved", "rejected"] | None
    ) = Query(
        default=None,
        description="Filter by moderation state: pending | approved | rejected",
    ),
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
    if moderation_status is not None:
        filters.append(
            Job.moderation_status == ModerationStatus(moderation_status)
        )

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


@router.patch(
    "/{job_id}",
    response_model=JobRead,
    summary="Partially update a vacancy",
)
async def update_admin_vacancy(
    job_id: uuid.UUID,
    payload: JobUpdate,
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> JobRead:
    """Apply a partial update to an existing non-deleted vacancy."""
    result = await session.execute(
        select(Job).where(Job.id == job_id, Job.deleted_at.is_(None))
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vacancy not found.",
        )
    updates = {
        field: getattr(payload, field)
        for field in payload.model_fields_set
    }
    if updates:
        repo = JobRepository(session, Job)
        await repo.update(job, **updates)
        await session.commit()
        await session.refresh(job)
    return JobRead.model_validate(job)


@router.delete(
    "/{job_id}",
    status_code=200,
    summary="Deactivate (soft-delete) a vacancy",
)
async def deactivate_admin_vacancy(
    job_id: uuid.UUID,
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Set is_active=False on a vacancy without physically removing it."""
    result = await session.execute(
        select(Job).where(Job.id == job_id, Job.deleted_at.is_(None))
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vacancy not found.",
        )
    if not job.is_active:
        return {"id": str(job_id), "is_active": False, "message": "Vacancy already deactivated."}
    repo = JobRepository(session, Job)
    await repo.update(job, is_active=False)
    await session.commit()
    return {"id": str(job_id), "is_active": False, "message": "Vacancy deactivated."}


@router.post(
    "/{job_id}/restore",
    response_model=JobRead,
    summary="Restore a deactivated vacancy",
)
async def restore_admin_vacancy(
    job_id: uuid.UUID,
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> JobRead:
    """Set is_active=True on a previously deactivated vacancy."""
    result = await session.execute(
        select(Job).where(Job.id == job_id, Job.deleted_at.is_(None))
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vacancy not found.",
        )
    repo = JobRepository(session, Job)
    await repo.update(job, is_active=True)
    await session.commit()
    await session.refresh(job)
    return JobRead.model_validate(job)


@router.post(
    "/{job_id}/approve",
    response_model=JobRead,
    summary="Approve a vacancy for public visibility",
)
async def approve_admin_vacancy(
    job_id: uuid.UUID,
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> JobRead:
    """Set moderation_status=approved on a vacancy (idempotent, no other fields)."""
    result = await session.execute(
        select(Job).where(Job.id == job_id, Job.deleted_at.is_(None))
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vacancy not found.",
        )
    if job.moderation_status != ModerationStatus.APPROVED:
        repo = JobRepository(session, Job)
        await repo.update(job, moderation_status=ModerationStatus.APPROVED)
        await session.commit()
        await session.refresh(job)
    return JobRead.model_validate(job)


@router.post(
    "/{job_id}/reject",
    response_model=JobRead,
    summary="Reject a vacancy (hides it from public visibility)",
)
async def reject_admin_vacancy(
    job_id: uuid.UUID,
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> JobRead:
    """Set moderation_status=rejected on a vacancy (idempotent, no other fields)."""
    result = await session.execute(
        select(Job).where(Job.id == job_id, Job.deleted_at.is_(None))
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vacancy not found.",
        )
    if job.moderation_status != ModerationStatus.REJECTED:
        repo = JobRepository(session, Job)
        await repo.update(job, moderation_status=ModerationStatus.REJECTED)
        await session.commit()
        await session.refresh(job)
    return JobRead.model_validate(job)
