"""Normalize tests: ReliefWeb/UN Careers mapping, Zambia filter, truncation."""

from __future__ import annotations

from collector import models
from collector.normalize import (
    html_to_text,
    normalize_reliefweb,
    normalize_un_careers,
    truncate,
)
from collector.tests.fixtures import reliefweb_item, un_careers_rss
from collector.sources.un_careers import parse_rss


# ---------------------------------------------------------------------------
# ReliefWeb mapping
# ---------------------------------------------------------------------------

class TestReliefWebMapping:
    def test_maps_documented_fields(self):
        job = normalize_reliefweb(reliefweb_item(4008435))
        assert job is not None
        assert job.title == "Programme Coordinator"
        assert job.company == "Concern"
        assert job.external_id == "reliefweb-4008435"
        assert job.source_name == "reliefweb"
        assert job.application_url == "https://example.org/apply"
        assert job.source_url == "https://reliefweb.int/node/12345"
        assert job.location == "Lusaka"
        assert job.country == "Zambia"
        assert job.city == "Lusaka"
        assert "Zambia programme" in job.description
        assert "Apply early" in job.description
        assert "https://example.org/apply" in job.requirements
        assert str(job.date_posted) == "2025-06-10 09:15:00+00:00"
        assert str(job.deadline) == "2025-07-01 00:00:00+00:00"

    def test_falls_back_to_source_url_when_no_apply_link(self):
        item = reliefweb_item(1, fields={"how_to_apply": ""})
        job = normalize_reliefweb(item)
        assert job is not None
        assert job.application_url == "https://reliefweb.int/node/12345"

    def test_missing_id_dropped(self):
        item = reliefweb_item(0)
        del item["id"]
        item["fields"].pop("id", None)
        assert normalize_reliefweb(item) is None

    def test_missing_title_dropped(self):
        item = reliefweb_item(1, fields={"title": ""})
        assert normalize_reliefweb(item) is None

    def test_falls_back_to_unknown_company(self):
        item = reliefweb_item(1, fields={"source": []})
        job = normalize_reliefweb(item)
        assert job is not None
        assert job.company == "Unknown Organisation"


# ---------------------------------------------------------------------------
# Zambia post-filter
# ---------------------------------------------------------------------------

class TestZambiaFilter:
    def test_zambia_kept(self):
        job = normalize_reliefweb(reliefweb_item(1))
        assert job is not None

    def test_non_zambia_country_dropped(self):
        item = reliefweb_item(
            2,
            fields={
                "country": [{"name": "Kenya"}],
                "city": "Nairobi",
                "title": "Regional Officer (Nairobi)",
            },
        )
        assert normalize_reliefweb(item) is None

    def test_no_country_at_all_dropped(self):
        item = reliefweb_item(3, fields={"country": [], "city": ""})
        assert normalize_reliefweb(item) is None

    def test_zambia_marker_in_title_kept(self):
        item = reliefweb_item(
            4, fields={"country": [], "city": "", "title": "Head of Office, Zambia"
        }
        )
        job = normalize_reliefweb(item)
        assert job is not None
        assert job.country == ""


# ---------------------------------------------------------------------------
# Truncation
# ---------------------------------------------------------------------------

class TestTruncation:
    def test_truncate_respects_limit(self):
        assert truncate("abcdef", 3) == "abc"
        assert truncate("abc", 10) == "abc"
        assert truncate(None, 10) == ""

    def test_title_truncated_to_500(self):
        item = reliefweb_item(5, fields={"title": "A" * 600})
        job = normalize_reliefweb(item)
        assert job is not None
        assert len(job.title) == models.MAX_TITLE

    def test_description_truncated_to_100k(self):
        item = reliefweb_item(6, fields={"body": "<p>x</p>" * 60000})
        job = normalize_reliefweb(item)
        assert job is not None
        assert len(job.description) <= models.MAX_DESCRIPTION
        assert len(job.description) >= 1000

    def test_company_truncated_to_500(self):
        item = reliefweb_item(
            7,
            fields={"source": [{"longname": "Org " + "N" * 700}]},
        )
        job = normalize_reliefweb(item)
        assert job is not None
        assert len(job.company) == models.MAX_COMPANY


# ---------------------------------------------------------------------------
# UN Careers mapping + Zambia duty-station filter
# ---------------------------------------------------------------------------

ZAMBIA_ITEM = {
    "title": "Programme Management Officer, Lusaka (P-3) (T)",
    "link": "https://careers.un.org/lbw/jobdetail.aspx?id=200001",
    "guid": "https://careers.un.org/lbw/jobdetail.aspx?id=200001",
    "description": (
        "<p>This position is located in the Office in Lusaka, Zambia. "
        "Duty Station: Lusaka, Zambia. Deadline: 15 August 2025.</p>"
    ),
    "pubDate": "Wed, 25 Jun 2025 10:00:00 +0000",
}

Nairobi_ITEM = {
    "title": "Programme Management Officer, Nairobi (P-3)",
    "link": "https://careers.un.org/lbw/jobdetail.aspx?id=200002",
    "guid": "https://careers.un.org/lbw/jobdetail.aspx?id=200002",
    "description": "<p>Duty Station: Nairobi, Kenya.</p>",
    "pubDate": "Wed, 25 Jun 2025 10:00:00 +0000",
}


class TestUNCareersMapping:
    def test_rss_parsing(self):
        xml = un_careers_rss([ZAMBIA_ITEM, Nairobi_ITEM])
        items = parse_rss(xml)
        assert len(items) == 2
        assert items[0]["title"].startswith("Programme Management Officer")

    def test_zambia_item_mapped(self):
        job = normalize_un_careers(dict(ZAMBIA_ITEM))
        assert job is not None
        assert job.source_name == "un_careers"
        assert job.external_id == "un_careers-" + ZAMBIA_ITEM["guid"]
        assert job.application_url == ZAMBIA_ITEM["link"]
        assert job.country == "Zambia"
        assert "Lusaka" in job.location
        assert job.company == "United Nations"
        assert "Lusaka, Zambia" in job.description
        assert job.date_posted is not None
        assert job.deadline is not None
        assert str(job.deadline).startswith("2025-08-15")

    def test_non_zambia_item_dropped(self):
        assert normalize_un_careers(dict(Nairobi_ITEM)) is None

    def test_remote_item_without_zambia_reference_dropped(self):
        item = dict(
            ZAMBIA_ITEM,
            title="Programme Officer (Remote)",
            description="<p>Remote position, worldwide.</p>",
        )
        assert normalize_un_careers(item) is None


# ---------------------------------------------------------------------------
# html_to_text
# ---------------------------------------------------------------------------

def test_html_to_text_strips_tags_and_entities():
    assert html_to_text("<p>A &amp; B</p><p>C</p>") == "A & B C"
    assert html_to_text("") == ""
