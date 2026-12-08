"""Focused Stage-3 tests: secure machine-to-machine collector ingestion.

Covers:

- Dedicated ``X-Collector-Key`` authentication (valid / missing / wrong /
  empty / unconfigured), with the key never appearing in response bodies.
- Batch validation: valid batch, empty batch, 200-record cap, malformed
  records, and rejection of privileged fields such as ``moderation_status``.
- Moderation: new collector records are ``pending``; generic ingestion
  (``_process_job`` default) and re-ingestion keep existing decisions;
  duplicate submissions create no second row.
- Batch-level ComplianceEvent audit with counts and no credential material.
- Regression: admin endpoints still require ``require_admin``.
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from backend.core.config import get_settings
from backend.database.session import async_session_factory
from backend.ingestion.schema import NormalizedJob
from backend.ingestion.sync import _process_job
from backend.models.enums import ModerationStatus, SourceType
from backend.models.ingestion import ComplianceEvent, IngestionSource
from backend.models.job import Job
from pydantic import SecretStr
from sqlalchemy import select

COLLECTOR_URL = "/api/v1/collector/jobs"

# Clearly synthetic test key — never a real credential.
TEST_KEY = "test-collector-key-0000"


# ------------------------------------------------------------------ #
# Helpers / fixtures                                                  #
# ------------------------------------------------------------------ #


@pytest.fixture
def collector_key(monkeypatch):
    """Configure a synthetic collector key for the duration of a test."""
    monkeypatch.setattr(
        get_settings(), "COLLECTOR_API_KEY", SecretStr(TEST_KEY), raising=True
    )
    return TEST_KEY


def _record(index: int = 0, **overrides) -> dict:
    uid = uuid.uuid4().hex[:10]
    payload = {
        "title": f"Collector Role {index}",
        "company": "CollectorCo",
        "application_url": f"https://example.com/collector/{uid}",
        "external_id": f"col-{uid}",
        "source_name": "gha_collector",
        "description": "Collected vacancy description.",
        "location": "Lusaka, Zambia",
    }
    payload.update(overrides)
    return payload


def _post(client, jobs, key=TEST_KEY):
    headers = {"X-Collector-Key": key} if key is not None else {}
    return client.post(COLLECTOR_URL, json={"jobs": jobs}, headers=headers)


def _run(coro):
    return asyncio.run(coro)


async def _fetch_job(external_id: str):
    async with async_session_factory() as session:
        result = await session.execute(
            select(Job).where(Job.external_id == external_id)
        )
        return result.scalar_one_or_none()


async def _set_moderation(external_id: str, value: ModerationStatus) -> None:
    async with async_session_factory() as session:
        result = await session.execute(
            select(Job).where(Job.external_id == external_id)
        )
        job = result.scalar_one()
        job.moderation_status = value
        await session.commit()


async def _events_for_external_id(external_id: str) -> list[ComplianceEvent]:
    async with async_session_factory() as session:
        result = await session.execute(
            select(ComplianceEvent).where(
                ComplianceEvent.event_type == "collector_ingestion"
            )
        )
        events = result.scalars().all()
    return [
        e
        for e in events
        if external_id in (json.loads(e.notes or "{}").get("external_ids") or [])
    ]


# ------------------------------------------------------------------ #
# Authentication                                                      #
# ------------------------------------------------------------------ #


def test_valid_key_and_empty_batch_accepted(client, collector_key):
    """A valid key receives 200; an empty batch yields zero counts."""
    resp = _post(client, [])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body == {
        "received": 0,
        "created": 0,
        "updated": 0,
        "rejected": 0,
        "outcome": "empty_batch",
    }


def test_missing_header_401(client, collector_key):
    resp = _post(client, [_record()], key=None)
    assert resp.status_code == 401, resp.text
    assert "detail" in resp.json()


def test_wrong_key_401(client, collector_key):
    resp = _post(client, [_record()], key="not-the-configured-key")
    assert resp.status_code == 401, resp.text


def test_empty_supplied_header_401(client, collector_key):
    resp = _post(client, [_record()], key="")
    assert resp.status_code == 401, resp.text


def test_empty_configured_key_fails_safely(client, monkeypatch):
    """An empty configured key must never authenticate anything."""
    monkeypatch.setattr(
        get_settings(), "COLLECTOR_API_KEY", SecretStr(""), raising=True
    )
    resp = _post(client, [_record()], key="")
    assert resp.status_code == 401, resp.text
    resp = _post(client, [_record()], key="anything")
    assert resp.status_code == 401, resp.text


def test_unset_key_returns_503(client, monkeypatch):
    """With no key configured the endpoint reports a misconfiguration (503)."""
    monkeypatch.setattr(get_settings(), "COLLECTOR_API_KEY", None, raising=True)
    resp = _post(client, [_record()], key=TEST_KEY)
    assert resp.status_code == 503, resp.text


def test_key_never_in_response_bodies(client, collector_key):
    """The collector key must not leak into any response body."""
    for resp in (
        _post(client, []),
        _post(client, [_record()], key=None),
        _post(client, [_record()], key="wrong-key"),
    ):
        assert TEST_KEY not in resp.text
        assert "X-Collector-Key" not in resp.text


def test_invalid_batch_cannot_bypass_authentication(client, collector_key):
    """Auth fails before the oversized batch is even validated."""
    resp = _post(client, [_record(i) for i in range(201)], key="wrong")
    assert resp.status_code == 401, resp.text


def test_admin_endpoint_still_requires_admin(client, collector_key):
    """Admin routes keep requiring require_admin (no bypass via collector)."""
    resp = client.get("/api/v1/admin/jobs/import/template")
    assert resp.status_code == 401, resp.text


# ------------------------------------------------------------------ #
# Batch / record validation                                           #
# ------------------------------------------------------------------ #


def test_valid_batch_accepted(client, collector_key):
    resp = _post(client, [_record(1), _record(2)])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["received"] == 2
    assert body["created"] == 2
    assert body["updated"] == 0
    assert body["outcome"] == "completed"


def test_batch_of_200_accepted(client, collector_key):
    jobs = [_record(i) for i in range(200)]
    resp = _post(client, jobs)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["received"] == 200
    assert body["created"] == 200
    assert body["rejected"] == 0


def test_batch_of_201_rejected_422(client, collector_key):
    jobs = [_record(i) for i in range(201)]
    resp = _post(client, jobs)
    assert resp.status_code == 422, resp.text


def test_malformed_record_rejected_422(client, collector_key):
    bad = _record()
    bad.pop("company")
    resp = _post(client, [bad])
    assert resp.status_code == 422, resp.text


def test_invalid_application_url_rejected_422(client, collector_key):
    bad = _record(application_url="javascript:alert(1)")
    resp = _post(client, [bad])
    assert resp.status_code == 422, resp.text
    assert "jobs[0]" in resp.text


def test_moderation_status_field_rejected_422(client, collector_key):
    """Privileged fields are forbidden — the collector cannot self-approve."""
    payload = _record()
    payload["moderation_status"] = "approved"
    resp = _post(client, [payload])
    assert resp.status_code == 422, resp.text


# ------------------------------------------------------------------ #
# Moderation semantics                                                #
# ------------------------------------------------------------------ #


def test_new_collector_job_is_pending(client, collector_key):
    record = _record()
    resp = _post(client, [record])
    assert resp.status_code == 200, resp.text
    assert resp.json()["created"] == 1

    job = _run(_fetch_job(record["external_id"]))
    assert job is not None
    assert job.moderation_status == ModerationStatus.PENDING


@pytest.mark.asyncio
async def test_generic_process_job_still_approved(db_session):
    """The default ``_process_job`` path keeps creating approved jobs."""
    source = IngestionSource(
        id=uuid.uuid4(),
        name=f"generic-source-{uuid.uuid4().hex[:8]}",
        organization_name="Generic Source Org",
        source_type=SourceType.API,
    )
    db_session.add(source)
    await db_session.flush()

    norm = NormalizedJob(
        title="Generic Ingested Role",
        company="GenericCo",
        application_url="https://example.com/generic/1",
        source_name=source.name,
        external_id="generic-1",
    )
    action = await _process_job(
        db_session, norm, db_source=source, seen_external_ids=set()
    )
    await db_session.flush()
    assert action == "created"

    result = await db_session.execute(
        select(Job).where(Job.external_id == "generic-1")
    )
    job = result.scalar_one()
    assert job.moderation_status == ModerationStatus.APPROVED


def test_manual_job_creation_still_approved(client, collector_key):
    """POST /api/v1/jobs (manual path) keeps the approved default."""
    email = f"collector_{uuid.uuid4().hex[:8]}@example.com"
    client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "topsecret99", "full_name": "Collector"},
    )
    login = client.post(
        "/api/v1/auth/login", json={"email": email, "password": "topsecret99"}
    )
    token = login.json()["access_token"]

    resp = client.post(
        "/api/v1/jobs",
        json={
            "title": "Manual Job Stays Approved",
            "company_name": "ManualCo",
            "description": "Manual creation path.",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["moderation_status"] == "approved"


@pytest.mark.parametrize(
    "status",
    ["approved", "pending", "rejected"],
)
def test_reingestion_preserves_moderation(client, collector_key, status):
    """A re-submitted collector record never resets its moderation state."""
    record = _record()
    first = _post(client, [record])
    assert first.status_code == 200, first.text
    assert first.json()["created"] == 1

    external_id = record["external_id"]
    _run(_set_moderation(external_id, ModerationStatus(status)))

    second = _post(client, [record])
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["created"] == 0
    assert body["updated"] == 1

    job = _run(_fetch_job(external_id))
    assert job.moderation_status == ModerationStatus(status)


def test_duplicate_submission_creates_no_second_row(client, collector_key):
    """The same external_id across two batches yields exactly one Job row."""
    record = _record()
    first = _post(client, [record])
    assert first.status_code == 200, first.text
    second = _post(client, [record])
    assert second.status_code == 200, second.text
    assert second.json()["created"] == 0
    assert second.json()["updated"] == 1

    async def count_jobs() -> int:
        async with async_session_factory() as session:
            result = await session.execute(
                select(Job).where(Job.external_id == record["external_id"])
            )
            return len(result.scalars().all())

    assert _run(count_jobs()) == 1


# ------------------------------------------------------------------ #
# Audit                                                               #
# ------------------------------------------------------------------ #


def test_audit_event_written_without_credentials(client, collector_key):
    record = _record()
    resp = _post(client, [record, _record(2)])
    assert resp.status_code == 200, resp.text

    events = _run(_events_for_external_id(record["external_id"]))
    assert events, "expected a collector_ingestion audit event for the batch"
    event = events[-1]
    assert event.requester == "collector-api"
    notes = json.loads(event.notes or "{}")
    assert notes["kind"] == "collector_ingestion"
    assert notes["received"] == 2
    assert notes["created"] == 2
    assert "gha_collector" in notes["source_names"]

    # No credential material in the audit row.
    assert TEST_KEY not in (event.notes or "")
    assert TEST_KEY not in (event.requester or "")
