"""Tests for GET /api/v1/admin/me — bootstrap sequencing fix."""

from __future__ import annotations

import pytest
from backend.core.config import settings

ADMIN_ME_URL = "/api/v1/admin/me"
REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register_and_login(client, email: str, password: str = "bootstrappass1") -> str:
    r = client.post(REGISTER, json={"email": email, "password": password, "full_name": "Test"})
    assert r.status_code in {201, 409}
    r = client.post(LOGIN, json={"email": email, "password": password})
    assert r.status_code == 200
    return r.json()["access_token"]


def test_admin_me_triggers_bootstrap(client, monkeypatch):
    """User with role='user' in ADMIN_EMAILS is bootstrapped to 'admin' on first GET /admin/me."""
    email = "bootstrap-test@example.com"
    monkeypatch.setattr(settings, "ADMIN_EMAILS", [email])
    token = register_and_login(client, email)

    # Before bootstrap: register gives role='user'; confirm it via /auth/me
    me_before = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert me_before.status_code == 200
    assert me_before.json()["role"] == "user"

    # Hit the bootstrap endpoint
    r = client.get(ADMIN_ME_URL, headers=auth_header(token))
    assert r.status_code == 200
    data = r.json()
    assert data["role"] == "admin"
    assert data["email"] == email

    # Confirm the DB record is now 'admin' by calling /auth/me again
    me_after = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert me_after.status_code == 200
    assert me_after.json()["role"] == "admin"


def test_admin_me_requires_auth(client):
    """No token → 401."""
    r = client.get(ADMIN_ME_URL)
    assert r.status_code == 401


def test_admin_me_rejects_non_admin(client, monkeypatch):
    """User not in ADMIN_EMAILS with role='user' → 403."""
    monkeypatch.setattr(settings, "ADMIN_EMAILS", ["other-admin@example.com"])
    token = register_and_login(client, "not-admin@example.com", "notadminpass1")
    r = client.get(ADMIN_ME_URL, headers=auth_header(token))
    assert r.status_code == 403
