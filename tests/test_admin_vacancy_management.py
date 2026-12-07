"""Focused tests for the new admin vacancy management endpoints.

Covers PATCH /{job_id}, DELETE /{job_id}, and POST /{job_id}/restore.
Does NOT touch or import from test_admin_csv_import.py.
Does NOT modify the 64 pre-existing Preview vacancies.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from backend.database.session import async_session_factory
from backend.models.job import Job
from backend.repositories.job import JobRepository

ADMIN_VACANCIES = "/api/v1/admin/jobs"
REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_job_sync(title: str, company: str = "Test Co") -> str:
    """Create a job directly via the repository and return its id string."""

    async def _run() -> str:
        async with async_session_factory() as session:
            repo = JobRepository(session, Job)
            job = await repo.create(title=title, company_name=company)
            await session.commit()
            return str(job.id)

    return asyncio.run(_run())


def _delete_job_sync(job_id: str) -> None:
    """Hard-delete a test job by id."""

    async def _run() -> None:
        async with async_session_factory() as session:
            job = await session.get(Job, uuid.UUID(job_id))
            if job is not None:
                await session.delete(job)
                await session.commit()

    asyncio.run(_run())


@pytest.fixture
def create_test_job():
    """Create a test job and hard-delete it after the test."""
    created_ids: list[str] = []

    def factory(title: str = "Test Vacancy", company: str = "Test Co") -> str:
        job_id = _create_job_sync(title, company)
        created_ids.append(job_id)
        return job_id

    yield factory

    for jid in created_ids:
        _delete_job_sync(jid)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_admin_can_edit_vacancy(client, create_persisted_admin_token, create_test_job):
    """PATCH title + company_logo_url → 200, fields updated in response."""
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"edit-{marker}@example.com")
    job_id = create_test_job(f"Original Title {marker}")

    response = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={"title": f"Updated Title {marker}", "company_logo_url": "https://example.com/logo.png"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["title"] == f"Updated Title {marker}"
    assert data["company_logo_url"] == "https://example.com/logo.png"
    assert data["id"] == job_id


def test_nonadmin_cannot_edit_vacancy(client, create_test_job):
    """PATCH by a regular user → 403."""
    marker = uuid.uuid4().hex
    job_id = create_test_job(f"NoAdmin Edit {marker}")

    # Register and log in as a non-admin
    email = f"nonadmin-edit-{marker}@example.com"
    client.post(REGISTER, json={"email": email, "password": "supersecret1", "full_name": "User"})
    login = client.post(LOGIN, json={"email": email, "password": "supersecret1"})
    assert login.status_code == 200
    token = login.json()["access_token"]

    response = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={"title": "Should Not Work"},
    )
    assert response.status_code == 403


def test_edit_nonexistent_vacancy(client, create_persisted_admin_token):
    """PATCH a random UUID → 404."""
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"edit-404-{marker}@example.com")
    fake_id = str(uuid.uuid4())

    response = client.patch(
        f"{ADMIN_VACANCIES}/{fake_id}",
        headers=_auth_header(token),
        json={"title": "Ghost"},
    )
    assert response.status_code == 404


def test_edit_partial_update_preserves_other_fields(
    client, create_persisted_admin_token, create_test_job
):
    """PATCH title only → company_name and other fields remain unchanged."""
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"partial-{marker}@example.com")
    original_company = f"Original Company {marker}"
    job_id = create_test_job(f"Original Title {marker}", company=original_company)

    response = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={"title": f"New Title {marker}"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["title"] == f"New Title {marker}"
    assert data["company_name"] == original_company


def test_admin_can_deactivate_vacancy(client, create_persisted_admin_token, create_test_job):
    """DELETE → 200, response confirms is_active=False."""
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"deactivate-{marker}@example.com")
    job_id = create_test_job(f"To Deactivate {marker}")

    response = client.delete(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["is_active"] is False
    assert data["id"] == job_id


def test_deactivate_idempotent(client, create_persisted_admin_token, create_test_job):
    """DELETE twice → both return 200 (idempotent, not 404)."""
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"idem-{marker}@example.com")
    job_id = create_test_job(f"Idempotent {marker}")

    r1 = client.delete(f"{ADMIN_VACANCIES}/{job_id}", headers=_auth_header(token))
    assert r1.status_code == 200, r1.text

    r2 = client.delete(f"{ADMIN_VACANCIES}/{job_id}", headers=_auth_header(token))
    assert r2.status_code == 200, r2.text
    assert r2.json()["is_active"] is False


def test_admin_can_restore_vacancy(client, create_persisted_admin_token, create_test_job):
    """POST /restore after deactivation → 200, is_active=True."""
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"restore-{marker}@example.com")
    job_id = create_test_job(f"To Restore {marker}")

    # First deactivate
    d = client.delete(f"{ADMIN_VACANCIES}/{job_id}", headers=_auth_header(token))
    assert d.status_code == 200

    # Then restore
    r = client.post(f"{ADMIN_VACANCIES}/{job_id}/restore", headers=_auth_header(token))
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is True
    assert r.json()["id"] == job_id


def test_nonadmin_cannot_deactivate(client, create_test_job):
    """DELETE by a regular user → 403."""
    marker = uuid.uuid4().hex
    job_id = create_test_job(f"NoAdmin Deactivate {marker}")

    email = f"nonadmin-deact-{marker}@example.com"
    client.post(REGISTER, json={"email": email, "password": "supersecret1", "full_name": "User"})
    login = client.post(LOGIN, json={"email": email, "password": "supersecret1"})
    assert login.status_code == 200
    token = login.json()["access_token"]

    response = client.delete(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
    )
    assert response.status_code == 403


def test_nonadmin_cannot_restore(client, create_persisted_admin_token, create_test_job):
    """POST /restore by a regular user → 403."""
    marker = uuid.uuid4().hex
    admin_token = create_persisted_admin_token(f"restore-admin-{marker}@example.com")
    job_id = create_test_job(f"NoAdmin Restore {marker}")

    # Deactivate as admin first
    client.delete(f"{ADMIN_VACANCIES}/{job_id}", headers=_auth_header(admin_token))

    email = f"nonadmin-rest-{marker}@example.com"
    client.post(REGISTER, json={"email": email, "password": "supersecret1", "full_name": "User"})
    login = client.post(LOGIN, json={"email": email, "password": "supersecret1"})
    assert login.status_code == 200
    token = login.json()["access_token"]

    response = client.post(
        f"{ADMIN_VACANCIES}/{job_id}/restore",
        headers=_auth_header(token),
    )
    assert response.status_code == 403


def test_edit_sets_logo_url_field(client, create_persisted_admin_token, create_test_job):
    """PATCH company_logo_url → 200, the field is returned in JobRead."""
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"logo-url-{marker}@example.com")
    job_id = create_test_job(f"Logo Test {marker}")
    logo = "https://cdn.example.com/logos/company.png"

    response = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={"company_logo_url": logo},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["company_logo_url"] == logo


@pytest.mark.parametrize("field", ["title", "company_name"])
def test_edit_rejects_null_required_fields(
    client, create_persisted_admin_token, create_test_job, field
):
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"null-{field}-{marker}@example.com")
    job_id = create_test_job(f"Required Null {marker}")

    response = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={field: None},
    )

    assert response.status_code == 422


def test_edit_rejects_unknown_field(
    client, create_persisted_admin_token, create_test_job
):
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"unknown-{marker}@example.com")
    job_id = create_test_job(f"Unknown Field {marker}")

    response = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={"unsupported_field": "value"},
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("category", "not_a_category"),
        ("employment_type", "not_an_employment_type"),
        ("experience_level", "not_an_experience_level"),
        ("remote_eligibility", "not_remote_eligibility"),
    ],
)
def test_edit_rejects_invalid_enum_values(
    client,
    create_persisted_admin_token,
    create_test_job,
    field,
    invalid_value,
):
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"enum-{field}-{marker}@example.com")
    job_id = create_test_job(f"Invalid Enum {marker}")

    response = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={field: invalid_value},
    )

    assert response.status_code == 422


def test_edit_nullable_field_can_be_cleared(
    client, create_persisted_admin_token, create_test_job
):
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"clear-{marker}@example.com")
    job_id = create_test_job(f"Clear Field {marker}")

    set_location = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={"location": "Lusaka"},
    )
    assert set_location.status_code == 200

    clear_location = client.patch(
        f"{ADMIN_VACANCIES}/{job_id}",
        headers=_auth_header(token),
        json={"location": None},
    )
    assert clear_location.status_code == 200
    assert clear_location.json()["location"] is None
