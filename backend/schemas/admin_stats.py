"""Schema for the admin platform statistics endpoint."""

from __future__ import annotations

from pydantic import BaseModel


class PlatformStats(BaseModel):
    total_users: int
    active_users: int
    admin_users: int
    total_jobs: int
    active_jobs: int
    total_applications: int
    cv_tailoring_sessions: int
    tailored_cvs_generated: int
    csv_imports_total: int
