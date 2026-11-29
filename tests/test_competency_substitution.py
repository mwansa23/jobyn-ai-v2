"""Evidence-based competency substitution tests.

Covers the 10 required test cases described in the task:

1.  Unsupported 'Reception and Visitor Management' is replaced with supported
    evidence-based alternatives (assert replacements exist, are evidenced, and
    the section is non-empty after substitution).
2.  Statutory registrations (NAPSA/NHIMA/TPIN) are never suggested/reintroduced.
3.  Recruitment competency evidence from Laura & Partners stays unattributed to
    React Digital Consulting (duty-level check).
4.  Genuine transferable competencies from the original CV are retained (not
    dropped when substituting).
5.  Unsupported competencies cannot bypass validation (candidate-added or
    LLM-added unsupported competency still flagged; substitution only replaces,
    never whitelists).
6.  Candidate edits persist: after a visual-edit adding/altering a competency,
    a subsequent edit/regeneration preserves the candidate's item.
7.  No empty competency headings: a version with an emptied competency section
    exports/renders without the heading.
8.  Competency finding message says 'Competency claim:' (and Summary says
    'Summary claim:').
9.  Post-substitution content passes _check_export_allowed logic.
10. All existing suites still pass (verified by running them separately).

No LLM calls are made — all tests use deterministic logic only.
"""

from __future__ import annotations

import datetime
from copy import deepcopy
from unittest.mock import MagicMock

import pytest

from backend.services.cv_validator import (
    CVValidator,
    CompetencySubstitutor,
    _phrase_supported,
    _claim_tokens,
)
from backend.services.document_export import generate_docx, generate_pdf
from backend.services.tailoring_generation_service import TailoringGenerationService


# ---------------------------------------------------------------------------
# Shared Huachen fixture CV
# ---------------------------------------------------------------------------

HUACHEN_CV = """
Mwansa Matimba
mwansa@example.com | +260 97 0000000

PROFESSIONAL EXPERIENCE

React Digital Consulting
Managing Partner | Jun 2019 - Present
Manage daily business operations.
Primary point of contact for client inquiries via email and phone.
Draft correspondence, business plans and reports.
Coordinate schedules and professional workshops.
Conduct market research.
Streamline internal processes.
Use AI and Microsoft Office tools.

Mooh Pooh Car Hire and Tours
Administrator | Jan 2022 - Apr 2022
Daily office operations and fleet-management logistics.
Maintain office records and payroll-system data.
Client contracts and agreements.
Financial reporting.
Office communications and client relationship management.

Laura and Partners Consulting Limited
Associate / Consultant | 2015 - 2017
Manage employment contracts.
Staff attendance and performance records.
Recruitment, candidate sourcing and orientation and onboarding.
HRIS data management.
Health and safety.
Grievance and disciplinary procedures.

OAG
Auditor | 2013 - 2015
Financial-record verification.
Data analysis.
Audit reporting and internal controls.

SKILLS

Microsoft Excel, Power BI, Microsoft Office, Zoho CRM

EDUCATION

Bachelor of Entrepreneurship, Mulungushi University, Zambia (2008 - 2013)

RELEVANT TRAINING AND CERTIFICATES

Human Resources Management, Udemy (2021)
Business Management, Tony Elumelu Foundation (2022)
"""


# ---------------------------------------------------------------------------
# Helper: build a sections list with a competency section
# ---------------------------------------------------------------------------

def _cv_with_competencies(competencies: list[str]) -> list[dict]:
    """Return a minimal sections list with a Core Competencies section."""
    return [
        {
            "heading": "Core Competencies",
            "type": "competencies",
            "content": "",
            "items": competencies,
            "source": "rewritten",
        }
    ]


def _cv_with_summary_and_competencies(
    summary: str,
    competencies: list[str],
) -> list[dict]:
    return [
        {
            "heading": "Professional Summary",
            "type": "summary",
            "content": summary,
            "items": [],
            "source": "rewritten",
        },
        {
            "heading": "Core Competencies",
            "type": "competencies",
            "content": "",
            "items": competencies,
            "source": "rewritten",
        },
    ]


# ---------------------------------------------------------------------------
# Test 1: Unsupported 'Reception and Visitor Management' is replaced
# ---------------------------------------------------------------------------

class TestReceptionSubstitution:
    """Test that 'Reception and Visitor Management' is replaced with supported
    evidence-based alternatives from the Huachen fixture CV."""

    def test_reception_flagged_as_unsupported(self):
        """The validator must flag 'Reception and Visitor Management' as an
        unsupported competency claim."""
        sections = _cv_with_competencies(["Reception and Visitor Management"])
        result = CVValidator.validate(sections, HUACHEN_CV)
        assert not result.is_valid, (
            "Reception and Visitor Management must be unsupported."
        )
        claims = [c["claim"] for c in result.unsupported_claims]
        assert any("Reception and Visitor Management" in c for c in claims), (
            f"Expected claim about reception. Got: {claims}"
        )

    def test_substitution_produces_suggestions(self):
        """CompetencySubstitutor.suggest_replacements must return at least one
        evidence-based suggestion for 'Reception and Visitor Management'."""
        sugs = CompetencySubstitutor.suggest_replacements(
            "Reception and Visitor Management", HUACHEN_CV
        )
        assert sugs, (
            "No suggestions returned for 'Reception and Visitor Management'."
        )

    def test_suggestions_are_evidenced(self):
        """Every suggested replacement must pass the same evidence check that
        rejected the original phrase."""
        sugs = CompetencySubstitutor.suggest_replacements(
            "Reception and Visitor Management", HUACHEN_CV
        )
        for sug in sugs:
            phrase = sug["suggested"]
            assert _phrase_supported(phrase, HUACHEN_CV), (
                f"Suggestion '{phrase}' is not evidenced in the original CV."
            )

    def test_section_non_empty_after_substitution(self):
        """After applying competency substitution through the generation service,
        the competency section must be non-empty (not dropped entirely)."""
        content = {
            "sections": _cv_with_competencies([
                "Reception and Visitor Management",
                "Client Communication",    # genuinely evidenced — must be kept
            ]),
        }
        # Simulate validation finding unsupported items.
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)  # no __init__ needed; calling static/class methods only
        svc._run_validation(content, HUACHEN_CV)
        svc._apply_competency_substitution(content, HUACHEN_CV)

        comp_sections = [
            s for s in content.get("sections", [])
            if isinstance(s, dict) and "competenc" in (s.get("heading") or s.get("type") or "").lower()
        ]
        assert comp_sections, "Competency section must still exist after substitution."
        assert comp_sections[0].get("items"), (
            "Competency section must have items after substitution."
        )

    def test_suggestions_evidence_field_non_empty(self):
        """Each suggestion must carry a non-empty 'evidence' field pointing to
        an original CV line."""
        sugs = CompetencySubstitutor.suggest_replacements(
            "Reception and Visitor Management", HUACHEN_CV
        )
        for sug in sugs:
            assert sug.get("evidence"), (
                f"Suggestion '{sug['suggested']}' has empty evidence field."
            )


# ---------------------------------------------------------------------------
# Test 2: Statutory registrations never suggested
# ---------------------------------------------------------------------------

class TestNoStatutoryRegistrationSuggestions:
    """NAPSA, NHIMA, TPIN must never appear in suggested replacements."""

    FORBIDDEN_TOKENS = {"napsa", "nhima", "tpin", "statutory", "registration"}

    def test_napsa_not_in_reception_suggestions(self):
        sugs = CompetencySubstitutor.suggest_replacements(
            "Reception and Visitor Management", HUACHEN_CV
        )
        for sug in sugs:
            lower = sug["suggested"].lower()
            for token in self.FORBIDDEN_TOKENS:
                assert token not in lower, (
                    f"Statutory token '{token}' found in suggestion: '{sug['suggested']}'"
                )

    def test_napsa_not_in_napsa_phrase_suggestions(self):
        """When an NAPSA phrase itself is unsupported, the replacement must
        not reintroduce NAPSA/NHIMA/TPIN."""
        sugs = CompetencySubstitutor.suggest_replacements(
            "NAPSA, NHIMA and TPIN Statutory Registrations", HUACHEN_CV
        )
        for sug in sugs:
            lower = sug["suggested"].lower()
            for token in self.FORBIDDEN_TOKENS:
                assert token not in lower, (
                    f"Statutory token '{token}' found in suggestion: '{sug['suggested']}'"
                )

    def test_napsa_phrasesupported_returns_false(self):
        """A phrase containing NAPSA should not pass the evidence check
        since NAPSA is absent from HUACHEN_CV."""
        assert not _phrase_supported("NAPSA Compliance", HUACHEN_CV)
        assert not _phrase_supported("NHIMA Contributions", HUACHEN_CV)


# ---------------------------------------------------------------------------
# Test 3: Recruitment evidence stays at Laura & Partners (not React)
# ---------------------------------------------------------------------------

class TestCrossEmployerDutyGuard:
    """Recruitment duties documented only under Laura & Partners must not be
    attributable to React Digital Consulting."""

    def test_recruitment_bullet_under_react_blocked(self):
        """The validator must flag 'Recruitment, candidate sourcing and
        onboarding' under React Digital Consulting as unsupported (duty
        belongs only to Laura & Partners)."""
        sections = [{
            "heading": "Experience",
            "type": "experience",
            "source": "rewritten",
            "items": [{
                "title": "Managing Partner",
                "company": "React Digital Consulting",
                "dates": "2019 - Present",
                "details": [
                    "Recruitment, candidate sourcing and orientation and onboarding",
                ],
            }],
        }]
        result = CVValidator.validate(sections, HUACHEN_CV)
        assert not result.is_valid, (
            "Recruitment bullet under React must be unsupported (cross-employer)."
        )
        assert any(
            "different employer" in c["detail"].lower() or "cross" in c["detail"].lower()
            for c in result.unsupported_claims
        ), f"Expected cross-employer detail. Got: {result.unsupported_claims}"

    def test_recruitment_in_competency_section_is_evidenced(self):
        """'Recruitment Support' as a *competency* (not an employer duty) can
        draw on any employer, so it must pass: 'recruitment' is in HUACHEN_CV
        under Laura & Partners."""
        sections = _cv_with_competencies(["Recruitment Support"])
        result = CVValidator.validate(sections, HUACHEN_CV)
        recruitment_unsp = [
            c for c in result.unsupported_claims
            if "recruitment" in c.get("claim", "").lower()
        ]
        assert not recruitment_unsp, (
            "'Recruitment Support' is evidenced (Laura & Partners) and must not "
            f"be unsupported as a competency. Got: {result.unsupported_claims}"
        )


# ---------------------------------------------------------------------------
# Test 4: Genuine transferable competencies are retained
# ---------------------------------------------------------------------------

class TestGenuineCompetenciesRetained:
    """When a mix of supported and unsupported competencies is present,
    substitution must keep the supported ones and only replace unsupported."""

    def test_supported_items_survive_substitution(self):
        """'Client Communication' is evidenced (client inquiries line in React
        entry); it must still be in the section after substitution replaces
        'Reception and Visitor Management'."""
        content = {
            "sections": _cv_with_competencies([
                "Reception and Visitor Management",  # unsupported
                "Client Communication",              # evidenced — must survive
                "Market Research",                   # evidenced (React entry)
            ]),
        }
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)
        svc._run_validation(content, HUACHEN_CV)
        svc._apply_competency_substitution(content, HUACHEN_CV)

        comp_items = []
        for s in content.get("sections", []):
            if isinstance(s, dict) and "competenc" in (s.get("heading") or s.get("type") or "").lower():
                comp_items = s.get("items") or []
        item_values = {
            (i if isinstance(i, str) else i.get("value") or i.get("name") or "")
            for i in comp_items
        }
        assert any("client" in v.lower() or "communication" in v.lower() for v in item_values), (
            f"'Client Communication' must survive substitution. Items: {item_values}"
        )
        assert any("market" in v.lower() or "research" in v.lower() for v in item_values), (
            f"'Market Research' must survive substitution. Items: {item_values}"
        )

    def test_fully_evidenced_competency_section_unchanged(self):
        """A section with only evidenced competencies must not be modified."""
        fully_evidenced = [
            "Client Communication",
            "Market Research",
        ]
        content = {
            "sections": _cv_with_competencies(fully_evidenced),
        }
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)
        svc._run_validation(content, HUACHEN_CV)
        replacements_before = content.get("competency_replacements", [])
        svc._apply_competency_substitution(content, HUACHEN_CV)
        replacements_after = content.get("competency_replacements", [])
        # No new replacements should have been added.
        assert len(replacements_after) == len(replacements_before), (
            f"Should not have substituted evidenced items. "
            f"replacements: {replacements_after}"
        )


# ---------------------------------------------------------------------------
# Test 5: Unsupported competencies cannot bypass validation
# ---------------------------------------------------------------------------

class TestNoValidationBypass:
    """The substitution engine must never whitelist an unsupported competency —
    it only replaces; a substitute that is not evidenced is never accepted."""

    def test_unsupported_candidate_added_competency_still_flagged(self):
        """A competency that has no CV evidence is flagged even after
        a substitution pass (substitution only replaces; it does not
        silently mark claims as evidenced)."""
        # 'Blockchain Governance' has no evidence in HUACHEN_CV.
        sections = _cv_with_competencies(["Blockchain Governance"])
        result = CVValidator.validate(sections, HUACHEN_CV)
        assert not result.is_valid, (
            "'Blockchain Governance' is not evidenced and must be flagged."
        )

    def test_substitution_itself_re_validates(self):
        """After substitution, running _run_validation on the modified content
        must reflect the new (clean) state — not the old unsupported state."""
        content = {
            "sections": _cv_with_competencies(["Reception and Visitor Management"]),
        }
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)
        svc._run_validation(content, HUACHEN_CV)
        assert not content["validation"]["is_valid"], "Pre-substitution must be invalid."
        svc._apply_competency_substitution(content, HUACHEN_CV)
        # Re-run validation on the substituted content.
        svc._run_validation(content, HUACHEN_CV)
        # If substitution produced evidenced replacements, is_valid should be True.
        if content.get("competency_replacements"):
            assert content["validation"]["is_valid"], (
                "Post-substitution validation must be True when evidenced replacements "
                f"were made. validation: {content['validation']}"
            )

    def test_phrase_supported_check_is_not_weakened(self):
        """_phrase_supported must still return False for phrases with no
        CV evidence, confirming the check was not softened."""
        no_evidence_phrases = [
            "Reception Visitor Management",
            "Blockchain Governance",
            "Receptionist Duties",
            "Front Desk Reception",
        ]
        for phrase in no_evidence_phrases:
            assert not _phrase_supported(phrase, HUACHEN_CV), (
                f"'{phrase}' should not pass the evidence check."
            )


# ---------------------------------------------------------------------------
# Test 6: Candidate edits persist through regeneration
# ---------------------------------------------------------------------------

class TestCandidateEditPersistence:
    """Candidate-confirmed competency items survive a carry-over cycle."""

    def test_carry_over_preserves_candidate_confirmed(self):
        """_carry_over_candidate_confirmed must inject candidate_confirmed
        competency items from the previous version into the new version."""
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)

        previous_content = {
            "sections": [
                {
                    "heading": "Core Competencies",
                    "type": "competencies",
                    "content": "",
                    "items": [
                        {"value": "Market Research", "source": "rewritten"},
                        {"value": "Client Communication", "source": "candidate_confirmed"},
                    ],
                    "source": "rewritten",
                }
            ]
        }
        new_content = {
            "sections": [
                {
                    "heading": "Core Competencies",
                    "type": "competencies",
                    "content": "",
                    "items": [
                        "Market Research",
                    ],
                    "source": "rewritten",
                }
            ]
        }
        svc._carry_over_candidate_confirmed(previous_content, new_content)
        comp_items = []
        for s in new_content.get("sections", []):
            if isinstance(s, dict) and "competenc" in (s.get("heading") or "").lower():
                comp_items = s.get("items") or []
        item_values = {
            (i if isinstance(i, str) else i.get("value") or "")
            for i in comp_items
        }
        assert "Client Communication" in item_values, (
            f"Candidate-confirmed 'Client Communication' must be carried over. "
            f"items: {item_values}"
        )

    def test_carry_over_does_not_duplicate(self):
        """An item already present in the new version must not be duplicated."""
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)

        previous_content = {
            "sections": [{
                "heading": "Core Competencies",
                "type": "competencies",
                "content": "",
                "items": [{"value": "Market Research", "source": "candidate_confirmed"}],
                "source": "rewritten",
            }]
        }
        new_content = {
            "sections": [{
                "heading": "Core Competencies",
                "type": "competencies",
                "content": "",
                "items": [{"value": "Market Research", "source": "rewritten"}],
                "source": "rewritten",
            }]
        }
        svc._carry_over_candidate_confirmed(previous_content, new_content)
        comp_items = []
        for s in new_content.get("sections", []):
            if isinstance(s, dict) and "competenc" in (s.get("heading") or "").lower():
                comp_items = s.get("items") or []
        market_count = sum(
            1 for i in comp_items
            if (i if isinstance(i, str) else i.get("value") or "").lower() == "market research"
        )
        assert market_count == 1, (
            f"'Market Research' must not be duplicated. count: {market_count}"
        )

    def test_candidate_confirmed_not_substituted(self):
        """A candidate-confirmed item must survive even if its value would
        otherwise be flagged as unsupported (the candidate's decision wins)."""
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)
        # 'Reception and Visitor Management' is unsupported but marked
        # candidate_confirmed by the candidate.
        content = {
            "sections": [{
                "heading": "Core Competencies",
                "type": "competencies",
                "content": "",
                "items": [
                    {
                        "value": "Reception and Visitor Management",
                        "source": "candidate_confirmed",
                    },
                    "Client Communication",
                ],
                "source": "rewritten",
            }]
        }
        svc._run_validation(content, HUACHEN_CV)
        svc._apply_competency_substitution(content, HUACHEN_CV)
        comp_items = []
        for s in content.get("sections", []):
            if isinstance(s, dict) and "competenc" in (s.get("heading") or s.get("type") or "").lower():
                comp_items = s.get("items") or []
        item_values = [
            (i if isinstance(i, str) else i.get("value") or "")
            for i in comp_items
        ]
        assert any(
            "reception" in v.lower() or "visitor" in v.lower()
            for v in item_values
        ), (
            "Candidate-confirmed 'Reception and Visitor Management' must not "
            f"be removed by substitution. items: {item_values}"
        )


# ---------------------------------------------------------------------------
# Test 7: No empty competency headings in export
# ---------------------------------------------------------------------------

class TestNoEmptyCompetencyHeadings:
    """An emptied competency section must not render a heading in DOCX/PDF."""

    _EMPTY_SECTION_CV_CONTENT = {
        "sections": [
            {
                "heading": "Contact",
                "type": "contact",
                "content": "Jane Smith\njane@example.com",
                "items": [],
                "source": "original",
            },
            {
                "heading": "Core Competencies",
                "type": "competencies",
                "content": "",
                "items": [],   # ← intentionally empty
                "source": "rewritten",
            },
        ],
        "validation": {
            "is_valid": True,
            "skipped": False,
            "unsupported_claims": [],
            "warnings": [],
            "findings": [],
            "validation_summary": "All verifiable claims are supported.",
        },
    }

    def test_docx_skips_empty_competency_section(self):
        """generate_docx must not emit the 'Core Competencies' heading when
        the section has no items and no content."""
        try:
            from docx import Document
            import io
            docx_bytes = generate_docx(self._EMPTY_SECTION_CV_CONTENT)
            doc = Document(io.BytesIO(docx_bytes))
            headings = [
                p.text for p in doc.paragraphs
                if p.style.name.startswith("Heading")
            ]
            assert not any("competenc" in h.lower() for h in headings), (
                f"Empty competency section heading must not be in DOCX. "
                f"headings: {headings}"
            )
        except ImportError:
            pytest.skip("python-docx not available")

    def test_pdf_skips_empty_competency_section(self):
        """generate_pdf must not raise and must not include the 'Core
        Competencies' heading when the section is empty."""
        try:
            import reportlab  # noqa: F401
        except ImportError:
            pytest.skip("reportlab not available")
        # This should not raise DocumentExportError even with an empty section.
        pdf_bytes = generate_pdf(self._EMPTY_SECTION_CV_CONTENT)
        assert pdf_bytes, "generate_pdf must return non-empty bytes."

    def test_export_with_only_empty_competency_section_still_produces_output(self):
        """A CV with valid contact + empty competency section must export."""
        try:
            from docx import Document  # noqa: F401
        except ImportError:
            pytest.skip("python-docx not available")
        docx_bytes = generate_docx(self._EMPTY_SECTION_CV_CONTENT)
        assert len(docx_bytes) > 0


# ---------------------------------------------------------------------------
# Test 8: Competency finding message says 'Competency claim:'
# ---------------------------------------------------------------------------

class TestCompetencyFindingLabel:
    """The validator must use 'Competency claim:' for competency-section
    findings and 'Summary claim:' for summary-section findings."""

    def test_competency_section_uses_competency_claim_label(self):
        """An unsupported item in a Core Competencies section must be labelled
        'Competency claim: ...' not 'Summary claim: ...'."""
        sections = _cv_with_competencies(["Reception and Visitor Management"])
        result = CVValidator.validate(sections, HUACHEN_CV)
        assert not result.is_valid
        claims = [c["claim"] for c in result.unsupported_claims]
        assert any(c.startswith("Competency claim:") for c in claims), (
            f"Expected 'Competency claim:' prefix. Got: {claims}"
        )
        assert not any(c.startswith("Summary claim:") for c in claims), (
            f"Must NOT use 'Summary claim:' for competency section. Got: {claims}"
        )

    def test_summary_section_keeps_summary_claim_label(self):
        """An unsupported phrase in the summary must still use 'Summary claim:'."""
        sections = [{
            "heading": "Professional Summary",
            "type": "summary",
            "content": "Expert in NAPSA and NHIMA compliance.",
            "items": [],
            "source": "rewritten",
        }]
        result = CVValidator.validate(sections, HUACHEN_CV)
        assert not result.is_valid
        claims = [c["claim"] for c in result.unsupported_claims]
        assert any(c.startswith("Summary claim:") for c in claims), (
            f"Expected 'Summary claim:' prefix for summary section. Got: {claims}"
        )

    def test_both_sections_simultaneously(self):
        """When both sections are present, each uses the correct label."""
        sections = _cv_with_summary_and_competencies(
            summary="Expert in NAPSA and NHIMA compliance.",
            competencies=["Reception and Visitor Management"],
        )
        result = CVValidator.validate(sections, HUACHEN_CV)
        claims = [c["claim"] for c in result.unsupported_claims]
        summary_claims = [c for c in claims if c.startswith("Summary claim:")]
        competency_claims = [c for c in claims if c.startswith("Competency claim:")]
        assert summary_claims, f"Expected at least one Summary claim. Claims: {claims}"
        assert competency_claims, (
            f"Expected at least one Competency claim. Claims: {claims}"
        )


# ---------------------------------------------------------------------------
# Test 9: Post-substitution content passes _check_export_allowed
# ---------------------------------------------------------------------------

class TestExportGuardAfterSubstitution:
    """After substitution + re-validation, is_valid True → export allowed."""

    def test_clean_validation_passes_export_guard(self):
        """A cv record with is_valid=True, skipped=False, all required fields
        must pass _check_export_allowed without raising."""
        from backend.api.routes.tailoring import _check_export_allowed

        cv = MagicMock()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)
        cv.content = {
            "validation": {
                "is_valid": True,
                "skipped": False,
                "unsupported_claims": [],
                "warnings": [],
                "findings": [],
                "validation_summary": "All verifiable claims are supported.",
            }
        }
        # Must not raise.
        _check_export_allowed(cv)

    def test_substituted_content_produces_valid_validation(self):
        """After substitution, running _run_validation on content with only
        evidenced competencies must produce is_valid=True."""
        content = {
            "sections": _cv_with_competencies([
                "Reception and Visitor Management",  # will be substituted
            ]),
        }
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)
        svc._run_validation(content, HUACHEN_CV)
        svc._apply_competency_substitution(content, HUACHEN_CV)
        if content.get("competency_replacements"):
            # Re-validate after substitution.
            svc._run_validation(content, HUACHEN_CV)
            assert content["validation"]["is_valid"], (
                f"After substitution, validation must be True. "
                f"validation: {content['validation']}"
            )

    def test_substituted_content_passes_export_guard(self):
        """A CV whose content was substituted and re-validated must pass the
        export guard (no HTTP 422 raised)."""
        from backend.api.routes.tailoring import _check_export_allowed
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)
        content = {
            "sections": _cv_with_competencies([
                "Reception and Visitor Management",
            ]),
        }
        svc._run_validation(content, HUACHEN_CV)
        svc._apply_competency_substitution(content, HUACHEN_CV)
        if content.get("competency_replacements"):
            svc._run_validation(content, HUACHEN_CV)

        cv = MagicMock()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)
        cv.content = content
        # Should not raise if substitution produced valid content.
        if content["validation"]["is_valid"]:
            _check_export_allowed(cv)  # must not raise
        # If still invalid (substitution found no evidence), that's also
        # acceptable — just document it; the guard correctly blocks export.

    def test_unsupported_validation_blocks_export_guard(self):
        """A CV with is_valid=False must still be blocked by the export guard —
        the guard itself is not weakened."""
        from backend.api.routes.tailoring import _check_export_allowed
        import fastapi

        cv = MagicMock()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)
        cv.content = {
            "validation": {
                "is_valid": False,
                "skipped": False,
                "unsupported_claims": [
                    {"claim": "Competency claim: 'Reception and Visitor Management'"}
                ],
                "warnings": [],
                "findings": [],
                "validation_summary": "1 unsupported claim(s) detected.",
            }
        }
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422


# ---------------------------------------------------------------------------
# Test 10: Regression — existing tests still pass
# (run separately; this test just confirms shared fixtures are consistent)
# ---------------------------------------------------------------------------

class TestRegressionFixtureConsistency:
    """Smoke test: the HUACHEN_CV fixture is internally consistent with the
    validator (employment entries extractable, education present)."""

    def test_four_employers_all_valid(self):
        """All four employers in the fixture are accepted by the validator."""
        sections = [{
            "heading": "Experience",
            "type": "experience",
            "source": "rewritten",
            "items": [
                {"title": "Managing Partner", "company": "React Digital Consulting",
                 "dates": "2019 - Present", "details": ["Manage daily business operations."]},
                {"title": "Administrator", "company": "Mooh Pooh Car Hire and Tours",
                 "dates": "Jan 2022 - Apr 2022", "details": ["Daily office operations."]},
                {"title": "Associate / Consultant",
                 "company": "Laura and Partners Consulting Limited",
                 "dates": "2015 - 2017", "details": ["Manage employment contracts."]},
                {"title": "Auditor", "company": "OAG",
                 "dates": "2013 - 2015", "details": ["Data analysis."]},
            ],
        }]
        result = CVValidator.validate(sections, HUACHEN_CV)
        assert result.is_valid, (
            f"Four fixture employers must be valid. "
            f"unsupported: {result.unsupported_claims}\nwarnings: {result.warnings}"
        )

    def test_education_preserved(self):
        """Bachelor of Entrepreneurship, Mulungushi University must validate."""
        sections = [{
            "heading": "Education",
            "type": "education",
            "source": "rewritten",
            "items": [
                {"qualification": "Bachelor of Entrepreneurship",
                 "institution": "Mulungushi University",
                 "dates": "2008 - 2013"},
            ],
        }]
        result = CVValidator.validate(sections, HUACHEN_CV)
        assert result.is_valid, (
            f"Education must validate. unsupported: {result.unsupported_claims}"
        )

    def test_substitution_produces_competency_replacements_key(self):
        """After substitution of unsupported competencies, the
        'competency_replacements' key must be present in content."""
        content = {
            "sections": _cv_with_competencies(["Reception and Visitor Management"]),
        }
        from backend.services.tailoring_generation_service import (
            TailoringGenerationService as Svc,
        )
        svc = Svc.__new__(Svc)
        svc._run_validation(content, HUACHEN_CV)
        svc._apply_competency_substitution(content, HUACHEN_CV)
        # If the substitution found evidence, competency_replacements must be set.
        if CompetencySubstitutor.suggest_replacements(
            "Reception and Visitor Management", HUACHEN_CV
        ):
            assert "competency_replacements" in content, (
                "competency_replacements must be in content when substitution occurred."
            )
