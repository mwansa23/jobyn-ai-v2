"""ReliefWeb Jobs API source (official UN OCHA API).

STATUS (Phase 0): the v1 API has been DECOMMISSIONED (HTTP 410:
"The API version 'v1' has been decommissioned. Please use version
'v2' instead.").  The v2 migration is conditionally approved but is
BLOCKED on an operator action:

    ReliefWeb v2 requires a pre-approved ``appname`` on every request.
    The operator must submit the request form (linked from
    apidoc.reliefweb.int) using an organization name + purpose +
    random characters; ReliefWeb reviews and replies by e-mail.
    Do NOT fabricate an appname or bypass the approval process.

Once the appname arrives: switch API_URL to the v2 endpoint, rewrite
_payload to the v2 filter syntax (verify against the v2 OpenAPI
schema), and add a RELIEFWEB_APPNAME setting to collector config.

Endpoint (v1, decommissioned): https://api.reliefweb.int/v1/jobs
Docs: apidoc.reliefweb.int

- Zambia filtering at the query level via a ``country.name`` condition.
- Only the fields we map are requested via ``fields[include]``.
- Sorted ``date.created:desc``; restricted to jobs created in the last
  ``WINDOW_DAYS`` days (default 7) with a hard cap of ``MAX_RECORDS``
  (default 200) records per run.
- Pagination via ``offset`` against the reported ``totalCount``.
- Rate limit (v1, unauthenticated): 1000 requests/day — one daily run
  used 2 requests (200 records / 100 per page). v2 retains the
  1000 calls/day per appname quota.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from collector.client import request_json
from collector.config import CollectorConfig
from collector.normalize import RELIEFWEB_ATTRIBUTION

API_URL = "https://api.reliefweb.int/v1/jobs"
PAGE_SIZE = 100  # maximum allowed by the API
MAX_PAGES = 2    # cap: 200 records per run
WINDOW_DAYS_DEFAULT = 7
MAX_RECORDS_DEFAULT = 200

FIELDS_INCLUDE = [
    "id",
    "title",
    "source",
    "country",
    "city",
    "theme",
    "type",
    "date",
    "body",
    "how_to_apply",
    "url",
    "job_closing_date",
    "career_categories",
]


class ReliefWebSource:
    """Fetch Zambia-relevant jobs from the ReliefWeb Jobs API."""

    def __init__(
        self,
        *,
        window_days: int = WINDOW_DAYS_DEFAULT,
        max_records: int = MAX_RECORDS_DEFAULT,
    ) -> None:
        self._window_days = window_days
        self._max_records = max_records

    @property
    def name(self) -> str:
        return "reliefweb"

    @property
    def attribution(self) -> str:
        return RELIEFWEB_ATTRIBUTION

    def is_enabled(self, config: CollectorConfig) -> bool:
        return config.is_source_enabled("reliefweb")

    def fetch(
        self, client: httpx.Client, config: CollectorConfig
    ) -> list[dict[str, Any]]:
        """Return raw ReliefWeb job items (id + fields)."""
        since = (
            datetime.now(UTC) - timedelta(days=self._window_days)
        ).strftime("%Y-%m-%dT%H:%M:%S%z")

        records: list[dict[str, Any]] = []
        for page in range(MAX_PAGES):
            offset = page * PAGE_SIZE
            payload = self._payload(offset, since)
            response = request_json(
                client,
                "POST",
                API_URL,
                json=payload,
                max_retries=config.max_retries,
            )
            if response.status_code >= 400:
                raise RuntimeError(
                    f"ReliefWeb API error (HTTP {response.status_code}) "
                    f"on page {page + 1}"
                )
            data = response.json()
            items = data.get("data", []) or []
            records.extend(items)
            total = int(data.get("totalCount", 0) or data.get("count", 0) or 0)
            offset_next = (page + 1) * PAGE_SIZE
            if not items or offset_next >= total:
                break
            if len(records) >= self._max_records:
                break
        return records[: self._max_records]

    def _payload(self, offset: int, since: str) -> dict[str, Any]:
        return {
            "appname": "jobyn-ai-collector",
            "fields": {"include": FIELDS_INCLUDE},
            "filter": {
                "operator": "AND",
                "conditions": [
                    {"field": "status", "value": "published"},
                    {"field": "country.name", "value": "Zambia"},
                    {
                        "field": "date.created",
                        "value": {"from": since},
                    },
                ],
            },
            "sort": [{"field": "date.created", "value": "desc"}],
            "limit": PAGE_SIZE,
            "offset": offset,
        }
