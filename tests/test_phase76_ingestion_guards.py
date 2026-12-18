"""Phase 7.6B — ingestion guards: deadline expiry + employer refresh.

Focused ``_process_job`` tests (isolated test database, no network, no
external requests).  Mirrors the fixtures pattern of
``tests/test_collector_ingestion.py``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from backend.ingestion.schema import NormalizedJob
from backend.ingestion.sync import _process_job
from backend.models.enums import (
    IngestionStatus,
    ModerationStatus,
    SourceType,
)
from backend.models.ingestion import IngestionSource
from backend.models.job import Job
from sqlalchemy import select

UNIQUE = uuid.uuid4().hex[:8]


def _source() -> IngestionSource:
    return IngestionSource(
        id=uuid.uuid4(),
        name=f"phase76-source-{UNIQUE}-{uuid.uuid4().hex[:6]}",
        organization_name="Phase 7.6B Test Source",
        source_type=SourceType.API,
    )


def _norm(ext: str, *, deadline=None, company="CollectorCo", location="Lusaka") -> NormalizedJob:
    return NormalizedJob(
        title="Phase 7.6B Guard Role",
        company=company,
        application_url=f"https://example.com/phase76/{ext}",
        source_name="gha_collector",
        external_id=ext,
        location=location,
        description="Guard test vacancy description.",
        deadline=deadline,
    )


def _past() -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=30)


def _future() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=30)


async def _fetch(db_session, ext: str) -> Job | None:
    result = await db_session.execute(select(Job).where(Job.external_id == ext))
    return result.scalar_one_or_none()


@pytest.mark.asyncio
async def test_expired_deadline_create_deactivates_and_preserves_pending(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-exp-create-{UNIQUE}"
    action = await _process_job(
        db_session,
        _norm(ext, deadline=_past()),
        db_source=source,
        seen_external_ids=set(),
        new_moderation_status=ModerationStatus.PENDING,
    )
    await db_session.flush()
    assert action == "created"

    job = await _fetch(db_session, ext)
    assert job is not None
    assert job.is_active is False
    assert job.ingestion_status == IngestionStatus.EXPIRED
    assert job.moderation_status == ModerationStatus.PENDING


@pytest.mark.asyncio
async def test_future_deadline_create_stays_active(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-fut-create-{UNIQUE}"
    await _process_job(
        db_session,
        _norm(ext, deadline=_future()),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    job = await _fetch(db_session, ext)
    assert job is not None
    assert job.is_active is True
    assert job.ingestion_status == IngestionStatus.ACTIVE
    assert job.moderation_status == ModerationStatus.APPROVED


@pytest.mark.asyncio
async def test_missing_deadline_never_deactivates(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    for ext in (f"p76-missing-create-{UNIQUE}", f"p76-missing-update-{UNIQUE}"):
        await _process_job(
            db_session, _norm(ext), db_source=source, seen_external_ids=set()
        )
        await _process_job(
            db_session, _norm(ext), db_source=source, seen_external_ids=set()
        )
        await db_session.flush()
        job = await _fetch(db_session, ext)
        assert job.is_active is True
        assert job.ingestion_status == IngestionStatus.ACTIVE


@pytest.mark.asyncio
async def test_update_none_deadline_preserves_existing_future(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-keep-dl-{UNIQUE}"
    future = _future()
    await _process_job(
        db_session,
        _norm(ext, deadline=future),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()
    await _process_job(
        db_session, _norm(ext, deadline=None), db_source=source, seen_external_ids=set()
    )
    await db_session.flush()

    job = await _fetch(db_session, ext)
    assert job.deadline is not None
    assert job.deadline.date() == future.date()
    assert job.is_active is True


@pytest.mark.asyncio
async def test_expired_update_marks_inactive_and_keeps_moderation(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-exp-update-{UNIQUE}"
    await _process_job(
        db_session,
        _norm(ext, deadline=_future()),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()
    job = await _fetch(db_session, ext)
    assert job.moderation_status == ModerationStatus.APPROVED

    await _process_job(
        db_session,
        _norm(ext, deadline=_past()),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    job = await _fetch(db_session, ext)
    assert job.is_active is False
    assert job.ingestion_status == IngestionStatus.EXPIRED
    assert job.moderation_status == ModerationStatus.APPROVED


@pytest.mark.asyncio
async def test_weak_employer_refreshed_by_reliable_incoming(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-emp-refresh-{UNIQUE}"
    await _process_job(
        db_session,
        _norm(ext, company="Foshizo Jobs"),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    await _process_job(
        db_session,
        _norm(ext, company="Zambia Statistics Agency"),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    job = await _fetch(db_session, ext)
    assert job.company_name == "Zambia Statistics Agency"


@pytest.mark.asyncio
async def test_genuine_employer_never_downgraded_to_portal(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-emp-keep-{UNIQUE}"
    await _process_job(
        db_session,
        _norm(ext, company="Acme Ltd"),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    await _process_job(
        db_session,
        _norm(ext, company="GoZambiaJobs"),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    job = await _fetch(db_session, ext)
    assert job.company_name == "Acme Ltd"


@pytest.mark.asyncio
async def test_existing_location_never_erased_by_empty_input(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-loc-keep-{UNIQUE}"
    await _process_job(
        db_session,
        _norm(ext, location="Lusaka"),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    await _process_job(
        db_session,
        _norm(ext, location=""),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    job = await _fetch(db_session, ext)
    assert job.location == "Lusaka"


@pytest.mark.asyncio
async def test_internal_user_row_excluded_from_collector_corrections(db_session):
    source = _source()
    db_session.add(source)
    await db_session.flush()

    ext = f"p76-internal-{UNIQUE}"
    await _process_job(
        db_session,
        _norm(ext, deadline=_future(), company="Acme Ltd"),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    # Mark the row as user-created and weaken its employer — through the
    # same db_session so fixture-transaction visibility is preserved.
    job = await _fetch(db_session, ext)
    assert job is not None
    job.created_by_user_id = uuid.uuid4()
    job.company_name = "Foshizo Jobs"
    await db_session.flush()

    await _process_job(
        db_session,
        _norm(ext, deadline=_past(), company="Zambia Statistics Agency"),
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    job = await _fetch(db_session, ext)
    assert job is not None
    assert job.company_name == "Foshizo Jobs"  # collector must not rewrite
    assert job.is_active is True  # collector must not deactivate
    assert job.ingestion_status == IngestionStatus.ACTIVE
