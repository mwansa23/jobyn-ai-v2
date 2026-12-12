"""Jobweb Zambia source tests: RSS, sitemap, detail-page parse (mocked)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from bs4 import BeautifulSoup

from collector.client import CollectorHTTPError, build_http_client
from collector.config import CollectorConfig, load_config
from collector.normalize import normalize_jobweb
from collector.sources import REGISTRY
from collector.sources.jobweb import (
    _SITEMAP_URLS,
    JOBWEB_MAX_DETAIL_PAGES,
    RSS_URL,
    JobwebSource,
    parse_rss,
)

# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------

_SITEMAP_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://jobwebzambia.com/job/accountant-acme-corporation/</loc>
    <lastmod>2025-06-10T08:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://jobwebzambia.com/job/driver-ecz/</loc>
    <lastmod>2025-06-15T12:00:00+00:00</lastmod>
  </url>
</urlset>
"""

_RSS_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>Jobweb Zambia</title>
    <link>https://jobwebzambia.com</link>
    <description>Latest jobs in Zambia</description>
    <item>
      <title>Accountant - Acme Corporation</title>
      <link>https://jobwebzambia.com/job/accountant-acme-corporation/</link>
      <guid isPermaLink="true">https://jobwebzambia.com/job/accountant-acme-corporation/</guid>
      <dc:creator>Acme Corporation</dc:creator>
      <category>Accounting</category>
      <description>&lt;p&gt;We are looking for an Accountant in Lusaka.&lt;/p&gt;</description>
      <pubDate>Tue, 10 Jun 2025 08:00:00 +0000</pubDate>
    </item>
    <item>
      <title>Driver - Examinations Council of Zambia (ECZ)</title>
      <link>https://jobwebzambia.com/job/driver-ecz/</link>
      <guid isPermaLink="true">https://jobwebzambia.com/job/driver-ecz/</guid>
      <dc:creator>Examinations Council of Zambia</dc:creator>
      <category>Transport</category>
      <description>&lt;p&gt;Driver position in Lusaka.&lt;/p&gt;</description>
      <pubDate>Sat, 15 Jun 2025 12:00:00 +0000</pubDate>
    </item>
  </channel>
</rss>
"""

_RSS_XML_MISSING_TITLE = """\
<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <title></title>
      <link>https://jobwebzambia.com/job/no-title/</link>
      <guid>https://jobwebzambia.com/job/no-title/</guid>
    </item>
    <item>
      <title>Valid Job Title</title>
      <link></link>
      <guid></guid>
    </item>
  </channel>
</rss>
"""

# Full detail page HTML fixture with all fields present.
_DETAIL_HTML_FULL = """\
<!DOCTYPE html>
<html>
<head><title>Accountant - Acme Corporation | Jobweb Zambia</title></head>
<body>
  <h1>Accountant - Acme Corporation</h1>
  <ul class="job-meta">
    <li><strong>Company:</strong> Acme Corporation</li>
    <li><strong>Location:</strong> Lusaka, Zambia</li>
    <li><strong>Job Type:</strong> Full-Time</li>
    <li><strong>Deadline:</strong> 30 June 2025</li>
  </ul>
  <div class="job-description">
    <p>We are seeking a qualified Accountant to join our team in Lusaka.</p>
    <p>Requirements: CPA qualification, 3 years experience.</p>
    <p>Salary: Competitive.</p>
  </div>
  <a href="https://acmecorp.example.com/careers/apply" class="apply-btn">Apply Now</a>
</body>
</html>
"""

# Detail page missing deadline, company, and off-site apply link.
_DETAIL_HTML_MINIMAL = """\
<!DOCTYPE html>
<html>
<head><title>Driver - ECZ | Jobweb Zambia</title></head>
<body>
  <h1>Driver - ECZ</h1>
  <div class="job-description">
    <p>Driver position available in Lusaka, Zambia.</p>
  </div>
</body>
</html>
"""

# Detail page with mailto apply link and deadline in description text.
_DETAIL_HTML_MAILTO = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Finance Officer - NGO Zambia</h1>
  <ul>
    <li><strong>Company:</strong> NGO Zambia</li>
    <li><strong>Location:</strong> Ndola</li>
  </ul>
  <div class="job-description">
    <p>Finance Officer role. Deadline: 15 July 2025.</p>
  </div>
  <a href="mailto:hr@ngozambia.example.org">Apply via Email</a>
</body>
</html>
"""

# Empty RSS feed (no items).
_EMPTY_RSS = '<?xml version="1.0"?><rss version="2.0"><channel></channel></rss>'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_BASE_ENV = {
    "INGEST_ENDPOINT": "https://backend.example",
    "COLLECTOR_API_KEY": "test-collector-key-0000",
}


def make_config(**overrides: Any) -> CollectorConfig:
    defaults: dict[str, Any] = {
        "ingest_endpoint": "https://backend.example",
        "collector_api_key": "test-collector-key-0000",
        "source_toggles": {"reliefweb": True, "un_careers": False, "jobweb": True},
        "jobweb_request_delay": 0.0,  # no real delay in tests
    }
    defaults.update(overrides)
    return CollectorConfig(**defaults)


# ---------------------------------------------------------------------------
# Registry and configuration
# ---------------------------------------------------------------------------


class TestJobwebRegistry:
    def test_registered_in_registry(self):
        assert "jobweb" in REGISTRY

    def test_spec_name(self):
        assert REGISTRY["jobweb"].name == "jobweb"

    def test_spec_has_normalizer_and_class(self):
        assert REGISTRY["jobweb"].normalizer_fn is not None
        assert REGISTRY["jobweb"].source_class is JobwebSource

    def test_default_enabled_true(self):
        assert REGISTRY["jobweb"].default_enabled is True

    def test_request_delay_stored(self):
        assert REGISTRY["jobweb"].request_delay == 0.5

    def test_source_name_property(self):
        assert JobwebSource().name == "jobweb"

    def test_attribution_property(self):
        from collector.normalize import JOBWEB_ATTRIBUTION

        assert JobwebSource().attribution == JOBWEB_ATTRIBUTION


class TestJobwebConfigToggle:
    def test_enabled_by_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.is_source_enabled("jobweb") is True

    def test_disabled_via_env(self):
        env = dict(_BASE_ENV, JOBWEB_ENABLED="false")
        # reliefweb is still enabled so ConfigError not raised.
        config = load_config(env)
        assert config.is_source_enabled("jobweb") is False

    def test_enabled_via_env_explicit(self):
        env = dict(_BASE_ENV, JOBWEB_ENABLED="true")
        config = load_config(env)
        assert config.is_source_enabled("jobweb") is True

    def test_is_enabled_uses_config(self):
        toggles_on = {"reliefweb": True, "un_careers": False, "jobweb": True}
        toggles_off = {"reliefweb": True, "un_careers": False, "jobweb": False}
        config_on = make_config(source_toggles=toggles_on)
        config_off = make_config(source_toggles=toggles_off)
        assert JobwebSource().is_enabled(config_on) is True
        assert JobwebSource().is_enabled(config_off) is False

    def test_jobweb_in_enabled_names_by_default(self):
        config = load_config(dict(_BASE_ENV))
        assert "jobweb" in config.enabled_source_names()

    def test_jobweb_request_delay_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.jobweb_request_delay == 0.5

    def test_jobweb_request_delay_from_env(self):
        env = dict(_BASE_ENV, JOBWEB_REQUEST_DELAY="1.5")
        config = load_config(env)
        assert config.jobweb_request_delay == 1.5


# ---------------------------------------------------------------------------
# RSS parsing
# ---------------------------------------------------------------------------


class TestParseRss:
    def test_parses_two_items(self):
        items = parse_rss(_RSS_XML)
        assert len(items) == 2

    def test_title_extracted(self):
        items = parse_rss(_RSS_XML)
        assert items[0]["title"] == "Accountant - Acme Corporation"

    def test_source_url_from_guid(self):
        items = parse_rss(_RSS_XML)
        assert (
            items[0]["source_url"]
            == "https://jobwebzambia.com/job/accountant-acme-corporation/"
        )

    def test_application_url_from_link(self):
        items = parse_rss(_RSS_XML)
        assert (
            items[0]["application_url"]
            == "https://jobwebzambia.com/job/accountant-acme-corporation/"
        )

    def test_company_from_dc_creator(self):
        items = parse_rss(_RSS_XML)
        assert items[0]["company"] == "Acme Corporation"

    def test_pub_date_extracted(self):
        items = parse_rss(_RSS_XML)
        assert items[0]["pubDate"] == "Tue, 10 Jun 2025 08:00:00 +0000"

    def test_categories_extracted(self):
        items = parse_rss(_RSS_XML)
        assert "Accounting" in items[0]["categories"]

    def test_missing_title_dropped(self):
        items = parse_rss(_RSS_XML_MISSING_TITLE)
        # Both items lack either title or link/guid -- both should be dropped.
        assert len(items) == 0

    def test_malformed_xml_returns_empty(self):
        items = parse_rss("<not-valid-rss>")
        assert items == []

    def test_empty_string_returns_empty(self):
        items = parse_rss("")
        assert items == []

    def test_no_channel_returns_empty(self):
        items = parse_rss('<?xml version="1.0"?><rss version="2.0"></rss>')
        assert items == []


# ---------------------------------------------------------------------------
# Full fetch with mocked HTTP (RSS + sitemap + detail pages)
# ---------------------------------------------------------------------------


class TestJobwebFetchRss:
    def test_rss_url_hit(self):
        """fetch() makes a request to the RSS feed URL."""
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            seen.append(url)
            if url == RSS_URL:
                return httpx.Response(200, text=_RSS_XML)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            JobwebSource().fetch(client, config)

        assert RSS_URL in seen

    def test_rss_records_returned(self):
        """RSS items are fetched as detail pages and returned as raw records."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_RSS_XML)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            records = JobwebSource().fetch(client, config)

        assert len(records) >= 1
        titles = [r["title"] for r in records]
        assert any("Accountant" in t for t in titles)

    def test_rss_error_raises(self):
        """HTTP error on the RSS feed must propagate (per-source isolation in main)."""

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == RSS_URL:
                return httpx.Response(500, text="server error")
            return httpx.Response(404, text="not found")

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError), build_http_client(
                config, transport=httpx.MockTransport(handler)
            ) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            JobwebSource().fetch(client, config)


# ---------------------------------------------------------------------------
# Sitemap fetch and delta
# ---------------------------------------------------------------------------


class TestJobwebSitemap:
    def test_sitemap_url_hit(self):
        """fetch() tries to fetch the first sitemap shard."""
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            seen.append(url)
            if url == RSS_URL:
                return httpx.Response(200, text=_EMPTY_RSS)
            if url == _SITEMAP_URLS[0]:
                return httpx.Response(200, text=_SITEMAP_XML)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            JobwebSource().fetch(client, config)

        assert _SITEMAP_URLS[0] in seen

    def test_sitemap_404_skipped_silently(self):
        """Missing sitemap shards (404) are skipped without raising."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_EMPTY_RSS)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_MINIMAL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            # Should not raise.
            records = JobwebSource().fetch(client, config)
        # Empty RSS + all sitemaps 404 = no URLs to fetch.
        assert records == []

    def test_sitemap_new_urls_fetched(self):
        """URLs from the sitemap are fetched as detail pages."""
        fetched_detail_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_EMPTY_RSS)
            if url == _SITEMAP_URLS[0]:
                return httpx.Response(200, text=_SITEMAP_XML)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            # Detail pages.
            fetched_detail_urls.append(url)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            JobwebSource().fetch(client, config)

        assert (
            "https://jobwebzambia.com/job/accountant-acme-corporation/"
            in fetched_detail_urls
        )
        assert "https://jobwebzambia.com/job/driver-ecz/" in fetched_detail_urls

    def test_rss_and_sitemap_deduplication(self):
        """A URL in both RSS and sitemap is only fetched once."""
        fetch_count: dict[str, int] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_RSS_XML)
            if url == _SITEMAP_URLS[0]:
                return httpx.Response(200, text=_SITEMAP_XML)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            fetch_count[url] = fetch_count.get(url, 0) + 1
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            JobwebSource().fetch(client, config)

        # accountant URL appears in both RSS and sitemap -- must only be fetched once.
        accountant_url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        assert fetch_count.get(accountant_url, 0) == 1


# ---------------------------------------------------------------------------
# Detail-page parsing
# ---------------------------------------------------------------------------


class TestJobwebDetailParse:
    def _fetch_one(
        self, html: str, url: str, partial: dict | None = None
    ) -> dict | None:
        from collector.sources.jobweb import _parse_detail_page

        return _parse_detail_page(html, url, partial or {})

    def test_title_extracted(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert "Accountant" in record["title"]

    def test_company_extracted(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["company"] == "Acme Corporation"

    def test_location_extracted(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert "Lusaka" in record["location"]

    def test_employment_type_extracted(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert "Full-Time" in record["employment_type"]

    def test_description_extracted(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert "Accountant" in record["description"] or "CPA" in record["description"]

    def test_deadline_extracted(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert isinstance(record["deadline_dt"], datetime)
        assert record["deadline_dt"].year == 2025
        assert record["deadline_dt"].month == 6
        assert record["deadline_dt"].day == 30

    def test_offsite_apply_url_extracted(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["application_url"] == "https://acmecorp.example.com/careers/apply"

    def test_external_id_format(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["external_id"].startswith("jobweb-")
        assert "accountant-acme-corporation" in record["external_id"]

    def test_source_url_preserved(self):
        url = "https://jobwebzambia.com/job/accountant-acme-corporation/"
        record = self._fetch_one(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["source_url"] == url

    def test_missing_deadline_is_none(self):
        url = "https://jobwebzambia.com/job/driver-ecz/"
        record = self._fetch_one(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert record["deadline_dt"] is None

    def test_missing_company_is_empty(self):
        url = "https://jobwebzambia.com/job/driver-ecz/"
        record = self._fetch_one(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        # Company is empty; normalize_jobweb will fall back to 'Jobweb Zambia'.
        assert record["company"] == ""

    def test_missing_title_returns_none(self):
        from collector.sources.jobweb import _parse_detail_page

        empty_html = "<html><body></body></html>"
        record = _parse_detail_page(empty_html, "https://jobwebzambia.com/job/x/", {})
        assert record is None

    def test_mailto_apply_url_extracted(self):
        url = "https://jobwebzambia.com/job/finance-officer-ngo-zambia/"
        record = self._fetch_one(_DETAIL_HTML_MAILTO, url)
        assert record is not None
        assert record["application_url"].startswith("mailto:")

    def test_apply_url_fallback_to_page_url(self):
        """When no off-site or mailto link exists, fall back to the detail page URL."""
        url = "https://jobwebzambia.com/job/driver-ecz/"
        record = self._fetch_one(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert record["application_url"] == url

    def test_title_fallback_from_partial(self):
        """If h1 is missing, the title comes from the partial RSS record."""
        from collector.sources.jobweb import _parse_detail_page

        no_h1 = "<html><body><div class='job-description'>Content here.</div></body></html>"
        partial = {"title": "Fallback Title From RSS", "company": ""}
        record = _parse_detail_page(
            no_h1, "https://jobwebzambia.com/job/x/", partial
        )
        assert record is not None
        assert record["title"] == "Fallback Title From RSS"

    def test_deadline_in_description_text(self):
        """Deadline parsed from free text in description when no labeled field."""
        url = "https://jobwebzambia.com/job/finance-officer-ngo-zambia/"
        record = self._fetch_one(_DETAIL_HTML_MAILTO, url)
        assert record is not None
        # _DETAIL_HTML_MAILTO has "Deadline: 15 July 2025" in description.
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].month == 7
        assert record["deadline_dt"].day == 15


# ---------------------------------------------------------------------------
# Per-listing error isolation
# ---------------------------------------------------------------------------


class TestJobwebErrorIsolation:
    def test_http_error_on_detail_page_drops_record(self):
        """An HTTP error on one detail page skips it; others are returned."""
        call_count = [0]

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_RSS_XML)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            call_count[0] += 1
            # First detail page fails with a non-retryable status; second succeeds.
            if call_count[0] == 1:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            records = JobwebSource().fetch(client, config)

        # One page failed (404), one succeeded.
        assert len(records) == 1

    def test_rss_error_propagates(self):
        """HTTP error on the RSS feed must propagate (per-source isolation in main)."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="unavailable")

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError), build_http_client(
                config, transport=httpx.MockTransport(handler)
            ) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            JobwebSource().fetch(client, config)


# ---------------------------------------------------------------------------
# Politeness delay
# ---------------------------------------------------------------------------


class TestJobwebPolitenessDelay:
    def test_sleep_called_with_correct_source_name(self):
        """sleep_between_requests is called with 'jobweb' as the source name."""
        calls: list[tuple] = []

        def mock_sleep(source_name: str, delay: float, **kwargs: Any) -> None:
            calls.append((source_name, delay))

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_EMPTY_RSS)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(jobweb_request_delay=1.5)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch(
                "collector.sources.jobweb.sleep_between_requests",
                side_effect=mock_sleep,
            ),
        ):
            JobwebSource().fetch(client, config)

        assert len(calls) > 0
        for source_name, delay in calls:
            assert source_name == "jobweb"
            assert delay == 1.5

    def test_delay_uses_config_value(self):
        """The delay passed to sleep matches config.jobweb_request_delay."""
        delays: list[float] = []

        def mock_sleep(source_name: str, delay: float, **kwargs: Any) -> None:
            delays.append(delay)

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_EMPTY_RSS)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(jobweb_request_delay=2.5)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch(
                "collector.sources.jobweb.sleep_between_requests",
                side_effect=mock_sleep,
            ),
        ):
            JobwebSource().fetch(client, config)

        assert all(d == 2.5 for d in delays)


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


class TestNormalizeJobweb:
    def _full_raw(self) -> dict:
        return {
            "title": "Accountant - Acme Corporation",
            "company": "Acme Corporation",
            "location": "Lusaka, Zambia",
            "employment_type": "Full-Time",
            "description": "We are seeking a qualified Accountant in Lusaka.",
            "deadline_raw": "30 June 2025",
            "deadline_dt": datetime(2025, 6, 30, tzinfo=UTC),
            "application_url": "https://acmecorp.example.com/careers/apply",
            "source_url": "https://jobwebzambia.com/job/accountant-acme-corporation/",
            "external_id": "jobweb-accountant-acme-corporation",
            "pubDate": "Tue, 10 Jun 2025 08:00:00 +0000",
            "categories": ["Accounting"],
        }

    def test_returns_collected_vacancy(self):
        from collector.models import CollectedVacancy

        record = normalize_jobweb(self._full_raw())
        assert isinstance(record, CollectedVacancy)

    def test_title(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert "Accountant" in record.title

    def test_company(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.company == "Acme Corporation"

    def test_company_fallback_when_missing(self):
        raw = self._full_raw()
        raw["company"] = ""
        record = normalize_jobweb(raw)
        assert record is not None
        # When no employer is identifiable, the neutral placeholder is used
        # rather than the job-board name.
        assert record.company == "Unknown Organisation"

    def test_application_url(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.application_url == "https://acmecorp.example.com/careers/apply"

    def test_source_name(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.source_name == "jobweb"

    def test_external_id_format(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.external_id.startswith("jobweb-")

    def test_source_url(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert (
            record.source_url
            == "https://jobwebzambia.com/job/accountant-acme-corporation/"
        )

    def test_attribution(self):
        from collector.normalize import JOBWEB_ATTRIBUTION

        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.attribution == JOBWEB_ATTRIBUTION

    def test_location(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert "Lusaka" in record.location

    def test_country_is_zambia(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.country == "Zambia"

    def test_employment_type(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.employment_type == "Full-Time"

    def test_deadline(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.deadline is not None
        assert record.deadline.day == 30

    def test_deadline_none_when_missing(self):
        raw = self._full_raw()
        raw["deadline_dt"] = None
        record = normalize_jobweb(raw)
        assert record is not None
        assert record.deadline is None

    def test_date_posted_parsed(self):
        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert record.date_posted is not None
        assert record.date_posted.year == 2025

    def test_missing_title_returns_none(self):
        raw = self._full_raw()
        raw["title"] = ""
        assert normalize_jobweb(raw) is None

    def test_missing_source_url_returns_none(self):
        raw = self._full_raw()
        raw["source_url"] = ""
        assert normalize_jobweb(raw) is None

    def test_all_required_fields_present(self):
        """CollectedVacancy validates required fields; construction must not raise."""
        from collector.models import CollectedVacancy

        record = normalize_jobweb(self._full_raw())
        assert record is not None
        assert isinstance(record, CollectedVacancy)
        assert record.title
        assert record.company
        assert record.application_url


# ---------------------------------------------------------------------------
# Page cap
# ---------------------------------------------------------------------------


class TestJobwebPageCap:
    def test_cap_at_max_detail_pages(self):
        """fetch() processes at most JOBWEB_MAX_DETAIL_PAGES detail pages."""
        # Build a sitemap with more URLs than the cap.
        over_cap = JOBWEB_MAX_DETAIL_PAGES + 20
        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
        ]
        for i in range(over_cap):
            lines.append(
                f"  <url><loc>https://jobwebzambia.com/job/job-{i}/</loc></url>"
            )
        lines.append("</urlset>")
        big_sitemap = "\n".join(lines)

        fetched: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == RSS_URL:
                return httpx.Response(200, text=_EMPTY_RSS)
            if url == _SITEMAP_URLS[0]:
                return httpx.Response(200, text=big_sitemap)
            if url.startswith("https://jobwebzambia.com/job_listing-sitemap"):
                return httpx.Response(404, text="not found")
            fetched.append(url)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.jobweb.sleep_between_requests"),
        ):
            JobwebSource().fetch(client, config)

        assert len(fetched) <= JOBWEB_MAX_DETAIL_PAGES


# ---------------------------------------------------------------------------
# Correction A — Application URL selection improvements (Phase 2.2)
# ---------------------------------------------------------------------------

# A page with a social "Apply via Facebook" link before the genuine apply link.
_DETAIL_HTML_SOCIAL_BEFORE_APPLY = """\
<!DOCTYPE html>
<html>
<body>
  <h1>IT Officer - Telezambia</h1>
  <div class="job-description">
    <p>IT Officer needed in Lusaka, Zambia.</p>
  </div>
  <a href="https://www.facebook.com/sharer/sharer.php?u=xyz">Apply via Facebook</a>
  <a href="https://telezambia.example.com/careers/apply-it-officer">Apply Now</a>
</body>
</html>
"""

# A page where the ONLY "apply" links are social (should fall back to page URL).
_DETAIL_HTML_SOCIAL_ONLY = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Finance Manager - Corp Ltd</h1>
  <div class="job-description">
    <p>Role based in Lusaka, Zambia.</p>
  </div>
  <a href="https://www.facebook.com/sharer">Apply on Facebook</a>
  <a href="https://twitter.com/intent/tweet">Apply via Twitter</a>
</body>
</html>
"""

# A page with multiple external links; only one is labelled Apply.
_DETAIL_HTML_MULTIPLE_EXTERNAL = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Programme Officer - NGO</h1>
  <div class="job-description">
    <p>Programme Officer role in Lusaka, Zambia. Requirements: degree.</p>
  </div>
  <a href="https://www.unrelated-news.example.com/article">Read announcement</a>
  <a href="https://www.linkedin.com/company/ngozambia">Our LinkedIn</a>
  <a href="https://ngozambia.example.org/jobs/programme-officer/apply">Apply for this job</a>
</body>
</html>
"""


class TestExtractApplyUrlCorrections:
    """Phase 2.2 Correction A: improved social-link rejection."""

    _URL = "https://jobwebzambia.com/job/test-job/"

    def _soup(self, html: str) -> BeautifulSoup:
        return BeautifulSoup(html, "html.parser")

    def test_social_link_before_employer_link_skipped(self):
        """Facebook 'Apply via Facebook' must not win over the employer link."""
        from collector.sources.jobweb import _extract_apply_url

        soup = self._soup(_DETAIL_HTML_SOCIAL_BEFORE_APPLY)
        url = _extract_apply_url(soup, self._URL)
        assert "facebook.com" not in url
        assert url == "https://telezambia.example.com/careers/apply-it-officer"

    def test_social_only_falls_back_to_page_url(self):
        """When every 'apply' link is social, fall back to the listing URL."""
        from collector.sources.jobweb import _extract_apply_url

        soup = self._soup(_DETAIL_HTML_SOCIAL_ONLY)
        url = _extract_apply_url(soup, self._URL)
        assert url == self._URL

    def test_multiple_external_links_picks_apply_labelled(self):
        """With several external links, pick the one labelled 'Apply'."""
        from collector.sources.jobweb import _extract_apply_url

        soup = self._soup(_DETAIL_HTML_MULTIPLE_EXTERNAL)
        url = _extract_apply_url(soup, self._URL)
        assert url == "https://ngozambia.example.org/jobs/programme-officer/apply"
        assert "linkedin.com" not in url
        assert "unrelated-news" not in url

    def test_legitimate_employer_url_accepted(self):
        """Off-site employer link with 'Apply' text is returned unchanged."""
        from collector.sources.jobweb import _extract_apply_url

        soup = self._soup(_DETAIL_HTML_FULL)
        url = _extract_apply_url(soup, self._URL)
        assert url == "https://acmecorp.example.com/careers/apply"

    def test_mailto_link_accepted(self):
        """A mailto: link in 'Apply via Email' text is returned."""
        from collector.sources.jobweb import _extract_apply_url

        soup = self._soup(_DETAIL_HTML_MAILTO)
        url = _extract_apply_url(soup, self._URL)
        assert url.startswith("mailto:")

    def test_no_apply_link_falls_back(self):
        """With no apply or mailto link, the detail page URL is returned."""
        from collector.sources.jobweb import _extract_apply_url

        soup = self._soup(_DETAIL_HTML_MINIMAL)
        url = _extract_apply_url(soup, self._URL)
        assert url == self._URL


# ---------------------------------------------------------------------------
# Correction B — RSS description HTML stripping (Phase 2.2)
# ---------------------------------------------------------------------------

class TestRssDescriptionFallback:
    """Phase 2.2 Correction B: HTML markup and entities stripped on RSS fallback."""

    def test_html_tags_stripped_in_fallback(self):
        """RSS description HTML is cleaned before being used as the description."""
        from collector.sources.jobweb import _parse_detail_page

        no_desc_div_html = "<html><body><h1>Finance Analyst</h1></body></html>"
        raw_rss_desc = (
            "<p>We are <strong>seeking</strong> a Finance Analyst"
            " in Lusaka &amp; surroundings.</p>"
        )
        partial = {"title": "Finance Analyst", "description": raw_rss_desc}
        record = _parse_detail_page(
            no_desc_div_html,
            "https://jobwebzambia.com/job/finance-analyst/",
            partial,
        )
        assert record is not None
        assert "<p>" not in record["description"]
        assert "<strong>" not in record["description"]
        assert "&amp;" not in record["description"]
        assert "Finance Analyst" in record["description"] or "seeking" in record["description"]
        assert "Lusaka" in record["description"]

    def test_already_clean_rss_description_unchanged(self):
        """Plain-text RSS description is returned as-is (no double-processing)."""
        from collector.sources.jobweb import _parse_detail_page

        no_desc_div_html = "<html><body><h1>Receptionist</h1></body></html>"
        clean_desc = "Receptionist role at Lusaka office. 2 years experience required."
        partial = {"title": "Receptionist", "description": clean_desc}
        record = _parse_detail_page(
            no_desc_div_html,
            "https://jobwebzambia.com/job/receptionist/",
            partial,
        )
        assert record is not None
        assert record["description"] == clean_desc

    def test_absent_rss_description_gives_empty(self):
        """When both page and RSS description are absent, description is empty."""
        from collector.sources.jobweb import _parse_detail_page

        no_desc_html = "<html><body><h1>Driver</h1></body></html>"
        record = _parse_detail_page(
            no_desc_html,
            "https://jobwebzambia.com/job/driver/",
            {},
        )
        assert record is not None
        assert record["description"] == ""


# ---------------------------------------------------------------------------
# Correction C — Deadline date format and independence (Phase 2.2)
# ---------------------------------------------------------------------------

_DETAIL_HTML_DEADLINE_SLASH = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Admin Officer - Govt Zambia</h1>
  <ul>
    <li><strong>Company:</strong> Govt Zambia</li>
    <li><strong>Location:</strong> Lusaka</li>
    <li><strong>Deadline:</strong> 25/07/2025</li>
  </ul>
  <div class="job-description"><p>Administrative role in Lusaka, Zambia.</p></div>
</body>
</html>
"""

_DETAIL_HTML_DEADLINE_DASH = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Nurse - Ministry of Health</h1>
  <ul>
    <li><strong>Company:</strong> Ministry of Health</li>
    <li><strong>Location:</strong> Ndola</li>
    <li><strong>Deadline:</strong> 15-08-2025</li>
  </ul>
  <div class="job-description"><p>Nursing position in Ndola, Zambia.</p></div>
</body>
</html>
"""

_DETAIL_HTML_PUBDATE_AND_DEADLINE = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Project Manager - NGO</h1>
  <ul>
    <li><strong>Company:</strong> NGO Zambia</li>
    <li><strong>Location:</strong> Lusaka</li>
    <li><strong>Deadline:</strong> 31 August 2025</li>
  </ul>
  <div class="job-description"><p>Project Manager in Lusaka, Zambia.</p></div>
</body>
</html>
"""


class TestDeadlineDateFormats:
    """Phase 2.2 Correction C: deadline format coverage and pub-date independence."""

    def _record(self, html: str, url: str, partial: dict | None = None):
        from collector.sources.jobweb import _parse_detail_page

        return _parse_detail_page(html, url, partial or {})

    def test_deadline_slash_format(self):
        """DD/MM/YYYY deadline is correctly parsed."""
        record = self._record(
            _DETAIL_HTML_DEADLINE_SLASH,
            "https://jobwebzambia.com/job/admin-officer/",
        )
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].day == 25
        assert record["deadline_dt"].month == 7
        assert record["deadline_dt"].year == 2025

    def test_deadline_dash_format(self):
        """DD-MM-YYYY deadline is correctly parsed."""
        record = self._record(
            _DETAIL_HTML_DEADLINE_DASH,
            "https://jobwebzambia.com/job/nurse-ministry/",
        )
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].day == 15
        assert record["deadline_dt"].month == 8
        assert record["deadline_dt"].year == 2025

    def test_invalid_deadline_returns_none(self):
        """An unparseable deadline string produces deadline_dt=None, not an error."""
        from collector.sources.jobweb import _parse_detail_page

        bad_date_html = """\
        <html><body>
          <h1>Analyst - Corp</h1>
          <ul><li><strong>Deadline:</strong> not-a-date-at-all</li></ul>
          <div class="job-description"><p>Role in Lusaka, Zambia.</p></div>
        </body></html>
        """
        record = _parse_detail_page(
            bad_date_html,
            "https://jobwebzambia.com/job/analyst/",
            {},
        )
        assert record is not None
        assert record["deadline_dt"] is None

    def test_pubdate_and_deadline_independent(self):
        """pubDate (from RSS partial) and deadline_dt are stored in separate fields."""
        pub_date = "Wed, 01 Jan 2025 09:00:00 +0000"
        partial = {"pubDate": pub_date}
        record = self._record(
            _DETAIL_HTML_PUBDATE_AND_DEADLINE,
            "https://jobwebzambia.com/job/project-manager/",
            partial,
        )
        assert record is not None
        # Deadline is 31 Aug 2025.
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].month == 8
        assert record["deadline_dt"].day == 31
        # Publication date is the RSS pubDate string, completely separate.
        assert record["pubDate"] == pub_date
        # Deadline was not assigned the pubDate.
        assert record["deadline_dt"].year == 2025
        assert record["deadline_dt"].month != 1 or record["deadline_dt"].day != 1
