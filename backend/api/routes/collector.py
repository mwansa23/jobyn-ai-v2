"""Machine-to-machine collector batch ingestion endpoint.

Authenticated by the dedicated ``X-Collector-Key`` header (see
``backend.api.deps.require_collector``), entirely separate from the
human-admin auth chain.  The endpoint reuses the ingestion engine's
``NormalizedJob`` contract and ``_process_job`` persistence path, so no
second ingestion implementation exists.

Behavioural contract:

- New records submitted here are created with ``moderation_status =
  pending`` (they are hidden from the public API until an admin approves).
- Re-submitted existing records are updated through the normal dedupe /
  upsert path and keep their current moderation status.
- Batches are processed atomically: a failed record rolls back the whole
  batch and the caller receives a 422 identifying the offending index.
- Empty batches are accepted and return a zero-count summary (chosen for
  consistency with idempotent polling collectors).
- One ComplianceEvent audit row is written per request; it never contains
  the collector key or any other credential.
"""

from __future__ import annotations  # noqa: I001

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, require_collector
from backend.ingestion.sanitize import sanitize_html, validate_application_url
from backend.ingestion.schema import NormalizedJob
from backend.ingestion.sync import _process_job
from backend.models.enums import (
    ComplianceEventType,
    ModerationStatus,
    PermissionStatus,
    SourceType,
)
from backend.models.ingestion import ComplianceEvent, IngestionSource
from backend.schemas.collector import (
    MAX_COLLECTOR_BATCH,
    CollectorBatchIn,
    CollectorJobIn,
    CollectorIngestResult,
)

router = APIRouter(prefix="/collector", tags=["Collector"])

COLLECTOR_SOURCE_NAME = "gha_collector"


def _to_normalized(record: CollectorJobIn, index: int) -> NormalizedJob:
    """Map one collector record onto the ingestion NormalizedJob contract."""

    app_url = validate_application_url(record.application_url)
    if not app_url:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"jobs[{index}]: application_url must be a valid http(s) URL.",
        )
    if record.salary_min is not None and record.salary_max is not None and (
        record.salary_max < record.salary_min
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"jobs[{index}]: salary_max must be >= salary_min.",
        )

    return NormalizedJob(
        title=record.title,
        company=record.company,
        application_url=app_url,
        source_name=record.source_name or COLLECTOR_SOURCE_NAME,
        external_id=record.external_id,
        source_url=record.source_url or app_url,
        attribution=record.attribution,
        location=record.location,
        country=record.country,
        province=record.province,
        city=record.city,
        remote_eligibility=record.remote_eligibility,
        description=sanitize_html(record.description),
        requirements=sanitize_html(record.requirements),
        employment_type=record.employment_type,
        experience_level=record.experience_level,
        category=record.category,
        department=record.department,
        seniority=record.seniority,
        date_posted=record.date_posted,
        deadline=record.deadline,
        salary_min=record.salary_min,
        salary_max=record.salary_max,
        currency=record.currency,
    )


async def _ensure_collector_source(session: AsyncSession) -> IngestionSource:
    """Return (or create) the stable IngestionSource for the collector."""
    result = await session.execute(
        select(IngestionSource).where(
            IngestionSource.name == COLLECTOR_SOURCE_NAME
        ).limit(1)
    )
    source = result.scalar_one_or_none()
    if source is None:
        source = IngestionSource(
            id=uuid.uuid4(),
            name=COLLECTOR_SOURCE_NAME,
            organization_name="Ghana collector pipeline",
            source_type=SourceType.API,
            base_url=None,
            permission_status=PermissionStatus.OFFICIAL_API,
            attribution_template="Collected via the Jobyn collector pipeline",
            active=True,
        )
        session.add(source)
        await session.flush()
    elif not source.is_ingestion_permitted():
        source.permission_status = PermissionStatus.OFFICIAL_API
        source.active = True
        await session.flush()
    return source


@router.post(
    "/jobs",
    response_model=CollectorIngestResult,
    status_code=status.HTTP_200_OK,
    summary="Ingest a batch of normalized vacancies (machine-to-machine)",
)
async def ingest_collector_jobs(
    batch: CollectorBatchIn,
    _: None = Depends(require_collector),
    session: AsyncSession = Depends(get_session),
) -> CollectorIngestResult:
    received = len(batch.jobs)

    # A hard cap, enforced again here even though the schema already
    # rejects oversized payloads, so the limit holds regardless of how the
    # body was validated.
    if received > MAX_COLLECTOR_BATCH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Batch exceeds the {MAX_COLLECTOR_BATCH}-record limit.",
        )

    source = await _ensure_collector_source(session)

    normalized: list[NormalizedJob] = []
    for index, record in enumerate(batch.jobs):
        normalized.append(_to_normalized(record, index))

    created = 0
    updated = 0
    rejected = 0

    try:
        for index, norm in enumerate(normalized):
            try:
                action = await _process_job(
                    session,
                    norm,
                    db_source=source,
                    seen_external_ids=set(),
                    new_moderation_status=ModerationStatus.PENDING,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        f"jobs[{index}]: the record could not be processed; "
                        "the whole batch was rolled back."
                    ),
                ) from exc
            if action == "created":
                created += 1
            elif action == "updated":
                updated += 1
            else:
                rejected += 1

        event = ComplianceEvent(
            id=uuid.uuid4(),
            source_id=source.id,
            event_type=ComplianceEventType.COLLECTOR_INGESTION,
            requester="collector-api",
            notes=json.dumps(
                {
                    "kind": "collector_ingestion",
                    "received": received,
                    "created": created,
                    "updated": updated,
                    "rejected": rejected,
                    "source_names": sorted({n.source_name for n in normalized}),
                    "external_ids": sorted(
                        n.external_id for n in normalized if n.external_id
                    ),
                    "status": "completed",
                },
                sort_keys=True,
            ),
        )
        session.add(event)
        # One commit for the whole batch: either every record and the audit
        # row land, or nothing does (atomic batch).
        await session.commit()
    except HTTPException:
        await session.rollback()
        raise
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "The batch was rejected and the database transaction was "
                "rolled back; no records were persisted."
            ),
        ) from exc

    return CollectorIngestResult(
        received=received,
        created=created,
        updated=updated,
        rejected=rejected,
        outcome="completed" if received else "empty_batch",
    )
