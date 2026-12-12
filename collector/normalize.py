"""Source payload -> normalized collected-vacancy mapping.

Responsibilities:
- Map each supported source's raw records onto
  :class:`collector.models.CollectedVacancy` (the Stage-3 contract).
- Zambia verification: a record is kept only when its country / duty
  station genuinely indicates Zambia (query-level filters are not
  trusted alone).
- Truncate over-length fields to the Stage-3 schema limits.
- Derive a stable ``external_id`` per source.

This module imports nothing from the backend; limits are hardcoded
mirrors of ``backend/schemas/collector.py``.
"""

from __future__ import annotations

import html as html_lib
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from collector import models
from collector.models import CollectedVacancy

RELIEFWEB_SOURCE_NAME = "reliefweb"
RELIEFWEB_ATTRIBUTION = "Via ReliefWeb (https://reliefweb.int)"

UN_CAREERS_SOURCE_NAME = "un_careers"
UN_CAREERS_ATTRIBUTION = "Via UN Careers (https://careers.un.org)"

JOBWEB_SOURCE_NAME = "jobweb"
JOBWEB_ATTRIBUTION = "Via Jobweb Zambia (https://jobwebzambia.com)"

FOSHIZO_SOURCE_NAME = "foshizo"
FOSHIZO_ATTRIBUTION = "Via Foshizo Jobs (https://jobs.foshizo.com)"

GOZAMBIAJOBS_SOURCE_NAME = "gozambiajobs"
GOZAMBIAJOBS_ATTRIBUTION = "Via GoZambiaJobs (https://gozambiajobs.com)"

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")

# Strings that identify a Zambia duty station / country reference.
_ZAMBIA_MARKERS = ("zambia", "lusaka", "ndola", "kitwe", "livingstone")


def html_to_text(raw: str) -> str:
    """Strip tags and collapse whitespace without external dependencies."""
    if not raw:
        return ""
    text = html_lib.unescape(raw)
    text = _TAG_RE.sub(" ", text)
    text = text.replace("\r", "\n")
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    text = _WS_RE.sub(" ", text)
    return text.strip()


def truncate(value: Any, limit: int) -> str:
    """Return a stripped string cut to at most ``limit`` characters."""
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip()


def looks_like_zambia(*texts: str) -> bool:
    """True when any text mentions a Zambia country/duty-station marker."""
    combined = " ".join(t or "" for t in texts).lower()
    return any(marker in combined for marker in _ZAMBIA_MARKERS)


def _parse_rw_date(raw: Any) -> datetime | None:
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(str(raw)[:25], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt
        except ValueError:
            continue
    return None


def _parse_rfc2822(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(str(raw))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


_URL_RE = re.compile(r"https?://[^\s\"'<>]+")


# ---------------------------------------------------------------------------
# ReliefWeb
# ---------------------------------------------------------------------------

def normalize_reliefweb(raw: dict[str, Any]) -> CollectedVacancy | None:
    """Map one ReliefWeb /v1/jobs item to a collected vacancy.

    Returns ``None`` (record dropped) when the record is not genuinely
    Zambia-based or lacks required identity fields.
    """
    fields = raw.get("fields", raw) or {}

    external_id = str(raw.get("id") or fields.get("id") or "")
    if not external_id:
        return None

    title = str(fields.get("title") or "").strip()
    if not title:
        return None

    # --- Zambia verification (post-filter, defense in depth) ------------
    countries = fields.get("country", [])
    if isinstance(countries, dict):
        countries = [countries]
    country_names = [
        str(c.get("name", "")).strip()
        for c in countries
        if isinstance(c, dict)
    ]
    city = str(fields.get("city") or "").strip()
    if not looks_like_zambia(" ".join(country_names), city, title):
        return None
    country = truncate(country_names[0] if country_names else "", models.MAX_COUNTRY)

    # --- Organisation (ReliefWeb "source" = publishing organisation) ----
    sources = fields.get("source", [])
    if isinstance(sources, dict):
        sources = [sources]
    company = ""
    if sources and isinstance(sources[0], dict):
        company = (
            sources[0].get("shortname")
            or sources[0].get("longname")
            or sources[0].get("name")
            or ""
        )
    company = truncate(company, models.MAX_COMPANY) or "Unknown Organisation"

    # --- URLs --------------------------------------------------------------
    source_url = str(fields.get("url") or "").strip()
    app_url = source_url
    how_to_apply = str(fields.get("how_to_apply") or "")
    if how_to_apply:
        # Search the RAW text: URLs usually appear in href attributes,
        # which tag-stripping would remove.
        match = _URL_RE.search(how_to_apply) or _URL_RE.search(
            html_to_text(how_to_apply)
        )
        if match:
            app_url = match.group(0)
    app_url = truncate(app_url, models.MAX_URL)
    if not app_url:
        return None
    source_url = truncate(source_url or app_url, models.MAX_URL)

    # --- Description / requirements ---------------------------------------
    description = truncate(
        html_to_text(str(fields.get("body") or "")), models.MAX_DESCRIPTION
    )
    requirements_text = html_to_text(how_to_apply)
    if app_url and app_url not in requirements_text:
        requirements_text = (requirements_text + f"\nApply: {app_url}").strip()
    requirements = truncate(requirements_text, models.MAX_REQUIREMENTS)

    # --- Employment type hint ----------------------------------------------
    employment_type = ""
    job_types = fields.get("type", [])
    if isinstance(job_types, list) and job_types and isinstance(job_types[0], dict):
        type_name = str(job_types[0].get("name") or "").lower()
        if "internship" in type_name:
            employment_type = "internship"
        elif "volunteer" in type_name or "consultancy" in type_name:
            employment_type = "contract"

    # --- Dates ---------------------------------------------------------------
    date_info = fields.get("date", {})
    posted = None
    if isinstance(date_info, dict):
        posted = _parse_rw_date(date_info.get("created") or date_info.get("changed"))
    deadline = _parse_rw_date(fields.get("job_closing_date") or fields.get("date_closing"))

    location = city or country

    return CollectedVacancy(
        title=truncate(title, models.MAX_TITLE),
        company=company,
        application_url=app_url,
        source_name=RELIEFWEB_SOURCE_NAME,
        external_id=truncate(f"reliefweb-{external_id}", models.MAX_EXTERNAL_ID),
        source_url=source_url,
        attribution=truncate(RELIEFWEB_ATTRIBUTION, models.MAX_ATTRIBUTION),
        location=truncate(location, models.MAX_LOCATION),
        country=country,
        city=truncate(city, models.MAX_CITY),
        description=description,
        requirements=requirements,
        employment_type=truncate(employment_type, models.MAX_EMPLOYMENT_TYPE),
        date_posted=posted,
        deadline=deadline,
    )


# ---------------------------------------------------------------------------
# UN Careers (RSS)
# ---------------------------------------------------------------------------

_DEPARTMENT_RE = re.compile(r"\(([^)]+)\)\s*$")
_DUTY_STATION_RE = re.compile(r"duty\s+station[:\s]+([^\n.;]+)", re.IGNORECASE)
_DEADLINE_PATTERNS = (
    re.compile(r"deadline[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
    re.compile(r"closing\s+date[:\s]+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE),
)
_DEADLINE_FORMATS = ("%d %B %Y", "%d %b %Y", "%Y-%m-%d")


def _un_careers_location(title: str, description: str) -> str:
    match = _DEPARTMENT_RE.search(title)
    if match:
        candidate = match.group(1).strip()
        # Real place names contain lowercase letters ("Lusaka, Zambia",
        # "New York"). Short all-caps tokens like "(T)" or "(P-3)" are
        # level/contract codes, not locations.
        if re.search(r"[a-z]", candidate):
            return candidate
    match = _DUTY_STATION_RE.search(description)
    if match:
        return match.group(1).strip()
    return ""


def _un_careers_deadline(description: str) -> datetime | None:
    for pattern in _DEADLINE_PATTERNS:
        match = pattern.search(description)
        if not match:
            continue
        raw = match.group(1).strip()
        for fmt in _DEADLINE_FORMATS:
            try:
                return datetime.strptime(raw, fmt).replace(tzinfo=UTC)
            except ValueError:
                continue
    return None


def normalize_un_careers(raw: dict[str, Any]) -> CollectedVacancy | None:
    """Map one UN Careers RSS item to a collected vacancy.

    The official RSS feed lists openings globally; only items whose
    title/description/duty station actually indicates a Zambian duty
    station (Zambia, Lusaka, and other Zambian cities) are kept.
    """
    title = str(raw.get("title") or "").strip()
    if not title:
        return None

    link = str(raw.get("link") or "").strip()
    guid = str(raw.get("guid") or "").strip() or link
    if not guid:
        return None

    description = html_to_text(str(raw.get("description") or ""))

    # --- Zambia duty-station verification ---------------------------------
    location = _un_careers_location(title, description)
    if not looks_like_zambia(title, description, location):
        return None

    company = "United Nations"
    match = _DEPARTMENT_RE.search(title)
    if match:
        candidate = match.group(1).strip()
        if re.match(r"^[A-Z/\-& ]{2,40}$", candidate):
            company = candidate

    if not location:
        location = "Zambia" if looks_like_zambia(title, description) else ""
    country = "Zambia" if looks_like_zambia(title, description, location) else ""

    app_url = truncate(link or guid, models.MAX_URL)
    if not app_url:
        return None

    return CollectedVacancy(
        title=truncate(title, models.MAX_TITLE),
        company=truncate(company, models.MAX_COMPANY),
        application_url=app_url,
        source_name=UN_CAREERS_SOURCE_NAME,
        external_id=truncate(f"un_careers-{guid}", models.MAX_EXTERNAL_ID),
        source_url=app_url,
        attribution=truncate(UN_CAREERS_ATTRIBUTION, models.MAX_ATTRIBUTION),
        location=truncate(location, models.MAX_LOCATION),
        country=truncate(country, models.MAX_COUNTRY),
        description=truncate(description, models.MAX_DESCRIPTION),
        date_posted=_parse_rfc2822(raw.get("pubDate")),
        deadline=_un_careers_deadline(description),
    )


# ---------------------------------------------------------------------------
# Jobweb Zambia (RSS + detail pages)
# ---------------------------------------------------------------------------


def normalize_jobweb(raw: dict[str, Any]) -> CollectedVacancy | None:
    """Map one Jobweb detail-page record to a collected vacancy.

    ``raw`` comes from ``jobweb.JobwebSource.fetch()`` / the detail-page
    parser.  Returns ``None`` when the record lacks a title or URL, or
    when the Zambia filter rejects it.
    """
    title = str(raw.get("title") or "").strip()
    if not title:
        return None

    source_url = str(raw.get("source_url") or "").strip()
    if not source_url:
        return None

    app_url = str(raw.get("application_url") or source_url).strip()

    company = str(raw.get("company") or "").strip() or "Unknown Organisation"
    location = str(raw.get("location") or "").strip()
    employment_type = str(raw.get("employment_type") or "").strip()
    description = str(raw.get("description") or "").strip()

    # Zambia filter: defense-in-depth (site is Zambia-only by construction).
    if location and not looks_like_zambia(title, location) and not looks_like_zambia(description):
        return None

    external_id = str(raw.get("external_id") or "").strip()
    if not external_id:
        from urllib.parse import urlparse
        path = urlparse(source_url).path.strip("/")
        parts = [p for p in path.split("/") if p]
        slug = parts[-1] if parts else path
        external_id = f"jobweb-{slug}"

    deadline = raw.get("deadline_dt")

    return CollectedVacancy(
        title=truncate(title, models.MAX_TITLE),
        company=truncate(company, models.MAX_COMPANY),
        application_url=truncate(app_url, models.MAX_URL),
        source_name=JOBWEB_SOURCE_NAME,
        external_id=truncate(external_id, models.MAX_EXTERNAL_ID),
        source_url=truncate(source_url, models.MAX_URL),
        attribution=truncate(JOBWEB_ATTRIBUTION, models.MAX_ATTRIBUTION),
        location=truncate(location, models.MAX_LOCATION),
        country=truncate("Zambia", models.MAX_COUNTRY),
        description=truncate(description, models.MAX_DESCRIPTION),
        employment_type=truncate(employment_type, models.MAX_EMPLOYMENT_TYPE),
        date_posted=_parse_rfc2822(raw.get("pubDate")),
        deadline=deadline,
    )


def normalize_foshizo(raw: dict[str, Any]) -> CollectedVacancy | None:
    """Map one Foshizo detail-page record to a collected vacancy.

    ``raw`` comes from ``foshizo.FoshizoSource.fetch()`` / the detail-page
    parser.  Returns ``None`` when the record lacks a title or URL, or
    when the Zambia filter rejects it.
    """
    title = str(raw.get("title") or "").strip()
    if not title:
        return None

    source_url = str(raw.get("source_url") or "").strip()
    if not source_url:
        return None

    app_url = str(raw.get("application_url") or source_url).strip()

    # Never substitute the job board name as employer; use a neutral placeholder
    # when no actual employer can be identified from the page.
    company = str(raw.get("company") or "").strip() or "Unknown Organisation"
    location = str(raw.get("location") or "").strip()
    employment_type = str(raw.get("employment_type") or "").strip()
    description = str(raw.get("description") or "").strip()

    # Zambia filter: defense-in-depth (site is Zambia-only by construction).
    if location and not looks_like_zambia(title, location) and not looks_like_zambia(description):
        return None

    external_id = str(raw.get("external_id") or "").strip()
    if not external_id:
        from urllib.parse import urlparse
        path = urlparse(source_url).path.strip("/")
        parts = [p for p in path.split("/") if p]
        slug = parts[-1] if parts else path
        external_id = f"foshizo-{slug}"

    deadline = raw.get("deadline_dt")

    # pubDate: may be an ISO timestamp string from sitemap lastmod.
    pub_date_raw = raw.get("pubDate") or ""
    date_posted = None
    if pub_date_raw:
        date_posted = _parse_rw_date(pub_date_raw)

    return CollectedVacancy(
        title=truncate(title, models.MAX_TITLE),
        company=truncate(company, models.MAX_COMPANY),
        application_url=truncate(app_url, models.MAX_URL),
        source_name=FOSHIZO_SOURCE_NAME,
        external_id=truncate(external_id, models.MAX_EXTERNAL_ID),
        source_url=truncate(source_url, models.MAX_URL),
        attribution=truncate(FOSHIZO_ATTRIBUTION, models.MAX_ATTRIBUTION),
        location=truncate(location, models.MAX_LOCATION),
        country=truncate("Zambia", models.MAX_COUNTRY),
        description=truncate(description, models.MAX_DESCRIPTION),
        employment_type=truncate(employment_type, models.MAX_EMPLOYMENT_TYPE),
        date_posted=date_posted,
        deadline=deadline,
    )


def normalize_gozambiajobs(raw: dict[str, Any]) -> CollectedVacancy | None:
    """Map one GoZambiaJobs detail-page record to a collected vacancy.

    ``raw`` comes from ``gozambiajobs.GoZambiaJobsSource.fetch()`` / the
    detail-page parser.  Returns ``None`` when the record lacks a title or
    URL, or when the Zambia filter rejects it.
    """
    title = str(raw.get("title") or "").strip()
    if not title:
        return None

    source_url = str(raw.get("source_url") or "").strip()
    if not source_url:
        return None

    app_url = str(raw.get("application_url") or source_url).strip()

    # Never substitute the job board name as employer; use a neutral placeholder
    # when no actual employer can be identified from the page.
    company = str(raw.get("company") or "").strip() or "Unknown Organisation"
    location = str(raw.get("location") or "").strip()
    employment_type = str(raw.get("employment_type") or "").strip()
    description = str(raw.get("description") or "").strip()

    # Zambia filter: defense-in-depth (site is Zambia-only by construction).
    if location and not looks_like_zambia(title, location) and not looks_like_zambia(description):
        return None

    external_id = str(raw.get("external_id") or "").strip()
    if not external_id:
        from urllib.parse import urlparse
        path = urlparse(source_url).path.strip("/")
        parts = [p for p in path.split("/") if p]
        slug = parts[-1] if parts else path
        external_id = f"gzj-{slug}"

    deadline = raw.get("deadline_dt")

    pub_date_raw = raw.get("pubDate") or ""
    date_posted = None
    if pub_date_raw:
        date_posted = _parse_rw_date(pub_date_raw)

    return CollectedVacancy(
        title=truncate(title, models.MAX_TITLE),
        company=truncate(company, models.MAX_COMPANY),
        application_url=truncate(app_url, models.MAX_URL),
        source_name=GOZAMBIAJOBS_SOURCE_NAME,
        external_id=truncate(external_id, models.MAX_EXTERNAL_ID),
        source_url=truncate(source_url, models.MAX_URL),
        attribution=truncate(GOZAMBIAJOBS_ATTRIBUTION, models.MAX_ATTRIBUTION),
        location=truncate(location, models.MAX_LOCATION),
        country=truncate("Zambia", models.MAX_COUNTRY),
        description=truncate(description, models.MAX_DESCRIPTION),
        employment_type=truncate(employment_type, models.MAX_EMPLOYMENT_TYPE),
        date_posted=date_posted,
        deadline=deadline,
    )


NORMALIZERS = {
    RELIEFWEB_SOURCE_NAME: normalize_reliefweb,
    UN_CAREERS_SOURCE_NAME: normalize_un_careers,
    JOBWEB_SOURCE_NAME: normalize_jobweb,
    FOSHIZO_SOURCE_NAME: normalize_foshizo,
    GOZAMBIAJOBS_SOURCE_NAME: normalize_gozambiajobs,
}
