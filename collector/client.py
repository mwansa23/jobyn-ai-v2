"""Polite shared HTTP client and ingest submission.

- Shared ``httpx.Client`` with timeout and the collector user agent.
- Retries with exponential backoff on 429/5xx (max 3 attempts).
- ``IngestClient.submit()`` chunks records into batches of <= 200 and
  POSTs them to ``{INGEST_ENDPOINT}/api/v1/collector/jobs`` with the
  ``X-Collector-Key`` header.

The key is never logged, never echoed in errors, and never included in
error excerpts.  Error excerpts include only status + a short, redacted
slice of the response body.
"""

from __future__ import annotations

import contextlib
import time
from typing import Any

import httpx

from collector.config import CollectorConfig
from collector.models import MAX_BATCH, CollectedVacancy

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_EXCERPT_LIMIT = 300

# Header names whose values must never appear in logs or error text.
_REDACT_HEADERS = {"x-collector-key", "authorization", "cookie", "set-cookie"}


class CollectorHTTPError(Exception):
    """Base error for collector HTTP failures (source or ingest)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class CollectorAuthError(CollectorHTTPError):
    """The ingest endpoint rejected the collector key (HTTP 401)."""


class CollectorIngestError(CollectorHTTPError):
    """A non-retryable ingest failure (e.g. 422 validation)."""


def redact_headers(headers: httpx.Headers | dict[str, str]) -> dict[str, str]:
    """Return a safe copy with secret-bearing header values masked."""
    safe: dict[str, str] = {}
    for name, value in dict(headers).items():
        safe[name] = "***" if name.lower() in _REDACT_HEADERS else value
    return safe


def safe_body_excerpt(body: str) -> str:
    body = body.replace("\n", " ").replace("\r", " ")
    if len(body) > _EXCERPT_LIMIT:
        body = body[:_EXCERPT_LIMIT] + "…[truncated]"
    return body


def build_http_client(
    config: CollectorConfig,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """Create the shared polite HTTP client (timeout + user agent)."""
    return httpx.Client(
        timeout=config.timeout,
        headers={"User-Agent": config.user_agent, "Accept": "application/json"},
        transport=transport,
    )


def request_json(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    json: Any = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    max_retries: int = 3,
    backoff_base: float = 1.0,
    retry_statuses: set[int] | None = None,
) -> httpx.Response:
    """Issue an HTTP request with retry/backoff on 429 and 5xx.

    Respects ``Retry-After`` when present.  Raises ``CollectorHTTPError``
    when all attempts are exhausted.
    """
    retryable = _RETRYABLE_STATUS if retry_statuses is None else retry_statuses
    attempts = max_retries
    last_response: httpx.Response | None = None
    for attempt in range(1, attempts + 1):
        response = client.request(
            method, url, json=json, params=params, headers=headers
        )
        if response.status_code not in retryable or attempt == attempts:
            return response
        last_response = response
        delay = backoff_base * (2 ** (attempt - 1))
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = max(delay, float(retry_after))
        time.sleep(delay)
    # Unreachable in practice: the loop returns on the final attempt.
    assert last_response is not None  # pragma: no cover
    raise CollectorHTTPError(
        f"Request to {url} failed after {attempts} attempts "
        f"(last status {last_response.status_code}).",
        status_code=last_response.status_code,
    )


_HTML_ACCEPT = "text/html, application/xhtml+xml"
# Headers that must not be overridden by caller-supplied extras.
_HTML_PROTECTED = {"user-agent", "accept"}


def request_html(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
    max_retries: int = 3,
    backoff_base: float = 1.0,
    retry_statuses: set[int] | None = None,
) -> httpx.Response:
    """Fetch an HTML page with retry/backoff on 429 and 5xx.

    - Sends ``Accept: text/html, application/xhtml+xml`` and preserves
      the configured ``User-Agent`` from the client's default headers.
    - ``headers`` may supply extra per-request headers; they are merged
      but cannot override the ``Accept`` or ``User-Agent`` values.
    - Does NOT send ``X-Collector-Key`` (that header is ingest-only).
    - On non-retryable HTTP failures raises ``CollectorHTTPError`` with
      a safe, truncated body excerpt.
    - Returns the raw ``httpx.Response`` for the caller to parse.
    """
    # Build merged headers: caller extras first, then protected overrides.
    merged: dict[str, str] = {}
    if headers:
        for k, v in headers.items():
            if k.lower() not in _HTML_PROTECTED:
                merged[k] = v
    # Always set Accept for HTML; User-Agent comes from client defaults.
    merged["Accept"] = _HTML_ACCEPT

    retryable = _RETRYABLE_STATUS if retry_statuses is None else retry_statuses
    attempts = max_retries
    last_response: httpx.Response | None = None

    for attempt in range(1, attempts + 1):
        req_kwargs: dict[str, Any] = {}
        if timeout is not None:
            req_kwargs["timeout"] = timeout
        response = client.get(url, headers=merged, **req_kwargs)
        if response.status_code not in retryable or attempt == attempts:
            if response.status_code >= 400:
                excerpt = safe_body_excerpt(response.text or "")
                raise CollectorHTTPError(
                    f"HTML request to {url} failed (HTTP {response.status_code}): "
                    f"{excerpt}",
                    status_code=response.status_code,
                )
            return response
        last_response = response
        delay = backoff_base * (2 ** (attempt - 1))
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = max(delay, float(retry_after))
        time.sleep(delay)
    # Unreachable: loop returns or raises on the final attempt.
    assert last_response is not None  # pragma: no cover
    raise CollectorHTTPError(
        f"HTML request to {url} failed after {attempts} attempts "
        f"(last status {last_response.status_code}).",
        status_code=last_response.status_code,
    )


class BatchSummary(dict):
    """Ingest response summary for one batch (received/created/...)."""

class IngestClient:
    """Submits normalized vacancies to the authenticated ingest endpoint."""

    def __init__(
        self,
        config: CollectorConfig,
        client: httpx.Client,
        backoff_base: float = 1.0,
    ) -> None:
        self._config = config
        self._client = client
        self._backoff_base = backoff_base

    def submit(
        self, records: list[CollectedVacancy]
    ) -> list[BatchSummary]:
        """Chunk into batches of <= MAX_BATCH and POST sequentially.

        Returns one summary dict per successful batch.  Raises
        ``CollectorAuthError`` on 401, ``CollectorIngestError`` on 422
        (or other non-retryable failures), and ``CollectorHTTPError``
        when retryable statuses persist.
        """
        summaries: list[BatchSummary] = []
        for start in range(0, len(records), MAX_BATCH):
            chunk = records[start : start + MAX_BATCH]
            summaries.append(self._submit_batch(chunk))
        return summaries

    def _submit_batch(self, chunk: list[CollectedVacancy]) -> BatchSummary:
        url = self._config.ingest_url
        payload = {"jobs": [r.model_dump(mode="json") for r in chunk]}
        attempts = self._config.max_retries
        for attempt in range(1, attempts + 1):
            try:
                response = request_json(
                    self._client,
                    "POST",
                    url,
                    json=payload,
                    # Per-request header: the key must only ever be sent to the
                    # ingest endpoint, never to external sources.
                    headers={"X-Collector-Key": self._config.collector_api_key},
                    max_retries=self._config.max_retries,
                    backoff_base=self._backoff_base,
                )
                break  # connection established; handle the response below
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # Safe to retry: connection never reached the server, so
                # the POST was not transmitted and no server-side effect
                # could have occurred.  Other transport exceptions (e.g.
                # ReadTimeout, WriteTimeout) are intentionally NOT caught
                # here because the server may already have processed the
                # request; retrying those could cause duplicate submissions.
                if attempt == attempts:
                    raise CollectorHTTPError(
                        f"Ingest endpoint unreachable after {attempts} "
                        f"attempt(s): {type(exc).__name__}",
                        status_code=None,
                    ) from exc
                delay = self._backoff_base * (2 ** (attempt - 1))
                time.sleep(delay)

        body_text = response.text or ""

        if response.status_code == 401:
            raise CollectorAuthError(
                "Ingest endpoint rejected the collector key (HTTP 401). "
                "Check that the COLLECTOR_API_KEY secret matches the "
                "backend Settings.COLLECTOR_API_KEY.",
                status_code=401,
            )
        if response.status_code == 422:
            raise CollectorIngestError(
                f"Ingest endpoint rejected the batch (HTTP 422): "
                f"{safe_body_excerpt(body_text)}",
                status_code=422,
            )
        if response.status_code == 503:
            raise CollectorHTTPError(
                "Ingest endpoint is unavailable (HTTP 503) — the backend may "
                "not have COLLECTOR_API_KEY configured.",
                status_code=503,
            )
        if response.status_code >= 400:
            raise CollectorHTTPError(
                f"Ingest failed (HTTP {response.status_code}): "
                f"{safe_body_excerpt(body_text)}",
                status_code=response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise CollectorHTTPError(
                "Ingest endpoint returned a non-JSON body: "
                f"{safe_body_excerpt(body_text)}",
                status_code=response.status_code,
            ) from exc
        return BatchSummary(data)
