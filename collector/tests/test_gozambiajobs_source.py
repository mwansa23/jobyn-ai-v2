"""GoZambiaJobs source tests: sitemap, detail-page parse, normalization (mocked).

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
from collector.normalize import (
    GOZAMBIAJOBS_ATTRIBUTION,
    GOZAMBIAJOBS_SOURCE_NAME,
    normalize_gozambiajobs,
)
from collector.sources import REGISTRY
from collector.sources.gozambiajobs import (
    GOZAMBIAJOBS_MAX_DETAIL_PAGES,
    GOZAMBIAJOBS_SITEMAP_URL,
    GoZambiaJobsSource,
    _external_id_from_url,
    _extract_apply_url_gzj,
    _extract_publication_date_gzj,
    _is_job_url,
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
    <loc>https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950</loc>
    <lastmod>2026-12-01T10:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://gozambiajobs.com/jobs/senior-accountant-zambia-sugar-14100</loc>
    <lastmod>2026-11-25T08:00:00+00:00</lastmod>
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
    <loc>https://gozambiajobs.com/jobs/driver-ecz-13700</loc>
  </url>
</urlset>
"""

_SITEMAP_XML_MIXED = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950</loc>
    <lastmod>2026-12-01T10:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://gozambiajobs.com/about</loc>
    <lastmod>2026-11-01T00:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://gozambiajobs.com/contact</loc>
    <lastmod>2026-11-01T00:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://gozambiajobs.com/jobs/senior-accountant-zambia-sugar-14100</loc>
    <lastmod>2026-11-25T08:00:00+00:00</lastmod>
  </url>
</urlset>
"""

_EMPTY_SITEMAP = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
</urlset>
"""

_MALFORMED_SITEMAP = "<not-valid-xml>"

# Sitemap index pointing to a child sitemap.
_SITEMAP_INDEX_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap>
    <loc>https://gozambiajobs.com/sitemap-jobs.xml</loc>
    <lastmod>2026-12-01T00:00:00+00:00</lastmod>
  </sitemap>
</sitemapindex>
"""

# Child sitemap returned when the index is followed.
_CHILD_SITEMAP_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950</loc>
    <lastmod>2026-12-01T10:00:00+00:00</lastmod>
  </url>
</urlset>
"""

# ---------------------------------------------------------------------------
# Synthetic fixtures — detail-page HTML
# ---------------------------------------------------------------------------

# Full page with all fields using strong/label pattern.
_DETAIL_HTML_FULL = """\
<!DOCTYPE html>
<html>
<head>
  <title>National Project Coordinator (NOA) at ILO | GoZambiaJobs</title>
  <meta property="og:title"
        content="National Project Coordinator (NOA) at International Labour Organization"/>
</head>
<body>
  <h1>National Project Coordinator (NOA)</h1>
  <div class="job-details">
    <ul>
      <li><strong>Company:</strong> International Labour Organization</li>
      <li><strong>Location:</strong> Lusaka, Zambia</li>
      <li><strong>Contract Type:</strong> Full-Time</li>
      <li><strong>Deadline:</strong> 31 December 2026</li>
    </ul>
  </div>
  <div class="job-description">
    <p>The ILO is seeking a National Project Coordinator based in Lusaka, Zambia
    to manage programme activities.</p>
    <h2>Responsibilities</h2>
    <ul>
      <li>Coordinate project activities and liaise with stakeholders.</li>
      <li>Prepare progress reports and documentation.</li>
    </ul>
    <h2>Requirements</h2>
    <ul>
      <li>University degree in Economics, Social Sciences or related field.</li>
      <li>Minimum 3 years of relevant experience.</li>
    </ul>
  </div>
  <a href="https://www.ilo.org/careers/apply/13950" class="btn">Apply Now</a>
</body>
</html>
"""

# Minimal page: title only, no structured fields.
_DETAIL_HTML_MINIMAL = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Driver - Examinations Council of Zambia</h1>
  <div class="job-description">
    <p>Driver position based in Lusaka, Zambia. Competitive salary offered.</p>
  </div>
</body>
</html>
"""

# Page with no h1 — should return None (fall through to meta og:title).
_DETAIL_HTML_NO_H1_HAS_META = """\
<!DOCTYPE html>
<html>
<head>
  <meta property="og:title" content="Finance Manager at Zambia National Bank"/>
</head>
<body>
  <div class="job-description">
    <p>Finance Manager role at Zambia National Bank in Lusaka, Zambia.</p>
  </div>
</body>
</html>
"""

# Page with no title at all — should return None.
_DETAIL_HTML_NO_TITLE = """\
<!DOCTYPE html>
<html>
<body>
  <div class="job-description">
    <p>Some content without a heading.</p>
  </div>
</body>
</html>
"""

# Page with mailto apply link.
_DETAIL_HTML_MAILTO = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Programme Officer - Save the Children Zambia</h1>
  <ul>
    <li><strong>Company:</strong> Save the Children</li>
    <li><strong>Location:</strong> Lusaka</li>
    <li><strong>Closing Date:</strong> 20 February 2027</li>
  </ul>
  <div class="job-description">
    <p>Programme Officer role for Save the Children in Lusaka, Zambia.</p>
  </div>
  <a href="mailto:hr@savethechildren.example.org">Apply via Email</a>
</body>
</html>
"""

# Page with social links before employer apply link.
_DETAIL_HTML_SOCIAL_BEFORE_APPLY = """\
<!DOCTYPE html>
<html>
<body>
  <h1>IT Manager - Zamtel</h1>
  <div class="job-description">
    <p>IT Manager needed in Lusaka, Zambia.</p>
  </div>
  <a href="https://www.facebook.com/sharer/sharer.php?u=xyz">Share on Facebook</a>
  <a href="https://www.linkedin.com/share?url=xyz">Share on LinkedIn</a>
  <a href="https://zamtel.example.com/careers/it-manager">Apply Now</a>
</body>
</html>
"""

# Page with only social apply links — should fall back to page URL.
_DETAIL_HTML_SOCIAL_ONLY = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Finance Director - Zambia Revenue Authority</h1>
  <div class="job-description">
    <p>Finance Director in Lusaka, Zambia.</p>
  </div>
  <a href="https://www.facebook.com/sharer">Apply on Facebook</a>
  <a href="https://twitter.com/intent/tweet">Apply via Twitter</a>
</body>
</html>
"""

# Page with deadline in description text.
_DETAIL_HTML_DEADLINE_IN_TEXT = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Field Officer - UNICEF Zambia</h1>
  <div class="job-description">
    <p>Field Officer role in Kitwe, Zambia. Application deadline: 28 February 2027.</p>
    <p>Requirements: Degree in Public Health or related field.</p>
  </div>
</body>
</html>
"""

# Page with ISO-format deadline.
_DETAIL_HTML_ISO_DEADLINE = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Nurse - Ministry of Health Zambia</h1>
  <ul>
    <li><strong>Company:</strong> Ministry of Health Zambia</li>
    <li><strong>Location:</strong> Ndola</li>
    <li><strong>Deadline:</strong> 2027-03-31</li>
  </ul>
  <div class="job-description">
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
  <h1>Admin Officer - Zambia Government</h1>
  <ul>
    <li><strong>Deadline:</strong> 15/06/2027</li>
  </ul>
  <div class="job-description"><p>Admin role in Lusaka, Zambia.</p></div>
</body>
</html>
"""

# Page for internship.
_DETAIL_HTML_INTERNSHIP = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Intern - Zambia National Commercial Bank</h1>
  <ul>
    <li><strong>Contract Type:</strong> Internship</li>
    <li><strong>Location:</strong> Lusaka</li>
  </ul>
  <div class="job-description"><p>Internship at Zanaco in Lusaka, Zambia.</p></div>
</body>
</html>
"""

# Page with part-time employment.
_DETAIL_HTML_PART_TIME = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Data Entry Clerk - Zambia Statistics</h1>
  <ul>
    <li><strong>Contract Type:</strong> Part-Time</li>
    <li><strong>Location:</strong> Lusaka</li>
  </ul>
  <div class="entry-content"><p>Data entry role in Lusaka, Zambia.</p></div>
</body>
</html>
"""

# Page with unknown contract type.
_DETAIL_HTML_UNKNOWN_TYPE = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Researcher - Zambia Institute of Policy</h1>
  <ul>
    <li><strong>Contract Type:</strong> Visiting Fellow</li>
    <li><strong>Location:</strong> Lusaka</li>
  </ul>
  <div class="job-description"><p>Research role at the Institute in Lusaka, Zambia.</p></div>
</body>
</html>
"""

# Page with <time datetime="..."> for publication date.
_DETAIL_HTML_WITH_TIME_ELEMENT = """\
<!DOCTYPE html>
<html>
<body>
  <h1>ICT Officer - Zambia Revenue Authority</h1>
  <article>
    <time class="entry-date published" datetime="2026-11-20T08:00:00+00:00">November 20, 2026</time>
    <div class="job-description"><p>ICT role at ZRA in Lusaka, Zambia.</p></div>
  </article>
</body>
</html>
"""

# Page where <time> signals a deadline (should not be used as pub date).
_DETAIL_HTML_TIME_IS_DEADLINE = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Procurement Officer - Zambia Copper Mining</h1>
  <article>
    <div class="deadline-info">
      <span>Deadline:</span>
      <time datetime="2027-02-28">28 February 2027</time>
    </div>
    <div class="job-description"><p>Procurement role in Kitwe, Zambia.</p></div>
  </article>
</body>
</html>
"""

# Page with 'Date Posted' label.
_DETAIL_HTML_DATE_POSTED_LABEL = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Accountant - Zambia Sugar PLC</h1>
  <ul>
    <li><strong>Date Posted:</strong> 15 November 2026</li>
    <li><strong>Company:</strong> Zambia Sugar PLC</li>
    <li><strong>Location:</strong> Mazabuka</li>
    <li><strong>Deadline:</strong> 31 January 2027</li>
  </ul>
  <div class="job-description"><p>Accountant role at Zambia Sugar in Mazabuka.</p></div>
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
            "gozambiajobs": True,
        },
        "gozambiajobs_request_delay": 0.0,  # no real delay in tests
        "gozambiajobs_max_detail_pages": GOZAMBIAJOBS_MAX_DETAIL_PAGES,
    }
    defaults.update(overrides)
    return CollectorConfig(**defaults)


# ---------------------------------------------------------------------------
# Section 1: Registry and configuration
# ---------------------------------------------------------------------------


class TestGoZambiaJobsRegistry:
    """Registry correctness tests."""

    def test_registered_in_registry(self):
        assert "gozambiajobs" in REGISTRY

    def test_spec_name(self):
        assert REGISTRY["gozambiajobs"].name == "gozambiajobs"

    def test_spec_has_normalizer(self):
        assert REGISTRY["gozambiajobs"].normalizer_fn is not None

    def test_spec_has_source_class(self):
        assert REGISTRY["gozambiajobs"].source_class is GoZambiaJobsSource

    def test_default_enabled_true(self):
        assert REGISTRY["gozambiajobs"].default_enabled is True

    def test_request_delay_stored(self):
        assert REGISTRY["gozambiajobs"].request_delay == 1.0

    def test_source_name_property(self):
        assert GoZambiaJobsSource().name == "gozambiajobs"

    def test_attribution_property(self):
        assert GoZambiaJobsSource().attribution == GOZAMBIAJOBS_ATTRIBUTION

    def test_attribution_contains_domain(self):
        assert "gozambiajobs.com" in GoZambiaJobsSource().attribution

    def test_source_name_constant(self):
        assert GOZAMBIAJOBS_SOURCE_NAME == "gozambiajobs"

    def test_attribution_constant(self):
        assert GOZAMBIAJOBS_ATTRIBUTION == "Via GoZambiaJobs (https://gozambiajobs.com)"

    def test_normalizer_fn_is_normalize_gozambiajobs(self):
        from collector.normalize import normalize_gozambiajobs
        assert REGISTRY["gozambiajobs"].normalizer_fn is normalize_gozambiajobs


class TestGoZambiaJobsConfigToggle:
    """Config toggle tests."""

    def test_enabled_by_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.is_source_enabled("gozambiajobs") is True

    def test_disabled_via_env(self):
        env = dict(_BASE_ENV, GOZAMBIAJOBS_ENABLED="false")
        config = load_config(env)
        assert config.is_source_enabled("gozambiajobs") is False

    def test_enabled_via_env_explicit(self):
        env = dict(_BASE_ENV, GOZAMBIAJOBS_ENABLED="true")
        config = load_config(env)
        assert config.is_source_enabled("gozambiajobs") is True

    def test_is_enabled_uses_config(self):
        toggles_on = {
            "reliefweb": True, "un_careers": False, "jobweb": True,
            "foshizo": True, "gozambiajobs": True,
        }
        toggles_off = {
            "reliefweb": True, "un_careers": False, "jobweb": True,
            "foshizo": True, "gozambiajobs": False,
        }
        config_on = make_config(source_toggles=toggles_on)
        config_off = make_config(source_toggles=toggles_off)
        assert GoZambiaJobsSource().is_enabled(config_on) is True
        assert GoZambiaJobsSource().is_enabled(config_off) is False

    def test_gozambiajobs_in_enabled_names_by_default(self):
        config = load_config(dict(_BASE_ENV))
        assert "gozambiajobs" in config.enabled_source_names()

    def test_gozambiajobs_request_delay_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.gozambiajobs_request_delay == 1.0

    def test_gozambiajobs_request_delay_from_env(self):
        env = dict(_BASE_ENV, GOZAMBIAJOBS_REQUEST_DELAY="2.5")
        config = load_config(env)
        assert config.gozambiajobs_request_delay == 2.5

    def test_gozambiajobs_max_detail_pages_default(self):
        config = load_config(dict(_BASE_ENV))
        assert config.gozambiajobs_max_detail_pages == 100

    def test_gozambiajobs_max_detail_pages_from_env(self):
        env = dict(_BASE_ENV, GOZAMBIAJOBS_MAX_DETAIL_PAGES="50")
        config = load_config(env)
        assert config.gozambiajobs_max_detail_pages == 50

    def test_existing_sources_still_enabled(self):
        """Adding gozambiajobs must not change defaults of existing sources."""
        config = load_config(dict(_BASE_ENV))
        assert config.is_source_enabled("jobweb") is True
        assert config.is_source_enabled("foshizo") is True
        assert config.is_source_enabled("reliefweb") is True
        assert config.is_source_enabled("un_careers") is False


# ---------------------------------------------------------------------------
# Section 2: RSS NOT used (robots.txt Disallow: /rss/)
# ---------------------------------------------------------------------------


class TestGoZambiaJobsNoRSS:
    """Confirm the adapter never requests /rss/ paths."""

    def test_rss_path_never_requested(self):
        """No request to /rss/ is ever made during a fetch() call."""
        rss_requests: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/rss" in url.lower():
                rss_requests.append(url)
                return httpx.Response(403, text="Forbidden")
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)

        assert rss_requests == [], f"RSS was requested: {rss_requests}"

    def test_feed_path_never_requested(self):
        """No request to /feed/ path is made."""
        feed_requests: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/feed/" in url.lower():
                feed_requests.append(url)
                return httpx.Response(403, text="Forbidden")
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)

        assert feed_requests == []


# ---------------------------------------------------------------------------
# Section 3: Sitemap fetch and parsing
# ---------------------------------------------------------------------------


class TestGoZambiaJobsSitemapFetch:
    """Sitemap-based discovery tests."""

    def test_sitemap_url_hit(self):
        """fetch() makes a request to the GoZambiaJobs sitemap URL."""
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            seen.append(url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)

        assert GOZAMBIAJOBS_SITEMAP_URL in seen

    def test_sitemap_error_propagates(self):
        """HTTP error on the sitemap must propagate (per-source isolation in main)."""

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(500, text="server error")
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError),
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)

    def test_sitemap_404_propagates(self):
        """404 on the sitemap propagates."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="not found")

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError),
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)

    def test_empty_sitemap_returns_no_records(self):
        """An empty sitemap yields no records."""

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_EMPTY_SITEMAP)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert records == []

    def test_malformed_sitemap_returns_no_records(self):
        """Malformed sitemap XML yields no records."""

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_MALFORMED_SITEMAP)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert records == []

    def test_non_job_urls_filtered_out(self):
        """URLs not matching /jobs/ path prefix are not fetched as detail pages."""
        fetched: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML_MIXED)
            fetched.append(url)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)

        # Only /jobs/ URLs should have been fetched.
        assert all("/jobs/" in u for u in fetched), f"Non-job URLs fetched: {fetched}"
        assert not any("/about" in u or "/contact" in u for u in fetched)

    def test_sitemap_entries_returned_as_records(self):
        """Detail pages for sitemap entries are fetched and returned."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert len(records) == 2

    def test_sitemap_lastmod_not_used_as_pub_date(self):
        """sitemap lastmod must NOT be propagated as pubDate.

        The detail-page fixture (_DETAIL_HTML_FULL) contains no <time> element
        and no 'Posted' label, so pubDate must be empty regardless of sitemap lastmod.
        """

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        # _DETAIL_HTML_FULL has no <time> or Posted label.
        assert all(r.get("pubDate") == "" for r in records)

    def test_sitemap_no_lastmod_gives_empty_pub_date(self):
        """When sitemap entry has no lastmod, pubDate is empty string."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML_NO_LASTMOD)
            return httpx.Response(200, text=_DETAIL_HTML_MINIMAL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert len(records) == 1
        assert records[0]["pubDate"] == ""

    def test_duplicate_urls_not_fetched_twice(self):
        """The same URL appearing twice in the sitemap is only fetched once."""
        dup_sitemap = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950</loc>
    <lastmod>2026-12-01T10:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950</loc>
    <lastmod>2026-12-01T10:00:00+00:00</lastmod>
  </url>
</urlset>
"""
        fetch_count: dict[str, int] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=dup_sitemap)
            fetch_count[url] = fetch_count.get(url, 0) + 1
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)

        target = "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950"
        assert fetch_count.get(target, 0) == 1

    def test_sitemap_index_followed(self):
        """When the root sitemap is an index, child sitemaps are fetched."""
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            seen.append(url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_INDEX_XML)
            if url == "https://gozambiajobs.com/sitemap-jobs.xml":
                return httpx.Response(200, text=_CHILD_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert "https://gozambiajobs.com/sitemap-jobs.xml" in seen
        assert len(records) == 1


# ---------------------------------------------------------------------------
# Section 4: Page cap enforcement
# ---------------------------------------------------------------------------


class TestGoZambiaJobsPageCap:
    """Detail-page cap tests."""

    def test_page_cap_respected(self):
        """Adapter fetches at most gozambiajobs_max_detail_pages detail pages."""
        entries = "\n".join(
            f"  <url><loc>https://gozambiajobs.com/jobs/job-{i}</loc>"
            f"<lastmod>2026-12-01T00:00:00+00:00</lastmod></url>"
            for i in range(1, 151)  # 150 entries, cap is 10
        )
        large_sitemap = _SITEMAP_XML_MANY.format(entries=entries)
        fetch_count = {"detail": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=large_sitemap)
            if "/jobs/" in url:
                fetch_count["detail"] += 1
                return httpx.Response(200, text=_DETAIL_HTML_FULL)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(gozambiajobs_max_detail_pages=10)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert len(records) <= 10
        assert fetch_count["detail"] <= 10

    def test_page_cap_zero_returns_empty(self):
        """Max pages = 0 returns no records."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(gozambiajobs_max_detail_pages=0)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert records == []

    def test_page_cap_default_is_100(self):
        assert GOZAMBIAJOBS_MAX_DETAIL_PAGES == 100


# ---------------------------------------------------------------------------
# Section 5: Crawl delay
# ---------------------------------------------------------------------------


class TestGoZambiaJobsCrawlDelay:
    """Crawl-delay invocation tests."""

    def test_sleep_called_between_requests(self):
        """sleep_between_requests is called for sitemap and detail pages."""
        sleep_calls: list[tuple[str, float]] = []

        def fake_sleep(source_name: str, delay: float, **kwargs: Any) -> None:
            sleep_calls.append((source_name, delay))

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(gozambiajobs_request_delay=1.5)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch(
                "collector.sources.gozambiajobs.sleep_between_requests",
                side_effect=fake_sleep,
            ),
        ):
            GoZambiaJobsSource().fetch(client, config)

        # Must have been called at least once (sitemap) + once per detail page.
        assert len(sleep_calls) >= 1
        assert all(source == "gozambiajobs" for source, _ in sleep_calls)
        assert all(delay == 1.5 for _, delay in sleep_calls)

    def test_delay_default_from_robots_is_1s(self):
        """The default crawl delay matches the robots.txt Crawl-delay: 1."""
        config = load_config(dict(_BASE_ENV))
        assert config.gozambiajobs_request_delay == 1.0

    def test_sleep_uses_configured_delay(self):
        """Zero delay in test config means sleep_between_requests called with 0."""
        sleep_calls: list[float] = []

        def fake_sleep(source_name: str, delay: float, **kwargs: Any) -> None:
            sleep_calls.append(delay)

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_EMPTY_SITEMAP)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config(gozambiajobs_request_delay=0.0)
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch(
                "collector.sources.gozambiajobs.sleep_between_requests",
                side_effect=fake_sleep,
            ),
        ):
            GoZambiaJobsSource().fetch(client, config)

        assert all(d == 0.0 for d in sleep_calls)


# ---------------------------------------------------------------------------
# Section 6: Per-listing failure isolation
# ---------------------------------------------------------------------------


class TestGoZambiaJobsFailureIsolation:
    """Per-listing failure isolation tests."""

    def test_http_error_on_detail_page_skipped(self):
        """HTTP error on a single detail page skips it; other pages succeed."""
        # Use sitemap with 2 job URLs; first one always 500, second always 200.
        sitemap_two = """\
<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://gozambiajobs.com/jobs/job-always-fails-00001</loc>
    <lastmod>2026-12-01T10:00:00+00:00</lastmod>
  </url>
  <url>
    <loc>https://gozambiajobs.com/jobs/job-always-succeeds-00002</loc>
    <lastmod>2026-11-25T08:00:00+00:00</lastmod>
  </url>
</urlset>
"""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=sitemap_two)
            if "always-fails" in url:
                # Always return 500; request_html will raise after retries.
                return httpx.Response(500, text="server error")
            if "always-succeeds" in url:
                return httpx.Response(200, text=_DETAIL_HTML_FULL)
            return httpx.Response(200, text=_DETAIL_HTML_FULL)

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        # One succeeded, one failed — no exception raised.
        assert len(records) == 1

    def test_404_on_detail_page_skipped(self):
        """404 on a detail page is isolated to that page."""

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == GOZAMBIAJOBS_SITEMAP_URL:
                return httpx.Response(200, text=_SITEMAP_XML_NO_LASTMOD)
            return httpx.Response(404, text="not found")

        config = make_config()
        with (
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            records = GoZambiaJobsSource().fetch(client, config)

        assert records == []

    def test_sitemap_error_propagates_not_isolated(self):
        """Sitemap errors are NOT isolated — they abort the whole source."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="service unavailable")

        config = make_config()
        with (
            pytest.raises(CollectorHTTPError),
            build_http_client(config, transport=httpx.MockTransport(handler)) as client,
            patch("collector.sources.gozambiajobs.sleep_between_requests"),
        ):
            GoZambiaJobsSource().fetch(client, config)


# ---------------------------------------------------------------------------
# Section 7: Detail-page parsing
# ---------------------------------------------------------------------------


class TestGoZambiaJobsDetailParse:
    """Detail-page extraction tests."""

    def _parse(
        self,
        html: str,
        url: str = "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950",
    ) -> dict | None:
        return _parse_detail_page(html, url)

    # --- Title ---

    def test_title_from_h1(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert "National Project Coordinator" in record["title"]

    def test_title_from_meta_og_when_no_h1(self):
        """Falls back to og:title when h1 is absent."""
        record = self._parse(_DETAIL_HTML_NO_H1_HAS_META)
        assert record is not None
        assert "Finance Manager" in record["title"]

    def test_missing_title_returns_none(self):
        record = self._parse(_DETAIL_HTML_NO_TITLE)
        assert record is None

    # --- Company ---

    def test_company_from_strong_label(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["company"] == "International Labour Organization"

    def test_company_missing_is_empty(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        assert record["company"] == ""

    # --- Location ---

    def test_location_from_strong_label(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert "Lusaka" in record["location"]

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
        url = "https://gozambiajobs.com/jobs/data-entry-clerk-13700"
        record = self._parse(_DETAIL_HTML_PART_TIME, url)
        assert record is not None
        assert record["employment_type"] == "part_time"

    def test_employment_type_internship_mapped(self):
        url = "https://gozambiajobs.com/jobs/intern-zanaco-14001"
        record = self._parse(_DETAIL_HTML_INTERNSHIP, url)
        assert record is not None
        assert record["employment_type"] == "internship"

    def test_employment_type_unknown_gives_empty(self):
        url = "https://gozambiajobs.com/jobs/researcher-14099"
        record = self._parse(_DETAIL_HTML_UNKNOWN_TYPE, url)
        assert record is not None
        assert record["employment_type"] == ""

    def test_employment_type_missing_is_empty(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        assert record["employment_type"] == ""

    # --- Description ---

    def test_description_from_job_description_class(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["description"] != ""
        assert "Coordinator" in record["description"] or "ILO" in record["description"]

    def test_description_from_entry_content(self):
        url = "https://gozambiajobs.com/jobs/data-entry-clerk-13700"
        record = self._parse(_DETAIL_HTML_PART_TIME, url)
        assert record is not None
        assert record["description"] != ""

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
        url = "https://gozambiajobs.com/jobs/field-officer-unicef-14050"
        record = self._parse(_DETAIL_HTML_DEADLINE_IN_TEXT, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].month == 2
        assert record["deadline_dt"].day == 28

    def test_deadline_iso_format(self):
        url = "https://gozambiajobs.com/jobs/nurse-moh-14010"
        record = self._parse(_DETAIL_HTML_ISO_DEADLINE, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].year == 2027
        assert record["deadline_dt"].month == 3
        assert record["deadline_dt"].day == 31

    def test_deadline_slash_format(self):
        url = "https://gozambiajobs.com/jobs/admin-officer-14080"
        record = self._parse(_DETAIL_HTML_SLASH_DEADLINE, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].day == 15
        assert record["deadline_dt"].month == 6
        assert record["deadline_dt"].year == 2027

    def test_deadline_from_closing_date_label(self):
        url = "https://gozambiajobs.com/jobs/programme-officer-scz-14090"
        record = self._parse(_DETAIL_HTML_MAILTO, url)
        assert record is not None
        assert record["deadline_dt"] is not None
        assert record["deadline_dt"].month == 2
        assert record["deadline_dt"].day == 20

    def test_deadline_missing_is_none(self):
        record = self._parse(_DETAIL_HTML_MINIMAL)
        assert record is not None
        assert record["deadline_dt"] is None

    def test_deadline_independent_of_pub_date(self):
        """Deadline and publication date are extracted independently.

        _DETAIL_HTML_DATE_POSTED_LABEL has both a 'Date Posted' label and
        a 'Deadline' label; they must map to different fields.
        """
        url = "https://gozambiajobs.com/jobs/accountant-zambia-sugar-14300"
        record = self._parse(_DETAIL_HTML_DATE_POSTED_LABEL, url)
        assert record is not None
        # pubDate should be non-empty (from 'Date Posted' label).
        assert record["pubDate"] != ""
        # deadline_dt should also be set.
        assert record["deadline_dt"] is not None
        # Pub date and deadline are different dates.
        assert record["pubDate"] != record["deadline_raw"]

    # --- Application URL ---

    def test_apply_url_offsite_employer(self):
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["application_url"] == "https://www.ilo.org/careers/apply/13950"

    def test_apply_url_mailto(self):
        url = "https://gozambiajobs.com/jobs/programme-officer-scz-14090"
        record = self._parse(_DETAIL_HTML_MAILTO, url)
        assert record is not None
        assert record["application_url"].startswith("mailto:")

    def test_apply_url_fallback_to_page_url(self):
        url = "https://gozambiajobs.com/jobs/driver-ecz-13700"
        record = self._parse(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert record["application_url"] == url

    def test_social_domain_rejected_employer_link_wins(self):
        url = "https://gozambiajobs.com/jobs/it-manager-zamtel-14200"
        record = self._parse(_DETAIL_HTML_SOCIAL_BEFORE_APPLY, url)
        assert record is not None
        assert "zamtel.example.com" in record["application_url"]
        assert "facebook.com" not in record["application_url"]
        assert "linkedin.com" not in record["application_url"]

    def test_social_only_falls_back_to_page_url(self):
        url = "https://gozambiajobs.com/jobs/finance-director-zra-14250"
        record = self._parse(_DETAIL_HTML_SOCIAL_ONLY, url)
        assert record is not None
        assert record["application_url"] == url

    # --- External ID ---

    def test_external_id_gzj_prefix(self):
        url = "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950"
        record = self._parse(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["external_id"] == "gzj-national-project-coordinator-noa-ilo-13950"

    def test_external_id_starts_with_gzj(self):
        url = "https://gozambiajobs.com/jobs/driver-ecz-13700"
        record = self._parse(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert record["external_id"].startswith("gzj-")

    def test_external_id_contains_slug(self):
        url = "https://gozambiajobs.com/jobs/senior-accountant-zambia-sugar-14100"
        record = self._parse(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert "senior-accountant-zambia-sugar-14100" in record["external_id"]

    def test_external_id_no_collision_with_foshizo(self):
        """gzj- prefix ensures no collision with foshizo- IDs."""
        url = "https://gozambiajobs.com/jobs/driver-ecz-13700"
        record = self._parse(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert not record["external_id"].startswith("foshizo-")

    def test_external_id_no_collision_with_jobweb(self):
        """gzj- prefix ensures no collision with jobweb- IDs."""
        url = "https://gozambiajobs.com/jobs/driver-ecz-13700"
        record = self._parse(_DETAIL_HTML_MINIMAL, url)
        assert record is not None
        assert not record["external_id"].startswith("jobweb-")

    # --- Source URL ---

    def test_source_url_preserved(self):
        url = "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950"
        record = self._parse(_DETAIL_HTML_FULL, url)
        assert record is not None
        assert record["source_url"] == url

    # --- pubDate from HTML, not from lastmod ---

    def test_pub_date_from_time_element(self):
        """A <time datetime="..."> on the page is used as pubDate."""
        url = "https://gozambiajobs.com/jobs/ict-officer-zra-14000"
        record = self._parse(_DETAIL_HTML_WITH_TIME_ELEMENT, url)
        assert record is not None
        assert record["pubDate"] == "2026-11-20"

    def test_pub_date_time_deadline_context_skipped(self):
        """A <time> inside a 'deadline' context is NOT used as pubDate."""
        url = "https://gozambiajobs.com/jobs/procurement-officer-14300"
        record = self._parse(_DETAIL_HTML_TIME_IS_DEADLINE, url)
        assert record is not None
        # The time element is in deadline context; pubDate should be empty.
        assert record["pubDate"] == ""

    def test_pub_date_from_date_posted_label(self):
        """'Date Posted' label is extracted as pubDate."""
        url = "https://gozambiajobs.com/jobs/accountant-zambia-sugar-14300"
        record = self._parse(_DETAIL_HTML_DATE_POSTED_LABEL, url)
        assert record is not None
        assert record["pubDate"] == "2026-11-15"

    def test_pub_date_empty_when_no_signal(self):
        """When no publication date signal is present, pubDate is empty."""
        record = self._parse(_DETAIL_HTML_FULL)
        assert record is not None
        assert record["pubDate"] == ""


# ---------------------------------------------------------------------------
# Section 8: External ID helper
# ---------------------------------------------------------------------------


class TestGoZambiaJobsExternalId:
    """External ID derivation tests."""

    def test_basic_slug(self):
        url = "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950"
        assert _external_id_from_url(url) == "gzj-national-project-coordinator-noa-ilo-13950"

    def test_trailing_slash_stripped(self):
        url = "https://gozambiajobs.com/jobs/driver-ecz-13700/"
        assert _external_id_from_url(url) == "gzj-driver-ecz-13700"

    def test_prefix_always_gzj(self):
        for slug in ("a-job", "b-role", "c-position"):
            url = f"https://gozambiajobs.com/jobs/{slug}"
            assert _external_id_from_url(url).startswith("gzj-")

    def test_different_slugs_different_ids(self):
        url1 = "https://gozambiajobs.com/jobs/job-a-100"
        url2 = "https://gozambiajobs.com/jobs/job-b-200"
        assert _external_id_from_url(url1) != _external_id_from_url(url2)

    def test_same_url_stable_id(self):
        url = "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950"
        assert _external_id_from_url(url) == _external_id_from_url(url)


# ---------------------------------------------------------------------------
# Section 9: URL filter helper
# ---------------------------------------------------------------------------


class TestGoZambiaJobsUrlFilter:
    """Job URL filtering tests."""

    def test_job_url_accepted(self):
        assert _is_job_url("https://gozambiajobs.com/jobs/some-job-13950") is True

    def test_root_job_path_rejected(self):
        # /jobs/ alone with no slug is rejected
        assert _is_job_url("https://gozambiajobs.com/jobs/") is False

    def test_about_url_rejected(self):
        assert _is_job_url("https://gozambiajobs.com/about") is False

    def test_contact_url_rejected(self):
        assert _is_job_url("https://gozambiajobs.com/contact") is False

    def test_rss_url_rejected(self):
        assert _is_job_url("https://gozambiajobs.com/rss/") is False

    def test_empty_string_rejected(self):
        assert _is_job_url("") is False


# ---------------------------------------------------------------------------
# Section 10: Apply URL extraction helper
# ---------------------------------------------------------------------------


class TestGoZambiaJobsApplyUrl:
    """Apply URL extraction tests."""

    def test_employer_apply_url(self):
        soup = BeautifulSoup(_DETAIL_HTML_FULL, "lxml")
        url = "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950"
        result = _extract_apply_url_gzj(soup, url)
        assert result == "https://www.ilo.org/careers/apply/13950"

    def test_mailto_link(self):
        soup = BeautifulSoup(_DETAIL_HTML_MAILTO, "lxml")
        url = "https://gozambiajobs.com/jobs/programme-officer-scz-14090"
        result = _extract_apply_url_gzj(soup, url)
        assert result.startswith("mailto:")

    def test_social_link_rejected(self):
        soup = BeautifulSoup(_DETAIL_HTML_SOCIAL_ONLY, "lxml")
        url = "https://gozambiajobs.com/jobs/finance-director-zra-14250"
        result = _extract_apply_url_gzj(soup, url)
        assert result == url

    def test_social_before_employer_gives_employer(self):
        soup = BeautifulSoup(_DETAIL_HTML_SOCIAL_BEFORE_APPLY, "lxml")
        url = "https://gozambiajobs.com/jobs/it-manager-zamtel-14200"
        result = _extract_apply_url_gzj(soup, url)
        assert "zamtel.example.com" in result

    def test_fallback_to_page_url(self):
        soup = BeautifulSoup(_DETAIL_HTML_MINIMAL, "lxml")
        url = "https://gozambiajobs.com/jobs/driver-ecz-13700"
        result = _extract_apply_url_gzj(soup, url)
        assert result == url

    def test_self_link_not_returned_as_employer(self):
        """An off-site apply link pointing back to the same host is ignored."""
        html = """\
<html><body>
  <h1>Test Job</h1>
  <a href="https://gozambiajobs.com/apply/13950">Apply Now</a>
</body></html>
"""
        soup = BeautifulSoup(html, "lxml")
        page_url = "https://gozambiajobs.com/jobs/test-job-13950"
        result = _extract_apply_url_gzj(soup, page_url)
        # Same host link should not win; fall back to page URL.
        assert result == page_url


# ---------------------------------------------------------------------------
# Section 11: Publication date extraction
# ---------------------------------------------------------------------------


class TestGoZambiaJobsPublicationDate:
    """Publication date extraction tests."""

    def test_time_element_iso(self):
        soup = BeautifulSoup(_DETAIL_HTML_WITH_TIME_ELEMENT, "lxml")
        result = _extract_publication_date_gzj(soup)
        assert result == "2026-11-20"

    def test_deadline_time_element_skipped(self):
        soup = BeautifulSoup(_DETAIL_HTML_TIME_IS_DEADLINE, "lxml")
        result = _extract_publication_date_gzj(soup)
        assert result == ""

    def test_date_posted_label(self):
        soup = BeautifulSoup(_DETAIL_HTML_DATE_POSTED_LABEL, "lxml")
        result = _extract_publication_date_gzj(soup)
        assert result == "2026-11-15"

    def test_no_date_returns_empty(self):
        soup = BeautifulSoup(_DETAIL_HTML_FULL, "lxml")
        result = _extract_publication_date_gzj(soup)
        assert result == ""

    def test_returns_string_not_datetime(self):
        soup = BeautifulSoup(_DETAIL_HTML_WITH_TIME_ELEMENT, "lxml")
        result = _extract_publication_date_gzj(soup)
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# Section 12: Employment type mapping
# ---------------------------------------------------------------------------


class TestGoZambiaJobsEmploymentTypeMap:
    """Employment type mapping tests."""

    def test_full_time(self):
        assert _map_employment_type("Full-Time") == "full_time"
        assert _map_employment_type("full time") == "full_time"

    def test_part_time(self):
        assert _map_employment_type("Part-Time") == "part_time"
        assert _map_employment_type("part time") == "part_time"

    def test_contract(self):
        assert _map_employment_type("Contract") == "contract"
        assert _map_employment_type("consultancy") == "contract"

    def test_internship(self):
        assert _map_employment_type("Internship") == "internship"
        assert _map_employment_type("intern") == "internship"

    def test_unknown_returns_empty(self):
        assert _map_employment_type("Visiting Fellow") == ""
        assert _map_employment_type("unknown type") == ""

    def test_empty_input_returns_empty(self):
        assert _map_employment_type("") == ""


# ---------------------------------------------------------------------------
# Section 13: Deadline parsing
# ---------------------------------------------------------------------------


class TestGoZambiaJobsDeadlineParsing:
    """Deadline parsing tests."""

    def test_long_month_format(self):
        result = _parse_deadline("31 December 2026")
        assert result is not None
        assert result.year == 2026
        assert result.month == 12
        assert result.day == 31

    def test_abbrev_month_format(self):
        result = _parse_deadline("31 Dec 2026")
        assert result is not None
        assert result.month == 12

    def test_iso_format(self):
        result = _parse_deadline("2027-03-31")
        assert result is not None
        assert result.year == 2027
        assert result.month == 3

    def test_slash_format(self):
        result = _parse_deadline("15/06/2027")
        assert result is not None
        assert result.day == 15
        assert result.month == 6

    def test_invalid_returns_none(self):
        result = _parse_deadline("not a date")
        assert result is None

    def test_from_text_deadline_pattern(self):
        text = "Application deadline: 28 February 2027. All applications should be submitted."
        result = _parse_deadline_from_text(text)
        assert result is not None
        assert result.month == 2
        assert result.day == 28

    def test_from_text_closing_date_pattern(self):
        text = "Closing date: 15 March 2027 for all applications."
        result = _parse_deadline_from_text(text)
        assert result is not None
        assert result.month == 3
        assert result.day == 15

    def test_from_text_no_match_returns_none(self):
        result = _parse_deadline_from_text("No date information here.")
        assert result is None


# ---------------------------------------------------------------------------
# Section 14: Normalization
# ---------------------------------------------------------------------------


class TestGoZambiaJobsNormalize:
    """normalize_gozambiajobs tests."""

    def _make_raw(self, **overrides: Any) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "title": "National Project Coordinator (NOA)",
            "company": "International Labour Organization",
            "location": "Lusaka, Zambia",
            "employment_type": "full_time",
            "contract_raw": "Full-Time",
            "description": "Project coordinator role in Lusaka, Zambia.",
            "deadline_raw": "31 December 2026",
            "deadline_dt": datetime(2026, 12, 31, tzinfo=UTC),
            "application_url": "https://www.ilo.org/careers/apply/13950",
            "source_url": "https://gozambiajobs.com/jobs/national-project-coordinator-noa-ilo-13950",
            "external_id": "gzj-national-project-coordinator-noa-ilo-13950",
            "pubDate": "",
        }
        defaults.update(overrides)
        return defaults

    def test_returns_collected_vacancy(self):
        from collector.models import CollectedVacancy
        result = normalize_gozambiajobs(self._make_raw())
        assert isinstance(result, CollectedVacancy)

    def test_source_name(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.source_name == "gozambiajobs"

    def test_attribution(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.attribution == GOZAMBIAJOBS_ATTRIBUTION

    def test_external_id(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.external_id == "gzj-national-project-coordinator-noa-ilo-13950"

    def test_title_field(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.title == "National Project Coordinator (NOA)"

    def test_company_field(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.company == "International Labour Organization"

    def test_company_fallback_to_unknown_when_missing(self):
        result = normalize_gozambiajobs(self._make_raw(company=""))
        assert result is not None
        # When no employer is identifiable, the neutral placeholder is used
        # rather than the job-board name.
        assert result.company == "Unknown Organisation"

    def test_country_always_zambia(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.country == "Zambia"

    def test_application_url(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.application_url == "https://www.ilo.org/careers/apply/13950"

    def test_source_url(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert "gozambiajobs.com" in result.source_url

    def test_deadline_field(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.deadline is not None
        assert result.deadline.year == 2026

    def test_missing_title_returns_none(self):
        result = normalize_gozambiajobs(self._make_raw(title=""))
        assert result is None

    def test_missing_source_url_returns_none(self):
        result = normalize_gozambiajobs(self._make_raw(source_url=""))
        assert result is None

    def test_pub_date_iso_string_parsed(self):
        result = normalize_gozambiajobs(self._make_raw(pubDate="2026-11-20"))
        assert result is not None
        assert result.date_posted is not None
        assert result.date_posted.year == 2026
        assert result.date_posted.month == 11

    def test_empty_pub_date_gives_none_date_posted(self):
        result = normalize_gozambiajobs(self._make_raw(pubDate=""))
        assert result is not None
        assert result.date_posted is None

    def test_employment_type_field(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert result.employment_type == "full_time"

    def test_description_field(self):
        result = normalize_gozambiajobs(self._make_raw())
        assert result is not None
        assert "coordinator" in result.description.lower() or result.description != ""

    def test_zambia_filter_drop_non_zambia(self):
        """Records with a non-Zambia location that mention no Zambia marker are dropped."""
        result = normalize_gozambiajobs(
            self._make_raw(
                location="London, UK",
                description="Finance role in London, United Kingdom.",
            )
        )
        assert result is None

    def test_zambia_filter_keeps_zambia_description(self):
        """Even if location string doesn't mention Zambia, description can save it."""
        result = normalize_gozambiajobs(
            self._make_raw(
                location="Lusaka",
                description="Role based in Lusaka, Zambia.",
            )
        )
        assert result is not None

    def test_external_id_fallback_from_url(self):
        """When external_id is empty, it is derived from source_url."""
        result = normalize_gozambiajobs(
            self._make_raw(
                external_id="",
                source_url="https://gozambiajobs.com/jobs/driver-ecz-13700",
            )
        )
        assert result is not None
        assert result.external_id.startswith("gzj-")

    def test_normalizer_registered_in_normalizers(self):
        """normalize_gozambiajobs is registered in NORMALIZERS."""
        from collector.normalize import NORMALIZERS
        assert "gozambiajobs" in NORMALIZERS
        assert NORMALIZERS["gozambiajobs"] is normalize_gozambiajobs
