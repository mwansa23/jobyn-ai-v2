"""ReliefWeb source tests: query payload, pagination, mapping (mocked)."""

from __future__ import annotations

import json

import httpx
import pytest

from collector.config import CollectorConfig
from collector.client import build_http_client
from collector.normalize import normalize_reliefweb
from collector.sources.reliefweb import PAGE_SIZE, ReliefWebSource
from collector.tests.fixtures import reliefweb_item, reliefweb_page


def make_config() -> CollectorConfig:
    return CollectorConfig(
        ingest_endpoint="https://backend.example",
        collector_api_key="test-collector-key-0000",
        source_toggles={"reliefweb": True, "un_careers": True},
    )


def run_fetch(handler, config=None) -> tuple[list, list]:
    """Run one fetch against a mocked transport; returns (records, payloads)."""
    payloads: list[dict] = []
    seen_requests: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        payload = json.loads(request.content.decode("utf-8"))
        payloads.append(payload)
        return handler(request, payload)

    config = config or make_config()
    with build_http_client(config, transport=httpx.MockTransport(transport)) as client:
        records = ReliefWebSource().fetch(client, config)
    return records, payloads


class TestReliefWebSource:
    def test_query_filters_zambia_and_requests_fields(self):
        items = [reliefweb_item(1)]
        _, payloads = run_fetch(
            lambda req, p: httpx.Response(
                200, json=reliefweb_page(items, total=len(items))
            )
        )
        assert len(payloads) == 1
        conditions = payloads[0]["filter"]["conditions"]
        assert {"field": "country.name", "value": "Zambia"} in conditions
        assert {"field": "status", "value": "published"} in conditions
        date_condition = next(
            c for c in conditions if c["field"] == "date.created"
        )
        assert date_condition["value"]["from"].endswith("+0000")
        assert "title" in payloads[0]["fields"]["include"]
        assert "body" in payloads[0]["fields"]["include"]
        assert payloads[0]["sort"] == [{"field": "date.created", "value": "desc"}]
        assert payloads[0]["limit"] == PAGE_SIZE
        assert payloads[0]["offset"] == 0

    def test_pagination_stops_on_total(self):
        items = [reliefweb_item(i) for i in range(1, 4)]
        _, payloads = run_fetch(
            lambda req, p: httpx.Response(
                200, json=reliefweb_page(items, total=3)
            )
        )
        assert len(payloads) == 1  # 3 < PAGE_SIZE -> single page

    def test_pagination_follows_offset(self):
        page = [reliefweb_item(i) for i in range(1, PAGE_SIZE + 1)]

        def handler(req, payload):
            if payload["offset"] == 0:
                return httpx.Response(
                    200, json=reliefweb_page(page, total=PAGE_SIZE + 1)
                )
            return httpx.Response(
                200,
                json=reliefweb_page(
                    [reliefweb_item(PAGE_SIZE + 1)], total=PAGE_SIZE + 1
                ),
            )

        records, payloads = run_fetch(handler)
        assert len(payloads) == 2
        assert payloads[1]["offset"] == PAGE_SIZE
        assert len(records) == PAGE_SIZE + 1

    def test_hard_cap_200_records(self):
        page = [reliefweb_item(i) for i in range(1, PAGE_SIZE + 1)]

        def handler(req, payload):
            # Pretend there are 500 total; cap must stop at 2 pages (200).
            return httpx.Response(200, json=reliefweb_page(page, total=500))

        records, payloads = run_fetch(handler)
        assert len(records) == 2 * PAGE_SIZE
        assert len(payloads) == 2

    def test_api_error_raises(self):
        with pytest.raises(RuntimeError, match="ReliefWeb API error"):
            run_fetch(lambda req, p: httpx.Response(500, json={}))

    def test_end_to_end_normalize_after_fetch(self):
        items = [reliefweb_item(10)]
        records, _ = run_fetch(
            lambda req, p: httpx.Response(
                200, json=reliefweb_page(items, total=1)
            )
        )
        job = normalize_reliefweb(records[0])
        assert job is not None
        assert job.external_id == "reliefweb-10"
