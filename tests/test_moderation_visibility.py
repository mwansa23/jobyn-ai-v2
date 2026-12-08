"""Focused Stage-2 tests: public vacancy visibility gate + admin moderation.

Covers:
- Public listing/search/recent/detail exclude pending and rejected vacancies.
- POST /api/v1/admin/jobs/{job_id}/approve and /reject (auth, idempotency,
  is_active preservation, 404 on unknown ids).
- Admin list optional moderation_status filter.
- Admin can still retrieve pending/rejected vacancies (detail + list).
- Manual creation (POST /jobs) stays approved; admin PATCH/deactivate/restore
  still work on all moderation states.

Follows the fixture patterns of tests/test_jobs.py (client + db_session,
register/login helpers) and tests/test_admin_vacancy_management.py
(create_persisted_admin_token).
"""

from __future__ import annotations

import uuid

import pytest
from backend.models.enums import ModerationStatus
from backend.models.job import Job
from backend.models.user import User
from fastapi.testclient import TestClient
from sqlalchemy import select

JOBS_URL = "/api/v1/jobs"
ADMIN_VACANCIES = "/api/v1/admin/jobs"
REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_and_login(client: TestClient) -> str:
    email = f"modvis_{uuid.uuid4().hex[:8]}@example.com"
    password = "topsecret99"
    reg = client.post(
        REGISTER,
        json={"email": email, "password": password, "full_name": "Mod Vis Tester"},
    )
    assert reg.status_code == 201, reg.text
    login = client.post(LOGIN, json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()["access_token"]


async def _admin_token(client: TestClient, db_session) -> str:
    """Register a fresh user, promote to admin via the shared session."""
    email = f"modadmin_{uuid.uuid4().hex[:8]}@example.com"
    password = "topsecret99"
    reg = client.post(
        REGISTER,
        json={"email": email, "password": password, "full_name": "Mod Admin"},
    )
    assert reg.status_code == 201, reg.text
    login = client.post(LOGIN, json={"email": email, "password": password})
    assert login.status_code == 200, login.text

    result = await db_session.execute(select(User).where(User.email == email))
    user = result.scalar_one()
    user.role = "admin"
    await db_session.commit()
    return login.json()["access_token"]


def _create_job(client: TestClient, token: str, title: str) -> dict:
    resp = client.post(
        JOBS_URL,
        json={
            "title": title,
            "company_name": "GateCo",
            "description": f"Description for {title}.",
            "location": "Lusaka",
        },
        headers=_auth_header(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _set_moderation(db_session, job_id: str, status: ModerationStatus) -> None:
    result = await db_session.execute(select(Job).where(Job.id == uuid.UUID(job_id)))
    job = result.scalar_one()
    job.moderation_status = status
    await db_session.commit()


async def _set_active(db_session, job_id: str, is_active: bool) -> None:
    result = await db_session.execute(select(Job).where(Job.id == uuid.UUID(job_id)))
    job = result.scalar_one()
    job.is_active = is_active
    await db_session.commit()


# ------------------------------------------------------------------ #
# PUBLIC: approved visible; pending/rejected hidden                   #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_pending_excluded_from_public_list(db_session, client: TestClient):
    token = _register_and_login(client)
    _create_job(client, token, "Gate Approved Listing")
    pending = _create_job(client, token, "Gate Pending Listing")
    rejected = _create_job(client, token, "Gate Rejected Listing")
    await _set_moderation(db_session, pending["id"], ModerationStatus.PENDING)
    await _set_moderation(db_session, rejected["id"], ModerationStatus.REJECTED)

    resp = client.get(JOBS_URL, headers=_auth_header(token))
    assert resp.status_code == 200, resp.text
    titles = [item["title"] for item in resp.json()["items"]]
    assert "Gate Approved Listing" in titles
    assert "Gate Pending Listing" not in titles
    assert "Gate Rejected Listing" not in titles
    assert resp.json()["total"] >= 1


@pytest.mark.asyncio
async def test_pending_rejected_excluded_from_search(db_session, client: TestClient):
    token = _register_and_login(client)
    _create_job(client, token, "Searchable Approved Widget Role")
    pending = _create_job(client, token, "Searchable Pending Widget Role")
    rejected = _create_job(client, token, "Searchable Rejected Widget Role")
    await _set_moderation(db_session, pending["id"], ModerationStatus.PENDING)
    await _set_moderation(db_session, rejected["id"], ModerationStatus.REJECTED)

    resp = client.get(
        f"{JOBS_URL}/search", params={"q": "widget"}, headers=_auth_header(token)
    )
    assert resp.status_code == 200, resp.text
    titles = [item["title"] for item in resp.json()["items"]]
    assert titles == ["Searchable Approved Widget Role"]


@pytest.mark.asyncio
async def test_public_detail_404_for_pending_and_rejected(
    db_session, client: TestClient
):
    token = _register_and_login(client)
    pending = _create_job(client, token, "Detail Pending")
    rejected = _create_job(client, token, "Detail Rejected")
    await _set_moderation(db_session, pending["id"], ModerationStatus.PENDING)
    await _set_moderation(db_session, rejected["id"], ModerationStatus.REJECTED)

    resp_pending = client.get(
        f"{JOBS_URL}/{pending['id']}", headers=_auth_header(token)
    )
    resp_rejected = client.get(
        f"{JOBS_URL}/{rejected['id']}", headers=_auth_header(token)
    )
    assert resp_pending.status_code == 404, resp_pending.text
    assert resp_rejected.status_code == 404, resp_rejected.text


@pytest.mark.asyncio
async def test_public_pagination_and_search_with_mixed_statuses(
    db_session, client: TestClient
):
    token = _register_and_login(client)
    for i in range(3):
        job = _create_job(client, token, f"Pagination Approved {i}")
        if i == 1:
            await _set_moderation(db_session, job["id"], ModerationStatus.PENDING)
    _create_job(client, token, "Pagination Approved 3")

    page1 = client.get(
        f"{JOBS_URL}", params={"limit": 2, "page": 1, "sort": "recent"},
        headers=_auth_header(token),
    )
    page2 = client.get(
        f"{JOBS_URL}", params={"limit": 2, "page": 2, "sort": "recent"},
        headers=_auth_header(token),
    )
    assert page1.status_code == 200 and page2.status_code == 200
    titles = [i["title"] for i in page1.json()["items"]]
    titles += [i["title"] for i in page2.json()["items"]]
    assert len(titles) == 3, "Only the 3 approved jobs are paginated"
    assert all("Pending" not in t for t in titles)

    q = client.get(
        f"{JOBS_URL}", params={"q": "pagination approved"}, headers=_auth_header(token)
    )
    assert q.status_code == 200
    assert q.json()["total"] == 3


@pytest.mark.asyncio
async def test_recent_excludes_pending(db_session, client: TestClient):
    token = _register_and_login(client)
    _create_job(client, token, "Recent Approved Job")
    pending = _create_job(client, token, "Recent Pending Job")
    await _set_moderation(db_session, pending["id"], ModerationStatus.PENDING)

    resp = client.get(
        f"{JOBS_URL}/recent", params={"limit": 50}, headers=_auth_header(token)
    )
    assert resp.status_code == 200, resp.text
    titles = [i["title"] for i in resp.json()["items"]]
    assert "Recent Approved Job" in titles
    assert "Recent Pending Job" not in titles


# ------------------------------------------------------------------ #
# APPROVE                                                             #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_admin_approve_pending_makes_job_public(db_session, client: TestClient):
    user_token = _register_and_login(client)
    admin_token = await _admin_token(client, db_session)
    job = _create_job(client, user_token, "Approve Pending Job")
    await _set_moderation(db_session, job["id"], ModerationStatus.PENDING)

    # Hidden before approval.
    resp = client.get(f"{JOBS_URL}/{job['id']}", headers=_auth_header(user_token))
    assert resp.status_code == 404

    resp = client.post(
        f"{ADMIN_VACANCIES}/{job['id']}/approve", headers=_auth_header(admin_token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["moderation_status"] == "approved"

    # Visible after approval.
    resp = client.get(f"{JOBS_URL}/{job['id']}", headers=_auth_header(user_token))
    assert resp.status_code == 200
    assert resp.json()["title"] == "Approve Pending Job"


@pytest.mark.asyncio
async def test_admin_approve_rejected_job(db_session, client: TestClient):
    user_token = _register_and_login(client)
    admin_token = await _admin_token(client, db_session)
    job = _create_job(client, user_token, "Approve Rejected Job")
    await _set_moderation(db_session, job["id"], ModerationStatus.REJECTED)

    resp = client.post(
        f"{ADMIN_VACANCIES}/{job['id']}/approve", headers=_auth_header(admin_token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["moderation_status"] == "approved"


@pytest.mark.asyncio
async def test_admin_approve_is_idempotent_and_preserves_is_active(
    db_session, client: TestClient
):
    user_token = _register_and_login(client)
    admin_token = await _admin_token(client, db_session)
    active_job = _create_job(client, user_token, "Idempotent Approve Active")
    inactive_job = _create_job(client, user_token, "Idempotent Approve Inactive")
    await _set_active(db_session, inactive_job["id"], False)

    for _ in range(2):
        resp = client.post(
            f"{ADMIN_VACANCIES}/{active_job['id']}/approve",
            headers=_auth_header(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["is_active"] is True

    resp = client.post(
        f"{ADMIN_VACANCIES}/{inactive_job['id']}/approve",
        headers=_auth_header(admin_token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["moderation_status"] == "approved"
    assert resp.json()["is_active"] is False, "Approve must not reactivate"


@pytest.mark.asyncio
async def test_approve_unknown_id_404(db_session, client: TestClient):
    admin_token = await _admin_token(client, db_session)
    resp = client.post(
        f"{ADMIN_VACANCIES}/{uuid.uuid4()}/approve", headers=_auth_header(admin_token)
    )
    assert resp.status_code == 404


def test_approve_requires_authentication(client: TestClient):
    resp = client.post(f"{ADMIN_VACANCIES}/{uuid.uuid4()}/approve")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_approve_requires_admin(db_session, client: TestClient):
    user_token = _register_and_login(client)
    job = _create_job(client, user_token, "Approve Forbidden Job")
    resp = client.post(
        f"{ADMIN_VACANCIES}/{job['id']}/approve", headers=_auth_header(user_token)
    )
    assert resp.status_code == 403


# ------------------------------------------------------------------ #
# REJECT                                                              #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_admin_reject_pending_hides_from_public(db_session, client: TestClient):
    user_token = _register_and_login(client)
    admin_token = await _admin_token(client, db_session)
    job = _create_job(client, user_token, "Reject Pending Job")
    await _set_moderation(db_session, job["id"], ModerationStatus.PENDING)

    resp = client.post(
        f"{ADMIN_VACANCIES}/{job['id']}/reject", headers=_auth_header(admin_token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["moderation_status"] == "rejected"

    detail = client.get(f"{JOBS_URL}/{job['id']}", headers=_auth_header(user_token))
    assert detail.status_code == 404


@pytest.mark.asyncio
async def test_admin_reject_approved_job(db_session, client: TestClient):
    user_token = _register_and_login(client)
    admin_token = await _admin_token(client, db_session)
    job = _create_job(client, user_token, "Reject Approved Job")

    resp = client.post(
        f"{ADMIN_VACANCIES}/{job['id']}/reject", headers=_auth_header(admin_token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["moderation_status"] == "rejected"

    listing = client.get(JOBS_URL, headers=_auth_header(user_token))
    titles = [i["title"] for i in listing.json()["items"]]
    assert "Reject Approved Job" not in titles


@pytest.mark.asyncio
async def test_admin_reject_is_idempotent_and_preserves_is_active(
    db_session, client: TestClient
):
    user_token = _register_and_login(client)
    admin_token = await _admin_token(client, db_session)
    active_job = _create_job(client, user_token, "Idempotent Reject Active")
    inactive_job = _create_job(client, user_token, "Idempotent Reject Inactive")
    await _set_active(db_session, inactive_job["id"], False)

    for _ in range(2):
        resp = client.post(
            f"{ADMIN_VACANCIES}/{active_job['id']}/reject",
            headers=_auth_header(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["is_active"] is True, "Reject must not deactivate"

    resp = client.post(
        f"{ADMIN_VACANCIES}/{inactive_job['id']}/reject",
        headers=_auth_header(admin_token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_active"] is False


@pytest.mark.asyncio
async def test_reject_unknown_id_404(db_session, client: TestClient):
    admin_token = await _admin_token(client, db_session)
    resp = client.post(
        f"{ADMIN_VACANCIES}/{uuid.uuid4()}/reject", headers=_auth_header(admin_token)
    )
    assert resp.status_code == 404


def test_reject_requires_authentication(client: TestClient):
    resp = client.post(f"{ADMIN_VACANCIES}/{uuid.uuid4()}/reject")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_reject_requires_admin(db_session, client: TestClient):
    user_token = _register_and_login(client)
    job = _create_job(client, user_token, "Reject Forbidden Job")
    resp = client.post(
        f"{ADMIN_VACANCIES}/{job['id']}/reject", headers=_auth_header(user_token)
    )
    assert resp.status_code == 403


# ------------------------------------------------------------------ #
# ADMIN LIST + DETAIL ACROSS ALL MODERATION STATES                    #
# ------------------------------------------------------------------ #


@pytest.fixture
async def mixed_status_jobs(db_session, client: TestClient):
    """Create one job per moderation state; return their API bodies."""
    token = _register_and_login(client)
    approved = _create_job(client, token, "AdminList Approved Job")
    pending = _create_job(client, token, "AdminList Pending Job")
    rejected = _create_job(client, token, "AdminList Rejected Job")
    await _set_moderation(db_session, pending["id"], ModerationStatus.PENDING)
    await _set_moderation(db_session, rejected["id"], ModerationStatus.REJECTED)
    return {"approved": approved, "pending": pending, "rejected": rejected}


@pytest.mark.asyncio
async def test_admin_list_without_filter_returns_all_states(
    db_session, client: TestClient, mixed_status_jobs
):
    admin_token = await _admin_token(client, db_session)
    resp = client.get(
        f"{ADMIN_VACANCIES}",
        params={"limit": 100, "q": "AdminList"},
        headers=_auth_header(admin_token),
    )
    assert resp.status_code == 200, resp.text
    titles = [i["title"] for i in resp.json()["items"]]
    assert "AdminList Approved Job" in titles
    assert "AdminList Pending Job" in titles
    assert "AdminList Rejected Job" in titles


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "approved", "rejected"])
async def test_admin_list_moderation_filter(
    db_session, client: TestClient, mixed_status_jobs, status
):
    admin_token = await _admin_token(client, db_session)
    resp = client.get(
        f"{ADMIN_VACANCIES}",
        params={"moderation_status": status, "limit": 100, "q": "AdminList"},
        headers=_auth_header(admin_token),
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert items, f"filter {status} must return its job"
    assert all(i["moderation_status"] == status for i in items)
    expected = mixed_status_jobs[status]["title"]
    titles = [i["title"] for i in items]
    assert expected in titles
    for other, body in mixed_status_jobs.items():
        if other != status:
            assert body["title"] not in titles


@pytest.mark.asyncio
async def test_admin_list_invalid_moderation_value_422(
    db_session, client: TestClient
):
    admin_token = await _admin_token(client, db_session)
    resp = client.get(
        f"{ADMIN_VACANCIES}",
        params={"moderation_status": "quarantined"},
        headers=_auth_header(admin_token),
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_admin_detail_retrieves_pending_and_rejected(
    db_session, client: TestClient, mixed_status_jobs
):
    admin_token = await _admin_token(client, db_session)
    for key in ("pending", "rejected"):
        resp = client.get(
            f"{ADMIN_VACANCIES}/{mixed_status_jobs[key]['id']}",
            headers=_auth_header(admin_token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["moderation_status"] == key


# ------------------------------------------------------------------ #
# COMPAT: existing flows unchanged                                    #
# ------------------------------------------------------------------ #


def test_manual_creation_stays_approved(client: TestClient):
    token = _register_and_login(client)
    job = _create_job(client, token, "Manual Creation Approved")
    assert job["moderation_status"] == "approved"


@pytest.mark.asyncio
async def test_admin_patch_deactivate_restore_work_across_states(
    db_session, client: TestClient
):
    user_token = _register_and_login(client)
    admin_token = await _admin_token(client, db_session)
    pending = _create_job(client, user_token, "Lifecycle Pending Job")
    await _set_moderation(db_session, pending["id"], ModerationStatus.PENDING)

    # PATCH still works on a pending vacancy.
    patch_resp = client.patch(
        f"{ADMIN_VACANCIES}/{pending['id']}",
        json={"title": "Lifecycle Pending Job Updated"},
        headers=_auth_header(admin_token),
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["title"] == "Lifecycle Pending Job Updated"
    assert patch_resp.json()["moderation_status"] == "pending"

    # Deactivate + restore still work.
    deact = client.delete(
        f"{ADMIN_VACANCIES}/{pending['id']}", headers=_auth_header(admin_token)
    )
    assert deact.status_code == 200, deact.text

    detail = client.get(
        f"{ADMIN_VACANCIES}/{pending['id']}", headers=_auth_header(admin_token)
    )
    assert detail.json()["is_active"] is False

    restore = client.post(
        f"{ADMIN_VACANCIES}/{pending['id']}/restore",
        headers=_auth_header(admin_token),
    )
    assert restore.status_code == 200, restore.text
    assert restore.json()["is_active"] is True
    assert restore.json()["moderation_status"] == "pending", (
        "Restore must not change moderation state"
    )


@pytest.mark.asyncio
async def test_rejected_job_cannot_be_applied_to(db_session, client: TestClient):
    user_token = _register_and_login(client)
    job = _create_job(client, user_token, "Apply Rejected Job")
    await _set_moderation(db_session, job["id"], ModerationStatus.REJECTED)

    resp = client.post(
        f"{JOBS_URL}/{job['id']}/apply", headers=_auth_header(user_token)
    )
    assert resp.status_code == 404, resp.text
