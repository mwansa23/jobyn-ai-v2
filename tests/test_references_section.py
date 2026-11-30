"""References-section guarantee tests.

Covers the 10 required test cases:

1.  Source CV with no references → default section added.
2.  Source CV with referee data → original details preserved.
3.  Existing references section is never replaced.
4.  Duplicate references sections are deduplicated.
5.  References section is placed at the end.
6.  Validation does not flag default "Available upon request." references.
7.  Validation does not flag preserved referee names from source.
8.  generate_tailored_cv includes a references section (mocked rewriter).
9.  save_visual_edit preserves the references section.
10. LLM-returned type "references" (non-standard) is recognised; no duplicate added.

No LLM calls are made — all tests use deterministic logic only.
"""

from __future__ import annotations

import uuid
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.services.cv_validator import CVValidator
from backend.services.tailoring_generation_service import TailoringGenerationService


# ---------------------------------------------------------------------------
# Shared fixture CVs
# ---------------------------------------------------------------------------

NO_REF_CV = """
Jane Smith
jane@example.com | +260 97 1234567

PROFESSIONAL EXPERIENCE

TechCorp
Senior Developer | 2020 - 2024
Built Python REST APIs.
Led microservices migration.

SKILLS
Python, FastAPI, Docker

EDUCATION
BSc Computer Science, University of Zambia (2014-2018)
"""

REF_CV = """
Mwansa Matimba
mwansa@example.com | +260 97 0000000

PROFESSIONAL EXPERIENCE

React Digital Consulting
Managing Partner | Jun 2019 - Present
Manage daily business operations.

SKILLS
Microsoft Excel, Power BI

REFERENCES
Mr John Smith, HR Director, ABC Corp, Tel: +260 211 123456
Ms Alice Banda, Finance Manager, XYZ Ltd, alice@xyzltd.zm
"""

AVAIL_REF_CV = """
Beatrice Mwale
beatrice@example.com

EXPERIENCE
Accountant at MNO Ltd (2018-2023)

References available upon request.
"""


# ---------------------------------------------------------------------------
# Helper: build a service instance without real deps
# ---------------------------------------------------------------------------

def _service() -> TailoringGenerationService:
    svc = TailoringGenerationService.__new__(TailoringGenerationService)
    return svc


def _sections_no_refs() -> list[dict]:
    return [
        {
            "heading": "Professional Summary",
            "type": "summary",
            "content": "Experienced developer.",
            "items": [],
            "source": "rewritten",
        },
        {
            "heading": "Experience",
            "type": "experience",
            "items": [
                {
                    "title": "Senior Developer",
                    "company": "TechCorp",
                    "dates": "2020-2024",
                    "details": ["Built Python REST APIs."],
                }
            ],
            "source": "rewritten",
        },
        {
            "heading": "Skills",
            "type": "skills",
            "content": "",
            "items": ["Python", "FastAPI"],
            "source": "rewritten",
        },
    ]


# ---------------------------------------------------------------------------
# Test 1: No references in source → default section added
# ---------------------------------------------------------------------------

class TestNoReferencesAddsDefault:
    def test_default_section_added(self):
        content = {"sections": _sections_no_refs()}
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        ref_sections = [
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        ]
        assert len(ref_sections) == 1, (
            f"Expected exactly one references section. Got: {ref_sections}"
        )
        assert ref_sections[0]["content"] == "Available upon request.", (
            f"Expected default text. Got: {ref_sections[0]['content']}"
        )

    def test_default_section_type_is_other(self):
        content = {"sections": _sections_no_refs()}
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        ref = next(
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        )
        assert ref["type"] == "other"

    def test_default_section_source_is_original(self):
        content = {"sections": _sections_no_refs()}
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        ref = next(
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        )
        assert ref["source"] == "original"


# ---------------------------------------------------------------------------
# Test 2: Existing referee data in source → preserved
# ---------------------------------------------------------------------------

class TestExistingReferencesPreserved:
    def test_referee_details_included(self):
        content = {"sections": _sections_no_refs()}
        TailoringGenerationService._ensure_references_section(content, REF_CV)
        ref_sections = [
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        ]
        assert len(ref_sections) == 1
        ref_content = ref_sections[0].get("content") or ""
        assert "John Smith" in ref_content, (
            f"Referee name 'John Smith' expected in content. Got: {ref_content!r}"
        )

    def test_default_text_not_used_when_refs_found(self):
        content = {"sections": _sections_no_refs()}
        TailoringGenerationService._ensure_references_section(content, REF_CV)
        ref = next(
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        )
        assert "Available upon request." not in ref["content"], (
            "Must not substitute default text when real referee data exists."
        )

    def test_avail_upon_request_in_source_not_replaced(self):
        """'available upon request' phrase in source → used as content, not referee names."""
        content = {"sections": _sections_no_refs()}
        TailoringGenerationService._ensure_references_section(content, AVAIL_REF_CV)
        ref = next(
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        )
        # The phrase is in the source, so it should be captured.
        assert "available upon request" in ref["content"].lower(), (
            f"Expected 'available upon request' in content. Got: {ref['content']!r}"
        )


# ---------------------------------------------------------------------------
# Test 3: Existing section in generated content is not replaced
# ---------------------------------------------------------------------------

class TestExistingSectionNotReplaced:
    def test_existing_section_preserved(self):
        existing_ref = {
            "heading": "References",
            "type": "other",
            "content": "Mrs Brenda Phiri, CEO, Sunrise Ltd, Tel: +260 211 999000",
            "items": [],
            "source": "original",
        }
        content = {"sections": _sections_no_refs() + [existing_ref]}
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        ref_sections = [
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        ]
        assert len(ref_sections) == 1
        assert "Brenda Phiri" in ref_sections[0]["content"], (
            "Existing referee content must be preserved."
        )

    def test_no_new_section_added_when_existing(self):
        existing_ref = {
            "heading": "References",
            "type": "other",
            "content": "Available upon request.",
            "items": [],
            "source": "original",
        }
        content = {"sections": _sections_no_refs() + [existing_ref]}
        original_count = len(content["sections"])
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        assert len(content["sections"]) == original_count, (
            "No new section should be added when one already exists."
        )


# ---------------------------------------------------------------------------
# Test 4: Duplicate references sections are deduplicated
# ---------------------------------------------------------------------------

class TestDuplicateReferencesDeduplicated:
    def test_two_references_sections_merged_to_one(self):
        ref1 = {
            "heading": "References",
            "type": "other",
            "content": "Mr John Smith, HR Director",
            "items": [],
            "source": "original",
        }
        ref2 = {
            "heading": "References",
            "type": "other",
            "content": "Available upon request.",
            "items": [],
            "source": "original",
        }
        content = {"sections": _sections_no_refs() + [ref1, ref2]}
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        ref_sections = [
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        ]
        assert len(ref_sections) == 1, (
            f"Expected exactly one references section after dedup. Got {len(ref_sections)}."
        )

    def test_merged_section_contains_unique_content(self):
        ref1 = {
            "heading": "References",
            "type": "other",
            "content": "Mr John Smith, HR Director",
            "items": [],
            "source": "original",
        }
        ref2 = {
            "heading": "References",
            "type": "other",
            "content": "Available upon request.",
            "items": [],
            "source": "original",
        }
        content = {"sections": _sections_no_refs() + [ref1, ref2]}
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        ref = next(
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
        )
        combined = ref["content"]
        assert "John Smith" in combined, "Primary content must be in merged section."
        assert "Available upon request." in combined, "Secondary content must be merged in."


# ---------------------------------------------------------------------------
# Test 5: References placed at the end
# ---------------------------------------------------------------------------

class TestReferencesPlacedAtEnd:
    def test_references_is_last_section_when_added(self):
        content = {"sections": _sections_no_refs()}
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        last = content["sections"][-1]
        assert "reference" in (last.get("heading") or "").lower(), (
            f"References section must be last. Last section: {last.get('heading')}"
        )

    def test_existing_references_moved_to_end(self):
        """An existing references section that is not last must be moved."""
        existing_ref = {
            "heading": "References",
            "type": "other",
            "content": "Available upon request.",
            "items": [],
            "source": "original",
        }
        trailing_section = {
            "heading": "Skills",
            "type": "skills",
            "content": "",
            "items": ["Python"],
            "source": "rewritten",
        }
        content = {
            "sections": [existing_ref, trailing_section],
        }
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        last = content["sections"][-1]
        assert "reference" in (last.get("heading") or "").lower(), (
            f"References section must be moved to last. Last: {last.get('heading')}"
        )


# ---------------------------------------------------------------------------
# Test 6: Validation does not flag default references
# ---------------------------------------------------------------------------

class TestValidationDoesNotFlagDefaultReferences:
    _SOME_CV = NO_REF_CV

    def test_default_references_does_not_invalidate(self):
        sections = [
            {
                "heading": "References",
                "type": "other",
                "content": "Available upon request.",
                "items": [],
                "source": "original",
            }
        ]
        result = CVValidator.validate(sections, self._SOME_CV)
        assert result.is_valid, (
            f"'Available upon request.' must not cause invalid result. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_default_references_no_unsupported_claims(self):
        sections = [
            {
                "heading": "References",
                "type": "other",
                "content": "Available upon request.",
                "items": [],
                "source": "original",
            }
        ]
        result = CVValidator.validate(sections, self._SOME_CV)
        ref_claims = [
            c for c in result.unsupported_claims
            if "reference" in (c.get("section") or "").lower()
            or "available" in (c.get("claim") or "").lower()
        ]
        assert not ref_claims, (
            f"No unsupported claims expected for references section. Got: {ref_claims}"
        )


# ---------------------------------------------------------------------------
# Test 7: Validation does not flag preserved referee from source
# ---------------------------------------------------------------------------

class TestValidationDoesNotFlagPreservedReferee:
    def test_preserved_referee_does_not_invalidate(self):
        sections = [
            {
                "heading": "References",
                "type": "other",
                "content": "Mr John Smith, HR Director, ABC Corp, Tel: +260 211 123456",
                "items": [],
                "source": "original",
            }
        ]
        result = CVValidator.validate(sections, REF_CV)
        assert result.is_valid, (
            f"Preserved referee from source must not invalidate. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_preserved_referee_no_fabrication_claim(self):
        sections = [
            {
                "heading": "References",
                "type": "other",
                "content": "Mr John Smith, HR Director, ABC Corp, Tel: +260 211 123456",
                "items": [],
                "source": "original",
            }
        ]
        result = CVValidator.validate(sections, REF_CV)
        ref_unsupported = [
            c for c in result.unsupported_claims
            if "reference" in (c.get("section") or "").lower()
        ]
        assert not ref_unsupported, (
            f"Preserved referee must not appear as unsupported. Got: {ref_unsupported}"
        )


# ---------------------------------------------------------------------------
# Test 8: generate_tailored_cv includes references (mocked rewriter)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
class TestGenerateTailoredCvIncludesReferences:
    async def test_references_in_persisted_content(self):
        """Mock the rewriter to return sections WITHOUT a references section.
        generate_tailored_cv must still persist a references section."""
        from backend.services.tailoring_generation_service import TailoringGenerationError

        # Build minimal mocked dependencies.
        rewritten_no_refs = {
            "sections": [
                {
                    "heading": "Professional Summary",
                    "type": "summary",
                    "content": "Experienced professional.",
                    "items": [],
                    "source": "rewritten",
                },
                {
                    "heading": "Experience",
                    "type": "experience",
                    "items": [
                        {
                            "title": "Senior Developer",
                            "company": "TechCorp",
                            "dates": "2020-2024",
                            "details": ["Built Python REST APIs."],
                        }
                    ],
                    "source": "rewritten",
                },
            ],
            "generation_notes": "Initial CV generated.",
        }

        # Analysis mock
        mock_analysis = MagicMock()
        mock_analysis.id = uuid.uuid4()
        mock_analysis.error = None
        mock_analysis.recommendations = {"gap_coverage": []}
        mock_analysis.jd_analysis = {"role": "developer"}
        mock_analysis.match_result = {"score": 80}
        mock_analysis.cv_document_id = uuid.uuid4()
        mock_analysis.jd_document_id = uuid.uuid4()

        # Document mocks
        mock_cv_doc = MagicMock()
        mock_cv_doc.extracted_text = NO_REF_CV
        mock_cv_doc.pasted_text = None

        mock_jd_doc = MagicMock()
        mock_jd_doc.extracted_text = "Looking for a Python developer."
        mock_jd_doc.pasted_text = None

        # Repository mocks
        mock_analysis_repo = AsyncMock()
        mock_analysis_repo.get_latest_for_user = AsyncMock(return_value=mock_analysis)

        mock_repo = AsyncMock()
        mock_repo.get_max_version_number = AsyncMock(return_value=0)
        mock_repo.get_latest_for_user = AsyncMock(return_value=None)
        created_cv = MagicMock()
        created_cv.id = uuid.uuid4()
        mock_repo.create = AsyncMock(return_value=created_cv)
        mock_repo.get_by = AsyncMock(return_value=created_cv)
        mock_repo.session = None

        # Document service mock
        mock_doc_service = AsyncMock()
        mock_doc_service.get_document_for_user = AsyncMock(
            side_effect=lambda doc_id, user_id: (
                mock_cv_doc if doc_id == mock_analysis.cv_document_id else mock_jd_doc
            )
        )

        # Rewriter mock — returns content WITHOUT a references section
        mock_rewriter = AsyncMock()
        mock_rewriter.rewrite = AsyncMock(return_value=deepcopy(rewritten_no_refs))

        svc = TailoringGenerationService(
            repository=mock_repo,
            document_service=mock_doc_service,
            analysis_repository=mock_analysis_repo,
            cv_rewriter=mock_rewriter,
        )
        # Patch commit so it doesn't need a real session
        svc.commit = AsyncMock()

        await svc.generate_tailored_cv(uuid.uuid4())

        # Inspect the content passed to repository.create
        assert mock_repo.create.called
        call_kwargs = mock_repo.create.call_args
        persisted_content = (
            call_kwargs.kwargs.get("content")
            or (call_kwargs.args[2] if len(call_kwargs.args) > 2 else None)
        )
        assert persisted_content is not None, "Content must be passed to repository.create"
        ref_sections = [
            s for s in persisted_content.get("sections", [])
            if "reference" in (s.get("heading") or "").lower()
            or s.get("type") == "references"
        ]
        assert ref_sections, (
            f"Persisted content must include a references section. "
            f"sections: {[s.get('heading') for s in persisted_content.get('sections', [])]}"
        )


# ---------------------------------------------------------------------------
# Test 9: save_visual_edit preserves references
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
class TestVisualEditPreservesReferences:
    async def test_references_survive_unrelated_visual_edit(self):
        """Edit the summary section only; the references section must remain."""
        ref_section = {
            "heading": "References",
            "type": "other",
            "content": "Available upon request.",
            "items": [],
            "source": "original",
        }
        original_sections = [
            {
                "heading": "Professional Summary",
                "type": "summary",
                "content": "Original summary.",
                "items": [],
                "source": "rewritten",
            },
            deepcopy(ref_section),
        ]
        edited_sections = [
            {
                "heading": "Professional Summary",
                "type": "summary",
                "content": "Updated summary text.",
                "items": [],
                "source": "rewritten",
            },
            deepcopy(ref_section),
        ]

        cv_id = uuid.uuid4()
        user_id = uuid.uuid4()
        analysis_id = uuid.uuid4()

        mock_current_cv = MagicMock()
        mock_current_cv.id = cv_id
        mock_current_cv.analysis_id = analysis_id
        mock_current_cv.content = {
            "sections": deepcopy(original_sections),
            "generation_notes": "Initial.",
        }

        mock_repo = AsyncMock()
        mock_repo.get_owned_by_id = AsyncMock(return_value=mock_current_cv)
        mock_repo.get_latest_for_user = AsyncMock(return_value=mock_current_cv)
        mock_repo.get_max_version_number = AsyncMock(return_value=1)
        saved_cv = MagicMock()
        saved_cv.id = uuid.uuid4()
        mock_repo.create = AsyncMock(return_value=saved_cv)
        mock_repo.get_by = AsyncMock(return_value=saved_cv)

        mock_analysis = MagicMock()
        mock_analysis.cv_document_id = uuid.uuid4()

        mock_analysis_repo = AsyncMock()
        mock_analysis_repo.get_by = AsyncMock(return_value=mock_analysis)

        mock_cv_doc = MagicMock()
        mock_cv_doc.extracted_text = NO_REF_CV
        mock_cv_doc.pasted_text = None

        mock_doc_service = AsyncMock()
        mock_doc_service.get_document_for_user = AsyncMock(return_value=mock_cv_doc)

        svc = TailoringGenerationService(
            repository=mock_repo,
            document_service=mock_doc_service,
            analysis_repository=mock_analysis_repo,
        )
        svc.commit = AsyncMock()

        await svc.save_visual_edit(user_id, cv_id, edited_sections)

        assert mock_repo.create.called
        call_kwargs = mock_repo.create.call_args
        saved_content = (
            call_kwargs.kwargs.get("content")
            or (call_kwargs.args[2] if len(call_kwargs.args) > 2 else None)
        )
        assert saved_content is not None
        ref_sections = [
            s for s in saved_content.get("sections", [])
            if "reference" in (s.get("heading") or "").lower()
        ]
        assert ref_sections, (
            "References section must be present after a visual edit to an unrelated section."
        )
        assert ref_sections[0]["content"] == "Available upon request.", (
            "References content must be unchanged."
        )


# ---------------------------------------------------------------------------
# Test 10: LLM-returned type "references" is recognised; no duplicate
# ---------------------------------------------------------------------------

class TestReferencesTypeNormalization:
    def test_nonstandard_references_type_recognized(self):
        """A section with type='references' (non-standard) must be treated as
        a references section and not cause a duplicate to be added."""
        llm_ref = {
            "heading": "References",
            "type": "references",  # non-standard — LLM sometimes uses this
            "content": "Available upon request.",
            "items": [],
            "source": "original",
        }
        content = {"sections": _sections_no_refs() + [llm_ref]}
        original_count = len(content["sections"])
        TailoringGenerationService._ensure_references_section(content, NO_REF_CV)
        ref_sections = [
            s for s in content["sections"]
            if "reference" in (s.get("heading") or "").lower()
            or s.get("type") == "references"
        ]
        assert len(ref_sections) == 1, (
            f"Non-standard 'references' type must be recognised; no duplicate added. "
            f"ref_sections: {ref_sections}"
        )
        assert len(content["sections"]) == original_count, (
            "No section should be added when one with type='references' exists."
        )
