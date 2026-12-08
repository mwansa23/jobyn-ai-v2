"""Job-domain models.

``Job`` records a job posting (internal or aggregated from an external source).
``MatchResult`` captures the outcome of scoring a user's resume against a job,
and ``Application`` tracks the user's progression through a job's pipeline.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.orm import relationship as orm_relationship

from backend.database.base_class import Base
from backend.models.enums import (
    ApplicationStatus,
    EmploymentType,
    ExperienceLevel,
    IngestionStatus,
    JobCategory,
    JobSource,
    LocationType,
    ModerationStatus,
    RemoteEligibility,
    enum_column,
)
from backend.models.mixins import (
    SoftDeleteMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)

if TYPE_CHECKING:
    from backend.models.ingestion import JobIngestionSource
    from backend.models.resume import Resume
    from backend.models.user import User


class Job(UUIDPrimaryKeyMixin, TimestampMixin, SoftDeleteMixin, Base):
    """A job posting that can be matched against a candidate's resume."""

    __tablename__ = "jobs"

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    company_logo_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    location_type: Mapped[LocationType | None] = mapped_column(
        enum_column(LocationType),
        nullable=True,
    )
    employment_type: Mapped[EmploymentType | None] = mapped_column(
        enum_column(EmploymentType),
        nullable=True,
    )
    experience_level: Mapped[ExperienceLevel | None] = mapped_column(
        enum_column(ExperienceLevel),
        nullable=True,
    )
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    salary_currency: Mapped[str] = mapped_column(
        String(3),
        default="USD",
        server_default="USD",
        nullable=False,
    )
    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=text("true"),
        nullable=False,
    )
    source: Mapped[JobSource] = mapped_column(
        enum_column(JobSource),
        default=JobSource.INTERNAL,
        server_default=JobSource.INTERNAL.value,
        nullable=False,
    )
    external_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    # ------------------------------------------------------------------
    # Ingestion metadata (added by Job Ingestion Engine)
    # ------------------------------------------------------------------
    # These columns are NULL for internally-created jobs (source=INTERNAL)
    # and populated by the ingestion pipeline for externally-sourced jobs.

    canonical_key: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
        index=True,
        comment="Stable deduplication key: sha256(source_name+external_id or application_url)",
    )
    external_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="Original ID from the source ATS/API",
    )
    source_name: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
        comment="Short source identifier, e.g. greenhouse, lever, reliefweb",
    )
    source_url: Mapped[str | None] = mapped_column(
        String(1024),
        nullable=True,
        comment="URL of the original job posting page at the source",
    )
    attribution: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="Attribution / credit line required by the source",
    )
    country: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
    )
    province: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
        comment="Administrative region / province, e.g. Lusaka Province",
    )
    city: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
    )
    remote_eligibility: Mapped[RemoteEligibility | None] = mapped_column(
        enum_column(RemoteEligibility),
        nullable=True,
        index=True,
    )
    category: Mapped[JobCategory | None] = mapped_column(
        enum_column(JobCategory),
        nullable=True,
        index=True,
        comment="Deterministic keyword-based job category",
    )
    requirements: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="Requirements section separate from description, if provided",
    )
    deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
        comment="Application deadline; distinct from expires_at (which is our internal expiry)",
    )
    ingestion_status: Mapped[IngestionStatus | None] = mapped_column(
        enum_column(IngestionStatus),
        nullable=True,
        index=True,
        server_default=IngestionStatus.ACTIVE.value,
        comment="Lifecycle state managed by the ingestion engine",
    )
    moderation_status: Mapped[ModerationStatus] = mapped_column(
        enum_column(ModerationStatus),
        default=ModerationStatus.APPROVED,
        server_default=ModerationStatus.APPROVED.value,
        nullable=False,
        index=True,
        comment="Editorial moderation state: pending/approved/rejected",
    )
    first_seen: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="When this job was first fetched from the source",
    )
    last_seen: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
        comment="Last time this job appeared in a successful source sync",
    )
    last_verified: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Last time the job was confirmed active at the source",
    )
    missed_syncs: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default=text("0"),
        nullable=False,
        comment="Consecutive successful syncs where this job was absent",
    )

    created_by_user: Mapped[User | None] = orm_relationship(
        back_populates="created_jobs",
        foreign_keys=[created_by_user_id],
    )
    match_results: Mapped[list[MatchResult]] = orm_relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    applications: Mapped[list[Application]] = orm_relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    ingestion_sources: Mapped[list["JobIngestionSource"]] = orm_relationship(  # type: ignore[name-defined]
        back_populates="job",
        cascade="all, delete-orphan",
    )


class MatchResult(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """The computed match between a user's resume and a job."""

    __tablename__ = "match_results"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    resume_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("resumes.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    match_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    matched_skills: Mapped[list | None] = mapped_column(JSON, nullable=True)
    missing_skills: Mapped[list | None] = mapped_column(JSON, nullable=True)
    strengths: Mapped[list | None] = mapped_column(JSON, nullable=True)
    weaknesses: Mapped[list | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    matcher_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="deterministic",
    )

    user: Mapped[User] = orm_relationship(back_populates="match_results")
    resume: Mapped[Resume | None] = orm_relationship(back_populates="match_results")
    job: Mapped[Job] = orm_relationship(back_populates="match_results")


class Application(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A user's application for a job and its pipeline status."""

    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("user_id", "job_id", name="uq_applications_user_job"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    resume_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("resumes.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[ApplicationStatus] = mapped_column(
        enum_column(ApplicationStatus),
        default=ApplicationStatus.DRAFT,
        server_default=ApplicationStatus.DRAFT.value,
        nullable=False,
    )
    cover_letter: Mapped[str | None] = mapped_column(Text, nullable=True)
    applied_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_activity_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resume_version: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = orm_relationship(back_populates="applications")
    job: Mapped[Job] = orm_relationship(back_populates="applications")
    resume: Mapped[Resume | None] = orm_relationship(back_populates="applications")
