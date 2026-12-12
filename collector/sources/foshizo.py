"""Foshizo Jobs source adapter.

Discovery strategy
------------------
Sitemap-first: fetch ``https://jobs.foshizo.com/hp_listing-sitemap.xml``
(a standard ``<urlset>`` listing every HivePress job with ``<loc>`` and
``<lastmod>``).  ``sitemap_delta(entries, None)`` is called because there
is currently no persistent checkpoint — **every entry is therefore treated
as new on each run** and the per-run cap (``FOSHIZO_MAX_DETAIL_PAGES``)
bounds the total pages fetched.  Cross-run deduplication is handled by
the backend ingest layer, not here.

Politeness
----------
``sleep_between_requests('foshizo', config.foshizo_request_delay)`` is
called before every request (sitemap fetch and each detail page).  The
default delay is 1.0 s (configurable via ``FOSHIZO_REQUEST_DELAY``).
Foshizo declares no crawl-delay in its robots.txt; 1.0 s is a
conservative, polite default for a Cloudflare-fronted site.

Bounds
------
At most ``FOSHIZO_MAX_DETAIL_PAGES`` (100) detail pages are fetched per
run to keep runtime bounded.

Sitemap failure
---------------
If the sitemap fetch fails, the exception propagates to main.py's
per-source isolation wrapper (the entire source fails; other sources
continue).  Per-detail-page failures are isolated (the record is skipped;
the remaining pages continue).

Zambia filter
-------------
Foshizo is a Zambia-only site by construction; ``looks_like_zambia()``
is applied as defense-in-depth consistent with the existing convention.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from collector.client import CollectorHTTPError, request_html
from collector.config import CollectorConfig
from collector.normalize import FOSHIZO_ATTRIBUTION
from collector.sitemap import parse_sitemap, sitemap_delta
from collector.throttle import sleep_between_requests

logger = logging.getLogger(__name__)

# Primary sitemap URL for HivePress job listings.
FOSHIZO_SITEMAP_URL = "https://jobs.foshizo.com/hp_listing-sitemap.xml"

# Hard cap on detail pages per run.
FOSHIZO_MAX_DETAIL_PAGES = 100

# URL pattern: /job/<slug>-fzj<NNN>/
# Captures the numeric ID from the slug suffix.
_FZJ_RE = re.compile(r"-fzj(\d+)/?$", re.IGNORECASE)

# Deadline patterns — mirrors jobweb.py conventions.
_DEADLINE_PATTERNS = (
    re.compile(r"deadline[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
    re.compile(r"closing\s+date[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
    re.compile(r"application\s+deadline[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
    re.compile(r"deadline[:\s]+(\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"closing\s+date[:\s]+(\d{4}-\d{2}-\d{2})", re.IGNORECASE),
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

# Social and promotional domains that are never genuine application destinations.
# (Duplicated from jobweb.py for adapter-level independence.)
_SOCIAL_DOMAINS: frozenset[str] = frozenset(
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

# Employment-type taxonomy values reported by HivePress -> backend enum values.
_EMPLOYMENT_TYPE_MAP: dict[str, str] = {
    "full-time": "full_time",
    "full time": "full_time",
    "part-time": "part_time",
    "part time": "part_time",
    "contract": "contract",
    "temporary": "contract",
    "internship": "internship",
    "intern": "internship",
    "freelance": "freelance",
    "volunteer": "contract",
    "consultancy": "contract",
    "consulting": "contract",
}


class FoshizoSource:
    """Fetch Zambia job listings from jobs.foshizo.com."""

    @property
    def name(self) -> str:
        return "foshizo"

    @property
    def attribution(self) -> str:
        return FOSHIZO_ATTRIBUTION

    def is_enabled(self, config: CollectorConfig) -> bool:
        return config.is_source_enabled("foshizo")

    def fetch(
        self, client: httpx.Client, config: CollectorConfig
    ) -> list[dict[str, Any]]:
        """Return raw record dicts ready for ``normalize_foshizo``.

        Sitemap-first discovery.  ``sitemap_delta(entries, None)`` treats
        every entry as new (no persistent checkpoint); the cap
        ``FOSHIZO_MAX_DETAIL_PAGES`` bounds the pages fetched per run.
        """
        delay = config.foshizo_request_delay
        max_pages = config.foshizo_max_detail_pages

        # --- 1. Fetch and parse sitemap ----------------------------------
        # Sitemap failure propagates; caught by main.py's per-source wrapper.
        sleep_between_requests("foshizo", delay)
        resp = request_html(client, FOSHIZO_SITEMAP_URL)
        entries = parse_sitemap(resp.text)

        # sitemap_delta with None checkpoint: all entries treated as new.
        new_entries = sitemap_delta(entries, None)

        # Build URL list; cap at max_pages.
        # Deduplicate by URL while preserving order (sitemap_delta may return
        # duplicates when the same URL appears multiple times in the sitemap).
        seen_urls: set[str] = set()
        urls_with_lastmod: list[tuple[str, datetime | None]] = []
        for entry in new_entries:
            if not entry.url.startswith("https://jobs.foshizo.com/job/"):
                continue
            if entry.url in seen_urls:
                continue
            seen_urls.add(entry.url)
            urls_with_lastmod.append((entry.url, entry.lastmod))
        urls_with_lastmod = urls_with_lastmod[:max_pages]

        # --- 2. Fetch detail pages ----------------------------------------
        records: list[dict[str, Any]] = []
        for url, lastmod in urls_with_lastmod:
            sleep_between_requests("foshizo", delay)
            try:
                detail_resp = request_html(client, url)
            except CollectorHTTPError as exc:
                logger.warning("[foshizo] skipping %s — HTTP error: %s", url, exc)
                continue
            try:
                record = _parse_detail_page(detail_resp.text, url, lastmod)
            except Exception as exc:
                logger.warning("[foshizo] skipping %s — parse error: %s", url, exc)
                continue
            if record is None:
                continue
            records.append(record)

        return records


# ---------------------------------------------------------------------------
# Detail-page parser
# ---------------------------------------------------------------------------


def _extract_employer_jsonld(soup: BeautifulSoup) -> str:
    """Extract employer/hiring organisation name from JSON-LD structured data.

    Looks for ``JobPosting`` schema with ``hiringOrganization.name``.
    Returns empty string when nothing usable is found.  Never raises.
    """
    import json

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("@type") != "JobPosting":
                continue
            hiring_org = item.get("hiringOrganization") or {}
            if isinstance(hiring_org, dict):
                name = str(hiring_org.get("name") or "").strip()
                if name:
                    return name
    return ""


def _parse_detail_page(
    html: str,
    url: str,
    lastmod: datetime | None,
) -> dict[str, Any] | None:
    """Extract vacancy fields from a Foshizo HivePress listing page.

    Returns None when the page has no usable title.
    """
    soup = BeautifulSoup(html, "lxml")

    # --- Title -----------------------------------------------------------
    title = ""
    h1 = soup.find("h1")
    if h1:
        title = h1.get_text(separator=" ", strip=True)
    if not title:
        return None

    # --- Company / Employer ----------------------------------------------
    # Priority: JSON-LD structured data > HivePress attribute fields > class-based.
    company = _extract_employer_jsonld(soup)
    if not company:
        company = _extract_hivepress_field(soup, ["company", "employer", "organisation",
                                                   "organization", "hiring organisation",
                                                   "hiring organization"])
    if not company:
        # Try the HivePress vendor/author block.
        for cls in ("hp-listing__author", "hp-vendor__name", "entry-author"):
            el = soup.find(class_=cls)
            if el:
                company = el.get_text(strip=True)
                break

    # --- Location --------------------------------------------------------
    location = _extract_hivepress_field(soup, ["location", "city", "town", "region",
                                                "province", "district"])
    if not location:
        for cls in ("hp-listing__location", "job-location", "location"):
            el = soup.find(class_=cls)
            if el:
                location = el.get_text(strip=True)
                break

    # --- Employment / Contract type --------------------------------------
    contract_raw = _extract_hivepress_field(
        soup, ["contract type", "employment type", "job type", "type"]
    )
    employment_type = _map_employment_type(contract_raw)

    # --- Description / responsibilities / requirements -------------------
    description = _extract_description(soup)

    # --- Deadline --------------------------------------------------------
    deadline_dt: datetime | None = None
    deadline_raw = _extract_hivepress_field(
        soup, ["deadline", "application deadline", "closing date", "closing date:"]
    )
    if deadline_raw:
        deadline_dt = _parse_deadline(deadline_raw)
    if deadline_dt is None and description:
        deadline_dt = _parse_deadline_from_text(description)

    # --- Application URL -------------------------------------------------
    app_url = _extract_apply_url_foshizo(soup, url)

    # --- External ID from slug -------------------------------------------
    external_id = _external_id_from_url(url)

    # --- Publication date from detail-page HTML --------------------------
    # We do NOT use sitemap ``lastmod`` here: lastmod is a page-modification
    # timestamp and advances on every edit, which would make an older
    # vacancy appear newly posted after any update.
    # Instead, try to find a genuine publication date on the page.
    pub_date_str = _extract_publication_date(soup)

    return {
        "title": title,
        "company": company,
        "location": location,
        "employment_type": employment_type,
        "contract_raw": contract_raw,
        "description": description,
        "deadline_raw": deadline_raw or "",
        "deadline_dt": deadline_dt,
        "application_url": app_url,
        "source_url": url,
        "external_id": external_id,
        "pubDate": pub_date_str,
    }


# ---------------------------------------------------------------------------
# Publication-date extraction
# ---------------------------------------------------------------------------

# ISO 8601 date/datetime pattern for <time datetime="..."> values.
_ISO_DATE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})"             # YYYY-MM-DD prefix
    r"(?:[T ](\d{2}:\d{2}(?::\d{2})?)"  # optional T/space + HH:MM[:SS]
    r"(?:[+-]\d{2}:?\d{2}|Z)?)?"        # optional timezone
)
_PUB_DATE_FORMATS = (
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d",
    "%d %B %Y",
    "%d %b %Y",
    "%B %d, %Y",
    "%d/%m/%Y",
    "%d-%m-%Y",
)
# Labels that signal a publication date (never a deadline).
_PUB_DATE_LABELS = ("posted", "date posted", "posted on", "published", "published on")


def _extract_publication_date(soup: BeautifulSoup) -> str:
    """Extract the genuine publication date from a HivePress vacancy page.

    Tries in order:
    1. ``<time datetime="...">`` whose class or parent context indicates a
       posting date (not a deadline).  The ``datetime`` attribute is
       preferred over visible text because it carries machine-readable
       ISO 8601 values.
    2. Labeled fields with text matching ``_PUB_DATE_LABELS``.

    Returns an ISO 8601 string on success, or ``""`` when no reliable
    publication date is found (resulting in ``date_posted=None`` in the
    normalizer).  Never raises.
    """
    # Pass 1 — <time datetime="..."> elements.
    # WordPress / HivePress renders publication dates as:
    #   <time class="entry-date published" datetime="2024-11-15T08:00:00+00:00">
    # We skip <time> elements whose class or nearby label suggests a deadline.
    _DEADLINE_SIGNALS = frozenset({"deadline", "closing", "expiry", "expire", "apply"})
    for time_el in soup.find_all("time", datetime=True):
        raw = str(time_el.get("datetime", "")).strip()
        if not raw:
            continue
        # Reject if the element's class or surrounding text signals a deadline.
        el_class = " ".join(time_el.get("class") or []).lower()
        parent_text = ""
        if time_el.parent:
            parent_text = time_el.parent.get_text(separator=" ", strip=True).lower()
        if any(s in el_class or s in parent_text for s in _DEADLINE_SIGNALS):
            continue
        # Parse the datetime attribute value.
        parsed = _parse_pub_date_str(raw)
        if parsed:
            return parsed

    # Pass 2 — labeled fields (e.g. "Posted: 15 November 2024").
    for label_text in _PUB_DATE_LABELS:
        raw = _extract_hivepress_field(soup, [label_text])
        if raw:
            parsed = _parse_pub_date_str(raw)
            if parsed:
                return parsed

    return ""


def _parse_pub_date_str(raw: str) -> str:
    """Parse a raw date string and return an ISO 8601 string, or '' on failure."""
    raw = raw.strip()
    # Try ISO 8601 datetime attribute values first (fastest path).
    m = _ISO_DATE_RE.match(raw)
    if m:
        # Return the YYYY-MM-DD portion only (timezone-independent, safe).
        return m.group(1)
    # Fallback: try human-readable formats.
    for fmt in _PUB_DATE_FORMATS:
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


# ---------------------------------------------------------------------------
# Field extraction helpers
# ---------------------------------------------------------------------------


def _extract_hivepress_field(soup: BeautifulSoup, labels: list[str]) -> str:
    """Find a labeled attribute field on a HivePress listing page.

    HivePress renders labeled attribute rows in several possible patterns:

    1. ``<li class="hp-listing__attribute">``
       ``<span class="hp-listing__attribute-label">Company:</span>``
       ``<span class="hp-listing__attribute-value">Acme</span>``

    2. ``<li><strong>Company:</strong> Acme Corp</li>``

    3. ``<dt>Company</dt><dd>Acme Corp</dd>``

    4. ``<div class="hp-field"><label>Company</label><div>Acme</div></div>``
    """
    for label_text in labels:
        clean_label = label_text.lower().rstrip(":").strip()

        # Pattern 1: HivePress attribute label/value span pair.
        for label_el in soup.find_all("span", class_=re.compile(r"attribute.label|label", re.I)):
            if label_el.get_text(strip=True).lower().rstrip(":").strip() == clean_label:
                # Value is in the next sibling or in an adjacent value span.
                nxt = label_el.find_next_sibling()
                if nxt:
                    val = nxt.get_text(strip=True)
                    if val:
                        return val
                # Try within the same parent container.
                parent = label_el.parent
                if parent:
                    for sib in label_el.next_siblings:
                        text = str(sib).strip()
                        if text:
                            # Strip any embedded tags.
                            val = BeautifulSoup(text, "lxml").get_text(strip=True)
                            if val:
                                return val

        # Pattern 2: strong/b/dt/th/span with matching text.
        for tag in soup.find_all(["strong", "b", "dt", "th", "span", "label"]):
            tag_text = tag.get_text(strip=True).lower().rstrip(":").strip()
            if tag_text == clean_label:
                parent = tag.parent
                if parent:
                    full_text = parent.get_text(separator=" ", strip=True)
                    label_prefix = tag.get_text(strip=True)
                    value = full_text[len(label_prefix):].lstrip(": ").strip()
                    if value:
                        return value
                # dd sibling for dt.
                nxt = tag.find_next_sibling("dd")
                if nxt:
                    return nxt.get_text(strip=True)

    return ""


def _extract_description(soup: BeautifulSoup) -> str:
    """Extract the main job description from a HivePress page.

    Priority:
    1. HivePress-specific description block (``.hp-listing__description``,
       ``.hp-listing__content``).
    2. WordPress post content (``.entry-content``, ``#content``).
    3. Generic article/main content area.
    """
    for selector in (
        {"class_": re.compile(r"hp-listing__description", re.I)},
        {"class_": re.compile(r"hp-listing__content", re.I)},
        {"class_": re.compile(r"hp-listing__attributes", re.I)},
        {"class_": "entry-content"},
        {"class_": "post-content"},
        {"class_": "job-description"},
        {"id": "content"},
    ):
        el = soup.find(**selector)
        if el:
            return el.get_text(separator="\n", strip=True)

    # Fallback: main tag or article.
    for tag_name in ("main", "article"):
        el = soup.find(tag_name)
        if el:
            return el.get_text(separator="\n", strip=True)

    return ""


def _extract_apply_url_foshizo(soup: BeautifulSoup, page_url: str) -> str:
    """Find the best application URL on a Foshizo page.

    Priority:
    1. ``<a>`` whose text contains 'apply' that points off-site, excluding
       social/promotional domains.
    2. Any ``<a href="mailto:...">`` link on the page.
    3. Fall back to the listing page URL.
    """
    page_host = urlparse(page_url).netloc

    def _is_employer_url(href: str) -> bool:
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
            parsed = urlparse(href)
            if parsed.scheme == "mailto":
                return href

    # Pass 2: any mailto link (without requiring "apply" in text).
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if href.startswith("mailto:"):
            return href

    return page_url


def _external_id_from_url(url: str) -> str:
    """Derive a stable external_id from a Foshizo job URL.

    Extracts the ``fzjNNN`` suffix from the slug, e.g.:
    ``/job/database-administrator-fzj247/`` -> ``foshizo-fzj247``

    Falls back to ``foshizo-<slug>`` if no fzjNNN token is found.
    """
    path = urlparse(url).path.strip("/")
    parts = [p for p in path.split("/") if p]
    slug = parts[-1] if parts else path

    match = _FZJ_RE.search(slug)
    if match:
        return f"foshizo-fzj{match.group(1)}"
    return f"foshizo-{slug}"


def _map_employment_type(raw: str) -> str:
    """Map a HivePress contract_type taxonomy value to a backend enum value.

    Returns an empty string for unknown values.
    """
    if not raw:
        return ""
    key = raw.lower().strip()
    return _EMPLOYMENT_TYPE_MAP.get(key, "")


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
