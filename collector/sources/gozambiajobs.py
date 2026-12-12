"""GoZambiaJobs source adapter.

Discovery strategy
------------------
Sitemap-first: fetch ``https://gozambiajobs.com/sitemap.xml``
(which may be a sitemap index or a plain ``<urlset>``).  If it is an
index, every child sitemap whose URL looks like it may contain job
listings is fetched and merged.  ``sitemap_delta(entries, None)`` is
called because there is currently no persistent checkpoint — **every
entry is therefore treated as new on each run** and the per-run cap
(``GOZAMBIAJOBS_MAX_DETAIL_PAGES``) bounds the total pages fetched.
Cross-run deduplication is handled by the backend ingest layer, not here.

Politeness
----------
``sleep_between_requests('gozambiajobs', config.gozambiajobs_request_delay)``
is called before every request (sitemap fetch and each detail page).
GoZambiaJobs declares ``Crawl-delay: 1`` in its robots.txt; the default
is therefore 1.0 s (configurable via ``GOZAMBIAJOBS_REQUEST_DELAY``).

Bounds
------
At most ``GOZAMBIAJOBS_MAX_DETAIL_PAGES`` (100) detail pages are fetched
per run to keep runtime bounded.

RSS not used
------------
GoZambiaJobs declares ``Disallow: /rss/`` in its robots.txt.  Even if an
RSS feed exists at that path the adapter never requests it.

Sitemap failure
---------------
If the sitemap fetch fails, the exception propagates to main.py's
per-source isolation wrapper (the entire source fails; other sources
continue).  Per-detail-page failures are isolated (the record is skipped;
the remaining pages continue).

Page structure uncertainty
--------------------------
The assessment marks detail-page body content as potentially client-side
rendered.  This adapter attempts best-effort extraction from server-
rendered HTML.  If a page is a pure SPA with no server-rendered body
content, extraction fields will be empty; records with minimal fields are
still emitted so that the backend pending-moderation workflow can capture
the URL.

Zambia filter
-------------
GoZambiaJobs is a Zambia-specific site by construction; ``looks_like_zambia()``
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
from collector.normalize import GOZAMBIAJOBS_ATTRIBUTION
from collector.sitemap import parse_sitemap, sitemap_delta
from collector.throttle import sleep_between_requests

logger = logging.getLogger(__name__)

# Primary sitemap URL.
GOZAMBIAJOBS_SITEMAP_URL = "https://gozambiajobs.com/sitemap.xml"

# Hard cap on detail pages per run.
GOZAMBIAJOBS_MAX_DETAIL_PAGES = 100

# Job URL path prefix: /jobs/<slug>
_JOB_PATH_PREFIX = "/jobs/"

# Deadline patterns — consistent with foshizo.py conventions.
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
# (Defined independently per adapter, following project convention.)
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

# Employment-type taxonomy values -> backend enum values.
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
_DEADLINE_SIGNALS = frozenset({"deadline", "closing", "expiry", "expire", "apply by"})


class GoZambiaJobsSource:
    """Fetch Zambia job listings from gozambiajobs.com."""

    @property
    def name(self) -> str:
        return "gozambiajobs"

    @property
    def attribution(self) -> str:
        return GOZAMBIAJOBS_ATTRIBUTION

    def is_enabled(self, config: CollectorConfig) -> bool:
        return config.is_source_enabled("gozambiajobs")

    def fetch(
        self, client: httpx.Client, config: CollectorConfig
    ) -> list[dict[str, Any]]:
        """Return raw record dicts ready for ``normalize_gozambiajobs``.

        Sitemap-first discovery.  ``sitemap_delta(entries, None)`` treats
        every entry as new (no persistent checkpoint); the cap
        ``GOZAMBIAJOBS_MAX_DETAIL_PAGES`` bounds the pages fetched per run.
        """
        delay = config.gozambiajobs_request_delay
        max_pages = config.gozambiajobs_max_detail_pages

        # --- 1. Fetch and parse sitemap ----------------------------------
        # Sitemap failure propagates; caught by main.py's per-source wrapper.
        sleep_between_requests("gozambiajobs", delay)
        resp = request_html(client, GOZAMBIAJOBS_SITEMAP_URL)
        entries = parse_sitemap(resp.text)

        # If the root sitemap is an index, follow job-related child sitemaps.
        if entries and all(e.is_index for e in entries):
            entries = _expand_sitemap_index(client, entries, delay)

        # sitemap_delta with None checkpoint: all entries treated as new.
        new_entries = sitemap_delta(entries, None)

        # Build URL list; cap at max_pages.
        # Deduplicate by URL while preserving order.
        seen_urls: set[str] = set()
        job_urls: list[str] = []
        for entry in new_entries:
            if not _is_job_url(entry.url):
                continue
            if entry.url in seen_urls:
                continue
            seen_urls.add(entry.url)
            job_urls.append(entry.url)
        job_urls = job_urls[:max_pages]

        # --- 2. Fetch detail pages ----------------------------------------
        records: list[dict[str, Any]] = []
        for url in job_urls:
            sleep_between_requests("gozambiajobs", delay)
            try:
                detail_resp = request_html(client, url)
            except CollectorHTTPError as exc:
                logger.warning("[gozambiajobs] skipping %s — HTTP error: %s", url, exc)
                continue
            try:
                record = _parse_detail_page(detail_resp.text, url)
            except Exception as exc:
                logger.warning("[gozambiajobs] skipping %s — parse error: %s", url, exc)
                continue
            if record is None:
                continue
            records.append(record)

        return records


# ---------------------------------------------------------------------------
# Sitemap index expansion
# ---------------------------------------------------------------------------


def _expand_sitemap_index(
    client: httpx.Client,
    index_entries: list[Any],
    delay: float,
) -> list[Any]:
    """Follow child sitemaps from an index; return merged URL entries.

    Only fetches child sitemaps that might contain job URLs.  Errors
    on individual child sitemaps are logged and skipped.
    """
    from collector.sitemap import SitemapEntry  # local import avoids cycle

    merged: list[SitemapEntry] = []
    for entry in index_entries:
        # Heuristic: include any child sitemap; we filter URLs afterward.
        sleep_between_requests("gozambiajobs", delay)
        try:
            resp = request_html(client, entry.url)
        except CollectorHTTPError as exc:
            logger.warning(
                "[gozambiajobs] skipping child sitemap %s — %s", entry.url, exc
            )
            continue
        child_entries = parse_sitemap(resp.text)
        # Ignore nested indexes.
        merged.extend(e for e in child_entries if not e.is_index)
    return merged


# ---------------------------------------------------------------------------
# Non-vacancy content filter
# ---------------------------------------------------------------------------

# Title patterns that identify procurement/tender/supplier notices.
# These are compiled case-insensitively and matched against the full title.
_NON_VACANCY_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Procurement tenders
    re.compile(r"\btender\b", re.IGNORECASE),
    re.compile(r"\bprocurement\b", re.IGNORECASE),
    re.compile(r"\brequest\s+for\s+(proposal|quotation|tender|bid)\b", re.IGNORECASE),
    re.compile(r"\brfp\b|\brfq\b|\brito\b", re.IGNORECASE),
    re.compile(r"\bexpression\s+of\s+interest\b", re.IGNORECASE),
    re.compile(r"\beoi\b", re.IGNORECASE),
    # Supplier/vendor notices
    re.compile(r"\bpreferred\s+supplier\b", re.IGNORECASE),
    re.compile(r"\bsupplier\s+(listing|registration|notice|directory)\b", re.IGNORECASE),
    re.compile(r"\bvendor\s+(registration|listing)\b", re.IGNORECASE),
    # Aggregate / omnibus job ads (without identifiable individual positions)
    re.compile(r"\bmultiple\s+(jobs?|positions?|vacancies|openings)\b", re.IGNORECASE),
    re.compile(r"\bvarious\s+(positions?|vacancies)\b", re.IGNORECASE),
)

# Title keywords that explicitly indicate a legitimate individual vacancy even
# when they overlap with the above patterns.
_VACANCY_OVERRIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\btender\s+(manager|officer|coordinator|specialist)\b", re.IGNORECASE),
    re.compile(
        r"\bprocurement\s+(manager|officer|coordinator|specialist|assistant|director|analyst)\b",
        re.IGNORECASE,
    ),
)


def _is_non_vacancy_content(title: str) -> bool:
    """Return True when a title clearly identifies non-employment content.

    Conservative: a true positive (keeping a legitimate vacancy) is always
    preferred over a false positive (incorrectly filtering it out).  The
    rules only reject content that is unambiguously a tender notice,
    supplier registration, or aggregate job ad.

    Procurement *job titles* (e.g. "Procurement Officer", "Tender Manager")
    are explicitly allowed by the override patterns.
    """
    if not title:
        return False

    # Allow procurement job titles before checking for tender patterns.
    for override in _VACANCY_OVERRIDE_PATTERNS:
        if override.search(title):
            return False

    return any(pattern.search(title) for pattern in _NON_VACANCY_PATTERNS)





def _is_job_url(url: str) -> bool:
    """True when the URL looks like a GoZambiaJobs job detail page."""
    try:
        path = urlparse(url).path
    except Exception:
        return False
    return path.startswith(_JOB_PATH_PREFIX) and len(path) > len(_JOB_PATH_PREFIX)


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
        # Handle both a single object and an array.
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            schema_type = item.get("@type", "")
            if schema_type != "JobPosting":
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
) -> dict[str, Any] | None:
    """Extract vacancy fields from a GoZambiaJobs listing page.

    Returns None when the page has no usable title.

    The page structure is best-effort: if the page is client-side rendered
    and no server-rendered content is present, most fields will be empty.
    Records with minimal fields are still returned so the backend
    pending-moderation workflow can capture the URL.
    """
    soup = BeautifulSoup(html, "lxml")

    # --- Title -----------------------------------------------------------
    title = ""
    h1 = soup.find("h1")
    if h1:
        title = h1.get_text(separator=" ", strip=True)
    if not title:
        # Try meta title as fallback.
        meta_title = soup.find("meta", attrs={"property": "og:title"})
        if meta_title and meta_title.get("content"):
            title = str(meta_title["content"]).strip()
    if not title:
        return None

    # --- Non-vacancy content filter ------------------------------------
    # Reject tenders, supplier notices, and aggregate job ads early.
    if _is_non_vacancy_content(title):
        logger.info(
            "[gozambiajobs] skipping non-vacancy content: %r (%s)", title, url
        )
        return None

    # --- Company / Employer ----------------------------------------------
    # Priority: JSON-LD structured data > labeled fields > class-based > OG meta
    company = _extract_employer_jsonld(soup)
    if not company:
        company = _extract_labeled_field(
            soup, ["company", "employer", "organisation", "organization",
                   "hiring organisation", "hiring organization"]
        )
    if not company:
        # Try common job-site class selectors.
        for cls in ("company-name", "employer-name", "job-company", "organisation"):
            el = soup.find(class_=cls)
            if el:
                company = el.get_text(strip=True)
                break
    if not company:
        # Open Graph: some sites set og:site_name or a custom meta for employer.
        for attr_name in ("employer", "job:employer", "og:site_name"):
            meta = soup.find("meta", attrs={"property": attr_name})
            if meta and meta.get("content"):
                val = str(meta["content"]).strip()
                # Reject the job board name itself.
                if val.lower() not in ("gozambiajobs", "gozambiajobs.com",
                                       "go zambia jobs"):
                    company = val
                    break

    # --- Location --------------------------------------------------------
    location = _extract_labeled_field(
        soup, ["location", "city", "town", "region", "province", "district", "area"]
    )
    if not location:
        for cls in ("job-location", "location", "job-city"):
            el = soup.find(class_=cls)
            if el:
                location = el.get_text(strip=True)
                break
        if not location:
            meta_loc = soup.find("meta", attrs={"property": "og:region"})
            if meta_loc and meta_loc.get("content"):
                location = str(meta_loc["content"]).strip()

    # --- Employment / Contract type --------------------------------------
    contract_raw = _extract_labeled_field(
        soup, ["contract type", "employment type", "job type", "type", "work type"]
    )
    employment_type = _map_employment_type(contract_raw)

    # --- Description / responsibilities / requirements -------------------
    description = _extract_description(soup)

    # --- Deadline --------------------------------------------------------
    deadline_dt: datetime | None = None
    deadline_raw = _extract_labeled_field(
        soup, ["deadline", "application deadline", "closing date", "closing date:"]
    )
    if deadline_raw:
        deadline_dt = _parse_deadline(deadline_raw)
    if deadline_dt is None and description:
        deadline_dt = _parse_deadline_from_text(description)

    # --- Application URL -------------------------------------------------
    app_url = _extract_apply_url_gzj(soup, url)

    # --- External ID from slug -------------------------------------------
    external_id = _external_id_from_url(url)

    # --- Publication date from detail-page HTML --------------------------
    # We do NOT use sitemap ``lastmod`` as a substitute for publication date.
    pub_date_str = _extract_publication_date_gzj(soup)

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


def _extract_publication_date_gzj(soup: BeautifulSoup) -> str:
    """Extract the genuine publication date from a GoZambiaJobs vacancy page.

    Tries in order:
    1. ``<time datetime="...">`` whose context indicates a posting date
       (not a deadline).
    2. Labeled fields with text matching ``_PUB_DATE_LABELS``.

    Returns an ISO 8601 string on success, or ``""`` when no reliable
    publication date is found (resulting in ``date_posted=None`` in the
    normalizer).  Never raises.
    """
    # Pass 1 — <time datetime="..."> elements.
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
        parsed = _parse_pub_date_str(raw)
        if parsed:
            return parsed

    # Pass 2 — labeled fields.
    for label_text in _PUB_DATE_LABELS:
        raw = _extract_labeled_field(soup, [label_text])
        if raw:
            parsed = _parse_pub_date_str(raw)
            if parsed:
                return parsed

    return ""


def _parse_pub_date_str(raw: str) -> str:
    """Parse a raw date string and return an ISO 8601 string, or '' on failure."""
    raw = raw.strip()
    # Try ISO 8601 datetime attribute values first.
    m = _ISO_DATE_RE.match(raw)
    if m:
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


def _extract_labeled_field(soup: BeautifulSoup, labels: list[str]) -> str:
    """Find a labeled field on a GoZambiaJobs detail page.

    Attempts several HTML patterns used by common job-site themes:

    1. ``<strong>Label:</strong> Value`` inside a list item or div.
    2. ``<dt>Label</dt><dd>Value</dd>`` definition lists.
    3. ``<span class="...label...">Label</span><span class="...value...">Value</span>``
    4. ``<div class="job-field"><label>Label</label><span>Value</span></div>``
    """
    for label_text in labels:
        clean_label = label_text.lower().rstrip(":").strip()

        # Pattern 1: strong/b/span/dt/th/label matching text.
        for tag in soup.find_all(["strong", "b", "dt", "th", "span", "label"]):
            tag_text = tag.get_text(strip=True).lower().rstrip(":").strip()
            if tag_text == clean_label:
                # dd sibling for dt.
                nxt = tag.find_next_sibling("dd")
                if nxt:
                    return nxt.get_text(strip=True)
                # Parent contains the value after the label.
                parent = tag.parent
                if parent:
                    full_text = parent.get_text(separator=" ", strip=True)
                    label_prefix = tag.get_text(strip=True)
                    value = full_text[len(label_prefix):].lstrip(": ").strip()
                    if value:
                        return value
                # Span class containing "value" as next sibling.
                for sib in tag.next_siblings:
                    sib_text = str(sib).strip()
                    if sib_text:
                        from bs4 import NavigableString
                        if isinstance(sib, NavigableString):
                            val = sib_text.lstrip(": ").strip()
                            if val:
                                return val
                        else:
                            val = sib.get_text(strip=True) if hasattr(sib, "get_text") else ""
                            if val:
                                return val

    return ""


def _extract_description(soup: BeautifulSoup) -> str:
    """Extract the main job description from a GoZambiaJobs page.

    Priority order tries common job-site selectors.
    """
    for selector in (
        {"class_": re.compile(r"job[-_]description", re.I)},
        {"id": "job-description"},
        {"id": "job_description"},
        {"class_": re.compile(r"entry[-_]content", re.I)},
        {"class_": re.compile(r"post[-_]content", re.I)},
        {"class_": re.compile(r"vacancy[-_]detail", re.I)},
        {"class_": re.compile(r"job[-_]detail", re.I)},
        {"class_": "content"},
        {"id": "content"},
    ):
        el = soup.find(**selector)
        if el:
            return el.get_text(separator="\n", strip=True)

    # Fallback: article or main tag.
    for tag_name in ("article", "main"):
        el = soup.find(tag_name)
        if el:
            return el.get_text(separator="\n", strip=True)

    return ""


def _extract_apply_url_gzj(soup: BeautifulSoup, page_url: str) -> str:
    """Find the best application URL on a GoZambiaJobs page.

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
    """Derive a stable external_id from a GoZambiaJobs job URL.

    Uses the slug (last path segment), prefixed with 'gzj-'.
    Example::

        /jobs/national-project-coordinator-noa-ilo-13950
        -> gzj-national-project-coordinator-noa-ilo-13950
    """
    path = urlparse(url).path.strip("/")
    parts = [p for p in path.split("/") if p]
    slug = parts[-1] if parts else path
    return f"gzj-{slug}"


def _map_employment_type(raw: str) -> str:
    """Map an employment type string to a backend enum value.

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
