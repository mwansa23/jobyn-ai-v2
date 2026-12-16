"""Pydantic schemas for job and match-result endpoints.

Follows the same conventions as ``backend/schemas/resume.py``:
- All read schemas inherit ``ORMModel`` (``from_attributes=True`` via base).
- Write/input schemas use plain ``BaseModel``.
- ``PaginatedResponse`` from ``schemas/common.py`` wraps list endpoints.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from backend.schemas.common import ORMModel, PaginatedResponse
from backend.models.enums import (
    EmploymentType,
    ExperienceLevel,
    JobCategory,
    LocationType,
    RemoteEligibility,
)


# ------------------------------------------------------------------ #
# Job update schema                                                    #
# ------------------------------------------------------------------ #


class JobUpdate(BaseModel):
    """Partial update payload for admin vacancy editing."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", min_length=1, max_length=255)
    description: str | None = None
    company_name: str = Field(default="", min_length=1, max_length=255)
    company_logo_url: str | None = Field(default=None, max_length=512)
    location: str | None = Field(default=None, max_length=255)
    location_type: LocationType | None = None
    employment_type: EmploymentType | None = None
    experience_level: ExperienceLevel | None = None
    remote_eligibility: RemoteEligibility | None = None
    category: JobCategory | None = None
    external_url: str | None = Field(default=None, max_length=512)
    province: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, max_length=100)
    deadline: datetime | None = None
    # Note: is_active is NOT in this schema — use dedicated deactivate/restore endpoints


# ------------------------------------------------------------------ #
# Job schemas                                                          #
# ------------------------------------------------------------------ #


class JobCreate(BaseModel):
    """Payload for creating an internal job posting."""

    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    company_name: str = Field(min_length=1, max_length=255)
    company_logo_url: str | None = Field(default=None, max_length=512)
    location: str | None = Field(default=None, max_length=255)
    location_type: str | None = None
    employment_type: str | None = None
    experience_level: str | None = None
    salary_min: Decimal | None = None
    salary_max: Decimal | None = None
    salary_currency: str = Field(default="USD", max_length=3)
    external_url: str | None = Field(default=None, max_length=512)


class JobRead(ORMModel):
    """Public representation of a job posting.

    ``posted_at`` is the ORM/DB column name.  ``alias="date_posted"`` causes:
      - Pydantic v2 to expose ``date_posted`` in the OpenAPI/JSON schema.
      - FastAPI (which serializes with ``by_alias=True``) to emit ``date_posted``
        in HTTP responses.
      - ``from_attributes=True`` to read the value from ``Job.posted_at``.
      - ``populate_by_name=True`` allows both names during deserialization.
    """

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    title: str
    description: str | None
    company_name: str
    company_logo_url: str | None
    location: str | None
    location_type: str | None
    employment_type: str | None
    experience_level: str | None
    salary_min: Decimal | None
    salary_max: Decimal | None
    salary_currency: str
    is_active: bool
    source: str
    external_url: str | None
    apply_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("apply_url", "external_url"),
    )
    created_at: datetime

    # ORM field name: posted_at  →  API/OpenAPI name: date_posted
    posted_at: datetime | None = Field(
        default=None,
        alias="date_posted",
        description="Date the job was originally posted at the source",
    )

    # Ingestion fields (null for internal/legacy jobs)
    country: str | None = None
    province: str | None = None
    city: str | None = None
    remote_eligibility: str | None = None
    category: str | None = None
    source_name: str | None = None
    attribution: str | None = None
    deadline: datetime | None = None
    last_verified: datetime | None = None
    ingestion_status: str | None = None
    moderation_status: str = "approved"


# ------------------------------------------------------------------ #
# Match result schemas                                                 #
# ------------------------------------------------------------------ #


class MatchResultRead(ORMModel):
    """A single AI-computed match between a resume and a job."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    resume_id: uuid.UUID | None
    job_id: uuid.UUID
    match_score: Decimal | None
    matched_skills: list[str] | None
    missing_skills: list[str] | None
    strengths: list[str] | None
    weaknesses: list[str] | None
    summary: str | None
    status: str | None
    matcher_type: str
    created_at: datetime

    # Vacancy identity — populated from the eagerly loaded MatchResult.job
    # relationship in the list_matches route handler.  All three fields are
    # nullable so that any defensive null-check in the route layer does not
    # break serialisation.
    job_title: str | None = None
    company_name: str | None = None
    job_location: str | None = None


# ------------------------------------------------------------------ #
# Job match response                                                   #
# ------------------------------------------------------------------ #


class JobMatchItem(BaseModel):
    """One ranked match entry in the AI response, enriched with DB ids."""

    match_result_id: uuid.UUID
    job_id: uuid.UUID
    job_title: str
    company: str
    match_score: int
    matching_skills: list[str]
    missing_skills: list[str]
    reason: str


class JobMatchResponse(BaseModel):
    """The full response returned by POST /jobs/match."""

    resume_id: uuid.UUID
    top_matches: list[JobMatchItem]
    overall_match_summary: str
    recommended_next_actions: list[str]


# ------------------------------------------------------------------ #
# Paginated wrappers                                                   #
# ------------------------------------------------------------------ #

JobListResponse = PaginatedResponse[JobRead]
MatchListResponse = PaginatedResponse[MatchResultRead]


# ------------------------------------------------------------------ #
# Deterministic match schemas                                          #
# ------------------------------------------------------------------ #


class DeterministicMatchItem(BaseModel):
    """One ranked match entry from the deterministic matching engine."""

    job_id: uuid.UUID
    job_title: str
    company: str
    location: str | None
    employment_type: str | None
    match_score: int
    match_level: str
    matched_skills: list[str]
    missing_skills: list[str]
    experience_match: bool
    role_match: bool
    recommendation: str
    skill_score: int
    experience_score: int
    role_score: int


class DeterministicMatchResponse(BaseModel):
    """Response for POST /jobs/deterministic-match."""

    resume_id: uuid.UUID
    total_jobs_evaluated: int
    matches: list[DeterministicMatchItem]
