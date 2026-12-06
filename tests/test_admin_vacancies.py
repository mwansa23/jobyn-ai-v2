"""Administrator vacancy listing API tests."""

from __future__ import annotations

import asyncio
import uuid

from backend.database.session import async_session_factory
from backend.models.job import Job

ADMIN_VACANCIES = "/api/v1/admin/jobs"
PUBLIC_JOBS = "/api/v1/jobs"
REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_admin_vacancy_list_includes_inactive_jobs_and_filters(client, create_persisted_admin_token):
    marker = uuid.uuid4().hex
    token = create_persisted_admin_token(f"vacancy-list-{marker}@example.com")
    headers = _auth_header(token)
    created = []

    for suffix in ("active", "inactive"):
        response = client.post(
            PUBLIC_JOBS,
            headers=headers,
            json={
                "title": f"Admin vacancy {marker} {suffix}",
                "company_name": f"Company {marker}",
            },
        )
        assert response.status_code == 201
        created.append(response.json())

    async def deactivate_job(job_id: str) -> None:
        async with async_session_factory() as session:
            job = await session.get(Job, uuid.UUID(job_id))
            assert job is not None
            job.is_active = False
            await session.commit()

    asyncio.run(deactivate_job(created[1]["id"]))

    response = client.get(ADMIN_VACANCIES, params={"q": marker}, headers=headers)
    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert {item["id"] for item in response.json()["items"]} == {
        item["id"] for item in created
    }

    inactive = client.get(
        ADMIN_VACANCIES,
        params={"q": marker, "is_active": "false"},
        headers=headers,
    )
    assert inactive.status_code == 200
    assert inactive.json()["total"] == 1
    assert inactive.json()["items"][0]["id"] == created[1]["id"]

    detail = client.get(
        f"{ADMIN_VACANCIES}/{created[1]['id']}",
        headers=headers,
    )
    assert detail.status_code == 200
    assert detail.json()["is_active"] is False


def test_admin_vacancy_list_rejects_non_administrators(client):
    assert client.get(ADMIN_VACANCIES).status_code == 401

    email = f"regular-vacancy-{uuid.uuid4().hex}@example.com"
    registration = client.post(
        REGISTER,
        json={"email": email, "password": "supersecret1", "full_name": "Regular User"},
    )
    assert registration.status_code == 201
    login = client.post(
        LOGIN,
        json={"email": email, "password": "supersecret1"},
    )
    assert login.status_code == 200

    response = client.get(
        ADMIN_VACANCIES,
        headers=_auth_header(login.json()["access_token"]),
    )
    assert response.status_code == 403
