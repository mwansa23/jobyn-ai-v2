"""Regression tests for the CORS allow-list and preflight behaviour.

Covers the Phase 7.4D incident: the production frontend origin
``https://jobynai.cv`` was absent from the allow-list, so browsers'
preflight OPTIONS requests were rejected with HTTP 400
("Disallowed CORS origin") before reaching any route.

Tests are HTTP-level and use the shared ``client`` fixture — no
database writes, no extra fixtures.
"""

from fastapi.testclient import TestClient

from backend.main import get_allowed_origins

_ALLOWED_LEGACY_ORIGIN = (
    "https://jobyn-landing-page.mwansamatimba.workers.dev"
)
_PRODUCTION_ORIGIN = "https://jobynai.cv"
_DISALLOWED_ORIGIN = "https://not-allowed.example"


def _preflight_headers(origin: str, request_method: str = "GET") -> dict[str, str]:
    return {
        "Origin": origin,
        "Access-Control-Request-Method": request_method,
        "Access-Control-Request-Headers": "authorization",
    }


def test_preflight_allowed_existing_frontend_origin(client: TestClient):
    """Preflight from a legacy baked-in frontend origin succeeds and echoes."""
    resp = client.options(
        "/api/v1/jobs/matches",
        headers=_preflight_headers(_ALLOWED_LEGACY_ORIGIN, "GET"),
    )
    assert resp.status_code == 200, (
        f"expected 200 for allowed origin preflight, got {resp.status_code}"
    )
    assert (
        resp.headers.get("access-control-allow-origin") == _ALLOWED_LEGACY_ORIGIN
    ), "allow-origin must echo the requesting origin"
    allowed_headers = resp.headers.get("access-control-allow-headers", "")
    assert "Authorization" in allowed_headers, (
        f"Authorization must be permitted; got allow-headers={allowed_headers!r}"
    )


def test_preflight_production_frontend_origin(client: TestClient):
    """The jobynai.cv production origin must pass preflight (Phase 7.4D fix)."""
    assert _PRODUCTION_ORIGIN in get_allowed_origins(), (
        "jobynai.cv must be present in get_allowed_origins()"
    )
    resp = client.options(
        "/api/v1/health",
        headers=_preflight_headers(_PRODUCTION_ORIGIN, "GET"),
    )
    assert resp.status_code == 200, (
        f"expected 200 for production-origin preflight, got {resp.status_code}: "
        f"{resp.text[:120]!r}"
    )
    assert (
        resp.headers.get("access-control-allow-origin") == _PRODUCTION_ORIGIN
    ), "allow-origin must echo the production frontend origin"


def test_preflight_disallowed_origin_rejected(client: TestClient):
    """Unknown origins are rejected with 400 and no allow-origin header."""
    resp = client.options(
        "/api/v1/jobs/matches",
        headers=_preflight_headers(_DISALLOWED_ORIGIN, "GET"),
    )
    assert resp.status_code == 400, (
        f"expected 400 for disallowed origin preflight, got {resp.status_code}"
    )
    assert resp.headers.get("access-control-allow-origin") is None, (
        "disallowed preflight must not receive an allow-origin header"
    )
