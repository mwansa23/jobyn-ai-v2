"""Shared closing-date parsing for the Zambia vacancy collectors.

Contract
--------
* ``parse_deadline_text(raw)`` parses a single candidate string that a
  labeled field or captured fragment produced.
* ``extract_deadline(text)`` searches free text but ONLY inside fragments
  that carry a closing-date trigger phrase, so unrelated dates elsewhere
  in a description are never mistaken for deadlines.
* Both return ``None`` when no reliable date is present.  Deadlines are
  never inferred or fabricated.
* Returned values are timezone-aware UTC ``datetime`` objects.  Because
  sources provide date-only values, the time component is normalized to
  23:59:59 UTC (end of day) so a stored deadline cannot expire
  prematurely during timezone conversion — matching the tz-aware storage
  (``DateTime(timezone=True)``) and the tz-aware comparisons in
  ``backend/ingestion/expiry.py``.

Supported phrasings (per Phase 7.5D pilot evidence):
- ``Closing Date : 15th November, 2026.``   (ordinal suffix + comma)
- ``not later than midnight CAT, 24th November 2026``
- ``Closing date: Monday 14th December 2026`` (weekday prefix + ordinal)
- ``deadline: 30 June 2025``, ISO, ``DD/MM/YYYY``, ``DD-MM-YYYY``,
  ``Month DD, YYYY`` / ``Month DD YYYY`` variants.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------

# Strip ordinal suffixes: 15th -> 15, 24th -> 24, 1st/2nd/3rd likewise.
_ORDINAL_RE = re.compile(r"\b(\d{1,2})(st|nd|rd|th)\b", re.IGNORECASE)

# Optional weekday prefix before a date.
_WEEKDAY_RE = re.compile(
    r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b[\s,]*",
    re.IGNORECASE,
)

# Trailing sentence punctuation and stray separators around candidates.
_EDGE_STRIP = " \t\r\n,;:.-–—"

_DAY_TOKEN_RE = re.compile(r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\b")
_MONTH_DAY_RE = re.compile(r"\b[A-Za-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s+\d{4}\b")
_ISO_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_SLASH_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")
_DASH_RE = re.compile(r"\b\d{1,2}-\d{1,2}-\d{4}\b")

_DAY_FORMATS = (
    "%d %B %Y",
    "%d %b %Y",
    "%B %d %Y",
    "%b %d %Y",
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
)

# Closing-date trigger phrases.  A fragment is only considered when one of
# these labels/phrases precedes it (case-insensitive, colon optional and
# possibly spaced as ``Closing Date :``).
_TRIGGER_RE = re.compile(
    r"(?:closing\s+date|application\s+deadline|deadline|apply\s+by|"
    r"submit\s+(?:by|before)|applications?\s+(?:by|before)|not\s+later\s+than)",
    re.IGNORECASE,
)
# Capture up to 72 chars after the trigger — enough for weekday + date.
_FRAGMENT_WINDOW_RE = re.compile(
    r"(?:closing\s+date|application\s+deadline|deadline|apply\s+by|"
    r"submit\s+(?:by|before)|applications?\s+(?:by|before)|not\s+later\s+than)"
    r"[\s:–—-]{0,6}([^.;\n]{0,72})",
    re.IGNORECASE,
)


def _normalise_candidate(raw: str) -> str:
    """Strip ordinals, weekday prefixes, commas and edge punctuation."""
    text = raw.strip(_EDGE_STRIP)
    text = _ORDINAL_RE.sub(r"\1", text)
    text = _WEEKDAY_RE.sub(" ", text)
    text = text.replace(",", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _end_of_day_utc(dt: datetime) -> datetime:
    """Return the tz-aware UTC datetime at 23:59:59 on the parsed date."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.replace(hour=23, minute=59, second=59, microsecond=0)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse_deadline_text(raw: str) -> datetime | None:
    """Parse one candidate deadline string; ``None`` when unreliable.

    Accepts ordinal suffixes, optional weekday prefixes, optional commas
    before years, ``DD Month YYYY`` / ``Month DD(,) YYYY`` / ISO /
    ``DD/MM/YYYY`` / ``DD-MM-YYYY`` forms.  Date-only results are
    normalised to end-of-day UTC.
    """
    if not raw or not raw.strip():
        return None

    text = _normalise_candidate(raw)

    # Extract the first plausible date token from the normalised fragment.
    candidates: list[str] = []
    for regex in (_DAY_TOKEN_RE, _MONTH_DAY_RE, _ISO_RE, _SLASH_RE, _DASH_RE):
        match = regex.search(text)
        if match:
            token = match.group(0)
            if token not in candidates:
                candidates.append(token)

    for token in candidates:
        for fmt in _DAY_FORMATS:
            try:
                return _end_of_day_utc(datetime.strptime(token, fmt))
            except ValueError:
                continue
    return None


def extract_deadline(text: str) -> datetime | None:
    """Find a closing date inside free text, trigger-phrase scoped.

    Only fragments that follow a closing-date trigger phrase are parsed;
    unrelated dates elsewhere in the description are ignored.  Returns
    ``None`` when no reliable closing date is present.
    """
    if not text:
        return None
    if not _TRIGGER_RE.search(text):
        return None
    for match in _FRAGMENT_WINDOW_RE.finditer(text):
        candidate = match.group(1)
        parsed = parse_deadline_text(candidate)
        if parsed is not None:
            return parsed
    return None
