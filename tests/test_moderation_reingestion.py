"""
Narrowly targeted Stage-2 regression: re-encountering an existing vacancy
through the ingestion upsert (``backend.ingestion.sync._process_job``)
must NOT reset its editorial moderation status.

Verified code path (backend/ingestion/sync.py, _process_job):
  - existing-job update branch (lines ~357-385) assigns title, description,
    requirements, location*, classification fields, salary, deadline,
    last_seen/last_verified, missed_syncs=0, ingestion_status=ACTIVE and
    is_active=True — but never assigns ``moderation_status``.
  - new-job branch (lines ~410+) constructs Job(...) without
    moderation_status, so the ORM default ('approved') applies.

Therefore: a rejected vacancy stays rejected on re-ingestion, an approved
vacancy stays approved on ordinary updates, and a newly discovered vacancy
defaults to approved (Stage 1 compatibility contract).
"""

from __future__ import annotations

import uuid

import pytest
from backend.ingestion.schema import NormalizedJob
from backend.ingestion.sync import _process_job
from backend.models.enums import ModerationStatus, SourceType
from backend.models.ingestion import IngestionSource
from backend.models.job import Job
from sqlalchemy import select


async def _make_source(db_session) -> IngestionSource:
    source = IngestionSource(
        id=uuid.uuid4(),
        name=f"reingest-source-{uuid.uuid4().hex[:8]}",
        organization_name="Re-ingestion Test Org",
        source_type=SourceType.API,
    )
    db_session.add(source)
    await db_session.flush()
    return source


def _norm(source: IngestionSource, external_id: str, title: str) -> NormalizedJob:
    return NormalizedJob(
        title=title,
        company="ReIngestCo",
        application_url=f"https://example.com/apply/{external_id}",
        source_name=source.name,
        external_id=external_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "initial_status",
    [ModerationStatus.REJECTED, ModerationStatus.PENDING, ModerationStatus.APPROVED],
)
async def test_reingestion_preserves_moderation_status(db_session, initial_status):
    """Re-encountering a job via _process_job never resets its moderation."""
    source = await _make_source(db_session)
    norm = _norm(source, "reing-1", "Re-ingested Role")

    action = await _process_job(
        db_session, norm, db_source=source, seen_external_ids=set()
    )
    await db_session.flush()
    assert action == "created"

    result = await db_session.execute(
        select(Job).where(Job.external_id == "reing-1")
    )
    job = result.scalar_one()
    assert job.moderation_status == ModerationStatus.APPROVED  # new job default

    # Simulate the admin moderation action (approve/reject/leave pending).
    job.moderation_status = initial_status
    await db_session.flush()

    # Re-encounter the same record (same external_id -> dedupe hit -> update).
    reingest = _norm(source, "reing-1", "Re-ingested Role (changed title)")
    action2 = await _process_job(
        db_session, reingest, db_source=source, seen_external_ids=set()
    )
    await db_session.flush()
    await db_session.refresh(job)

    assert action2 == "updated"
    assert job.moderation_status == initial_status, (
        "re-ingestion must not reset moderation_status; the update branch "
        "must leave the editorial decision untouched"
    )
    # Ordinary updates did go through:
    assert job.title == "Re-ingested Role (changed title)"


@pytest.mark.asyncio
async def test_newly_discovered_job_defaults_to_approved(db_session):
    """A brand-new ingested vacancy receives the intended default (approved)."""
    source = await _make_source(db_session)
    norm = _norm(source, "reing-new-1", "Brand New Role")

    action = await _process_job(
        db_session, norm, db_source=source, seen_external_ids=set()
    )
    await db_session.flush()
    assert action == "created"

    result = await db_session.execute(
        select(Job).where(Job.external_id == "reing-new-1")
    )
    job = result.scalar_one()
    assert job.moderation_status == ModerationStatus.APPROVED
    assert job.is_active is True
