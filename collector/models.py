"""Pydantic model for a normalized collected vacancy.

This mirrors the Stage-3 ``CollectorJobIn`` contract in
``backend/schemas/collector.py`` EXACTLY (field names, limits, defaults,
``extra="forbid"``) so payloads are accepted by
``POST /api/v1/collector/jobs``.  The collector never imports backend
code; limits below are hardcoded copies of the Stage-3 schema.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

# Limits copied from backend/schemas/collector.py (Stage 3 contract).
MAX_TITLE = 500
MAX_COMPANY = 500
MAX_URL = 2048
MAX_SOURCE_NAME = 100
MAX_EXTERNAL_ID = 512
MAX_ATTRIBUTION = 1000
MAX_LOCATION = 500
MAX_COUNTRY = 100
MAX_PROVINCE = 150
MAX_CITY = 150
MAX_REMOTE_ELIGIBILITY = 50
MAX_DESCRIPTION = 100_000
MAX_REQUIREMENTS = 100_000
MAX_EMPLOYMENT_TYPE = 50
MAX_EXPERIENCE_LEVEL = 50
MAX_CATEGORY = 50
MAX_DEPARTMENT = 200
MAX_SENIORITY = 100
MAX_CURRENCY = 8

MAX_BATCH = 200


class CollectedVacancy(BaseModel):
    """One normalized vacancy record submitted to the ingest endpoint."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Required
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    company: str = Field(min_length=1, max_length=MAX_COMPANY)
    application_url: str = Field(min_length=1, max_length=MAX_URL)

    # Source identity
    source_name: str = Field(default="", max_length=MAX_SOURCE_NAME)
    external_id: str = Field(default="", max_length=MAX_EXTERNAL_ID)
    source_url: str = Field(default="", max_length=MAX_URL)
    attribution: str = Field(default="", max_length=MAX_ATTRIBUTION)

    # Location
    location: str = Field(default="", max_length=MAX_LOCATION)
    country: str = Field(default="", max_length=MAX_COUNTRY)
    province: str = Field(default="", max_length=MAX_PROVINCE)
    city: str = Field(default="", max_length=MAX_CITY)
    remote_eligibility: str = Field(default="", max_length=MAX_REMOTE_ELIGIBILITY)

    # Job details
    description: str = Field(default="", max_length=MAX_DESCRIPTION)
    requirements: str = Field(default="", max_length=MAX_REQUIREMENTS)
    employment_type: str = Field(default="", max_length=MAX_EMPLOYMENT_TYPE)
    experience_level: str = Field(default="", max_length=MAX_EXPERIENCE_LEVEL)
    category: str = Field(default="", max_length=MAX_CATEGORY)
    department: str = Field(default="", max_length=MAX_DEPARTMENT)
    seniority: str = Field(default="", max_length=MAX_SENIORITY)

    # Dates
    date_posted: datetime | None = None
    deadline: datetime | None = None

    # Salary
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", max_length=MAX_CURRENCY)
