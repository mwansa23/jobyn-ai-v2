"""Tests for collector.sitemap: parsing, delta, and checkpoint utilities."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from collector.sitemap import (
    SitemapEntry,
    checkpoint_from_entries,
    parse_sitemap,
    sitemap_delta,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# parse_sitemap — standard sitemap
# ---------------------------------------------------------------------------


class TestParseStandard:
    def test_returns_three_entries(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        assert len(entries) == 3

    def test_urls_extracted(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        urls = [e.url for e in entries]
        assert "https://example.org/jobs/1" in urls
        assert "https://example.org/jobs/2" in urls
        assert "https://example.org/jobs/3" in urls

    def test_lastmod_datetime_aware(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        by_url = {e.url: e for e in entries}
        dt = by_url["https://example.org/jobs/1"].lastmod
        assert dt is not None
        assert dt.tzinfo is not None
        assert dt == datetime(2025, 6, 1, 10, 0, 0, tzinfo=UTC)

    def test_date_only_lastmod(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        by_url = {e.url: e for e in entries}
        dt = by_url["https://example.org/jobs/3"].lastmod
        assert dt is not None
        assert dt.year == 2025 and dt.month == 6 and dt.day == 20

    def test_is_index_false(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        assert all(not e.is_index for e in entries)


# ---------------------------------------------------------------------------
# parse_sitemap — sitemap index
# ---------------------------------------------------------------------------


class TestParseIndex:
    def test_returns_two_entries(self):
        entries = parse_sitemap(_load("sitemap_index.xml"))
        assert len(entries) == 2

    def test_is_index_true(self):
        entries = parse_sitemap(_load("sitemap_index.xml"))
        assert all(e.is_index for e in entries)

    def test_child_sitemap_urls(self):
        entries = parse_sitemap(_load("sitemap_index.xml"))
        urls = [e.url for e in entries]
        assert "https://example.org/sitemap-jobs-2025-06.xml" in urls

    def test_lastmod_parsed(self):
        entries = parse_sitemap(_load("sitemap_index.xml"))
        by_url = {e.url: e for e in entries}
        dt = by_url["https://example.org/sitemap-jobs-2025-06.xml"].lastmod
        assert dt is not None


# ---------------------------------------------------------------------------
# parse_sitemap — nested (child sitemap treated as standard urlset)
# ---------------------------------------------------------------------------


class TestParseNested:
    def test_nested_sitemap_as_urlset(self):
        entries = parse_sitemap(_load("sitemap_nested.xml"))
        assert len(entries) == 2
        assert not entries[0].is_index

    def test_lastmod_values(self):
        entries = parse_sitemap(_load("sitemap_nested.xml"))
        dates = sorted(e.lastmod for e in entries if e.lastmod is not None)
        assert len(dates) == 2


# ---------------------------------------------------------------------------
# parse_sitemap — missing lastmod
# ---------------------------------------------------------------------------


class TestParseMissingLastmod:
    def test_entries_still_returned(self):
        entries = parse_sitemap(_load("sitemap_missing_lastmod.xml"))
        assert len(entries) == 3

    def test_missing_lastmod_is_none(self):
        entries = parse_sitemap(_load("sitemap_missing_lastmod.xml"))
        by_url = {e.url: e for e in entries}
        assert by_url["https://example.org/jobs/no-date-1"].lastmod is None

    def test_empty_lastmod_is_none(self):
        entries = parse_sitemap(_load("sitemap_missing_lastmod.xml"))
        by_url = {e.url: e for e in entries}
        assert by_url["https://example.org/jobs/no-date-2"].lastmod is None

    def test_valid_lastmod_still_parsed(self):
        entries = parse_sitemap(_load("sitemap_missing_lastmod.xml"))
        by_url = {e.url: e for e in entries}
        assert by_url["https://example.org/jobs/has-date"].lastmod is not None


# ---------------------------------------------------------------------------
# parse_sitemap — invalid dates
# ---------------------------------------------------------------------------


class TestParseInvalidDate:
    def test_invalid_date_becomes_none(self):
        entries = parse_sitemap(_load("sitemap_invalid_date.xml"))
        by_url = {e.url: e for e in entries}
        assert by_url["https://example.org/jobs/bad-date-1"].lastmod is None
        assert by_url["https://example.org/jobs/bad-date-2"].lastmod is None

    def test_valid_entry_still_parsed(self):
        entries = parse_sitemap(_load("sitemap_invalid_date.xml"))
        by_url = {e.url: e for e in entries}
        assert by_url["https://example.org/jobs/valid"].lastmod is not None

    def test_all_entries_returned_despite_bad_dates(self):
        entries = parse_sitemap(_load("sitemap_invalid_date.xml"))
        assert len(entries) == 3


# ---------------------------------------------------------------------------
# parse_sitemap — malformed XML
# ---------------------------------------------------------------------------


class TestParseMalformed:
    def test_malformed_returns_empty(self):
        entries = parse_sitemap(_load("sitemap_malformed.xml"))
        assert entries == []

    def test_empty_string_returns_empty(self):
        assert parse_sitemap("") == []

    def test_whitespace_only_returns_empty(self):
        assert parse_sitemap("   \n  ") == []

    def test_non_sitemap_xml_returns_empty(self):
        assert parse_sitemap("<rss><channel/></rss>") == []


# ---------------------------------------------------------------------------
# sitemap_delta
# ---------------------------------------------------------------------------


class TestSitemapDelta:
    def _entries(self):
        return parse_sitemap(_load("sitemap_new_and_updated.xml"))

    def test_none_checkpoint_returns_all(self):
        entries = self._entries()
        result = sitemap_delta(entries, None)
        assert len(result) == len(entries)

    def test_none_checkpoint_sorted_by_url(self):
        entries = self._entries()
        result = sitemap_delta(entries, None)
        urls = [e.url for e in result]
        assert urls == sorted(urls)

    def test_unchanged_entry_excluded(self):
        entries = self._entries()
        checkpoint = {
            "https://example.org/jobs/existing-unchanged": "2025-05-01T00:00:00+00:00",
            "https://example.org/jobs/existing-updated": "2025-06-01T00:00:00+00:00",
        }
        result = sitemap_delta(entries, checkpoint)
        result_urls = [e.url for e in result]
        assert "https://example.org/jobs/existing-unchanged" not in result_urls

    def test_updated_entry_included(self):
        entries = self._entries()
        checkpoint = {
            "https://example.org/jobs/existing-unchanged": "2025-05-01T00:00:00+00:00",
            "https://example.org/jobs/existing-updated": "2025-06-01T00:00:00+00:00",
        }
        result = sitemap_delta(entries, checkpoint)
        result_urls = [e.url for e in result]
        assert "https://example.org/jobs/existing-updated" in result_urls

    def test_new_entry_included(self):
        entries = self._entries()
        checkpoint = {
            "https://example.org/jobs/existing-unchanged": "2025-05-01T00:00:00+00:00",
            "https://example.org/jobs/existing-updated": "2025-06-01T00:00:00+00:00",
        }
        result = sitemap_delta(entries, checkpoint)
        result_urls = [e.url for e in result]
        assert "https://example.org/jobs/brand-new" in result_urls

    def test_result_sorted_by_url(self):
        entries = self._entries()
        result = sitemap_delta(entries, {})
        urls = [e.url for e in result]
        assert urls == sorted(urls)

    def test_no_changes_returns_empty(self):
        entries = parse_sitemap(_load("sitemap_unchanged.xml"))
        checkpoint = {
            "https://example.org/jobs/old-1": "2025-05-01T00:00:00+00:00",
            "https://example.org/jobs/old-2": "2025-05-15T00:00:00+00:00",
        }
        result = sitemap_delta(entries, checkpoint)
        assert result == []

    def test_none_lastmod_treated_as_new(self):
        entries = [SitemapEntry(url="https://example.org/x", lastmod=None)]
        checkpoint = {"https://example.org/x": "2025-05-01T00:00:00+00:00"}
        result = sitemap_delta(entries, checkpoint)
        assert len(result) == 1

    def test_empty_checkpoint_string_treated_as_new(self):
        entries = [
            SitemapEntry(
                url="https://example.org/y",
                lastmod=datetime(2025, 6, 1, tzinfo=UTC),
            )
        ]
        checkpoint = {"https://example.org/y": ""}
        result = sitemap_delta(entries, checkpoint)
        assert len(result) == 1

    def test_same_date_not_updated(self):
        entries = [
            SitemapEntry(
                url="https://example.org/same",
                lastmod=datetime(2025, 5, 1, tzinfo=UTC),
            )
        ]
        checkpoint = {"https://example.org/same": "2025-05-01T00:00:00+00:00"}
        result = sitemap_delta(entries, checkpoint)
        assert result == []


# ---------------------------------------------------------------------------
# checkpoint_from_entries
# ---------------------------------------------------------------------------


class TestCheckpointFromEntries:
    def test_url_keys(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        cp = checkpoint_from_entries(entries)
        assert "https://example.org/jobs/1" in cp

    def test_lastmod_stored_as_iso(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        cp = checkpoint_from_entries(entries)
        val = cp["https://example.org/jobs/1"]
        # Should parse back as a datetime
        dt = datetime.fromisoformat(val)
        assert dt is not None

    def test_none_lastmod_stored_as_empty_string(self):
        entries = [SitemapEntry(url="https://example.org/no-date", lastmod=None)]
        cp = checkpoint_from_entries(entries)
        assert cp["https://example.org/no-date"] == ""

    def test_all_entries_in_checkpoint(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        cp = checkpoint_from_entries(entries)
        assert len(cp) == len(entries)

    def test_no_side_effects_on_input(self):
        entries = parse_sitemap(_load("sitemap_standard.xml"))
        original_count = len(entries)
        checkpoint_from_entries(entries)
        assert len(entries) == original_count
