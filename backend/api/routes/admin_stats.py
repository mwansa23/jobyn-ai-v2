"""Administrator platform statistics endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, require_admin
from backend.models.ingestion import ComplianceEvent
from backend.models.job import Application, Job
from backend.models.tailored_cv import TailoredCV
from backend.models.tailoring_analysis import TailoringAnalysis
from backend.models.user import User
from backend.schemas.admin_stats import PlatformStats
from backend.schemas.user import UserRead

router = APIRouter(prefix="/admin", tags=["Admin Stats"])


@router.get(
    "/me",
    response_model=UserRead,
    summary="Return the current admin user, bootstrapping if needed",
)
async def get_admin_me(
    current_admin: User = Depends(require_admin),
) -> UserRead:
    """Return the current user's profile after admin role verification.

    This endpoint is intentionally protected by require_admin so that
    ADMIN_EMAILS bootstrap fires on first access. The React frontend
    calls this instead of GET /api/v1/auth/me when checking admin access,
    which triggers bootstrap_admin() for users whose email is in ADMIN_EMAILS
    but whose DB role hasn't been updated yet.
    """
    return UserRead.model_validate(current_admin)


async def _count(session: AsyncSession, stmt) -> int:
    result = await session.execute(stmt)
    return result.scalar_one() or 0


@router.get(
    "/stats",
    response_model=PlatformStats,
    summary="Platform summary statistics",
)
async def get_platform_stats(
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> PlatformStats:
    total_users = await _count(
        session,
        select(func.count(User.id)).where(User.deleted_at.is_(None)),
    )
    active_users = await _count(
        session,
        select(func.count(User.id)).where(
            User.is_active.is_(True),
            User.deleted_at.is_(None),
        ),
    )
    admin_users = await _count(
        session,
        select(func.count(User.id)).where(
            User.role == "admin",
            User.deleted_at.is_(None),
        ),
    )
    total_jobs = await _count(
        session,
        select(func.count(Job.id)).where(Job.deleted_at.is_(None)),
    )
    active_jobs = await _count(
        session,
        select(func.count(Job.id)).where(
            Job.is_active.is_(True),
            Job.deleted_at.is_(None),
        ),
    )
    total_applications = await _count(
        session,
        select(func.count(Application.id)),
    )
    cv_tailoring_sessions = await _count(
        session,
        select(func.count(TailoringAnalysis.id)).where(
            TailoringAnalysis.deleted_at.is_(None),
        ),
    )
    tailored_cvs_generated = await _count(
        session,
        select(func.count(TailoredCV.id)).where(
            TailoredCV.deleted_at.is_(None),
        ),
    )
    csv_imports_total = await _count(
        session,
        select(func.count(ComplianceEvent.id)).where(
            ComplianceEvent.notes.like("%admin_csv_import%"),
        ),
    )

    return PlatformStats(
        total_users=total_users,
        active_users=active_users,
        admin_users=admin_users,
        total_jobs=total_jobs,
        active_jobs=active_jobs,
        total_applications=total_applications,
        cv_tailoring_sessions=cv_tailoring_sessions,
        tailored_cvs_generated=tailored_cvs_generated,
        csv_imports_total=csv_imports_total,
    )
