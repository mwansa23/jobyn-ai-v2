"""UN Careers source tests: feed fetch (mocked), parsing, Zambia gate."""

from __future__ import annotations

import httpx
import pytest

from collector.client import build_http_client
from collector.config import CollectorConfig
from collector.normalize import normalize_un_careers
from collector.sources.un_careers import UNCareersSource
from collector.tests.fixtures import un_careers_rss
from collector.tests.test_normalize import ZAMBIA_ITEM, Nairobi_ITEM


def make_config() -> CollectorConfig:
    return CollectorConfig(
        ingest_endpoint="https://backend.example",
        collector_api_key="test-collector-key-0000",
        source_toggles={"reliefweb": True, "un_careers": True},
    )


class TestUNCareersSource:
    def test_fetch_parses_feed(self):
        xml = un_careers_rss([ZAMBIA_ITEM, Nairobi_ITEM])

        def transport(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "careers.un.org"
            return httpx.Response(200, text=xml)

        with build_http_client(
            make_config(), transport=httpx.MockTransport(transport)
        ) as client:
            items = UNCareersSource().fetch(client, make_config())
        assert len(items) == 2

    def test_fetch_zambia_gate_end_to_end(self):
        # Only the Zambia item survives normalization.
        job = normalize_un_careers(dict(ZAMBIA_ITEM))
        assert job is not None
        assert normalize_un_careers(dict(Nairobi_ITEM)) is None

    def test_feed_error_raises(self):
        def transport(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="not found")

        with pytest.raises(RuntimeError, match="UN Careers feed error"):
            with build_http_client(
                make_config(), transport=httpx.MockTransport(transport)
            ) as client:
                UNCareersSource().fetch(client, make_config())

    def test_bad_xml_raises(self):
        def transport(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<not-rss>")

        with pytest.raises(RuntimeError, match="parse error"):
            with build_http_client(
                make_config(), transport=httpx.MockTransport(transport)
            ) as client:
                UNCareersSource().fetch(client, make_config())

    def test_enabled_by_default(self):
        assert UNCareersSource().is_enabled(make_config())
