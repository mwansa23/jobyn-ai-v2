"""Tests for request_html and per-source throttling (Phase 1C)."""

from __future__ import annotations

import httpx
import pytest

from collector.client import (
    CollectorHTTPError,
    build_http_client,
    request_html,
)
from collector.config import CollectorConfig
from collector.throttle import sleep_between_requests


def make_config() -> CollectorConfig:
    return CollectorConfig(
        ingest_endpoint="https://backend.example",
        collector_api_key="test-key",
        source_toggles={"reliefweb": True},
    )


class TestRequestHtml:
    def test_sends_html_accept_header(self):
        def handler(request: httpx.Request) -> httpx.Response:
            accept = request.headers.get("Accept", "")
            assert "text/html" in accept
            return httpx.Response(200, text="<html><body>OK</body></html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            response = request_html(client, "https://example.org/page")
            assert response.status_code == 200

    def test_preserves_user_agent(self):
        def handler(request: httpx.Request) -> httpx.Response:
            ua = request.headers.get("User-Agent", "")
            assert "Jobyn-AI-Collector" in ua
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            request_html(client, "https://example.org/page")

    def test_extra_headers_merged(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("X-Custom") == "value"
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            request_html(client, "https://example.org/page", headers={"X-Custom": "value"})

    def test_extra_headers_cannot_override_accept(self):
        def handler(request: httpx.Request) -> httpx.Response:
            accept = request.headers.get("Accept", "")
            assert "text/html" in accept
            assert "application/json" not in accept
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            # Attempt to override Accept — should be ignored.
            request_html(
                client,
                "https://example.org/page",
                headers={"Accept": "application/json"},
            )

    def test_extra_headers_cannot_override_user_agent(self):
        def handler(request: httpx.Request) -> httpx.Response:
            ua = request.headers.get("User-Agent", "")
            assert "Jobyn-AI-Collector" in ua
            assert "EvilBot" not in ua
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            request_html(
                client,
                "https://example.org/page",
                headers={"User-Agent": "EvilBot"},
            )

    def test_no_x_collector_key_sent(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert "X-Collector-Key" not in request.headers
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            request_html(client, "https://example.org/page")

    def test_403_raises_collector_http_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, text="Forbidden")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(CollectorHTTPError) as excinfo:
                request_html(client, "https://example.org/page", max_retries=1)
            assert excinfo.value.status_code == 403
            assert "403" in str(excinfo.value)

    def test_404_raises_with_safe_body_excerpt(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="Not found: some details here")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(CollectorHTTPError) as excinfo:
                request_html(client, "https://example.org/page", max_retries=1)
            assert "404" in str(excinfo.value)
            assert "Not found" in str(excinfo.value)

    def test_retry_on_429(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] < 2:
                return httpx.Response(429, text="Rate limit")
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            response = request_html(
                client, "https://example.org/page", max_retries=3, backoff_base=0.0
            )
            assert response.status_code == 200
            assert calls["n"] == 2

    def test_retry_on_503(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] < 2:
                return httpx.Response(503, text="Temporarily unavailable")
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            response = request_html(
                client, "https://example.org/page", max_retries=3, backoff_base=0.0
            )
            assert response.status_code == 200
            assert calls["n"] == 2

    def test_exhausted_retries_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="Down")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client, \
                pytest.raises(CollectorHTTPError, match="503"):
            request_html(
                client, "https://example.org/page", max_retries=2, backoff_base=0.0
            )

    def test_timeout_parameter_accepted(self):
        # Smoke test: ensure timeout kwarg doesn't crash.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>OK</html>")

        config = make_config()
        with build_http_client(config, transport=httpx.MockTransport(handler)) as client:
            response = request_html(client, "https://example.org/page", timeout=10.0)
            assert response.status_code == 200


class TestSleepBetweenRequests:
    def test_zero_delay_does_not_call_sleep(self):
        called = {"flag": False}

        def spy(seconds: float) -> None:
            called["flag"] = True

        sleep_between_requests("test_source", 0.0, sleep_fn=spy)
        assert not called["flag"]

    def test_positive_delay_calls_sleep(self):
        calls = []

        def spy(seconds: float) -> None:
            calls.append(seconds)

        sleep_between_requests("test_source", 1.5, sleep_fn=spy)
        assert calls == [1.5]

    def test_negative_delay_does_not_call_sleep(self):
        called = {"flag": False}

        def spy(seconds: float) -> None:
            called["flag"] = True

        sleep_between_requests("test_source", -1.0, sleep_fn=spy)
        assert not called["flag"]

    def test_delay_recorded_per_call(self):
        calls = []

        def spy(seconds: float) -> None:
            calls.append(seconds)

        sleep_between_requests("jobweb", 2.0, sleep_fn=spy)
        sleep_between_requests("jobweb", 3.0, sleep_fn=spy)
        assert calls == [2.0, 3.0]
