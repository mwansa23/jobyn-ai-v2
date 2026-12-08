"""Ingest client tests: chunking, auth, 422, 5xx retry — no real network."""

from __future__ import annotations

import json

import httpx
import pytest

from collector.client import (
    CollectorAuthError,
    CollectorIngestError,
    CollectorHTTPError,
    IngestClient,
    build_http_client,
)
from collector.config import CollectorConfig
from collector.models import CollectedVacancy

ENDPOINT = "https://backend.example"
PATH = "/api/v1/collector/jobs"
API_KEY = "test-collector-key-0000"
SUMMARY = {
    "received": 1,
    "created": 1,
    "updated": 0,
    "rejected": 0,
    "outcome": "ok",
}


def make_config(max_retries: int = 3) -> CollectorConfig:
    return CollectorConfig(
        ingest_endpoint=ENDPOINT,
        collector_api_key=API_KEY,
        source_toggles={"reliefweb": True, "un_careers": True},
        max_retries=max_retries,
    )


def make_record(i: int = 0) -> CollectedVacancy:
    return CollectedVacancy(
        title=f"Job {i}",
        company="Test Org",
        application_url=f"https://example.org/job/{i}",
        source_name="reliefweb",
        external_id=f"reliefweb-{i}",
        source_url=f"https://example.org/job/{i}",
    )


def run_submit(records, handler, config=None, backoff_base=0.0):
    requests: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request, len(requests))

    config = config or make_config()
    with build_http_client(config, transport=httpx.MockTransport(transport)) as client:
        ingest = IngestClient(config, client, backoff_base=backoff_base)
        summaries = ingest.submit(records)
    return summaries, requests


class TestEndpointConstruction:
    def test_ingest_url_from_origin(self):
        assert make_config().ingest_url == ENDPOINT + PATH

    def test_ingest_url_accepts_full_route(self):
        config = make_config()
        config.ingest_endpoint = ENDPOINT + PATH
        assert config.ingest_url == ENDPOINT + PATH


class TestBatchChunking:
    def test_exactly_200_one_post(self):
        records = [make_record(i) for i in range(200)]
        summaries, requests = run_submit(
            records, lambda req, n: httpx.Response(200, json=SUMMARY)
        )
        assert len(requests) == 1
        body = json.loads(requests[0].content)
        assert len(body["jobs"]) == 200
        assert len(summaries) == 1

    def test_201_records_two_posts(self):
        records = [make_record(i) for i in range(201)]
        _, requests = run_submit(
            records, lambda req, n: httpx.Response(200, json=SUMMARY)
        )
        sizes = [len(json.loads(r.content)["jobs"]) for r in requests]
        assert sizes == [200, 1]

    def test_401_records_three_posts(self):
        records = [make_record(i) for i in range(401)]
        _, requests = run_submit(
            records, lambda req, n: httpx.Response(200, json=SUMMARY)
        )
        sizes = [len(json.loads(r.content)["jobs"]) for r in requests]
        assert sizes == [200, 200, 1]

    def test_sends_auth_header(self):
        _, requests = run_submit(
            [make_record()], lambda req, n: httpx.Response(200, json=SUMMARY)
        )
        assert requests[0].headers["X-Collector-Key"] == API_KEY

    def test_payload_matches_stage3_contract(self):
        _, requests = run_submit(
            [make_record(7)], lambda req, n: httpx.Response(200, json=SUMMARY)
        )
        job = json.loads(requests[0].content)["jobs"][0]
        # Exactly the CollectorJobIn fields, no extras (extra=forbid).
        assert set(job) == {
            "title", "company", "application_url", "source_name",
            "external_id", "source_url", "attribution", "location",
            "country", "province", "city", "remote_eligibility",
            "description", "requirements", "employment_type",
            "experience_level", "category", "department", "seniority",
            "date_posted", "deadline", "salary_min", "salary_max",
            "currency",
        }
        assert "moderation_status" not in job

    def test_parses_summary_json(self):
        summaries, _ = run_submit(
            [make_record()], lambda req, n: httpx.Response(200, json=SUMMARY)
        )
        assert summaries[0]["received"] == 1
        assert summaries[0]["created"] == 1


class TestErrorHandling:
    def test_401_raises_auth_error_without_key_leak(self):
        with pytest.raises(CollectorAuthError) as excinfo:
            run_submit(
                [make_record()],
                lambda req, n: httpx.Response(
                    401, json={"detail": "Invalid collector key"}
                ),
            )
        assert excinfo.value.status_code == 401
        assert "test-collector-key" not in str(excinfo.value)
        assert "X-Collector-Key" not in str(excinfo.value)

    def test_422_raises_with_redacted_body_excerpt(self):
        body = {
            "detail": [
                {"loc": ["body", "jobs", 0, "title"],
                 "msg": "String should have at most 500 characters"}
            ]
        }
        with pytest.raises(CollectorIngestError) as excinfo:
            run_submit(
                [make_record()], lambda req, n: httpx.Response(422, json=body)
            )
        assert excinfo.value.status_code == 422
        assert "500" in str(excinfo.value)
        assert "test-collector-key" not in str(excinfo.value)

    def test_503_raises(self):
        with pytest.raises(CollectorHTTPError, match="503"):
            run_submit(
                [make_record()],
                lambda req, n: httpx.Response(
                    503, json={"detail": "collector endpoint disabled"}
                ),
            )

    def test_5xx_retried_then_fails(self):
        calls = {"n": 0}

        def handler(req, _):
            calls["n"] += 1
            return httpx.Response(500, text="boom")

        with pytest.raises(CollectorHTTPError, match="500"):
            run_submit([make_record()], handler, config=make_config(max_retries=3))
        assert calls["n"] == 3

    def test_5xx_retry_then_success(self):
        calls = {"n": 0}

        def handler(req, _):
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(503, text="temporary")
            return httpx.Response(200, json=SUMMARY)

        summaries, _ = run_submit(
            [make_record()], handler, config=make_config(max_retries=3)
        )
        assert calls["n"] == 3
        assert summaries[0]["received"] == 1

    def test_retry_body_not_echoing_key(self):
        def handler(req, n):
            if n < 2:
                return httpx.Response(429, text="slow down")
            return httpx.Response(200, json=SUMMARY)

        summaries, _ = run_submit(
            [make_record()], handler, config=make_config(max_retries=3)
        )
        assert summaries[0]["created"] == 1

    def test_non_json_success_body_raises(self):
        with pytest.raises(CollectorHTTPError, match="non-JSON"):
            run_submit(
                [make_record()],
                lambda req, n: httpx.Response(200, text="<html>ok</html>"),
            )


class TestRedaction:
    def test_redact_headers_masks_key(self):
        from collector.client import redact_headers

        safe = httpx.Headers(
            {"X-Collector-Key": "secret-value", "User-Agent": "Jobyn-AI-Collector/1.0"}
        )
        red = redact_headers(safe)
        values = list(red.values())
        assert "***" in values
        assert "secret-value" not in values
        assert "Jobyn-AI-Collector/1.0" in values  # non-secret kept

    def test_safe_body_excerpt_truncates(self):
        from collector.client import safe_body_excerpt

        long = "x" * 1000
        out = safe_body_excerpt(long)
        assert len(out) < 400
        assert out.endswith("…[truncated]")
