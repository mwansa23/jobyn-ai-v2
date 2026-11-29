"""Regression tests for advisory-mode export (is_valid=False no longer blocks).

Covers the 6 required test cases from the advisory-mode task:

1. test_export_allowed_with_unsupported_claims
2. test_export_still_blocked_on_skipped
3. test_export_still_blocked_on_malformed
4. test_export_still_blocked_on_missing_is_valid
5. test_export_still_blocked_on_bypass
6. test_export_allowed_with_warnings_only
"""

from __future__ import annotations

import datetime
import uuid
from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock

import fastapi
import pytest

from backend.api.routes.tailoring import (
    _check_export_allowed,
    _VALIDATION_ENFORCEMENT_DATE,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_cv(content: dict[str, Any], created_at: datetime.datetime | None = None) -> MagicMock:
    """Return a MagicMock that looks like a TailoredCV row."""
    cv = MagicMock()
    cv.id = uuid.uuid4()
    cv.content = deepcopy(content)
    cv.user_id = uuid.uuid4()
    # Default: after the enforcement cutoff so that "no validation" triggers a block.
    cv.created_at = created_at or datetime.datetime(
        2026, 11, 20, tzinfo=datetime.timezone.utc
    )
    cv.version_number = 1
    return cv


_VALID_VALIDATION_BASE: dict[str, Any] = {
    "is_valid": True,
    "skipped": False,
    "unsupported_claims": [],
    "warnings": [],
    "findings": [],
    "validation_summary": "All claims supported.",
}


# ---------------------------------------------------------------------------
# Test 1: is_valid=False must NOT raise (advisory mode)
# ---------------------------------------------------------------------------

class TestExportAllowedWithUnsupportedClaims:
    """Key regression: a CV with is_valid=False, unsupported_claims populated,
    skipped=False must be downloadable in advisory mode."""

    def test_export_allowed_with_unsupported_claims(self) -> None:
        cv = _mock_cv({
            "validation": {
                "is_valid": False,
                "skipped": False,
                "unsupported_claims": [
                    {
                        "section": "Professional Summary",
                        "section_index": 0,
                        "claim": "Summary claim: 'Coordinating staff transport'",
                        "classification": "unsupported",
                        "detail": "No evidence of staff transport coordination.",
                    }
                ],
                "warnings": [],
                "findings": [],
                "validation_summary": "1 unsupported claim(s) detected.",
            }
        })
        # Must NOT raise — advisory mode allows export.
        _check_export_allowed(cv)

    def test_export_allowed_with_multiple_unsupported_claims(self) -> None:
        """Six unsupported claims must still allow export."""
        claims = [
            "Summary claim: 'Coordinating staff transport'",
            "Summary claim: 'Maintaining attendance records'",
            "Summary claim: 'Supporting employee onboarding processes'",
            "Summary claim: 'Airtime purchases'",
            "Summary claim: 'Staff welfare funds'",
            "Experience claim: 'Led marketing campaigns'",
        ]
        cv = _mock_cv({
            "validation": {
                "is_valid": False,
                "skipped": False,
                "unsupported_claims": [
                    {
                        "section": "Summary",
                        "section_index": 0,
                        "claim": c,
                        "classification": "unsupported",
                        "detail": "No evidence.",
                    }
                    for c in claims
                ],
                "warnings": [],
                "findings": [],
                "validation_summary": "6 unsupported claim(s) detected.",
            }
        })
        # Must NOT raise.
        _check_export_allowed(cv)


# ---------------------------------------------------------------------------
# Test 2: skipped=True must still block
# ---------------------------------------------------------------------------

class TestExportStillBlockedOnSkipped:
    """skipped=True means validation was interrupted; content is unverified.
    Export must still be blocked with HTTP 422."""

    def test_export_still_blocked_on_skipped(self) -> None:
        cv = _mock_cv({
            "validation": {
                "is_valid": False,
                "skipped": True,
                "unsupported_claims": [],
                "warnings": [],
                "findings": [],
                "validation_summary": "",
            }
        })
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_skipped_true_is_valid_true_still_blocked(self) -> None:
        """Even if is_valid=True, skipped=True must block (structural guard)."""
        cv = _mock_cv({
            "validation": {
                "is_valid": True,
                "skipped": True,
                "unsupported_claims": [],
                "warnings": [],
                "findings": [],
                "validation_summary": "",
            }
        })
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422


# ---------------------------------------------------------------------------
# Test 3: malformed validation dict must still block
# ---------------------------------------------------------------------------

class TestExportStillBlockedOnMalformed:
    """A non-dict validation value must trigger HTTP 422."""

    def test_export_still_blocked_on_malformed_string(self) -> None:
        cv = _mock_cv({"validation": "some string, not a dict"})
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_export_still_blocked_on_malformed_list(self) -> None:
        cv = _mock_cv({"validation": [{"is_valid": True}]})
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_export_still_blocked_on_malformed_integer(self) -> None:
        cv = _mock_cv({"validation": 1})
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422


# ---------------------------------------------------------------------------
# Test 4: missing is_valid field must still block
# ---------------------------------------------------------------------------

class TestExportStillBlockedOnMissingIsValid:
    """A validation dict that lacks is_valid (or has a non-bool value) must
    block with HTTP 422."""

    def test_export_still_blocked_on_missing_is_valid(self) -> None:
        cv = _mock_cv({
            "validation": {
                # is_valid intentionally omitted
                "skipped": False,
                "unsupported_claims": [],
                "warnings": [],
            }
        })
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_export_still_blocked_on_non_bool_is_valid(self) -> None:
        cv = _mock_cv({
            "validation": {
                "is_valid": "true",  # string, not bool
                "skipped": False,
                "unsupported_claims": [],
                "warnings": [],
            }
        })
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_export_still_blocked_on_missing_unsupported_claims(self) -> None:
        """unsupported_claims missing → HTTP 422."""
        cv = _mock_cv({
            "validation": {
                "is_valid": True,
                "skipped": False,
                # unsupported_claims intentionally omitted
                "warnings": [],
            }
        })
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_export_still_blocked_on_missing_warnings(self) -> None:
        """warnings missing → HTTP 422."""
        cv = _mock_cv({
            "validation": {
                "is_valid": True,
                "skipped": False,
                "unsupported_claims": [],
                # warnings intentionally omitted
            }
        })
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422


# ---------------------------------------------------------------------------
# Test 5: bypass guard — no validation, post-enforcement → still blocks
# ---------------------------------------------------------------------------

class TestExportStillBlockedOnBypass:
    """A CV created after the enforcement cutoff with no validation record
    must be blocked with HTTP 422 (pipeline bypass)."""

    def test_export_still_blocked_on_bypass(self) -> None:
        # created_at is exactly at the enforcement cutoff (on/after → block).
        at_cutoff = _VALIDATION_ENFORCEMENT_DATE
        cv = _mock_cv({"sections": []}, created_at=at_cutoff)
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_export_still_blocked_on_bypass_one_second_after(self) -> None:
        after_cutoff = _VALIDATION_ENFORCEMENT_DATE + datetime.timedelta(seconds=1)
        cv = _mock_cv({"sections": []}, created_at=after_cutoff)
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_legacy_row_before_cutoff_still_allowed(self) -> None:
        """A row created before the enforcement cutoff with no validation must
        be allowed (backward-compatible legacy path)."""
        before_cutoff = _VALIDATION_ENFORCEMENT_DATE - datetime.timedelta(seconds=1)
        cv = _mock_cv({"sections": []}, created_at=before_cutoff)
        # Must NOT raise.
        _check_export_allowed(cv)


# ---------------------------------------------------------------------------
# Test 6: is_valid=True with warnings — must allow (regression guard)
# ---------------------------------------------------------------------------

class TestExportAllowedWithWarningsOnly:
    """is_valid=True with warnings in the warnings list must allow export.
    This was always the case; this test is a regression guard."""

    def test_export_allowed_with_warnings_only(self) -> None:
        cv = _mock_cv({
            "validation": {
                "is_valid": True,
                "skipped": False,
                "unsupported_claims": [],
                "warnings": [
                    {
                        "section": "Experience",
                        "claim": "Employer: 'React Digital Consulting'",
                        "detail": "Employer attribution may need confirmation.",
                    }
                ],
                "findings": [],
                "validation_summary": "1 warning(s). No unsupported claims.",
            }
        })
        # Must NOT raise.
        _check_export_allowed(cv)

    def test_export_allowed_clean_no_warnings(self) -> None:
        cv = _mock_cv({"validation": deepcopy(_VALID_VALIDATION_BASE)})
        _check_export_allowed(cv)
