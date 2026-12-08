"""Request/response schemas for the machine-to-machine collector endpoint.

``CollectorJobIn`` mirrors the public fields of the ingestion
``NormalizedJob`` contract.  Both models use ``extra="forbid"`` so that any
privileged or unexpected field (notably ``moderation_status``) is rejected
with a 422 instead of being silently ignored.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

MAX_COLLECTOR_BATCH = 200


class CollectorJobIn(BaseModel):
    """One normalized vacancy record submitted by the collector."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Required
    title: str = Field(min_length=1, max_length=500)
    company: str = Field(min_length=1, max_length=500)
    application_url: str = Field(min_length=1, max_length=2048)

    # Source identity
    source_name: str = Field(default="", max_length=100)
    external_id: str = Field(default="", max_length=512)
    source_url: str = Field(default="", max_length=2048)
    attribution: str = Field(default="", max_length=1000)

    # Location
    location: str = Field(default="", max_length=500)
    country: str = Field(default="", max_length=100)
    province: str = Field(default="", max_length=150)
    city: str = Field(default="", max_length=150)
    remote_eligibility: str = Field(default="", max_length=50)

    # Job details
    description: str = Field(default="", max_length=100_000)
    requirements: str = Field(default="", max_length=100_000)
    employment_type: str = Field(default="", max_length=50)
    experience_level: str = Field(default="", max_length=50)
    category: str = Field(default="", max_length=50)
    department: str = Field(default="", max_length=200)
    seniority: str = Field(default="", max_length=100)

    # Dates
    date_posted: datetime | None = None
    deadline: datetime | None = None

    # Salary
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", max_length=8)


class CollectorBatchIn(BaseModel):
    """A batch of collector vacancy records (empty batches are accepted)."""

    model_config = ConfigDict(extra="forbid")

    jobs: list[CollectorJobIn] = Field(
        default_factory=list,
        max_length=MAX_COLLECTOR_BATCH,
        description="At most 200 records per request.",
    )


class CollectorIngestResult(BaseModel):
    """Summary of a collector ingestion batch."""

    received: int
    created: int
    updated: int
    rejected: int
    outcome: str
