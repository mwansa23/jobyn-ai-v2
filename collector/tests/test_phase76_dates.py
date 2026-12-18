"""Phase 7.6B (P1) — shared closing-date parser tests.

Fixture phrasings come verbatim from the Phase 7.5D pilot pages.  No
network access; pure parser unit tests.
"""

from __future__ import annotations

from datetime import UTC, datetime

from collector.dates import extract_deadline, parse_deadline_text
from collector.sources.foshizo import _parse_deadline_from_text as foshizo_extract
from collector.sources.gozambiajobs import (
    _parse_deadline_from_text as gzj_extract,
)
from collector.sources.jobweb import _parse_deadline_from_text as jobweb_extract


def _assert_utc_end_of_day(value: datetime, year: int, month: int, day: int) -> None:
    assert value is not None
    assert value.tzinfo is not None
    assert (value.year, value.month, value.day) == (year, month, day)
    assert (value.hour, value.minute, value.second) == (23, 59, 59)
    assert value.utcoffset().total_seconds() == 0


# --------------------------------------------------------------------------- #
# Pilot regression phrasings (Phase 7.5D)                                    #
# --------------------------------------------------------------------------- #


def test_jobweb_pilot_phrase_with_ordinal_and_comma():
    text = (
        "Applicants should submit CVs via the portal. "
        "Closing Date : 15th November, 2026. Late applications are rejected."
    )
    parsed = jobweb_extract(text)
    _assert_utc_end_of_day(parsed, 2026, 11, 15)


def test_foshizo_pilot_phrase_not_later_than():
    text = (
        "Suitably qualified candidates should submit applications not later than "
        "midnight CAT, 24th November 2026. Applications received later shall "
        "not be considered."
    )
    parsed = foshizo_extract(text)
    _assert_utc_end_of_day(parsed, 2026, 11, 24)


def test_gozambiajobs_pilot_phrase_weekday_and_ordinal():
    text = (
        "Send a cover letter and CV quoting the reference. "
        "Closing date: Monday 14th December 2026 All applications are treated "
        "in strict confidence."
    )
    parsed = gzj_extract(text)
    _assert_utc_end_of_day(parsed, 2026, 12, 14)


# --------------------------------------------------------------------------- #
# Previously supported formats remain working                                  #
# --------------------------------------------------------------------------- #


def test_existing_labeled_formats_parse():
    assert parse_deadline_text("31 January 2027") is not None
    assert parse_deadline_text("31 Jan 2027") is not None
    assert parse_deadline_text("2027-01-31") is not None
    assert parse_deadline_text("31/01/2027") is not None
    assert parse_deadline_text("31-01-2027") is not None
    assert parse_deadline_text("Deadline: 30 June 2025") is not None


def test_extract_supports_plain_deadline_label():
    parsed = extract_deadline(
        "Role overview text. deadline: 30 June 2025 Applications close then."
    )
    assert parsed is not None
    assert (parsed.year, parsed.month, parsed.day) == (2025, 6, 30)


def test_month_day_comma_year_variant():
    parsed = parse_deadline_text("November 15, 2026")
    assert parsed is not None
    assert (parsed.year, parsed.month, parsed.day) == (2026, 11, 15)


# --------------------------------------------------------------------------- #
# Negatives: nothing fabricated                                               #
# --------------------------------------------------------------------------- #


def test_missing_date_returns_none():
    assert parse_deadline_text("") is None
    assert parse_deadline_text("   ") is None
    assert extract_deadline("") is None
    assert extract_deadline("No closing information anywhere in this text.") is None


def test_invalid_date_strings_return_none():
    assert parse_deadline_text("soon") is None
    assert parse_deadline_text("Closing date: soon") is None
    assert parse_deadline_text("99 Zulu 9999") is None


def test_unrelated_dates_without_trigger_are_ignored():
    text = (
        "The company was founded on 3rd March 2001 and the AGM was held on "
        "5th June 2026. This paragraph contains no closing instruction."
    )
    assert extract_deadline(text) is None


def test_fabrication_guard_two_digit_year_not_parsed():
    # 2-digit years are deliberately unsupported to avoid inventing dates.
    assert parse_deadline_text("15th November 26") is None
