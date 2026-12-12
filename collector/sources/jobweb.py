"""Jobweb Zambia source adapter.

Discovery strategy
------------------
1. RSS feed (https://jobwebzambia.com/jobs/feed/) for recent listings.
2. Sitemap delta (https://jobwebzambia.com/job_listing-sitemap1.xml and
   variants) for completeness.

Both discovery paths produce a de-duplicated set of detail-page URLs.
Each URL is fetched once with ``request_html()`` and parsed with
BeautifulSoup + html.parser.

Politeness
----------
``sleep_between_requests('jobweb', config.jobweb_request_delay)`` is
called before every detail-page and sitemap request.  The default delay
is 0.5 s (configurable via JOBWEB_REQUEST_DELAY env var); Jobweb declares
no crawl-delay in its robots.txt.

Bounds
------
At most ``JOBWEB_MAX_DETAIL_PAGES`` (100) detail pages are fetched per
run to keep runtime bounded.

Zambia filter
-------------
All Jobweb listings are Zambia-based by site construction.  We still run
``looks_like_zambia(title, location)`` as defense-in-depth consistent
with the existing source convention.  Records where location is empty
(but title passes or is unknown) are accepted.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from collector.client import CollectorHTTPError, request_html, request_json
from collector.config import CollectorConfig
from collector.normalize import JOBWEB_ATTRIBUTION, html_to_text
from collector.sitemap import parse_sitemap, sitemap_delta
from collector.throttle import sleep_between_requests

RSS_URL = "https://jobwebzambia.com/jobs/feed/"

# Sitemap shards to try.  Jobweb splits listings across numbered shards;
# we try shards 1-4.  Missing shards (HTTP 404) are silently skipped.
_SITEMAP_URLS = [
    "https://jobwebzambia.com/job_listing-sitemap1.xml",
    "https://jobwebzambia.com/job_listing-sitemap2.xml",
    "https://jobwebzambia.com/job_listing-sitemap3.xml",
    "https://jobwebzambia.com/job_listing-sitemap4.xml",
]

# Hard cap on detail pages per run.
JOBWEB_MAX_DETAIL_PAGES = 100

# Dublin Core namespace used for dc:creator in some RSS feeds.
_DC_NS = "http://purl.org/dc/elements/1.1/"

# Deadline patterns (similar to normalize._DEADLINE_PATTERNS).
_DEADLINE_PATTERNS = (
    re.compile(r"deadline[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
    re.compile(r"closing\s+date[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
    re.compile(r"application\s+deadline[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
    # ISO / numeric formats
    re.compile(r"deadline[:\s]+(\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"closing\s+date[:\s]+(\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    # "DD/MM/YYYY" and "DD-MM-YYYY"
    re.compile(r"deadline[:\s]+(\d{1,2}[/-]\d{1,2}[/-]\d{4})", re.IGNORECASE),
    re.compile(r"closing\s+date[:\s]+(\d{1,2}[/-]\d{1,2}[/-]\d{4})", re.IGNORECASE),
)
_DEADLINE_FORMATS = (
    "%d %B %Y",
    "%d %b %Y",
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
)


class JobwebSource:
    """Fetch Zambia job listings from jobwebzambia.com."""

    @property
    def name(self) -> str:
        return "jobweb"

    @property
    def attribution(self) -> str:
        return JOBWEB_ATTRIBUTION

    def is_enabled(self, config: CollectorConfig) -> bool:
        return config.is_source_enabled("jobweb")

    def fetch(
        self, client: httpx.Client, config: CollectorConfig
    ) -> list[dict[str, Any]]:
        """Return raw record dicts ready for ``normalize_jobweb``."""
        delay = config.jobweb_request_delay

        # --- 1. RSS discovery -------------------------------------------
        rss_urls: dict[str, dict[str, Any]] = {}  # url -> partial raw record
        try:
            rss_items = _fetch_rss(client, config)
        except CollectorHTTPError:
            raise
        for item in rss_items:
            url = item.get("source_url", "")
            if url:
                rss_urls[url] = item

        # --- 2. Sitemap discovery ----------------------------------------
        sitemap_urls: set[str] = set()
        for sitemap_url in _SITEMAP_URLS:
            sleep_between_requests("jobweb", delay)
            try:
                resp = request_html(client, sitemap_url)
            except CollectorHTTPError:
                # Missing shards are expected (404); skip silently.
                continue
            entries = parse_sitemap(resp.text)
            # sitemap_delta with no checkpoint: treat all as new.
            new_entries = sitemap_delta(entries, None)
            for entry in new_entries:
                sitemap_urls.add(entry.url)

        # Merge: sitemap adds URLs not already in RSS results.
        all_urls: list[str] = list(rss_urls.keys())
        for url in sorted(sitemap_urls):
            if url not in rss_urls:
                all_urls.append(url)

        # Cap total detail pages.
        all_urls = all_urls[:JOBWEB_MAX_DETAIL_PAGES]

        # --- 3. Fetch detail pages ---------------------------------------
        records: list[dict[str, Any]] = []
        for url in all_urls:
            sleep_between_requests("jobweb", delay)
            try:
                resp = request_html(client, url)
            except CollectorHTTPError:
                # One bad listing does not abort the whole source.
                continue
            partial = rss_urls.get(url, {})
            record = _parse_detail_page(resp.text, url, partial)
            if record is None:
                continue
            records.append(record)

        return records


# ---------------------------------------------------------------------------
# RSS helpers
# ---------------------------------------------------------------------------


def _fetch_rss(
    client: httpx.Client, config: CollectorConfig
) -> list[dict[str, Any]]:
    """Fetch and parse the Jobweb RSS feed.  Raises on HTTP error."""
    response = request_json(
        client,
        "GET",
        RSS_URL,
        max_retries=config.max_retries,
    )
    if response.status_code >= 400:
        raise CollectorHTTPError(
            f"Jobweb RSS feed error (HTTP {response.status_code})",
            status_code=response.status_code,
        )
    return parse_rss(response.text)


def parse_rss(xml_text: str) -> list[dict[str, Any]]:
    """Parse Jobweb RSS 2.0 XML into raw item dicts (stdlib only).

    Returns an empty list (never raises) on malformed XML; individual
    items missing title or link are skipped.
    """
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except ET.ParseError:
        return []

    channel = root.find("channel")
    if channel is None:
        return []

    items: list[dict[str, Any]] = []
    for item_el in channel.findall("item"):
        title = _el_text(item_el, "title")
        # Prefer <guid isPermaLink="true"> or <guid>, fall back to <link>.
        guid_el = item_el.find("guid")
        guid = ""
        if guid_el is not None:
            guid = (guid_el.text or "").strip()
        link = _el_text(item_el, "link")
        url = guid or link
        if not title or not url:
            continue

        # dc:creator for company name (optional).
        dc_creator_el = item_el.find(f"{{{_DC_NS}}}creator")
        company = ""
        if dc_creator_el is not None:
            company = (dc_creator_el.text or "").strip()

        # Category tags may carry location or job-type hints.
        categories = [
            (el.text or "").strip()
            for el in item_el.findall("category")
            if el.text
        ]

        items.append(
            {
                "title": title,
                "source_url": url,
                "application_url": link or url,
                "pubDate": _el_text(item_el, "pubDate"),
                "description": _el_text(item_el, "description"),
                "company": company,
                "categories": categories,
            }
        )
    return items


def _el_text(parent: ET.Element, tag: str) -> str:
    el = parent.find(tag)
    return (el.text or "").strip() if el is not None else ""


# ---------------------------------------------------------------------------
# Detail-page parser
# ---------------------------------------------------------------------------

# Tags and class patterns that identify navigational/boilerplate content
# within a job content container. These are removed in-place before
# extracting plain text so that sidebar widgets, breadcrumbs, related-jobs
# sections, and social-share buttons do not pollute the description.
_BOILERPLATE_TAGS = frozenset({"nav", "header", "footer", "script", "style", "noscript"})
_BOILERPLATE_CLASSES = re.compile(
    r"(sidebar|widget|related|share|social|breadcrumb|navigation|navbar"
    r"|comments|comment|advertisement|advert|banner|popup|cookie)",
    re.IGNORECASE,
)


def _strip_boilerplate(el: BeautifulSoup) -> None:
    """Remove navigational / boilerplate sub-elements from a content block in-place."""
    for child in el.find_all(_BOILERPLATE_TAGS):
        child.decompose()
    for child in el.find_all(class_=_BOILERPLATE_CLASSES):
        child.decompose()



def _parse_detail_page(
    html: str,
    url: str,
    partial: dict[str, Any],
) -> dict[str, Any] | None:
    """Extract vacancy fields from a Jobweb listing detail page.

    ``partial`` carries RSS-derived fields (title, company, pubDate,
    description) that are used as fallbacks when the page omits them.
    Returns None when the page has no usable title.
    """
    soup = BeautifulSoup(html, "html.parser")

    # --- Title -----------------------------------------------------------
    title = ""
    h1 = soup.find("h1")
    if h1:
        title = h1.get_text(separator=" ", strip=True)
    if not title:
        title = str(partial.get("title", "")).strip()
    if not title:
        return None

    # --- Company ---------------------------------------------------------
    company = _extract_labeled_field(
        soup, ["company", "employer", "organisation", "organization"]
    )
    if not company:
        company = str(partial.get("company", "")).strip()

    # --- Location --------------------------------------------------------
    location = _extract_labeled_field(soup, ["location", "state", "region", "city"])
    if not location:
        # Try structured fields with class hints.
        for cls in ("job-location", "location"):
            el = soup.find(class_=cls)
            if el:
                location = el.get_text(strip=True)
                break

    # --- Job type --------------------------------------------------------
    employment_type = _extract_labeled_field(
        soup, ["job type", "employment type", "contract type"]
    )

    # --- Main description ------------------------------------------------
    description = ""
    # Look for the main job content area by common class/id patterns.
    # Jobweb Zambia is a WP Job Manager site; common containers are:
    # .job_description (WP Job Manager), .entry-content (classic WP theme),
    # .job-description (generic), .content (generic).
    for selector in (
        {"class_": "job_description"},
        {"class_": "job-description"},
        {"class_": "jobsearch-jobDescriptionText"},
        {"id": "job-description"},
        {"id": "job_description"},
        {"class_": "entry-content"},
        {"class_": "post-content"},
        {"class_": "post_content"},
        {"class_": "td-post-content"},
        {"class_": "site-content"},
    ):
        el = soup.find(**selector)
        if el:
            # Strip any navigation/sidebar/boilerplate sub-elements
            _strip_boilerplate(el)
            text = el.get_text(separator="\n", strip=True)
            if len(text) > 10:  # ignore trivially-empty containers
                description = text
                break
    if not description:
        # Try the article or main tag as broad fallback.
        for tag_name in ("article", "main"):
            el = soup.find(tag_name)
            if el:
                _strip_boilerplate(el)
                text = el.get_text(separator="\n", strip=True)
                if len(text) > 10:
                    description = text
                    break
    if not description:
        # RSS description may contain HTML markup and encoded entities;
        # strip before storing so the fallback text is as clean as the
        # detail-page path.
        rss_desc = html_to_text(str(partial.get("description", "")))
        # Only use RSS description if it has meaningful content (not just a
        # title echo or a few words).
        if len(rss_desc) > 30:
            description = rss_desc

    # --- Deadline --------------------------------------------------------
    deadline_dt = None
    # First try a labeled field on the page.
    deadline_raw = _extract_labeled_field(
        soup, ["deadline", "application deadline", "closing date", "closing date:"]
    )
    if deadline_raw:
        deadline_dt = _parse_deadline(deadline_raw)
    if deadline_dt is None and description:
        deadline_dt = _parse_deadline_from_text(description)

    # --- Application URL -------------------------------------------------
    # Prefer an off-site "Apply" link on the page.
    app_url = _extract_apply_url(soup, url)

    # --- External ID from slug -------------------------------------------
    external_id = _slug_from_url(url)

    # --- Publication date ------------------------------------------------
    pub_date = str(partial.get("pubDate", "")).strip()

    return {
        "title": title,
        "company": company,
        "location": location,
        "employment_type": employment_type,
        "description": description,
        "deadline_raw": deadline_raw or "",
        "deadline_dt": deadline_dt,
        "application_url": app_url,
        "source_url": url,
        "external_id": external_id,
        "pubDate": pub_date,
        "categories": partial.get("categories", []),
    }


def _extract_labeled_field(soup: BeautifulSoup, labels: list[str]) -> str:
    """Find a labeled field on a Jobweb detail page.

    Jobweb uses a ``<li>`` / ``<strong>`` / ``<span>`` pattern like::

        <li><strong>Deadline:</strong> 30 June 2025</li>
        <li><b>Company:</b> Acme Corp</li>

    Also handles ``<div class="job-field"><span class="label">Company:</span>
    <span class="value">Acme</span></div>`` patterns.
    """
    for label_text in labels:
        # Try strong/b tags where the text matches label.
        for tag in soup.find_all(["strong", "b", "dt", "th", "span"]):
            tag_text = tag.get_text(strip=True).lower().rstrip(":").strip()
            if tag_text == label_text.lower().rstrip(":").strip():
                # Value is typically in the next sibling or parent's tail.
                parent = tag.parent
                if parent:
                    full_text = parent.get_text(separator=" ", strip=True)
                    # Remove the label prefix.
                    label_prefix = tag.get_text(strip=True)
                    value = full_text[len(label_prefix):].lstrip(": ").strip()
                    if value:
                        return value
    return ""


def _extract_apply_url(soup: BeautifulSoup, page_url: str) -> str:
    """Find the best application URL on the page.

    Priority:
    1. ``<a>`` whose text contains 'apply' that points off-site, excluding
       well-known social-media and promotional domains that are never genuine
       application destinations.
    2. Any ``<a href="mailto:...">`` link on the page.
    3. Fall back to the detail page URL itself.

    Social/promotional hosts are rejected so that a "Share on Facebook" link
    appearing before the employer apply button cannot win the selection.
    """
    # Hosts that are never genuine application destinations.
    _SOCIAL_DOMAINS = frozenset(
        {
            "facebook.com", "www.facebook.com",
            "twitter.com", "www.twitter.com", "x.com",
            "linkedin.com", "www.linkedin.com",
            "instagram.com", "www.instagram.com",
            "youtube.com", "www.youtube.com",
            "wa.me", "api.whatsapp.com",
            "t.me", "telegram.me",
            "pinterest.com", "www.pinterest.com",
            "tiktok.com", "www.tiktok.com",
        }
    )

    page_host = urlparse(page_url).netloc

    def _is_employer_url(href: str) -> bool:
        """True when href is an http(s) off-site non-social URL."""
        try:
            parsed = urlparse(href)
        except Exception:
            return False
        if parsed.scheme not in ("http", "https"):
            return False
        host = parsed.netloc.lower()
        return host not in _SOCIAL_DOMAINS and host != page_host and bool(host)

    # Pass 1: "apply"-labelled off-site employer links.
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        text = a.get_text(strip=True).lower()
        if "apply" in text:
            if _is_employer_url(href):
                return href
            # mailto apply links are legitimate.
            parsed = urlparse(href)
            if parsed.scheme == "mailto":
                return href

    # Pass 2: any mailto link (without requiring "apply" in the text).
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if href.startswith("mailto:"):
            return href

    return page_url


def _slug_from_url(url: str) -> str:
    """Extract the path slug from a Jobweb listing URL.

    ``https://jobwebzambia.com/job/driver-ecz/`` -> ``jobweb-driver-ecz``
    """
    path = urlparse(url).path.strip("/")
    # Take the last non-empty path segment.
    parts = [p for p in path.split("/") if p]
    slug = parts[-1] if parts else path
    return f"jobweb-{slug}"


# ---------------------------------------------------------------------------
# Date parsing
# ---------------------------------------------------------------------------


def _parse_deadline(raw: str) -> datetime | None:
    """Parse a deadline string from a labeled field."""
    raw = raw.strip()
    for fmt in _DEADLINE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _parse_deadline_from_text(text: str) -> datetime | None:
    """Search free text for a deadline pattern."""
    for pattern in _DEADLINE_PATTERNS:
        match = pattern.search(text)
        if match:
            raw = match.group(1).strip()
            result = _parse_deadline(raw)
            if result:
                return result
    return None
