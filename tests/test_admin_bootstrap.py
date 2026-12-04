"""Tests for database-backed administrator authorization."""

from __future__ import annotations

from backend.auth.jwt import create_access_token

ADMIN_ME_URL = "/api/v1/admin/me"
REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register_and_login(client, email: str, password: str = "bootstrappass1") -> str:
    response = client.post(
        REGISTER,
        json={"email": email, "password": password, "full_name": "Test"},
    )
    assert response.status_code == 201
    response = client.post(LOGIN, json={"email": email, "password": password})
    assert response.status_code == 200
    return response.json()["access_token"]


def test_admin_me_requires_auth(client):
    response = client.get(ADMIN_ME_URL)
    assert response.status_code == 401


def test_admin_me_allows_active_persisted_admin(client, create_persisted_admin_token):
    token = create_persisted_admin_token("persisted-admin@example.com")
    response = client.get(ADMIN_ME_URL, headers=auth_header(token))
    assert response.status_code == 200
    assert response.json()["role"] == "admin"


def test_admin_me_rejects_inactive_persisted_admin(client, create_persisted_admin_token):
    token = create_persisted_admin_token("inactive-admin@example.com", is_active=False)
    response = client.get(ADMIN_ME_URL, headers=auth_header(token))
    assert response.status_code == 403


def test_admin_email_allowlist_does_not_promote_or_authorize_user(
    client, monkeypatch
):
    email = "allowlisted-user@example.com"
    monkeypatch.setenv("ADMIN_EMAILS", email)
    token = register_and_login(client, email)

    before = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert before.status_code == 200
    assert before.json()["role"] == "user"

    response = client.get(ADMIN_ME_URL, headers=auth_header(token))
    assert response.status_code == 403

    after = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert after.status_code == 200
    assert after.json()["role"] == "user"


def test_admin_me_does_not_trust_token_role_claim(client):
    token = register_and_login(client, "role-claim-user@example.com")
    user = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert user.status_code == 200

    forged_role_token = create_access_token(
        user.json()["id"],
        additional_claims={"role": "admin"},
    )
    response = client.get(ADMIN_ME_URL, headers=auth_header(forged_role_token))
    assert response.status_code == 403
