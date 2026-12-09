"""Focused tests for the Stage-1 vacancy moderation foundation.

Covers the ``jobs.moderation_status`` column added in Stage 1 of the Zambia
vacancy-collection plan:

- ORM default: a newly constructed Job is ``approved``.
- Allowed states: pending/approved/rejected persist; anything else is
  rejected by the portable enum column.
- Existing creation paths (internal POST /jobs, ingestion ``_process_job``)
  keep ``approved`` without setting the field explicitly.
- ``JobRead`` serializes the new field.
- The Alembic migration backfills existing rows to ``approved`` and creates
  the ``ix_jobs_moderation_status`` index (verified via offline SQL
  generation — no database is contacted).
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from backend.database.session import async_session_factory
from backend.ingestion.schema import NormalizedJob
from backend.ingestion.sync import _process_job
from backend.models.enums import ModerationStatus, SourceType
from backend.models.ingestion import IngestionSource
from backend.models.job import Job
from backend.schemas.job import JobRead
from sqlalchemy import select
from sqlalchemy.exc import StatementError

REPO_ROOT = Path(__file__).resolve().parents[1]

JOBS_URL = "/api/v1/jobs"


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------------ #
# ORM default + allowed states                                        #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_new_job_defaults_to_approved(db_session):
    """A Job constructed without moderation_status is approved."""
    job = Job(title="Moderation Default", company_name="DefaultCo")
    db_session.add(job)
    await db_session.flush()
    await db_session.refresh(job)
    assert job.moderation_status == ModerationStatus.APPROVED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [ModerationStatus.PENDING, ModerationStatus.APPROVED, ModerationStatus.REJECTED],
)
async def test_all_moderation_states_persist(db_session, status):
    """Each of the three approved states round-trips through the database."""
    job = Job(
        title=f"State {status.value}",
        company_name="StateCo",
        moderation_status=status,
    )
    db_session.add(job)
    await db_session.flush()
    await db_session.refresh(job)
    assert job.moderation_status == status


@pytest.mark.asyncio
async def test_invalid_moderation_state_rejected(db_session):
    """A value outside the enum is rejected at flush time."""
    job = Job(
        title="Bad State",
        company_name="BadCo",
        moderation_status=12345,  # not a ModerationStatus member/value
    )
    db_session.add(job)
    with pytest.raises(StatementError):
        await db_session.flush()
    await db_session.rollback()


def test_invalid_moderation_string_rejected_by_enum():
    """The ModerationStatus enum itself rejects unknown values."""
    with pytest.raises(ValueError):
        ModerationStatus("quarantined")  # type: ignore[arg-type]


# ------------------------------------------------------------------ #
# Existing creation paths retain approved                             #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_process_job_creates_approved_job(db_session):
    """Ingestion/CSV ``_process_job`` leaves the default to do its work."""
    source = IngestionSource(
        id=uuid.uuid4(),
        name=f"test-source-{uuid.uuid4().hex[:8]}",
        organization_name="Test Source Org",
        source_type=SourceType.API,
    )
    db_session.add(source)
    await db_session.flush()

    norm = NormalizedJob(
        title="Ingested Role",
        company="IngestCo",
        application_url="https://example.com/apply/1",
        source_name=source.name,
        external_id="ext-1",
    )
    action = await _process_job(
        db_session,
        norm,
        db_source=source,
        seen_external_ids=set(),
    )
    await db_session.flush()

    assert action == "created"
    result = await db_session.execute(
        select(Job).where(Job.external_id == "ext-1")
    )
    job = result.scalar_one()
    assert job.moderation_status == ModerationStatus.APPROVED
    assert job.source.value == "external"


def test_create_job_api_returns_approved(client):
    """POST /jobs (existing internal creation path) creates an approved job."""
    email = f"moderation_{uuid.uuid4().hex[:8]}@example.com"
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "topsecret99", "full_name": "Mod Tester"},
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "topsecret99"},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]

    resp = client.post(
        JOBS_URL,
        json={
            "title": "Moderation API Job",
            "company_name": "ApiCo",
            "description": "Created through the existing internal endpoint.",
        },
        headers=_auth_header(token),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["moderation_status"] == "approved"

    # The persisted row matches the response.
    job_id = uuid.UUID(body["id"])

    def fetch_job():
        import asyncio

        async def _run():
            async with async_session_factory() as session:
                return await session.get(Job, job_id)

        return asyncio.run(_run())

    job = fetch_job()
    assert job is not None
    assert job.moderation_status == ModerationStatus.APPROVED


# ------------------------------------------------------------------ #
# JobRead serialization                                               #
# ------------------------------------------------------------------ #


def test_job_read_serializes_moderation_status():
    """JobRead exposes moderation_status, defaulting to approved."""
    job = Job(title="Schema Job", company_name="SchemaCo")
    job.moderation_status = ModerationStatus.PENDING
    read = JobRead.model_validate(
        {
            "id": uuid.uuid4(),
            "title": job.title,
            "description": None,
            "company_name": job.company_name,
            "company_logo_url": None,
            "location": None,
            "location_type": None,
            "employment_type": None,
            "experience_level": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "USD",
            "is_active": True,
            "source": "internal",
            "external_url": None,
            "created_at": "2026-01-01T00:00:00Z",
            "moderation_status": job.moderation_status.value,
        }
    )
    assert read.moderation_status == "pending"


def test_job_read_defaults_to_approved():
    """JobRead without an explicit moderation_status reports approved."""
    read = JobRead.model_validate(
        {
            "id": uuid.uuid4(),
            "title": "t",
            "description": None,
            "company_name": "c",
            "company_logo_url": None,
            "location": None,
            "location_type": None,
            "employment_type": None,
            "experience_level": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "USD",
            "is_active": True,
            "source": "internal",
            "external_url": None,
            "created_at": "2026-01-01T00:00:00Z",
        }
    )
    assert read.moderation_status == "approved"


# ------------------------------------------------------------------ #
# Migration backfill (offline SQL generation — no DB contacted)       #
# ------------------------------------------------------------------ #


def test_migration_backfills_approved_and_creates_index(capsys):
    """The e5a6b7c8d9e0 upgrade SQL backfills approved and adds the index."""
    import warnings

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    # Offline (SQL-only) mode renders the migration without connecting to
    # any database; the URL configured by conftest (isolated SQLite) is
    # never used for a connection.
    with warnings.catch_warnings():
        # alembic.ini predates the path_separator option; silence its
        # deprecation notice while generating offline SQL.
        warnings.simplefilter("ignore", DeprecationWarning)
        command.upgrade(cfg, "d9f34a72c1b6:e5a6b7c8d9e0", sql=True)
    sql = capsys.readouterr().out

    assert "moderation_status" in sql
    # New column carries server_default 'approved' …
    assert "'approved'" in sql
    # … existing rows are explicitly backfilled …
    assert "UPDATE jobs SET moderation_status = 'approved'" in sql
    # … and the index for admin / future public-gate queries is created.
    assert "ix_jobs_moderation_status" in sql
    # … and the CHECK constraint enforcing the three allowed values is added.
    assert "ck_jobs_moderation_status" in sql


def test_migration_revision_parent():
    """The migration chains onto the verified current head d9f34a72c1b6."""
    import importlib.util

    path = REPO_ROOT / "alembic" / "versions" / "e5a6b7c8d9e0_add_jobs_moderation_status.py"
    spec = importlib.util.spec_from_file_location("mod_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e5a6b7c8d9e0"
    assert module.down_revision == "d9f34a72c1b6"


def test_migration_check_constraint_in_upgrade_sql(capsys):
    """Upgrade SQL contains the ck_jobs_moderation_status CHECK constraint."""
    import warnings

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        command.upgrade(cfg, "d9f34a72c1b6:e5a6b7c8d9e0", sql=True)
    sql = capsys.readouterr().out

    assert "ck_jobs_moderation_status" in sql
    # All three allowed values must appear in the constraint expression.
    assert "'pending'" in sql
    assert "'approved'" in sql
    assert "'rejected'" in sql


def test_migration_drop_constraint_in_downgrade_sql(capsys):
    """Downgrade SQL drops the CHECK constraint before the index and column.

    The correct order is:
      1. DROP CONSTRAINT ck_jobs_moderation_status
      2. DROP INDEX ix_jobs_moderation_status
      3. DROP COLUMN moderation_status (via ALTER TABLE)
    All three operations must exist and appear in that sequence.
    """
    import warnings

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        command.downgrade(cfg, "e5a6b7c8d9e0:d9f34a72c1b6", sql=True)
    sql = capsys.readouterr().out
    sql_upper = sql.upper()

    # All three operations must be present.
    assert "DROP CONSTRAINT" in sql_upper, "DROP CONSTRAINT not found in downgrade SQL"
    assert "DROP INDEX" in sql_upper or "ix_jobs_moderation_status" in sql, \
        "index drop not found in downgrade SQL"
    assert "DROP COLUMN" in sql_upper, "DROP COLUMN not found in downgrade SQL"

    # Operations must appear in the correct order: constraint → index → column.
    pos_constraint = sql_upper.find("DROP CONSTRAINT")
    pos_index = sql.find("ix_jobs_moderation_status")
    pos_column = sql_upper.find("DROP COLUMN")

    assert pos_constraint < pos_index, (
        "DROP CONSTRAINT must precede the index drop in downgrade SQL"
    )
    assert pos_index < pos_column, (
        "index drop must precede DROP COLUMN in downgrade SQL"
    )
