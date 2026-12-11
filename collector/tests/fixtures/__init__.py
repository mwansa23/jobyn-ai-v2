"""Shared test fixtures: synthetic records, realistic API payloads, and
XML file helpers.

The XML sitemap fixtures live as .xml files in this directory; use
``pathlib.Path(__file__).parent / "sitemap_*.xml"`` to load them.
"""

from __future__ import annotations

from typing import Any


def reliefweb_item(item_id: int, **overrides: Any) -> dict[str, Any]:
    """A realistic ReliefWeb /v1/jobs item (mirrors the documented shape)."""
    fields: dict[str, Any] = {
        "title": "Programme Coordinator",
        "source": [
            {
                "id": 1684,
                "name": "Concern Worldwide",
                "shortname": "Concern",
                "longname": "Concern Worldwide",
                "type": "organization",
            }
        ],
        "country": [{"id": 271, "name": "Zambia", "iso3": "zmb"}],
        "city": "Lusaka",
        "theme": [{"name": "Health"}],
        "type": [{"id": 3, "name": "Job"}],
        "date": {
            "created": "2025-06-10T09:15:00+00:00",
            "changed": "2025-06-11T08:00:00+00:00",
        },
        "body": "<p>Manage the <b>Zambia</b> programme.</p><p>Apply early.</p>",
        "how_to_apply": 'Send CV to <a href="https://example.org/apply">apply</a>',
        "url": "https://reliefweb.int/node/12345",
        "job_closing_date": "2025-07-01",
        "career_categories": [{"name": "Programme Management"}],
    }
    fields.update(overrides.pop("fields", {}))
    item: dict[str, Any] = {"id": item_id, "score": 1.0, "fields": fields}
    item.update(overrides)
    return item


def reliefweb_page(items: list[dict[str, Any]], total: int) -> dict[str, Any]:
    return {
        "count": len(items),
        "totalCount": total,
        "data": items,
        "took": 12,
    }


def un_careers_rss(items: list[dict[str, str]]) -> str:
    """Render an RSS 2.0 feed like careers.un.org's."""
    body = []
    for item in items:
        body.append(
            f"""<item>
<title>{item['title']}</title>
<link>{item['link']}</link>
<guid>{item['guid']}</guid>
<description><![CDATA[{item['description']}]]></description>
<pubDate>{item['pubDate']}</pubDate>
<category>Jobs</category>
</item>"""
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<rss version=\"2.0\"><channel><title>UN Careers</title>"
        "<link>https://careers.un.org</link>"
        "<description>UN job openings</description>"
        + "".join(body)
        + "</channel></rss>"
    )
