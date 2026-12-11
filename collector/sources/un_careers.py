"""UN Careers source — official RSS feed (no authentication).

DISABLED BY DEFAULT (Phase 0): the feed at the URL below currently
returns HTTP 403 to all tested user agents, and no alternate official
interface exists (careers.un.org fronts Inspira, an authenticated
applicant portal that must not be scraped). Re-enable by setting
UN_CAREERS_ENABLED=true if the feed returns; the adapter, parser and
tests are preserved unchanged for that purpose.

Feed: https://careers.un.org/lbw/home.aspx?viewtype=rss&lang=en-US

This is the same permitted structured interface the backend
``un_careers`` connector uses (verified there).  UN Careers exposes no
search-parameter form of the feed, so the feed is fetched in full
(one request) and Zambia duty stations are verified per record during
normalization (``normalize.normalize_un_careers`` drops every item
whose title/description/duty station does not indicate Zambia,
Lusaka, or another Zambian city).

If UN Careers ever withdraws this feed, this source should be reduced
to a disabled stub rather than scraping the HTML portal.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

import httpx

from collector.client import request_json
from collector.config import CollectorConfig
from collector.normalize import UN_CAREERS_ATTRIBUTION

RSS_URL = "https://careers.un.org/lbw/home.aspx?viewtype=rss&lang=en-US"


class UNCareersSource:
    """Fetch the official UN Careers RSS feed (latest openings)."""

    @property
    def name(self) -> str:
        return "un_careers"

    @property
    def attribution(self) -> str:
        return UN_CAREERS_ATTRIBUTION

    def is_enabled(self, config: CollectorConfig) -> bool:
        return config.is_source_enabled("un_careers")

    def fetch(
        self, client: httpx.Client, config: CollectorConfig
    ) -> list[dict[str, Any]]:
        """Return RSS item dicts (title/link/guid/description/pubDate)."""
        response = request_json(
            client,
            "GET",
            RSS_URL,
            max_retries=config.max_retries,
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"UN Careers feed error (HTTP {response.status_code})"
            )
        return parse_rss(response.text)


def parse_rss(xml_text: str) -> list[dict[str, Any]]:
    """Parse RSS 2.0 XML into item dicts (stdlib only)."""
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except ET.ParseError as exc:
        raise RuntimeError(f"UN Careers RSS parse error: {exc}") from exc

    channel = root.find("channel")
    if channel is None:
        return []

    items: list[dict[str, Any]] = []
    for item_el in channel.findall("item"):
        items.append(
            {
                "title": _el_text(item_el, "title"),
                "link": _el_text(item_el, "link"),
                "guid": _el_text(item_el, "guid"),
                "description": _el_text(item_el, "description"),
                "pubDate": _el_text(item_el, "pubDate"),
                "category": _el_text(item_el, "category"),
            }
        )
    return items


def _el_text(parent: ET.Element, tag: str) -> str:
    el = parent.find(tag)
    return (el.text or "").strip() if el is not None else ""
