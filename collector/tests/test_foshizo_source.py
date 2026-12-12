"""Foshizo Jobs source tests: sitemap, detail-page parse, normalization (mocked).

All HTTP is mocked via httpx.MockTransport.  No real network requests are made.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from bs4 import BeautifulSoup

from collector.client import CollectorHTTPError, build_http_client
from collector.config import CollectorConfig, load_config
from collector.normalize import FOSHIZO_ATTRIBUTION, FOSHIZO_SOURCE_NAME, normalize_foshizo
from collector.sources import REGISTRY
from collector.sources.foshizo import (
    FOSHIZO_MAX_DETAIL_PAGES,
    FOSHIZO_SITEMAP_URL,
    FoshizoSource,
    _external_id_from_url,
    _extract_apply_url_foshizo,
    _map_employment_type,
    _parse_deadline,
    _parse_deadline_from_text,
    _parse_detail_page,
)

# ---------------------------------------------------------------------------
# Synthetic fixtures — sitemap XML
# ---------------------------------------------------------------------------

_SITEMAP_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://jobs.foshizo.com/job/database-administrator-fzj247/</loc>
    <lastmod>2026-12-09T10:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://jobs.foshizo.com/job/senior-accountant-fzj188/</loc>
    <lastmod>2026-11-22T08:00:00+00:00</lastmod>
  </url>
</urlset>
"""

_SITEMAP_XML_MANY = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{entries}
</urlset>
"""

_SITEMAP_XML_NO_LASTMOD = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://jobs.foshizo.com/job/driver-fzj100/</loc>
  </url>
</urlset>
"""

_SITEMAP_XML_MIXED = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://jobs.foshizo.com/job/database-administrator-fzj247/</loc>
    <lastmod>2026-12-09T10:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://jobs.foshizo.com/wp-admin/something/</loc>
    <lastmod>2026-12-01T00:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://jobs.foshizo.com/job/senior-accountant-fzj188/</loc>
    <lastmod>2026-11-22T08:00:00+00:00</lastmod>
  </url>
</urlset>
"""

_EMPTY_SITEMAP = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
</urlset>
"""

_MALFORMED_SITEMAP = "<not-valid-xml>"

# ---------------------------------------------------------------------------
# Synthetic fixtures — detail-page HTML
# ---------------------------------------------------------------------------

# Full HivePress-style detail page with all fields.
_DETAIL_HTML_FULL = """\
<!DOCTYPE html>
<html>
<head><title>Database Administrator at Zambia Statistics Agency | Foshizo Jobs</title></head>
<body>
  <h1>Database Administrator</h1>
  <div class="hp-listing__attributes">
    <ul>
      <li class="hp-listing__attribute">
        <span class="hp-listing__attribute-label">Company:</span>
        <span class="hp-listing__attribute-value">Zambia Statistics Agency</span>
      </li>
      <li class="hp-listing__attribute">
        <span class="hp-listing__attribute-label">Location:</span>
        <span class="hp-listing__attribute-value">Lusaka</span>
      </li>
      <li class="hp-listing__attribute">
        <span class="hp-listing__attribute-label">Contract Type:</span>
        <span class="hp-listing__attribute-value">Full-Time</span>
      </li>
      <li class="hp-listing__attribute">
        <span class="hp-listing__attribute-label">Deadline:</span>
        <span class="hp-listing__attribute-value">31 December 2026</span>
      </li>
    </ul>
  </div>
  <div class="hp-listing__description">
    <p>We are seeking an experienced Database Administrator to manage our
    data systems in Lusaka, Zambia.</p>
    <h2>Responsibilities</h2>
    <ul>
      <li>Manage and maintain databases.</li>
      <li>Ensure data integrity and security.</li>
    </ul>
    <h2>Requirements</h2>
    <ul>
      <li>Bachelor's degree in Computer Science.</li>
      <li>3+ years experience with Oracle/MySQL.</li>
    </ul>
  </div>
  <a href="https://zamstats.gov.zm/careers/apply" class="hp-btn">Apply Now</a>
</body>
</html>
"""

# Minimal page: title only, no structured fields.
_DETAIL_HTML_MINIMAL = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Driver - Foshizo Company</h1>
  <div class="hp-listing__description">
    <p>Driver position in Lusaka, Zambia. Competitive salary offered.</p>
  </div>
</body>
</html>
"""

# Page with strong/b label pattern (alternative to span classes).
_DETAIL_HTML_STRONG_LABELS = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Senior Accountant</h1>
  <ul>
    <li><strong>Company:</strong> Acme Zambia Ltd</li>
    <li><strong>Location:</strong> Ndola</li>
    <li><strong>Contract Type:</strong> Part-Time</li>
    <li><strong>Closing Date:</strong> 15 January 2027</li>
  </ul>
  <div class="entry-content">
    <p>Senior Accountant role at Acme Zambia Ltd in Ndola.</p>
    <p>Requirements: ZICA membership, 5 years experience.</p>
  </div>
  <a href="https://acmezambia.example.com/jobs/apply">Apply Here</a>
</body>
</html>
"""

# Page with mailto apply link.
_DETAIL_HTML_MAILTO = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Programme Officer</h1>
  <ul>
    <li><strong>Company:</strong> NGO Lusaka</li>
    <li><strong>Location:</strong> Lusaka</li>
  </ul>
  <div class="hp-listing__description">
    <p>Programme Officer role. Closing Date: 20 February 2027.</p>
  </div>
  <a href="mailto:hr@ngolus.example.org">Apply via Email</a>
</body>
</html>
"""

# Page with social link before employer apply link.
_DETAIL_HTML_SOCIAL_BEFORE_APPLY = """\
<!DOCTYPE html>
<html>
<body>
  <h1>IT Manager - Telezambia</h1>
  <div class="hp-listing__description">
    <p>IT Manager needed in Lusaka, Zambia.</p>
  </div>
  <a href="https://www.facebook.com/sharer/sharer.php?u=xyz">Apply via Facebook</a>
  <a href="https://telezambia.example.com/careers/it-manager">Apply Now</a>
</body>
</html>
"""

# Page with only social apply links (should fall back to page URL).
_DETAIL_HTML_SOCIAL_ONLY = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Finance Director</h1>
  <div class="hp-listing__description">
    <p>Finance Director in Lusaka, Zambia.</p>
  </div>
  <a href="https://www.facebook.com/sharer">Apply on Facebook</a>
  <a href="https://twitter.com/intent/tweet">Apply via Twitter</a>
</body>
</html>
"""

# Page with no h1 (should return None).
_DETAIL_HTML_NO_TITLE = """\
<!DOCTYPE html>
<html>
<body>
  <div class="hp-listing__description">
    <p>Some content without a title.</p>
  </div>
</body>
</html>
"""

# Page with deadline in description text (no labeled field).
_DETAIL_HTML_DEADLINE_IN_TEXT = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Field Officer - Save Zambia</h1>
  <div class="hp-listing__description">
    <p>Field Officer role in Kitwe. Application deadline: 28 February 2027.</p>
    <p>Requirements: Diploma in development studies.</p>
  </div>
</body>
</html>
"""

# Page with ISO-format deadline.
_DETAIL_HTML_ISO_DEADLINE = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Nurse - Ministry of Health</h1>
  <ul>
    <li><strong>Company:</strong> Ministry of Health Zambia</li>
    <li><strong>Location:</strong> Ndola</li>
    <li><strong>Deadline:</strong> 2027-03-31</li>
  </ul>
  <div class="hp-listing__description">
    <p>Nursing position in Ndola, Zambia.</p>
  </div>
</body>
</html>
"""

# Page with slash-format deadline.
_DETAIL_HTML_SLASH_DEADLINE = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Admin Officer - Govt</h1>
  <ul>
    <li><strong>Deadline:</strong> 15/06/2027</li>
  </ul>
  <div class="hp-listing__description"><p>Admin role in Lusaka.</p></div>
</body>
</html>
"""

# Page for internship employment type.
_DETAIL_HTML_INTERNSHIP = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Intern - Zambia Tech</h1>
  <ul>
    <li><strong>Contract Type:</strong> Internship</li>
    <li><strong>Location:</strong> Lusaka</li>
  </ul>
  <div class="hp-listing__description"><p>Internship at Zambia Tech in Lusaka.</p></div>
</body>
</html>
"""

# Page with part-time employment.
_DETAIL_HTML_PART_TIME = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Data Entry Clerk</h1>
  <ul>
    <li><strong>Contract Type:</strong> Part-Time</li>
    <li><strong>Location:</strong> Lusaka</li>
  </ul>
  <div class="entry-content"><p>Data entry role in Lusaka.</p></div>
</body>
</html>
"""

# Page with unknown contract type (should map to empty string).
_DETAIL_HTML_UNKNOWN_TYPE = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Researcher - Think Tank</h1>
  <ul>
    <li><strong>Contract Type:</strong> Visiting Fellow</li>
    <li><strong>Location:</strong> Lusaka</li>
  </ul>
  <div class="hp-listing__description"><p>Research role in Lusaka, Zambia.</p></div>
</body>
</html>
"""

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
        "source_toggles": {
            "reliefweb": True,
            "un_careers": False,
            "jobweb": True,
            "foshizo": True,
        },
        "foshizo_request_delay": 0.0,  # no real delay in tests
        "foshizo_max_detail_pages": FOSHIZO_MAX_DETAIL_PAGES,
    }
    defaults.update(overrides)
    return CollectorConfig(**defaults)


# ---------------------------------------------------------------------------
# Section 1: Registry and configuration
# ---------------------------------------------------------------------------


class TestFoshizoRegistry:
    """Sitemap tests 1-4: registry correctness."""

    def test_registered_in_registry(self):
        assert "foshizo" in REGISTRY

    def test_spec_name(self):
        assert REGISTRY["foshizo"].name == "foshizo"

    def test_spec_has_normalizer_and_class(self):
        assert REGISTRY["foshizo"].normalizer_fn is not None
        assert REGISTRY["foshizo"].source_class is FoshizoSource

    def test_default_enabled_true(self):
        assert REGISTRY["foshizo"].default_enabled is True

    def test_request_delay_stored(self):
        assert REGISTRY["foshizo"].request_delay == 1.0

    def test_source_name_property(self):
        assert FoshizoSource().name == "foshizo"

    def test_attribution_property(self):
        assert FoshizoSource().attribution == FOSHIZO_ATTRIBUTION

    def test_attribution_contains_domain(self):
        assert "jobs.foshizo.com" in FoshizoSource().attribution

    def test_source_name_constant(self):
        assert FOSHIZO_SOURCE_NAME == "foshizo"

    def test_attribution_constant(self):
        assert FOSHIZO_ATTRIBUTION == "Via Foshizo Jobs (https://jobs.foshizo.com)"


class TestFoshizoConfigToggle:
    """Config toggle tests."""

    def test_enabled_by_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.is_source_enabled("foshizo") is True

    def test_disabled_via_env(self):
        env = dict(_BASE_ENV, FOSHIZO_ENABLED="false")
        config = load_config(env)
        assert config.is_source_enabled("foshizo") is False

    def test_enabled_via_env_explicit(self):
        env = dict(_BASE_ENV, FOSHIZO_ENABLED="true")
        config = load_config(env)
        assert config.is_source_enabled("foshizo") is True

    def test_is_enabled_uses_config(self):
        toggles_on = {
            "reliefweb": True, "un_careers": False, "jobweb": True, "foshizo": True
        }
        toggles_off = {
            "reliefweb": True, "un_careers": False, "jobweb": True, "foshizo": False
        }
        config_on = make_config(source_toggles=toggles_on)
        config_off = make_config(source_toggles=toggles_off)
        assert FoshizoSource().is_enabled(config_on) is True
        assert FoshizoSource().is_enabled(config_off) is False

    def test_foshizo_in_enabled_names_by_default(self):
        config = load_config(dict(_BASE_ENV))
        assert "foshizo" in config.enabled_source_names()

    def test_foshizo_request_delay_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.foshizo_request_delay == 1.0

    def test_foshizo_request_delay_from_env(self):
        env = dict(_BASE_ENV, FOSHIZO_REQUEST_DELAY="2.5")
        config = load_config(env)
        assert config.foshizo_request_delay == 2.5

    def test_foshizo_max_detail_pages_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.foshizo_max_detail_pages == 100

    def test_foshizo_max_detail_pages_from_env(self):
        env = dict(_BASE_ENV, FOSHIZO_MAX_DETAIL_PAGES="50")
        config = load_config(env)
        assert config.foshizo_max_detail_pages == 50


# ---------------------------------------------------------------------------
# Section 2: Sitemap fetch and parsing
# ---------------------------------------------------------------------------


class TestFoshizoSitemapFetch:
    """Sitemap tests 5-11."""

    def test_sitemap_url_hit(self):
        """fetch() makes a request to the Foshizo sitemap URL."""
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            seen.append(url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

        assert FOSHIZO_SITEMAP_URL in seen

    def test_sitemap_error_propagates(self):
        """HTTP error on the sitemap must propagate (per-source isolation in main)."""

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == FOSHIZO_SITEMAP_URL:
                return httpx.Response(500, text="server error")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError),
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

    def test_sitemap_404_propagates(self):
        """404 on the sitemap propagates (the whole source fails)."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="not found")

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError),
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

    def test_empty_sitemap_returns_no_records(self):
        """An empty sitemap yields no detail-page fetches and no records."""

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_EMPTY_SITEMAP)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        assert records == []

    def test_malformed_sitemap_returns_no_records(self):
        """Malformed sitemap XML yields no detail-page fetches."""

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_MALFORMED_SITEMAP)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        assert records == []

    def test_non_job_urls_filtered_out(self):
        """URLs not matching /job/ path prefix are not fetched as detail pages."""
        fetched: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML_MIXED)
            # Track detail-page fetches.
            if url != FOSHIZO_SITEMAP_URL:
                fetched.append(url)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

        assert all("/job/" in u for u in fetched)
        assert not any("wp-admin" in u for u in fetched)

    def test_sitemap_entries_returned_as_records(self):
        """Detail pages for sitemap entries are fetched and returned."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        assert len(records) == 2

    def test_sitemap_lastmod_not_used_as_pub_date(self):
        """sitemap lastmod must NOT be propagated as pubDate.

        The detail-page fixture (_DETAIL_HTML_FULL) contains no <time> element
        and no 'Posted' label, so pubDate must be empty regardless of the
        sitemap lastmod value.
        """

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        # _DETAIL_HTML_FULL has no <time> or Posted label, so pubDate
        # must be empty — lastmod must not be used as a fallback.
        assert all(r.get("pubDate") == "" for r in records)

    def test_sitemap_no_lastmod_gives_empty_pub_date(self):
        """When sitemap entry has no lastmod, pubDate is empty string."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML_NO_LASTMOD)
            return httpx.Response(200, text=_DETAIL_HTML_MINIMAL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        assert len(records) == 1
        assert records[0]["pubDate"] == ""

    def test_duplicate_urls_not_fetched_twice(self):
        """The same URL appearing twice in the sitemap is only fetched once."""
        dup_sitemap = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://jobs.foshizo.com/job/database-administrator-fzj247/</loc>
    <lastmod>2026-12-09T10:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://jobs.foshizo.com/job/database-administrator-fzj247/</loc>
    <lastmod>2026-12-09T10:00:00+00:00</lastmod>
  </url>
</urlset>
"""
        fetch_count: dict[str, int] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=dup_sitemap)
            fetch_count[url] = fetch_count.get(url, 0) + 1
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

        # sitemap_delta with None checkpoint deduplicates by URL sort, so each
        # URL appears at most once in the delta result.
        target = "https://jobs.foshizo.com/job/database-administrator-fzj247/"
        assert fetch_count.get(target, 0) == 1


# ---------------------------------------------------------------------------
# Section 3: Detail-page parsing
# ---------------------------------------------------------------------------


class TestFoshizoDetailParse:
    """Detail-page tests 1-17."""

    def _parse(
        self,
        html: str,
        url: str = "https://jobs.foshizo.com/job/database-administrator-fzj247/",
        lastmod: datetime | None = None,
    ) -> dict | None:
        return _parse_detail_page(html, url, lastmod)

    # --- Title ---

    def test_title_extracted(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert "Database Administrator" in record["title"]

    def test_missing_title_returns_none(self):
        record = self._parse(_DETAIL_HTML_NO_TITLE)
        assert record is None

    # --- Company ---

    def test_company_from_hivepress_attribute(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["company"] == "Zambia Statistics Agency"

    def test_company_from_strong_label(self):
        url = "https://jobs.foshizo.com/job/senior-accountant-fzj188/"
        record = self._parse(_DETAIL_HTML_STRONG_LABELS, url)
        assert record is not None
        assert record["company"] == "Acme Zambia Ltd"

    def test_company_missing_is_empty(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        # No company field — empty string expected.
        assert record["company"] == ""

    # --- Location ---

    def test_location_from_hivepress_attribute(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert "Lusaka" in record["location"]

    def test_location_from_strong_label(self):
        url = "https://jobs.foshizo.com/job/senior-accountant-fzj188/"
        record = self._parse(_DETAIL_HTML_STRONG_LABELS, url)
        assert record is not None
        assert "Ndola" in record["location"]

    def test_location_missing_is_empty(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        assert record["location"] == ""

    # --- Employment type ---

    def test_employment_type_full_time_mapped(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["employment_type"] == "full_time"

    def test_employment_type_part_time_mapped(self):
        url = "https://jobs.foshizo.com/job/data-entry-fzj99/"
        record = self._parse(_DETAIL_HTML_PART_TIME, url)
        assert record is not None
        assert record["employment_type"] == "part_time"

    def test_employment_type_internship_mapped(self):
        url = "https://jobs.foshizo.com/job/intern-fzj55/"
        record = self._parse(_DETAIL_HTML_INTERNSHIP, url)
        assert record is not None
        assert record["employment_type"] == "internship"

    def test_employment_type_unknown_gives_empty(self):
        url = "https://jobs.foshizo.com/job/researcher-fzj77/"
        record = self._parse(_DETAIL_HTML_UNKNOWN_TYPE, url)
        assert record is not None
        assert record["employment_type"] == ""

    def test_employment_type_missing_is_empty(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        assert record["employment_type"] == ""

    # --- Description ---

    def test_description_extracted(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert (
            "Database Administrator" in record["description"]
            or "data systems" in record["description"]
        )

    def test_description_from_entry_content(self):
        url = "https://jobs.foshizo.com/job/senior-accountant-fzj188/"
        record = self._parse(_DETAIL_HTML_STRONG_LABELS, url)
        assert record is not None
        assert "Accountant" in record["description"] or "ZICA" in record["description"]

    def test_description_from_minimal_page(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        assert record["description"] != ""

    # --- Deadline ---

    def test_deadline_from_labeled_field(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert isinstance(record["deadline_dt"], datetime)
        assert record["deadline_dt"].day == 31
        assert record["deadline_dt"].month == 12
        assert record["deadline_dt"].year == 2026

    def test_deadline_from_text(self):
        url = "https://jobs.foshizo.com/job/field-officer-fzj33/"
        record = self._parse(_DETAIL_HTML_DEADLINE_IN_TEXT, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].month == 2
        assert record["deadline_dt"].day == 28

    def test_deadline_iso_format(self):
        url = "https://jobs.foshizo.com/job/nurse-fzj44/"
        record = self._parse(_DETAIL_HTML_ISO_DEADLINE, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].year == 2027
        assert record["deadline_dt"].month == 3
        assert record["deadline_dt"].day == 31

    def test_deadline_slash_format(self):
        url = "https://jobs.foshizo.com/job/admin-officer-fzj66/"
        record = self._parse(_DETAIL_HTML_SLASH_DEADLINE, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].day == 15
        assert record["deadline_dt"].month == 6
        assert record["deadline_dt"].year == 2027

    def test_deadline_from_closing_date_label(self):
        url = "https://jobs.foshizo.com/job/programme-officer-fzj22/"
        record = self._parse(_DETAIL_HTML_MAILTO, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].month == 2
        assert record["deadline_dt"].day == 20

    def test_deadline_missing_is_none(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        assert record["deadline_dt"] is None

    # --- Application URL ---

    def test_apply_url_offsite_employer(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["application_url"] == "https://zamstats.gov.zm/careers/apply"

    def test_apply_url_mailto(self):
        url = "https://jobs.foshizo.com/job/programme-officer-fzj22/"
        record = self._parse(_DETAIL_HTML_MAILTO, url)
        assert record is not None
        assert record["application_url"].startswith("mailto:")

    def test_apply_url_fallback_to_page_url(self):
        url = "https://jobs.foshizo.com/job/driver-fzj100/"
        record = self._parse(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert record["application_url"] == url

    # --- External ID ---

    def test_external_id_from_fzj_suffix(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["external_id"] == "foshizo-fzj247"

    def test_external_id_fallback_to_slug(self):
        url = "https://jobs.foshizo.com/job/some-job-no-id/"
        record = self._parse(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert record["external_id"].startswith("foshizo-")
        assert "some-job-no-id" in record["external_id"]

    # --- Source URL ---

    def test_source_url_preserved(self):
        url = "https://jobs.foshizo.com/job/database-administrator-fzj247/"
        record = self._parse(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["source_url"] == url

    # --- pubDate from HTML, not from lastmod ---

    def test_pub_date_from_time_element(self):
        """A <time datetime="..."> on the page is used as pubDate."""
        html_with_time = """\
<!DOCTYPE html>
<html>
<body>
  <h1>ICT Officer - Govt Agency</h1>
  <article class="hp-listing">
    <time class="entry-date published" datetime="2026-11-20T08:00:00+00:00">November 20, 2026</time>
    <div class="hp-listing__description"><p>Role in Lusaka, Zambia.</p></div>
  </article>
</body>
</html>
"""
        record = self._parse(html_with_time, lastmod=datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC))
        assert record is not None
        assert record["pubDate"] == "2026-11-20"

    def test_pub_date_from_posted_label(self):
        """A 'Posted: DD Month YYYY' labeled field on the page is used as pubDate."""
        html_with_label = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Finance Manager - Corp</h1>
  <ul class="hp-listing__attributes">
    <li><strong>Posted:</strong> 15 October 2026</li>
  </ul>
  <div class="hp-listing__description"><p>Finance role in Ndola, Zambia.</p></div>
</body>
</html>
"""
        record = self._parse(html_with_label, lastmod=None)
        assert record is not None
        assert record["pubDate"] == "2026-10-15"

    def test_pub_date_from_date_posted_label(self):
        """A 'Date Posted: ...' labeled field is recognised."""
        html_with_label = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Driver - Logistics</h1>
  <ul>
    <li><strong>Date Posted:</strong> 01 December 2026</li>
  </ul>
  <div class="hp-listing__description"><p>Driver role in Kitwe, Zambia.</p></div>
</body>
</html>
"""
        record = self._parse(html_with_label, lastmod=None)
        assert record is not None
        assert record["pubDate"] == "2026-12-01"

    def test_pub_date_empty_when_no_time_or_label(self):
        """With no <time> element and no Posted label, pubDate is empty."""
        record = self._parse(_DETAIL_HTML_FULL, lastmod=None)
        assert record is not None
        assert record["pubDate"] == ""

    def test_pub_date_empty_when_lastmod_only(self):
        """sitemap lastmod must NOT be used as a fallback for pubDate."""
        lastmod = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
        # _DETAIL_HTML_FULL has no <time> or Posted label.
        record = self._parse(_DETAIL_HTML_FULL, lastmod=lastmod)
        assert record is not None
        assert record["pubDate"] == ""

    def test_pub_date_invalid_date_in_time_element(self):
        """An unparseable datetime attribute yields empty pubDate."""
        html_bad_time = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Admin - Ministry</h1>
  <time class="entry-date published" datetime="not-a-date">Unknown</time>
  <div class="hp-listing__description"><p>Admin role in Lusaka, Zambia.</p></div>
</body>
</html>
"""
        record = self._parse(html_bad_time, lastmod=None)
        assert record is not None
        assert record["pubDate"] == ""

    def test_pub_date_not_confused_with_deadline(self):
        """A <time> element next to 'deadline' text is not used as pubDate."""
        html_deadline_time = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Programme Officer - NGO</h1>
  <ul>
    <li class="deadline-field">
      Deadline: <time datetime="2026-12-31T00:00:00+00:00">31 December 2026</time>
    </li>
  </ul>
  <div class="hp-listing__description"><p>Role in Lusaka, Zambia.</p></div>
</body>
</html>
"""
        record = self._parse(html_deadline_time, lastmod=None)
        assert record is not None
        # The <time> element is inside a deadline context — must not be pubDate.
        assert record["pubDate"] == ""


# ---------------------------------------------------------------------------
# Section 4: Per-listing error isolation
# ---------------------------------------------------------------------------


class TestFoshizoErrorIsolation:
    def test_http_error_on_detail_page_drops_record(self):
        """HTTP error on one detail page skips it; others are returned."""
        call_count = [0]

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            call_count[0] += 1
            if call_count[0] == 1:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        # One page failed (404), one succeeded.
        assert len(records) == 1

    def test_all_detail_pages_fail_returns_empty(self):
        """When all detail page fetches fail, an empty list is returned."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(503, text="unavailable")

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        assert records == []

    def test_sitemap_error_propagates(self):
        """HTTP error on the sitemap propagates; detail pages are never attempted."""
        detail_fetched: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(503, text="unavailable")
            detail_fetched.append(url)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError),
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

        assert detail_fetched == []


# ---------------------------------------------------------------------------
# Section 5: Politeness delay
# ---------------------------------------------------------------------------


class TestFoshizoPolitenessDelay:
    def test_sleep_called_with_correct_source_name(self):
        """sleep_between_requests is called with 'foshizo' as the source name."""
        calls: list[tuple] = []

        def mock_sleep(source_name: str, delay: float, **kwargs: Any) -> None:
            calls.append((source_name, delay))

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(foshizo_request_delay=1.5)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch(
                "collector.sources.foshizo.sleep_between_requests",
                side_effect=mock_sleep,
            ),
        ):
            FoshizoSource().fetch(client, config)

        assert len(calls) > 0
        for source_name, delay in calls:
            assert source_name == "foshizo"
            assert delay == 1.5

    def test_delay_uses_config_value(self):
        """The delay passed to sleep matches config.foshizo_request_delay."""
        delays: list[float] = []

        def mock_sleep(source_name: str, delay: float, **kwargs: Any) -> None:
            delays.append(delay)

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(foshizo_request_delay=2.0)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch(
                "collector.sources.foshizo.sleep_between_requests",
                side_effect=mock_sleep,
            ),
        ):
            FoshizoSource().fetch(client, config)

        assert all(d == 2.0 for d in delays)

    def test_sleep_called_for_sitemap_and_each_detail_page(self):
        """sleep is called once for the sitemap and once per detail page."""
        call_count = [0]

        def mock_sleep(source_name: str, delay: float, **kwargs: Any) -> None:
            call_count[0] += 1

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(foshizo_request_delay=1.0)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch(
                "collector.sources.foshizo.sleep_between_requests",
                side_effect=mock_sleep,
            ),
        ):
            FoshizoSource().fetch(client, config)

        # 1 sitemap + 2 detail pages = 3 sleep calls.
        assert call_count[0] == 3

    def test_zero_delay_does_not_call_time_sleep(self):
        """With delay=0, sleep_between_requests does not call time.sleep."""
        real_sleep_called = [False]

        def spy_sleep(s: float) -> None:
            real_sleep_called[0] = True
            # Don't actually sleep.

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(foshizo_request_delay=0.0)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("time.sleep", side_effect=spy_sleep),
        ):
            FoshizoSource().fetch(client, config)

        assert not real_sleep_called[0]


# ---------------------------------------------------------------------------
# Section 6: Page cap
# ---------------------------------------------------------------------------


class TestFoshizoPageCap:
    def test_cap_at_max_detail_pages(self):
        """fetch() processes at most FOSHIZO_MAX_DETAIL_PAGES detail pages."""
        over_cap = FOSHIZO_MAX_DETAIL_PAGES + 20
        entries = "\n".join(
            f"  <url><loc>https://jobs.foshizo.com/job/job-fzj{i}/</loc></url>"
            for i in range(over_cap)
        )
        big_sitemap = _SITEMAP_XML_MANY.format(entries=entries)

        fetched: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=big_sitemap)
            fetched.append(url)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

        assert len(fetched) <= FOSHIZO_MAX_DETAIL_PAGES

    def test_configurable_cap(self):
        """foshizo_max_detail_pages config value caps the detail page count."""
        over_cap = 30
        entries = "\n".join(
            f"  <url><loc>https://jobs.foshizo.com/job/job-fzj{i}/</loc></url>"
            for i in range(over_cap)
        )
        big_sitemap = _SITEMAP_XML_MANY.format(entries=entries)

        fetched: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=big_sitemap)
            fetched.append(url)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(foshizo_max_detail_pages=10)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            FoshizoSource().fetch(client, config)

        assert len(fetched) == 10

    def test_fewer_pages_than_cap(self):
        """When sitemap has fewer URLs than the cap, all are fetched."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        # Sitemap has 2 entries; cap is 100.
        assert len(records) == 2


# ---------------------------------------------------------------------------
# Section 7: _extract_apply_url_foshizo unit tests
# ---------------------------------------------------------------------------


class TestExtractApplyUrlFoshizo:
    _PAGE_URL = "https://jobs.foshizo.com/job/test-fzj1/"

    def _soup(self, html: str) -> BeautifulSoup:
        return BeautifulSoup(html, "lxml")

    def test_offsite_employer_url_selected(self):
        """Off-site employer apply link is preferred."""
        soup = self._soup(_DETAIL_HTML_FULL)
        url = _extract_apply_url_foshizo(soup, self._PAGE_URL)
        assert url == "https://zamstats.gov.zm/careers/apply"

    def test_social_link_before_employer_link_skipped(self):
        """Facebook 'Apply via Facebook' must not win over the employer link."""
        soup = self._soup(_DETAIL_HTML_SOCIAL_BEFORE_APPLY)
        url = _extract_apply_url_foshizo(
            soup,
            "https://jobs.foshizo.com/job/it-manager-fzj55/",
        )
        assert "facebook.com" not in url
        assert url == "https://telezambia.example.com/careers/it-manager"

    def test_social_only_falls_back_to_page_url(self):
        """When every 'apply' link is social, fall back to the listing URL."""
        soup = self._soup(_DETAIL_HTML_SOCIAL_ONLY)
        page_url = "https://jobs.foshizo.com/job/finance-director-fzj66/"
        url = _extract_apply_url_foshizo(soup, page_url)
        assert url == page_url

    def test_mailto_link_accepted(self):
        """A mailto: link is returned when no off-site employer URL exists."""
        soup = self._soup(_DETAIL_HTML_MAILTO)
        url = _extract_apply_url_foshizo(
            soup,
            "https://jobs.foshizo.com/job/programme-officer-fzj22/",
        )
        assert url.startswith("mailto:")

    def test_fallback_to_page_url_when_no_apply_link(self):
        """With no apply or mailto link, the detail page URL is returned."""
        soup = self._soup(_DETAIL_HTML_MINIMAL)
        page_url = "https://jobs.foshizo.com/job/driver-fzj100/"
        url = _extract_apply_url_foshizo(soup, page_url)
        assert url == page_url

    def test_same_host_link_not_selected(self):
        """Links on the same host as the listing page are not treated as employer apply links."""
        html = """\
<html><body>
  <h1>Test Job</h1>
  <a href="https://jobs.foshizo.com/apply/test/">Apply Here</a>
</body></html>
"""
        soup = self._soup(html)
        page_url = "https://jobs.foshizo.com/job/test-fzj1/"
        url = _extract_apply_url_foshizo(soup, page_url)
        assert url == page_url

    def test_linkedin_link_rejected(self):
        """LinkedIn apply link must not be selected."""
        html = """\
<html><body>
  <h1>Test Job</h1>
  <a href="https://www.linkedin.com/jobs/apply/123">Apply on LinkedIn</a>
</body></html>
"""
        soup = self._soup(html)
        page_url = "https://jobs.foshizo.com/job/test-fzj1/"
        url = _extract_apply_url_foshizo(soup, page_url)
        assert url == page_url


# ---------------------------------------------------------------------------
# Section 8: _external_id_from_url unit tests
# ---------------------------------------------------------------------------


class TestExternalIdFromUrl:
    def test_fzj_suffix_extracted(self):
        url = "https://jobs.foshizo.com/job/database-administrator-fzj247/"
        assert _external_id_from_url(url) == "foshizo-fzj247"

    def test_fzj_suffix_different_number(self):
        url = "https://jobs.foshizo.com/job/driver-fzj1/"
        assert _external_id_from_url(url) == "foshizo-fzj1"

    def test_fzj_suffix_large_number(self):
        url = "https://jobs.foshizo.com/job/engineer-fzj9999/"
        assert _external_id_from_url(url) == "foshizo-fzj9999"

    def test_no_fzj_suffix_uses_slug(self):
        url = "https://jobs.foshizo.com/job/some-job-no-id/"
        eid = _external_id_from_url(url)
        assert eid.startswith("foshizo-")
        assert "some-job-no-id" in eid

    def test_prefix_always_foshizo(self):
        url = "https://jobs.foshizo.com/job/anything-fzj42/"
        assert _external_id_from_url(url).startswith("foshizo-")

    def test_case_insensitive_fzj(self):
        url = "https://jobs.foshizo.com/job/job-FZJ100/"
        # _FZJ_RE is case-insensitive; should still extract.
        eid = _external_id_from_url(url)
        assert "fzj100" in eid.lower()


# ---------------------------------------------------------------------------
# Section 9: _map_employment_type unit tests
# ---------------------------------------------------------------------------


class TestMapEmploymentType:
    def test_full_time_hyphen(self):
        assert _map_employment_type("Full-Time") == "full_time"

    def test_full_time_space(self):
        assert _map_employment_type("Full Time") == "full_time"

    def test_part_time_hyphen(self):
        assert _map_employment_type("Part-Time") == "part_time"

    def test_part_time_space(self):
        assert _map_employment_type("Part Time") == "part_time"

    def test_contract(self):
        assert _map_employment_type("Contract") == "contract"

    def test_temporary(self):
        assert _map_employment_type("Temporary") == "contract"

    def test_internship(self):
        assert _map_employment_type("Internship") == "internship"

    def test_intern(self):
        assert _map_employment_type("Intern") == "internship"

    def test_freelance(self):
        assert _map_employment_type("Freelance") == "freelance"

    def test_volunteer(self):
        assert _map_employment_type("Volunteer") == "contract"

    def test_consultancy(self):
        assert _map_employment_type("Consultancy") == "contract"

    def test_unknown_returns_empty(self):
        assert _map_employment_type("Visiting Fellow") == ""

    def test_empty_string_returns_empty(self):
        assert _map_employment_type("") == ""

    def test_case_insensitive(self):
        assert _map_employment_type("FULL-TIME") == "full_time"
        assert _map_employment_type("full-time") == "full_time"

    def test_whitespace_stripped(self):
        assert _map_employment_type("  Full-Time  ") == "full_time"


# ---------------------------------------------------------------------------
# Section 10: Deadline parsing unit tests
# ---------------------------------------------------------------------------


class TestDeadlineParsing:
    def test_full_month_name(self):
        dt = _parse_deadline("31 December 2026")
        assert dt is not None
        assert dt.day == 31
        assert dt.month == 12
        assert dt.year == 2026

    def test_abbreviated_month_name(self):
        dt = _parse_deadline("15 Jan 2027")
        assert dt is not None
        assert dt.month == 1
        assert dt.day == 15

    def test_iso_format(self):
        dt = _parse_deadline("2027-03-31")
        assert dt is not None
        assert dt.year == 2027
        assert dt.month == 3
        assert dt.day == 31

    def test_slash_format(self):
        dt = _parse_deadline("15/06/2027")
        assert dt is not None
        assert dt.day == 15
        assert dt.month == 6

    def test_dash_format(self):
        dt = _parse_deadline("20-02-2027")
        assert dt is not None
        assert dt.day == 20
        assert dt.month == 2

    def test_invalid_returns_none(self):
        assert _parse_deadline("not-a-date") is None

    def test_empty_returns_none(self):
        assert _parse_deadline("") is None

    def test_result_is_utc(self):
        dt = _parse_deadline("01 January 2027")
        assert dt is not None
        assert dt.tzinfo is not None

    def test_from_text_deadline_keyword(self):
        text = "Application deadline: 28 February 2027. Send your CV."
        dt = _parse_deadline_from_text(text)
        assert dt is not None
        assert dt.month == 2
        assert dt.day == 28

    def test_from_text_closing_date_keyword(self):
        text = "Closing date: 15 March 2027"
        dt = _parse_deadline_from_text(text)
        assert dt is not None
        assert dt.month == 3

    def test_from_text_no_match_returns_none(self):
        assert _parse_deadline_from_text("No date info here.") is None


# ---------------------------------------------------------------------------
# Section 11: normalize_foshizo unit tests
# ---------------------------------------------------------------------------


class TestNormalizeFoshizo:
    def _full_raw(self) -> dict:
        return {
            "title": "Database Administrator",
            "company": "Zambia Statistics Agency",
            "location": "Lusaka",
            "employment_type": "full_time",
            "contract_raw": "Full-Time",
            "description": (
                "We are seeking an experienced Database Administrator"
                " in Lusaka, Zambia."
            ),
            "deadline_raw": "31 December 2026",
            "deadline_dt": datetime(2026, 12, 31, tzinfo=UTC),
            "application_url": "https://zamstats.gov.zm/careers/apply",
            "source_url": "https://jobs.foshizo.com/job/database-administrator-fzj247/",
            "external_id": "foshizo-fzj247",
            "pubDate": "2026-12-09T10:00:00+00:00",
        }

    def test_returns_collected_vacancy(self):
        from collector.models import CollectedVacancy

        record = normalize_foshizo(self._full_raw())
        assert isinstance(record, CollectedVacancy)

    def test_title(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert "Database Administrator" in record.title

    def test_company(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.company == "Zambia Statistics Agency"

    def test_company_fallback_when_missing(self):
        raw = self._full_raw()
        raw["company"] = ""
        record = normalize_foshizo(raw)
        assert record is not None
        # When no employer is identifiable, the neutral placeholder is used
        # rather than the job-board name.
        assert record.company == "Unknown Organisation"

    def test_application_url(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.application_url == "https://zamstats.gov.zm/careers/apply"

    def test_source_name(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.source_name == "foshizo"

    def test_external_id_format(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.external_id == "foshizo-fzj247"

    def test_source_url(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert (
            record.source_url
            == "https://jobs.foshizo.com/job/database-administrator-fzj247/"
        )

    def test_attribution(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.attribution == FOSHIZO_ATTRIBUTION

    def test_location(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert "Lusaka" in record.location

    def test_country_is_zambia(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.country == "Zambia"

    def test_employment_type(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.employment_type == "full_time"

    def test_deadline(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.deadline is not None
        assert record.deadline.day == 31
        assert record.deadline.month == 12

    def test_deadline_none_when_missing(self):
        raw = self._full_raw()
        raw["deadline_dt"] = None
        record = normalize_foshizo(raw)
        assert record is not None
        assert record.deadline is None

    def test_date_posted_from_iso_pub_date(self):
        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert record.date_posted is not None
        assert record.date_posted.year == 2026
        assert record.date_posted.month == 12

    def test_date_posted_none_when_no_pub_date(self):
        raw = self._full_raw()
        raw["pubDate"] = ""
        record = normalize_foshizo(raw)
        assert record is not None
        assert record.date_posted is None

    def test_missing_title_returns_none(self):
        raw = self._full_raw()
        raw["title"] = ""
        assert normalize_foshizo(raw) is None

    def test_missing_source_url_returns_none(self):
        raw = self._full_raw()
        raw["source_url"] = ""
        assert normalize_foshizo(raw) is None

    def test_external_id_fallback_from_url(self):
        """When external_id is empty, derive it from source_url path."""
        raw = self._full_raw()
        raw["external_id"] = ""
        record = normalize_foshizo(raw)
        assert record is not None
        assert record.external_id.startswith("foshizo-")

    def test_all_required_fields_present(self):
        from collector.models import CollectedVacancy

        record = normalize_foshizo(self._full_raw())
        assert record is not None
        assert isinstance(record, CollectedVacancy)
        assert record.title
        assert record.company
        assert record.application_url

    def test_application_url_falls_back_to_source_url(self):
        raw = self._full_raw()
        raw["application_url"] = ""
        record = normalize_foshizo(raw)
        assert record is not None
        assert record.application_url == raw["source_url"]

    def test_description_truncated_to_limit(self):
        from collector.models import MAX_DESCRIPTION

        raw = self._full_raw()
        raw["description"] = "x" * (MAX_DESCRIPTION + 1000)
        record = normalize_foshizo(raw)
        assert record is not None
        assert len(record.description) <= MAX_DESCRIPTION


# ---------------------------------------------------------------------------
# Section 12: Zambia filter in normalize_foshizo
# ---------------------------------------------------------------------------


class TestFoshizoZambiaFilter:
    """Defense-in-depth Zambia filter in normalize_foshizo."""

    def _base(self) -> dict:
        return {
            "title": "Project Officer",
            "company": "Test Org",
            "location": "",
            "employment_type": "",
            "contract_raw": "",
            "description": "",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": "https://testorg.example.com/apply",
            "source_url": "https://jobs.foshizo.com/job/project-officer-fzj1/",
            "external_id": "foshizo-fzj1",
            "pubDate": "",
        }

    def test_no_location_accepted(self):
        """When location is empty, the record is accepted (no false rejection)."""
        raw = self._base()
        record = normalize_foshizo(raw)
        assert record is not None

    def test_zambia_location_accepted(self):
        raw = self._base()
        raw["location"] = "Lusaka"
        record = normalize_foshizo(raw)
        assert record is not None

    def test_zambia_in_description_accepted(self):
        raw = self._base()
        raw["location"] = "Lagos"
        raw["description"] = "Role based in Zambia."
        record = normalize_foshizo(raw)
        assert record is not None

    def test_non_zambia_location_with_no_description_dropped(self):
        """Non-Zambia location AND no Zambia mention in description → dropped."""
        raw = self._base()
        raw["location"] = "Lagos, Nigeria"
        raw["description"] = "Role based in Nigeria."
        record = normalize_foshizo(raw)
        assert record is None


# ---------------------------------------------------------------------------
# Section 13: Full end-to-end fetch + normalize
# ---------------------------------------------------------------------------


class TestFoshizoFetchAndNormalize:
    def test_end_to_end_full_page(self):
        """Full fetch + normalize pipeline produces a valid CollectedVacancy."""
        from collector.models import CollectedVacancy

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        vacancies = [normalize_foshizo(r) for r in records]
        vacancies = [v for v in vacancies if v is not None]

        assert len(vacancies) > 0
        for v in vacancies:
            assert isinstance(v, CollectedVacancy)
            assert v.source_name == "foshizo"
            assert v.attribution == FOSHIZO_ATTRIBUTION

    def test_end_to_end_all_fields_valid(self):
        """Verify all required CollectedVacancy fields are populated after pipeline."""
        from collector.models import CollectedVacancy

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == FOSHIZO_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            if "fzj247" in url:
                return httpx.Response(200, text=_DETAIL_HTML_FULL)
            return httpx.Response(200, text=_DETAIL_HTML_STRONG_LABELS)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.foshizo.sleep_between_requests"),
        ):
            records = FoshizoSource().fetch(client, config)

        for raw in records:
            v = normalize_foshizo(raw)
            assert v is not None
            assert isinstance(v, CollectedVacancy)
            assert v.title
            assert v.company
            assert v.application_url
            assert v.source_name == "foshizo"
            assert v.external_id.startswith("foshizo-")

    def test_normalizer_in_registry_matches_normalize_foshizo(self):
        """The normalizer registered for foshizo is exactly normalize_foshizo."""
        assert REGISTRY["foshizo"].normalizer_fn is normalize_foshizo

    def test_normalizers_dict_contains_foshizo(self):
        """NORMALIZERS dict in normalize.py includes foshizo."""
        from collector.normalize import NORMALIZERS

        assert "foshizo" in NORMALIZERS
        assert NORMALIZERS["foshizo"] is normalize_foshizo
