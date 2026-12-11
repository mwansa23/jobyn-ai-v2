"""Reusable sitemap-delta utilities for HTML-based source adapters.

Three public functions:

``parse_sitemap(xml_text)``
    Parse a standard ``<urlset>`` or ``<sitemapindex>`` XML document into
    a list of :class:`SitemapEntry` objects.

``sitemap_delta(entries, checkpoint)``
    Return only entries that are new or whose ``lastmod`` is strictly
    newer than the value stored in a previous checkpoint dict.

``checkpoint_from_entries(entries)``
    Produce a fresh checkpoint dict (url -> ISO string) from a list of
    processed entries.

No network calls; callers fetch XML and pass it as a string.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime

# XML namespace used in sitemap documents.
_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"

# Hard limit: URLs longer than this are discarded (spec recommends ≤2048).
_MAX_URL_LEN = 2048


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass
class SitemapEntry:
    """One URL record from a sitemap or sitemap index."""

    url: str
    lastmod: datetime | None = field(default=None)
    is_index: bool = field(default=False)


# ---------------------------------------------------------------------------
# ISO 8601 / W3C datetime parser (no third-party deps)
# ---------------------------------------------------------------------------

_DATE_FORMATS = (
    "%Y-%m-%dT%H:%M:%S%z",   # with timezone
    "%Y-%m-%dT%H:%M:%S",      # no timezone (treat as UTC)
    "%Y-%m-%d",               # date only
)


def _parse_lastmod(raw: str) -> datetime | None:
    """Parse a W3C/ISO 8601 date string; return None on any error."""
    if not raw:
        return None
    raw = raw.strip()
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(raw[:25], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# parse_sitemap
# ---------------------------------------------------------------------------


def _ns(tag: str) -> str:
    return f"{{{_NS}}}{tag}"


def parse_sitemap(xml_text: str) -> list[SitemapEntry]:
    """Parse a sitemap XML document into a list of :class:`SitemapEntry`.

    Handles both ``<urlset>`` (standard sitemap) and ``<sitemapindex>``
    (index pointing to child sitemaps).  On malformed XML returns an
    empty list (does not raise).  Entries with a missing or empty
    ``<loc>`` are silently dropped; URLs are truncated to 2 048 chars.
    """
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except ET.ParseError:
        return []

    # Strip namespace for tag comparison.
    local_tag = root.tag.split("}")[-1] if "}" in root.tag else root.tag

    if local_tag == "sitemapindex":
        return _parse_index(root)
    if local_tag == "urlset":
        return _parse_urlset(root)
    return []


def _parse_index(root: ET.Element) -> list[SitemapEntry]:
    entries: list[SitemapEntry] = []
    for sitemap_el in root:
        local = sitemap_el.tag.split("}")[-1] if "}" in sitemap_el.tag else sitemap_el.tag
        if local != "sitemap":
            continue
        loc = _child_text(sitemap_el, "loc")
        if not loc:
            continue
        loc = loc[:_MAX_URL_LEN]
        lastmod_raw = _child_text(sitemap_el, "lastmod")
        entries.append(
            SitemapEntry(
                url=loc,
                lastmod=_parse_lastmod(lastmod_raw),
                is_index=True,
            )
        )
    return entries


def _parse_urlset(root: ET.Element) -> list[SitemapEntry]:
    entries: list[SitemapEntry] = []
    for url_el in root:
        local = url_el.tag.split("}")[-1] if "}" in url_el.tag else url_el.tag
        if local != "url":
            continue
        loc = _child_text(url_el, "loc")
        if not loc:
            continue
        loc = loc[:_MAX_URL_LEN]
        lastmod_raw = _child_text(url_el, "lastmod")
        entries.append(
            SitemapEntry(
                url=loc,
                lastmod=_parse_lastmod(lastmod_raw),
                is_index=False,
            )
        )
    return entries


def _child_text(parent: ET.Element, local_name: str) -> str:
    """Return stripped text of the first child with the given local name."""
    for child in parent:
        child_local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if child_local == local_name:
            return (child.text or "").strip()
    return ""


# ---------------------------------------------------------------------------
# sitemap_delta
# ---------------------------------------------------------------------------


def sitemap_delta(
    entries: list[SitemapEntry],
    checkpoint: dict[str, str] | None,
) -> list[SitemapEntry]:
    """Return entries that are new or updated relative to *checkpoint*.

    Rules:
    - If *checkpoint* is None (first run), every entry is returned.
    - An entry is **new** if its URL is not in the checkpoint.
    - An entry is **updated** if its ``lastmod`` is strictly newer than
      the checkpoint's stored value for that URL.
    - If ``lastmod`` is None, the entry is treated as new (conservative:
      always fetch when we cannot compare dates).
    - Result is deterministically sorted by URL.
    """
    if checkpoint is None:
        return sorted(entries, key=lambda e: e.url)

    result: list[SitemapEntry] = []
    for entry in entries:
        if entry.url not in checkpoint:
            result.append(entry)
            continue
        if entry.lastmod is None:
            # Cannot compare; conservatively treat as new.
            result.append(entry)
            continue
        stored_raw = checkpoint[entry.url]
        if not stored_raw:
            # Stored value is empty string (was None when checkpointed).
            result.append(entry)
            continue
        stored_dt = _parse_lastmod(stored_raw)
        if stored_dt is None or entry.lastmod > stored_dt:
            result.append(entry)

    return sorted(result, key=lambda e: e.url)


# ---------------------------------------------------------------------------
# checkpoint_from_entries
# ---------------------------------------------------------------------------


def checkpoint_from_entries(entries: list[SitemapEntry]) -> dict[str, str]:
    """Build a checkpoint dict (url -> lastmod ISO string) from *entries*.

    If an entry's ``lastmod`` is None, it is stored as an empty string.
    Callers update their own checkpoint; this function has no side effects.
    """
    result: dict[str, str] = {}
    for entry in entries:
        if entry.lastmod is not None:
            result[entry.url] = entry.lastmod.isoformat()
        else:
            result[entry.url] = ""
    return result
