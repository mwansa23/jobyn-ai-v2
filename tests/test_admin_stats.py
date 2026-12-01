"""Tests for GET /api/v1/admin/stats."""

from __future__ import annotations

import pytest
from backend.core.config import settings

STATS_URL = "/api/v1/admin/stats"
REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register_and_login(client, email: str, password: str = "statspass1") -> str:
    r = client.post(REGISTER, json={"email": email, "password": password, "full_name": "Test"})
    assert r.status_code in {201, 409}
    r = client.post(LOGIN, json={"email": email, "password": password})
    assert r.status_code == 200
    return r.json()["access_token"]


def test_stats_requires_admin_unauthenticated(client):
    """Unauthenticated request must return 401."""
    r = client.get(STATS_URL)
    assert r.status_code == 401


def test_stats_requires_admin_non_admin(client, monkeypatch):
    """Authenticated non-admin request must return 403."""
    monkeypatch.setattr(settings, "ADMIN_EMAILS", ["other@example.com"])
    token = register_and_login(client, "stats-user@example.com")
    r = client.get(STATS_URL, headers=auth_header(token))
    assert r.status_code == 403


def test_stats_returns_correct_shape(client, monkeypatch):
    """Admin request returns all required fields as non-negative integers."""
    monkeypatch.setattr(settings, "ADMIN_EMAILS", ["stats-admin@example.com"])
    token = register_and_login(client, "stats-admin@example.com")
    r = client.get(STATS_URL, headers=auth_header(token))
    assert r.status_code == 200
    data = r.json()
    required_fields = [
        "total_users",
        "active_users",
        "admin_users",
        "total_jobs",
        "active_jobs",
        "total_applications",
        "cv_tailoring_sessions",
        "tailored_cvs_generated",
        "csv_imports_total",
    ]
    for field in required_fields:
        assert field in data, f"Missing field: {field}"
        assert isinstance(data[field], int), f"Field {field} is not an int: {data[field]}"
        assert data[field] >= 0, f"Field {field} is negative: {data[field]}"


def test_stats_counts_users(client, monkeypatch):
    """total_users is at least 1 after creating a user."""
    monkeypatch.setattr(settings, "ADMIN_EMAILS", ["stats-admin2@example.com"])
    token = register_and_login(client, "stats-admin2@example.com")
    r = client.get(STATS_URL, headers=auth_header(token))
    assert r.status_code == 200
    data = r.json()
    assert data["total_users"] >= 1


def test_stats_counts_jobs(client, monkeypatch):
    """total_jobs is a non-negative integer."""
    monkeypatch.setattr(settings, "ADMIN_EMAILS", ["stats-admin3@example.com"])
    token = register_and_login(client, "stats-admin3@example.com")
    r = client.get(STATS_URL, headers=auth_header(token))
    assert r.status_code == 200
    data = r.json()
    assert data["total_jobs"] >= 0
