"""Tests for the deterministic factual CV validation service.

No LLM calls are made â€” all tests use synthetic structured CV sections and
original CV text to verify deterministic validation logic.
"""

from __future__ import annotations

import datetime
import pytest

from backend.services.cv_validator import CVValidator, CVValidationResult


# â”€â”€ Test CVs â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

ORIGINAL_CV = """
Jane Smith
Senior Software Engineer
jane@example.com | +260 97 1234567

Experience:
- Senior Developer at TechCorp (2020-2024): Built Python REST APIs with FastAPI.
  Led microservices migration. Reduced API latency by 40%.
- Developer at DataStart (2018-2020): Built Python data pipelines.
  Used PostgreSQL and Docker.

Skills: Python, FastAPI, PostgreSQL, Docker, Git, Linux
Education: BSc Computer Science, University of Zambia (2014-2018)
Certifications: AWS Certified Solutions Architect
"""

# â”€â”€ Test cases â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


class TestSupportedClaims:
    """Claims that are directly traceable to the original CV text."""

    def test_supported_employer_passes(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Senior Developer", "company": "TechCorp", "dates": "2020-2024",
             "details": ["Built Python REST APIs with FastAPI"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid
        assert len(result.unsupported_claims) == 0

    def test_supported_skill_passes(self):
        sections = [{"heading": "Skills", "type": "skills", "items": [
            "Python", "FastAPI", "PostgreSQL", "Docker",
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid

    def test_supported_education_passes(self):
        sections = [{"heading": "Education", "type": "education", "items": [
            {"institution": "University of Zambia", "qualification": "BSc Computer Science",
             "dates": "2014-2018"},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid

    def test_supported_certification_passes(self):
        sections = [{"heading": "Certifications", "type": "certifications", "items": [
            "AWS Certified Solutions Architect",
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid


class TestUnsupportedClaims:
    """Claims that have no basis in the original CV text."""

    def test_fabricated_employer_fails(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Senior Developer", "company": "Google", "dates": "2020-2024",
             "details": ["Built Python REST APIs"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert not result.is_valid
        assert len(result.unsupported_claims) == 1
        assert "Google" in result.unsupported_claims[0]["claim"]

    def test_fabricated_date_fails(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Developer", "company": "DataStart", "dates": "2025-2027",
             "details": ["Built Python data pipelines"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert not result.is_valid
        claim_text = " ".join(c["detail"] for c in result.unsupported_claims)
        assert "2025" in claim_text or "2027" in claim_text

    def test_fabricated_institution_fails(self):
        sections = [{"heading": "Education", "type": "education", "items": [
            {"institution": "Harvard University", "qualification": "MBA",
             "dates": "2014-2018"},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert not result.is_valid

    def test_fabricated_skill_flagged(self):
        sections = [{"heading": "Skills", "type": "skills", "items": [
            "Python", "Kubernetes",
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        # Kubernetes is not in the original â€” should be needs_confirmation at minimum
        all_findings = result.findings
        k8s_finding = [f for f in all_findings if "Kubernetes" in f.get("claim", "")]
        assert len(k8s_finding) == 1
        assert k8s_finding[0]["classification"] in ("needs_confirmation", "unsupported")


class TestReasonableRewording:
    """Claims that are supported but reworded."""

    def test_reworded_title_accepted(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Lead Software Engineer", "company": "TechCorp", "dates": "2020-2024",
             "details": ["Architected and delivered Python REST APIs using FastAPI"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        # Should pass because employer and dates match; title is a rewording
        assert result.is_valid


class TestQuantifiedFigures:
    """Quantified achievement validation."""

    def test_supported_figure_passes(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Senior Developer", "company": "TechCorp", "dates": "2020-2024",
             "details": ["Reduced API latency by 40%"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid

    def test_fabricated_figure_flagged(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Senior Developer", "company": "TechCorp", "dates": "2020-2024",
             "details": ["Increased revenue by 500%"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        # "500%" is not in the original â€” should be flagged
        all_findings = result.findings + result.warnings + result.unsupported_claims
        fig_finding = [f for f in all_findings if "500" in f.get("claim", "") or "500" in f.get("detail", "")]
        assert len(fig_finding) >= 1
        assert fig_finding[0]["classification"] in ("needs_confirmation", "unsupported")


class TestContactAndOriginalSections:
    """Contact and 'original' sourced sections should always pass."""

    def test_contact_section_always_supported(self):
        sections = [{"heading": "Contact", "type": "contact",
                      "content": "Jane Smith\njane@example.com", "source": "original"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid

    def test_original_source_sections_pass(self):
        sections = [{"heading": "Education", "type": "education", "items": [
            "BSc Computer Science, University of Zambia",
        ], "source": "original"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid


class TestEmptyOriginal:
    """When no original CV text is available, validation should pass with a note."""

    def test_empty_original_passes(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Developer", "company": "AnyCompany", "dates": "2020-2024",
             "details": ["Did things"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, "")
        assert result.is_valid
        assert "skipped" in result.validation_summary.lower()


class TestValidationSummary:
    """The validation summary should be human-readable."""

    def test_all_supported_summary(self):
        sections = [{"heading": "Contact", "type": "contact",
                      "content": "Jane Smith", "source": "original"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert "supported" in result.validation_summary.lower()

    def test_unsupported_summary(self):
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Developer", "company": "Google", "dates": "2020-2024",
             "details": ["Did things"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert "unsupported" in result.validation_summary.lower()

    def test_to_dict_produces_valid_json(self):
        sections = [{"heading": "Contact", "type": "contact",
                      "content": "Jane Smith", "source": "original"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        d = result.to_dict()
        assert isinstance(d, dict)
        assert "is_valid" in d
        assert "unsupported_claims" in d
        assert "warnings" in d
        assert "findings" in d
        assert "validation_summary" in d


# ---------------------------------------------------------------------------
# Employer-validation fix: multi-token matching
# ---------------------------------------------------------------------------

# Original text reflecting the actual CV content, with section headings so
# the section-scoped extraction is exercised.
# - "eHemp House Zambia Limited" is the full employer name on record.
# - "Google Africa Developer Training Program" is a mentoring entry that
#   appears inside PROFESSIONAL EXPERIENCE (realistic), so "google" IS in
#   the employment-section evidence.  "Google Healthcare" still fails because
#   "healthcare" is absent â†’ 1/2 tokens â†’ below min_needed=2.
MWANSA_CV_TEXT = """
MWANSA MATIMBA

PROFESSIONAL EXPERIENCE

Managing Partner, React Digital Consulting (Jun 2019 - Present)
Develop business plans and financial models for SMEs.

HR Manager, eHemp House Zambia Limited (Jul 2020 - Jan 2021)
Supported HR administration and staff coordination.

Associate / Consultant, Laura & Partners Consulting Limited (2015 - 2017)
Managed employment contracts and HRIS records.

Mentor, Google Africa Developer Training Program (2021 - 2022)
Held regular check-ins with learners.

Administrator, Mooh Pooh Car Hire & Tours (Jan 2022 - Apr 2022)
Maintained business records.

Training Consultant, Yojimbo Management Solutions (Mar 2021 - Aug 2021)
Prepared training materials.

EDUCATION

Bachelor of Entrepreneurship, Mulungushi University, Zambia (2008 - 2013)

RELEVANT TRAINING AND CERTIFICATES

Human Resources Management, Udemy (2021)
Business Management, Tony Elumelu Foundation (2022)
Zoho CRM, LinkedIn Learning (2021)
"""


class TestEmployerMultiTokenMatching:
    """
    Tests that employer validation requires meaningful multi-token evidence,
    not just the presence of a first word anywhere in the CV.
    """

    # â”€â”€ False-acceptance cases (must now be UNSUPPORTED) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def test_google_healthcare_is_unsupported(self):
        """'Google Healthcare' must be unsupported.

        In MWANSA_CV_TEXT the word 'Google' appears only on the mentoring line
        "Mentor, Google Africa Developer Training Program (2021 - 2022)".
        That line contains a year so it IS included in date-bearing evidence.
        However _employer_tokens("Google Healthcare") = {"google", "healthcare"};
        "healthcare" is absent from the evidence set entirely, so only 1/2
        tokens match, which is below min_needed=2 â†’ unsupported.
        """
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Paid Search Manager", "company": "Google Healthcare",
                        "dates": "2019 - Present", "details": ["Managed PPC campaigns"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert not result.is_valid, (
            "Validator passed 'Google Healthcare' â€” 'healthcare' token is absent "
            "from date-bearing CV lines, so only 1/2 tokens match (below min_needed=2)."
        )
        claims = [c["claim"] for c in result.unsupported_claims]
        assert any("Google Healthcare" in c for c in claims), f"Wrong claim flagged: {claims}"

    def test_microsoft_ads_is_unsupported_when_microsoft_only_in_skills(self):
        """'Microsoft Ads Agency' must be unsupported when 'Microsoft' only
        appears in a skills/software context, not as an employer."""
        orig = "Skills: Microsoft Word, Excel, PowerPoint. React Digital Consulting 2019-Present."
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Paid Media Manager", "company": "Microsoft Ads Agency",
                        "dates": "2020 - 2022", "details": ["Ran display campaigns"]}]},
        ]
        result = CVValidator.validate(sections, orig)
        assert not result.is_valid, (
            "Validator passed 'Microsoft Ads Agency' â€” 'Microsoft' from skills "
            "must not constitute employer evidence."
        )

    def test_laura_solutions_agency_needs_confirmation_not_unsupported(self):
        """'Laura Solutions Agency' â€” after stripping generic suffixes ('solutions',
        'agency'), only 'laura' remains, which IS in the original from 'Laura &
        Partners Consulting Limited'.  Single-token employer â†’ 1 match needed â†’
        warning (needs_confirmation) is the correct outcome, not unsupported."""
        orig = "Laura & Partners Consulting Limited 2015 - 2017. React Digital."
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Consultant", "company": "Laura Solutions Agency",
                        "dates": "2015 - 2017", "details": ["Did consulting"]}]},
        ]
        result = CVValidator.validate(sections, orig)
        # 'laura' is the only meaningful token and it matches â†’ needs_confirmation,
        # not unsupported.  is_valid stays True; a warning is issued.
        assert result.is_valid, (
            f"'Laura Solutions Agency' reduces to 1 meaningful token ('laura') which "
            f"matches â€” should produce a warning, not a hard block. "
            f"unsupported_claims: {result.unsupported_claims}"
        )
        warn_claims = [w["detail"] for w in result.warnings]
        assert any("Laura Solutions Agency" in w for w in warn_claims), (
            f"Expected a needs_confirmation warning mentioning 'Laura Solutions Agency'. "
            f"warnings: {result.warnings}"
        )

    # â”€â”€ Legitimate variation cases (must remain PASS) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def test_ehemp_house_matches_ehemp_zambia_limited(self):
        """'eHemp House' must pass via the token fallback.

        The original CV records 'eHemp House Zambia Limited' (not 'eHemp House'
        verbatim), so _present_in fails.  The token fallback fires:
        _employer_tokens('eHemp House') = {'ehemp', 'house'}.
        The date-bearing evidence set from MWANSA_CV_TEXT contains 'ehemp'
        (from 'eHemp House Zambia Limited') and 'house' is also present on that
        line, so matching_tokens = {'ehemp', 'house'} â†’ 2 â‰¥ min_needed=2 â†’ pass.
        """
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "HR Manager", "company": "eHemp House",
                        "dates": "Jul 2020 - Jan 2021", "details": ["Did HR"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert result.is_valid, (
            f"'eHemp House' should pass via token fallback â€” 'ehemp' and 'house' "
            f"both appear on the employment line 'eHemp House Zambia Limited'. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_react_digital_exact_match(self):
        """'React Digital Consulting' â€” exact match, must pass."""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Managing Partner", "company": "React Digital Consulting",
                        "dates": "Jun 2019 - Present", "details": ["Ran the business"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert result.is_valid, (
            f"'React Digital Consulting' should pass. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_mooh_pooh_exact_match(self):
        """'Mooh Pooh Car Hire & Tours' â€” exact match, must pass."""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Administrator", "company": "Mooh Pooh Car Hire & Tours",
                        "dates": "Jan 2022 - Apr 2022", "details": ["Admin work"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert result.is_valid, (
            f"'Mooh Pooh Car Hire & Tours' should pass. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_laura_partners_consulting_limited_exact_match(self):
        """Full 'Laura & Partners Consulting Limited' must pass exactly."""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Consultant", "company": "Laura & Partners Consulting Limited",
                        "dates": "2015 - 2017", "details": ["Consulting"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert result.is_valid, (
            f"'Laura & Partners Consulting Limited' should pass. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_laura_partners_abbreviated_needs_confirmation(self):
        """'Laura & Partners' abbreviated form â€” 'laura' and 'partners' both
        appear in the original, so at least 2 tokens match â†’ needs_confirmation
        (warning), not unsupported."""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "HR Associate", "company": "Laura & Partners",
                        "dates": "2015 - 2017", "details": ["HR consulting"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        # 2 tokens ("laura" and "partners") match â€” warning allowed, not block
        # is_valid can be True (needs_confirmation does not block)
        assert result.is_valid, (
            f"'Laura & Partners' abbreviated should be a warning, not unsupported. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_yojimbo_management_solutions(self):
        """'Yojimbo Management Solutions' must pass â€” 'yojimbo' is unique."""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Training Consultant",
                        "company": "Yojimbo Management Solutions",
                        "dates": "Mar 2021 - Aug 2021", "details": ["Trained people"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert result.is_valid, (
            f"'Yojimbo Management Solutions' should pass. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_google_africa_developer_training_exact_match(self):
        """'Google Africa Developer Training Program' â€” the full original name
        must still pass verbatim."""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Mentor", "company": "Google Africa Developer Training Program",
                        "dates": "2021 - 2022", "details": ["Mentored developers"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert result.is_valid, (
            f"Full original employer name must pass. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_completely_fabricated_employer_unsupported(self):
        """An employer with no tokens in the original must always be unsupported."""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Manager", "company": "Accenture Digital Africa",
                        "dates": "2020 - 2022", "details": ["Consulting"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert not result.is_valid, (
            "Completely fabricated employer must be unsupported."
        )

    def test_tony_elumelu_as_employer_rejected(self):
        """'Tony Elumelu Foundation' appears only under RELEVANT TRAINING AND
        CERTIFICATES, not in PROFESSIONAL EXPERIENCE.

        With section-scoped verbatim matching, it must not pass as an employer.
        The employment-section text does not contain 'Tony Elumelu Foundation',
        so the verbatim check fails; the token fallback also finds no matching
        tokens in the employment evidence â†’ unsupported.
        """
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Business Advisor",
                        "company": "Tony Elumelu Foundation",
                        "dates": "2022 - Present",
                        "details": ["Advised SMEs"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert not result.is_valid, (
            "'Tony Elumelu Foundation' is in the training section only and "
            "must be unsupported as an employer claim."
        )

    def test_mulungushi_university_as_employer_rejected(self):
        """'Mulungushi University' appears only under EDUCATION.

        The employment-section text does not contain it, so both the verbatim
        and token fallback checks fail â†’ unsupported.
        """
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Research Officer",
                        "company": "Mulungushi University",
                        "dates": "2008 - 2013",
                        "details": ["Did research"]}]},
        ]
        result = CVValidator.validate(sections, MWANSA_CV_TEXT)
        assert not result.is_valid, (
            "'Mulungushi University' is in the EDUCATION section only and "
            "must be unsupported as an employer claim."
        )

    # â”€â”€ False-heading-detection regression tests â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def test_google_africa_developer_training_program_accepted_as_employer(self):
        """Regression: 'Google Africa Developer Training Program' must NOT be
        treated as a section-close heading even though it contains 'Training'.

        This is the exact defect that was introduced when _NON_EMPLOYMENT_HEADINGS
        used re.search instead of re.match: the word 'Training' mid-string caused
        the employer line to close the employment window and exclude itself from
        evidence, making the claim unsupported.

        In a two-line CV format the date is on the role line; the employer name
        is on the following line without a year.  With the fix the employer line
        is correctly retained in the employment section.
        """
        cv_with_two_line_format = """
PROFESSIONAL EXPERIENCE

Mentor, 2021 - 2022
Google Africa Developer Training Program
Held regular check-ins with learners.

EDUCATION

Bachelor of Entrepreneurship, Mulungushi University (2008 - 2013)
"""
        sections = [
            {"heading": "Professional Experience", "type": "experience",
             "source": "rewritten",
             "items": [{"title": "Mentor",
                        "company": "Google Africa Developer Training Program",
                        "dates": "2021 - 2022",
                        "details": ["Held regular check-ins"]}]},
        ]
        result = CVValidator.validate(sections, cv_with_two_line_format)
        assert result.is_valid, (
            "'Google Africa Developer Training Program' must be accepted â€” it "
            "is a real employer inside PROFESSIONAL EXPERIENCE, not a heading. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_relevant_training_and_certificates_still_closes_employment_section(self):
        """'RELEVANT TRAINING AND CERTIFICATES' must still close the employment
        window even though it starts with 'RELEVANT', not 'TRAINING'.

        The optional leading-qualifier prefix in _NON_EMPLOYMENT_HEADINGS covers
        exactly this heading pattern.
        """
        cv = """
PROFESSIONAL EXPERIENCE

Managing Partner, React Digital Consulting (Jun 2019 - Present)
Develop business plans.

RELEVANT TRAINING AND CERTIFICATES

Human Resources Management, Udemy (2021)
Tony Elumelu Foundation Business Management (2022)
"""
        # Tony Elumelu Foundation is in the training section; claiming it as
        # an employer must be rejected.
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Business Advisor",
                        "company": "Tony Elumelu Foundation",
                        "dates": "2022 - Present",
                        "details": ["Advised SMEs"]}]},
        ]
        result = CVValidator.validate(sections, cv)
        assert not result.is_valid, (
            "'RELEVANT TRAINING AND CERTIFICATES' must close the employment "
            "section so that Tony Elumelu Foundation is not accepted as an employer."
        )

    def test_training_solutions_international_accepted_as_employer(self):
        """An employer whose name starts with 'Training' â€” e.g. 'Training
        Solutions International' â€” must NOT close the employment section.

        The vocabulary-based heading check recognises only lines where EVERY
        word is a known heading word or connector.  'Training Solutions
        International' contains 'solutions' and 'international' which are not
        in the heading vocabulary, so the line is NOT treated as a heading and
        stays inside the employment section.

        This test uses the two-line CV format (role+date on one line, employer
        on the next) to prove the employer line is retained.
        """
        cv_with_training_employer = """
PROFESSIONAL EXPERIENCE

Business Analyst, Jan 2020 - Dec 2021
Training Solutions International
Delivered analytical reports.

EDUCATION
BSc, University of Zambia (2015)
"""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Business Analyst",
                        "company": "Training Solutions International",
                        "dates": "Jan 2020 - Dec 2021",
                        "details": ["Delivered analytical reports"]}]},
        ]
        result = CVValidator.validate(sections, cv_with_training_employer)
        # The employer name is on its own line (no year) inside the employment
        # section.  With the vocabulary-based heading check, "Training Solutions
        # International" is NOT a heading (contains non-heading words), so the
        # line is retained in employment_lines.  _present_in finds it verbatim.
        assert result.is_valid, (
            "'Training Solutions International' on its own line must stay inside "
            "the employment section and pass verbatim. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    # â”€â”€ Heading-detection sentinel regression â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def test_education_only_cv_does_not_accept_education_org_as_employer(self):
        """A CV with EDUCATION and RELEVANT TRAINING AND CERTIFICATES headings
        but NO employment section must not fall back to full-text matching.

        _extract_employment_section_text returns "" (not None) when headings
        exist but no employment section was found.  The caller must use the
        empty string as evidence text â€” not the full CV â€” so organisations
        appearing only in education/training sections are rejected as
        employers.
        """
        cv_with_education_only = """
EDUCATION

Bachelor of Entrepreneurship, Mulungushi University, Zambia (2008 - 2013)

RELEVANT TRAINING AND CERTIFICATES

Human Resources Management, Udemy (2021)
Business Management, Tony Elumelu Foundation (2022)
"""
        sections = [
            {"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": "Student",
                        "company": "Mulungushi University",
                        "dates": "2008 - 2013",
                        "details": ["Studied entrepreneurship"]}]},
        ]
        result = CVValidator.validate(sections, cv_with_education_only)
        assert not result.is_valid, (
            "'Mulungushi University' appears only under EDUCATION â€” must not be "
            "accepted as an employer when no employment section exists. "
            f"unsupported_claims: {result.unsupported_claims}"
        )


class TestEducationTokenOverlapFix:
    """F5 regression: education institution must use min(2,N)-token overlap, not first-word."""

    def test_first_word_only_institution_rejected(self):
        """'University of Cape Town' must fail when original only contains
        'University of Zambia' â€” 'university' alone must not be sufficient
        because 'cape' and 'town' are absent."""
        sections = [{"heading": "Education", "type": "education", "items": [
            {"institution": "University of Cape Town",
             "qualification": "BSc Engineering", "dates": "2010-2014"},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        # Only "university" matches; "cape" and "town" are absent â†’ 1/3 tokens < min_needed=2
        assert not result.is_valid

    def test_verbatim_institution_still_passes(self):
        """Institution present verbatim must still pass after the fix."""
        sections = [{"heading": "Education", "type": "education", "items": [
            {"institution": "University of Zambia",
             "qualification": "BSc Computer Science", "dates": "2014-2018"},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid

    def test_single_token_institution_requires_one_match(self):
        """A one-word institution name requires 1 matching token (min(2,1)=1)."""
        # ORIGINAL_CV contains "University of Zambia" â€” test that an abbreviated
        # single-token institution passes when the one meaningful token is present.
        sections = [{"heading": "Education", "type": "education", "items": [
            {"institution": "Zambia",
             "qualification": "BSc Computer Science", "dates": "2014-2018"},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        # "zambia" IS in ORIGINAL_CV (from "University of Zambia") â†’ 1/1 match â†’ passes
        assert result.is_valid


class TestSummaryQuantFigureReclassification:
    """F4 regression: unrecognised summary figures must set is_valid=False."""

    def test_fabricated_summary_percent_sets_is_valid_false(self):
        """A percent figure absent from the original in a summary section must block."""
        sections = [{"heading": "Summary", "type": "summary",
                     "content": "Drove a 95% improvement in team productivity.",
                     "items": [], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        # 95% is not in ORIGINAL_CV
        assert not result.is_valid

    def test_supported_summary_figure_passes(self):
        """A figure present verbatim in the original must still pass."""
        orig = "Reduced API latency by 40%."
        sections = [{"heading": "Summary", "type": "summary",
                     "content": "Drove a 40% reduction in API latency.",
                     "items": [], "source": "rewritten"}]
        result = CVValidator.validate(sections, orig)
        assert result.is_valid

    def test_no_figure_summary_passes(self):
        """A summary section with no quantified figures must pass unconditionally."""
        sections = [{"heading": "Summary", "type": "summary",
                     "content": "Experienced software engineer with strong Python skills.",
                     "items": [], "source": "rewritten"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.is_valid


class TestSkippedSentinelInToDict:
    """Design-review: CVValidationResult.to_dict() must emit skipped=False."""

    def test_to_dict_has_skipped_false_on_success(self):
        sections = [{"heading": "Contact", "type": "contact",
                     "content": "Jane Smith", "source": "original"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        d = result.to_dict()
        assert "skipped" in d
        assert d["skipped"] is False

    def test_to_dict_has_all_required_keys(self):
        sections = [{"heading": "Contact", "type": "contact",
                     "content": "Jane Smith", "source": "original"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        d = result.to_dict()
        for key in ("is_valid", "skipped", "unsupported_claims", "warnings",
                    "findings", "validation_summary"):
            assert key in d, f"Missing key: {key}"


class TestEmptySourceFailClosed:
    """Empty/whitespace-only original CV text must produce skipped=True,
    not is_valid=True with skipped=False."""

    def test_empty_source_produces_skipped_true(self):
        """Empty source text must set skipped=True so export is blocked."""
        sections = [{"heading": "Experience", "type": "experience", "items": [
            {"title": "Manager", "company": "Totally Fabricated Corp",
             "dates": "2020-2021", "details": ["Built everything"]},
        ], "source": "rewritten"}]
        result = CVValidator.validate(sections, "")
        assert result.skipped is True
        d = result.to_dict()
        assert d["skipped"] is True
        assert d["is_valid"] is True  # nothing was contradicted, but nothing was verified

    def test_whitespace_only_source_produces_skipped_true(self):
        """Whitespace-only source text must also be treated as skipped."""
        sections = [{"heading": "Summary", "type": "summary",
                     "content": "Increased revenue by 999%.", "items": [],
                     "source": "rewritten"}]
        result = CVValidator.validate(sections, "   \n\t  \n  ")
        assert result.skipped is True
        d = result.to_dict()
        assert d["skipped"] is True

    def test_empty_source_does_not_catch_fabricated_content(self):
        """With empty source, fabricated employers and figures must NOT be
        flagged as unsupported (because no comparison was possible).  The
        protection is the skipped=True flag, not unsupported_claims."""
        sections = [
            {"heading": "Experience", "type": "experience", "items": [
                {"title": "CTO", "company": "Totally Fabricated Corp",
                 "dates": "2020-2021",
                 "details": ["Increased revenue by 999%"]},
            ], "source": "rewritten"},
            {"heading": "Summary", "type": "summary",
             "content": "Increased revenue by 999%.", "items": [],
             "source": "rewritten"},
        ]
        result = CVValidator.validate(sections, "")
        assert result.skipped is True
        assert len(result.unsupported_claims) == 0  # no comparison ran

    def test_valid_source_still_produces_skipped_false(self):
        """Normal validation with real source text must still produce skipped=False."""
        sections = [{"heading": "Contact", "type": "contact",
                     "content": "Jane Smith", "source": "original"}]
        result = CVValidator.validate(sections, ORIGINAL_CV)
        assert result.skipped is False
        d = result.to_dict()
        assert d["skipped"] is False


class TestCVValidationResultBackwardCompat:
    """Backward-compatibility for the new ``skipped`` field on
    ``CVValidationResult``.

    The field was added with ``default=False`` so that existing callers that do
    not pass ``skipped`` continue to get ``False`` (genuine validation ran and
    was not skipped).  These tests guard against accidental changes to the
    default or to ``to_dict()`` serialization.
    """

    def test_constructor_without_skipped_defaults_to_false(self):
        """Old-style constructor call (no ``skipped`` argument) must default
        to ``False``, meaning validation genuinely ran."""
        result = CVValidationResult(is_valid=True)
        assert result.skipped is False

    def test_constructor_without_skipped_serializes_as_false(self):
        """``to_dict()`` on an old-style result must emit ``skipped: False``."""
        result = CVValidationResult(is_valid=True, validation_summary="ok")
        d = result.to_dict()
        assert d["skipped"] is False

    def test_constructor_with_skipped_true_serializes_correctly(self):
        """Explicit ``skipped=True`` must propagate through ``to_dict()``."""
        result = CVValidationResult(is_valid=True, skipped=True,
                                    validation_summary="skipped")
        d = result.to_dict()
        assert d["skipped"] is True

    def test_old_validation_dict_without_skipped_key_is_safe(self):
        """A validation dict from the committed code (pre-``skipped`` field)
        must not crash any consumer.  ``_check_export_allowed`` uses
        ``.get('skipped')`` which returns ``None`` (falsy) for absent keys,
        so old dicts fall through to the ``is_valid`` check â€” safe."""
        old_dict = {
            "is_valid": True,
            "unsupported_claims": [],
            "warnings": [],
            "findings": [],
            "validation_summary": "All verifiable claims are supported.",
        }
        # Simulate what _check_export_allowed does:
        skipped = old_dict.get("skipped")  # None â€” falsy
        is_valid = old_dict.get("is_valid", True)
        # Old clean-pass dict â†’ not blocked
        assert not skipped
        assert is_valid is True

    def test_old_validation_dict_with_is_valid_false_still_blocks(self):
        """An old dict with ``is_valid: False`` (no ``skipped`` key) must still
        be blocked by the export guard."""
        old_dict = {
            "is_valid": False,
            "unsupported_claims": [{"claim": "Employer: 'Google'"}],
            "warnings": [],
            "findings": [],
            "validation_summary": "1 unsupported claim(s) detected.",
        }
        skipped = old_dict.get("skipped")  # None â€” falsy
        is_valid = old_dict.get("is_valid", True)
        # Old failed-validation dict â†’ blocked by is_valid=False
        assert not skipped  # no skipped key
        assert not is_valid  # blocked


class TestMalformedValidationDict:
    """Malformed or incomplete validation dicts must fail closed, not pass
    as clean validation."""

    def test_non_dict_validation_record_blocks(self):
        """A validation value that is not a dict must not pass."""
        from unittest.mock import MagicMock
        from backend.api.routes.tailoring import _check_export_allowed
        import fastapi
        import uuid as _uuid

        cv = MagicMock()
        cv.content = {"validation": "not a dict"}  # malformed
        cv.id = _uuid.uuid4()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)

        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_validation_dict_missing_is_valid_blocks(self):
        """A validation dict without is_valid must not pass."""
        from unittest.mock import MagicMock
        from backend.api.routes.tailoring import _check_export_allowed
        import fastapi
        import uuid as _uuid

        cv = MagicMock()
        cv.content = {"validation": {"unsupported_claims": [], "warnings": []}}
        cv.id = _uuid.uuid4()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)

        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422
        assert "incomplete" in exc_info.value.detail.lower()

    def test_validation_dict_missing_unsupported_claims_blocks(self):
        """A validation dict without unsupported_claims must not pass."""
        from unittest.mock import MagicMock
        from backend.api.routes.tailoring import _check_export_allowed
        import fastapi
        import uuid as _uuid

        cv = MagicMock()
        cv.content = {"validation": {"is_valid": True, "warnings": []}}
        cv.id = _uuid.uuid4()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)

        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_validation_dict_missing_warnings_blocks(self):
        """A validation dict without warnings must not pass."""
        from unittest.mock import MagicMock
        from backend.api.routes.tailoring import _check_export_allowed
        import fastapi
        import uuid as _uuid

        cv = MagicMock()
        cv.content = {"validation": {"is_valid": True, "unsupported_claims": []}}
        cv.id = _uuid.uuid4()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)

        with pytest.raises(fastapi.HTTPException) as exc_info:
            _check_export_allowed(cv)
        assert exc_info.value.status_code == 422

    def test_old_complete_dict_without_skipped_still_allowed(self):
        """An old dict with all required fields but no skipped key is
        structurally valid and should be allowed if is_valid=True."""
        from unittest.mock import MagicMock
        from backend.api.routes.tailoring import _check_export_allowed
        import uuid as _uuid

        cv = MagicMock()
        cv.content = {"validation": {
            "is_valid": True,
            "unsupported_claims": [],
            "warnings": [],
            "findings": [],
            "validation_summary": "All verifiable claims are supported.",
        }}
        cv.id = _uuid.uuid4()
        cv.created_at = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)

        # Should NOT raise â€” the dict is structurally complete.
        _check_export_allowed(cv)


# ---------------------------------------------------------------------------
# False-positive fix: split-line employer format
#
# The real CV has employer/role/dates on separate lines.  The validator must
# harvest employer tokens from complete employment entries (blocks), not only
# from lines that carry a 4-digit year.
# ---------------------------------------------------------------------------

# A representative CV that mirrors the real user's CV structure:
# employer on its own line, role + dates on the next, bullets follow.
SPLIT_LINE_CV = """
MWANSA MATIMBA

PROFESSIONAL EXPERIENCE

Laura & Partners
Associate/Consultant | 2015 - 2017
Managed employment contracts and HRIS records.

React Digital Consulting
Managing Partner | 2019 - Present
Developed business plans and financial models.

Mooh Pooh Car Hire & Tours
Administrator | Jan 2022 - Apr 2022
Maintained business records.

eHemp House
HR Manager / Risk & Data Analyst | Jul 2020 - Jan 2021
Supported HR administration and staff coordination.

Google Africa Developer Program
Mentor | 2021 - 2022
Held regular check-ins with learners.

EDUCATION

Bachelor of Entrepreneurship, Mulungushi University (2008 - 2013)

RELEVANT TRAINING AND CERTIFICATES

Human Resources Management, Udemy (2021)
Business Management, Tony Elumelu Foundation (2022)
"""


def _exp_section(company: str, title: str, dates: str, detail: str = "Some work done") -> list[dict]:
    """Shorthand: single experience section with one item."""
    return [{"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": title, "company": company, "dates": dates,
                        "details": [detail]}]}]


class TestFalsePositiveEmployerFix:
    """Regression tests covering the five confirmed false-positive employers.

    Each test uses SPLIT_LINE_CV (employer/role/dates on separate lines) to
    confirm that employer evidence is harvested from complete employment entries,
    not just date-bearing lines.
    """

    # 1. Laura and Partners Consulting Limited

    def test_laura_and_partners_consulting_limited_supported(self):
        """'Laura and Partners Consulting Limited' (AI variant with 'and' instead
        of '&' and full suffix) must resolve to supported or needs_confirmation
        when the original CV shows 'Laura & Partners'.

        Normalization: 'and' <-> '&', strip 'consulting' and 'limited' ->
        'laura partners' on both sides -> full token match in one entry.
        """
        result = CVValidator.validate(
            _exp_section("Laura and Partners Consulting Limited", "Consultant",
                         "2015 - 2017"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'Laura and Partners Consulting Limited' must not be unsupported. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_laura_ampersand_partners_consulting_limited_supported(self):
        """'Laura & Partners Consulting Limited' (using '&') must also resolve
        to supported or needs_confirmation."""
        result = CVValidator.validate(
            _exp_section("Laura & Partners Consulting Limited", "Consultant",
                         "2015 - 2017"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'Laura & Partners Consulting Limited' must not be unsupported. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    # 2. React Digital Consulting

    def test_react_digital_consulting_split_line_supported(self):
        """'React Digital Consulting' in split-line CV format must pass."""
        result = CVValidator.validate(
            _exp_section("React Digital Consulting", "Managing Partner",
                         "2019 - Present"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'React Digital Consulting' must be supported (verbatim match). "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    # 3. Mooh Pooh Car Hire & Tours

    def test_mooh_pooh_split_line_supported(self):
        """'Mooh Pooh Car Hire & Tours' in split-line CV format must pass."""
        result = CVValidator.validate(
            _exp_section("Mooh Pooh Car Hire & Tours", "Administrator",
                         "Jan 2022 - Apr 2022"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'Mooh Pooh Car Hire & Tours' must be supported. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    # 4. eHemp House Zambia Limited

    def test_ehemp_house_zambia_limited_supported(self):
        """'eHemp House Zambia Limited' (AI variant) vs CV entry 'eHemp House'.

        After normalizing: strip 'zambia' (geo) and 'limited' (suffix),
        leaving 'ehemp house'; the CV entry 'eHemp House' normalizes identically
        -> full token match in one employment entry.
        """
        result = CVValidator.validate(
            _exp_section("eHemp House Zambia Limited", "HR Manager",
                         "Jul 2020 - Jan 2021"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'eHemp House Zambia Limited' must not be unsupported. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_ehemp_house_exact_split_line_supported(self):
        """'eHemp House' exact name against split-line CV must pass."""
        result = CVValidator.validate(
            _exp_section("eHemp House", "HR Manager", "Jul 2020 - Jan 2021"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'eHemp House' must be supported. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    # 5. Google Africa Developer Training Program

    def test_google_africa_developer_training_program_needs_confirmation(self):
        """'Google Africa Developer Training Program' vs CV entry 'Google Africa
        Developer Program'.

        Shared meaningful tokens: google, developer, program (africa is a geo
        word stripped from both sides).  The difference: 'training' in the claim
        has no counterpart in the CV entry ('mentor' is the role, not the
        employer), so the full token set does not match within one entry.

        3 of 4 tokens match within one entry -> multi-token partial match ->
        needs_confirmation (warning), NOT unsupported.  is_valid stays True.
        """
        result = CVValidator.validate(
            _exp_section("Google Africa Developer Training Program", "Mentor",
                         "2021 - 2022"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'Google Africa Developer Training Program' must not be unsupported "
            "(3 shared tokens in one entry -> needs_confirmation). "
            f"unsupported_claims: {result.unsupported_claims}"
        )
        assert not result.unsupported_claims, (
            f"Must not be unsupported: {result.unsupported_claims}"
        )
        # The employer must have produced a needs_confirmation warning
        # (possible name variant), not a silent pass.
        assert any(
            "Google Africa Developer Training Program" in w["detail"]
            for w in result.warnings
        ), (
            "Expected a needs_confirmation warning for the Google programme name "
            f"variant. warnings: {result.warnings}"
        )


class TestEmployerNameNormalization:
    """Employer name normalization: &/and, Ltd/Limited, country suffixes,
    punctuation variants."""

    def test_ampersand_vs_and(self):
        """'Mooh Pooh Car Hire and Tours' (and) must match 'Mooh Pooh Car Hire & Tours'."""
        result = CVValidator.validate(
            _exp_section("Mooh Pooh Car Hire and Tours", "Administrator",
                         "Jan 2022 - Apr 2022"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'Mooh Pooh Car Hire and Tours' must match '& Tours' via normalization. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_limited_suffix_stripped(self):
        """'React Digital Consulting Limited' must still match 'React Digital Consulting'."""
        result = CVValidator.validate(
            _exp_section("React Digital Consulting Limited", "Managing Partner",
                         "2019 - Present"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'React Digital Consulting Limited' must match via suffix stripping. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_country_suffix_stripped(self):
        """'eHemp House Zambia' (country suffix) must still match 'eHemp House'."""
        result = CVValidator.validate(
            _exp_section("eHemp House Zambia", "HR Manager", "Jul 2020 - Jan 2021"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'eHemp House Zambia' must match via geo-suffix stripping. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_punctuation_variant(self):
        """Minor punctuation differences must not cause false positives."""
        result = CVValidator.validate(
            _exp_section("React-Digital Consulting", "Managing Partner",
                         "2019 - Present"),
            SPLIT_LINE_CV,
        )
        assert result.is_valid, (
            "'React-Digital Consulting' must match 'React Digital Consulting'. "
            f"unsupported_claims: {result.unsupported_claims}"
        )


class TestSeparateEmployerDateLines:
    """Employer evidence must be found even when no single line contains both
    the employer name and a year."""

    def test_employer_line_without_year_still_evidence(self):
        """When employer is on one line and dates are on the next, the employer
        name must still be found as valid evidence."""
        cv = """
PROFESSIONAL EXPERIENCE

Acme Widgets Ltd
Senior Engineer | 2018 - 2022
Built widgets.

EDUCATION
BSc, State University (2014)
"""
        result = CVValidator.validate(
            _exp_section("Acme Widgets", "Senior Engineer", "2018 - 2022"),
            cv,
        )
        assert result.is_valid, (
            "Employer on a separate line from dates must still be evidence. "
            f"unsupported_claims: {result.unsupported_claims}"
        )

    def test_role_dates_line_does_not_need_to_contain_employer(self):
        """Dates may appear on a different line from the employer name."""
        cv = """
Professional Experience

BrightPath Analytics
Data Analyst | Jan 2020 - Dec 2021
Analysed data.

SKILLS
SQL, Python
"""
        result = CVValidator.validate(
            _exp_section("BrightPath Analytics", "Data Analyst", "Jan 2020 - Dec 2021"),
            cv,
        )
        assert result.is_valid, (
            "Employer on its own line (no year) must be accepted. "
            f"unsupported_claims: {result.unsupported_claims}"
        )


class TestFabricatedEmployerStillRejected:
    """Genuinely fabricated employers that do not appear in the original CV
    must still be classified as unsupported."""

    def test_acme_quantum_dynamics_unsupported(self):
        """'Acme Quantum Dynamics Corporation' has no tokens in the split-line CV."""
        result = CVValidator.validate(
            _exp_section("Acme Quantum Dynamics Corporation", "Manager",
                         "2020 - 2022"),
            SPLIT_LINE_CV,
        )
        assert not result.is_valid, (
            "Completely fabricated employer must be unsupported. "
            f"findings: {result.findings}"
        )
        assert any("Acme Quantum Dynamics" in c["claim"] for c in result.unsupported_claims), (
            f"Wrong claim flagged: {result.unsupported_claims}"
        )

    def test_unrelated_tokens_unsupported(self):
        """An employer with no tokens in the employment section must still fail."""
        result = CVValidator.validate(
            _exp_section("Nebula Technologies Ltd", "Engineer", "2018 - 2020"),
            SPLIT_LINE_CV,
        )
        assert not result.is_valid, (
            "'Nebula Technologies' (no tokens in SPLIT_LINE_CV) must be unsupported."
        )


# ---------------------------------------------------------------------------
# Evidence-aware CV tailoring: per-bullet duty grounding, summary claims,
# and education qualification preservation.
# ---------------------------------------------------------------------------

# Fixture CV based on verified source evidence for the four employers.
# EDUCATION section uses an explicit heading so the education extractor works.
EVIDENCE_CV = """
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

Mooh Pooh Car Hire & Tours
Administrator | Jan 2022 - Apr 2022
Daily office operations and fleet-management logistics.
Maintain office records and payroll-system data.
Client contracts and agreements.
Financial reporting.
Office communications and client relationship management.

Laura & Partners Consulting Limited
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

EDUCATION

Bachelor of Entrepreneurship, Mulungushi University, Zambia (2008 - 2013)

RELEVANT TRAINING AND CERTIFICATES

Human Resources Management, Udemy (2021)
Business Management, Tony Elumelu Foundation (2022)
"""


def _make_exp_section(company: str, title: str, dates: str, details: list[str]) -> list[dict]:
    """Return a minimal sections list with one experience item."""
    return [{"heading": "Experience", "type": "experience", "source": "rewritten",
             "items": [{"title": title, "company": company,
                        "dates": dates, "details": details}]}]


class TestDutiesNotTransferredBetweenEmployers:
    """Duty bullets must only be validated against the matched employer's own
    evidence — not transferred from another employer."""

    def test_genuine_react_bullet_supported(self):
        """A genuine React Digital Consulting duty bullet must be supported."""
        result = CVValidator.validate(
            _make_exp_section(
                "React Digital Consulting",
                "Managing Partner",
                "2019 - Present",
                ["Draft correspondence, business plans and reports"],
            ),
            EVIDENCE_CV,
        )
        assert result.is_valid, (
            "A genuine React bullet must be supported. "
            f"unsupported: {result.unsupported_claims}"
        )

    def test_laura_bullet_under_react_unsupported(self):
        """A recruitment duty (documented only under Laura & Partners) must be
        unsupported when attributed to React Digital Consulting."""
        result = CVValidator.validate(
            _make_exp_section(
                "React Digital Consulting",
                "Managing Partner",
                "2019 - Present",
                ["Recruitment, candidate sourcing and orientation and onboarding"],
            ),
            EVIDENCE_CV,
        )
        assert not result.is_valid, (
            "A Laura & Partners recruitment bullet under React must be "
            "unsupported (cross-employer transfer). "
            f"unsupported: {result.unsupported_claims}"
        )
        assert any(
            "different employer" in c["detail"] or "cross" in c["detail"].lower()
            or "different" in c["detail"].lower()
            for c in result.unsupported_claims
        ), (
            f"Expected cross-employer detail. unsupported: {result.unsupported_claims}"
        )


class TestStatutoryClaimsRejected:
    """NAPSA, NHIMA and TPIN nowhere in the CV — bullets claiming these must
    be unsupported regardless of the employer."""

    def test_napsa_nhima_tpin_bullet_under_react_unsupported(self):
        """'NAPSA, NHIMA and TPIN statutory registrations' under React must
        be unsupported — these acronyms appear nowhere in the CV."""
        result = CVValidator.validate(
            _make_exp_section(
                "React Digital Consulting",
                "Managing Partner",
                "2019 - Present",
                ["NAPSA, NHIMA and TPIN statutory registrations"],
            ),
            EVIDENCE_CV,
        )
        assert not result.is_valid, (
            "NAPSA/NHIMA/TPIN bullet must be unsupported (not in CV). "
            f"unsupported: {result.unsupported_claims}"
        )


class TestJDKeywordsCannotInventReceptionDuties:
    """JD keywords must not cause the validator to accept invented
    reception/visitor-management duties under employers that have no such
    evidence."""

    def test_reception_bullet_under_react_unsupported(self):
        """'Front desk reception and visitor management' under React must be
        unsupported — React has no reception evidence."""
        result = CVValidator.validate(
            _make_exp_section(
                "React Digital Consulting",
                "Managing Partner",
                "2019 - Present",
                ["Front desk reception and visitor management"],
            ),
            EVIDENCE_CV,
        )
        assert not result.is_valid, (
            "Reception/visitor-management bullet under React must be unsupported. "
            f"unsupported: {result.unsupported_claims}"
        )

    def test_reception_bullet_under_mooh_pooh_unsupported(self):
        """'Front desk reception and visitor management' under Mooh Pooh must
        also be unsupported — Mooh Pooh has no reception evidence."""
        result = CVValidator.validate(
            _make_exp_section(
                "Mooh Pooh Car Hire & Tours",
                "Administrator",
                "Jan 2022 - Apr 2022",
                ["Front desk reception and visitor management"],
            ),
            EVIDENCE_CV,
        )
        assert not result.is_valid, (
            "Reception bullet under Mooh Pooh must be unsupported. "
            f"unsupported: {result.unsupported_claims}"
        )


class TestTransferableSkillInSummaryAllowed:
    """A summary mentioning a skill documented under any employer must pass.
    A summary mentioning an unsupported acronym must be blocked."""

    def test_recruitment_in_summary_supported(self):
        """'Recruitment and onboarding support' — documented under Laura &
        Partners — must not be unsupported in a summary."""
        sections = [{
            "heading": "Professional Summary",
            "type": "summary",
            "content": (
                "Seasoned business operations professional with recruitment "
                "and onboarding experience."
            ),
            "items": [],
            "source": "rewritten",
        }]
        result = CVValidator.validate(sections, EVIDENCE_CV)
        summary_unsp = [
            c for c in result.unsupported_claims
            if "recruitment" in c.get("claim", "").lower()
            or "onboarding" in c.get("claim", "").lower()
        ]
        assert not summary_unsp, (
            "Summary phrase mentioning recruitment (evidenced under Laura & Partners) "
            "must not be unsupported. "
            f"unsupported: {result.unsupported_claims}"
        )

    def test_napsa_in_summary_unsupported(self):
        """'NAPSA and NHIMA compliance' in a summary must be unsupported —
        these acronyms appear nowhere in the CV."""
        sections = [{
            "heading": "Professional Summary",
            "type": "summary",
            "content": "Expert in NAPSA and NHIMA compliance for all employees.",
            "items": [],
            "source": "rewritten",
        }]
        result = CVValidator.validate(sections, EVIDENCE_CV)
        assert not result.is_valid, (
            "Summary mentioning NAPSA/NHIMA must be unsupported. "
            f"unsupported: {result.unsupported_claims}"
        )


class TestSupportedClaimsStillPass:
    """Genuine bullets from all four employers must validate as supported
    end-to-end when submitted together."""

    def test_all_four_employers_genuine_bullets_pass(self):
        """All four employers with genuine bullets must be fully supported."""
        sections = [{
            "heading": "Experience", "type": "experience", "source": "rewritten",
            "items": [
                {
                    "title": "Managing Partner",
                    "company": "React Digital Consulting",
                    "dates": "2019 - Present",
                    "details": [
                        "Primary point of contact for client inquiries via email and phone",
                        "Conduct market research",
                    ],
                },
                {
                    "title": "Administrator",
                    "company": "Mooh Pooh Car Hire & Tours",
                    "dates": "Jan 2022 - Apr 2022",
                    "details": [
                        "Client contracts and agreements",
                        "Financial reporting",
                    ],
                },
                {
                    "title": "Associate / Consultant",
                    "company": "Laura & Partners Consulting Limited",
                    "dates": "2015 - 2017",
                    "details": [
                        "Manage employment contracts",
                        "HRIS data management",
                    ],
                },
                {
                    "title": "Auditor",
                    "company": "OAG",
                    "dates": "2013 - 2015",
                    "details": [
                        "Data analysis",
                        "Audit reporting and internal controls",
                    ],
                },
            ],
        }]
        result = CVValidator.validate(sections, EVIDENCE_CV)
        assert result.is_valid, (
            "All four employers with genuine bullets must be fully supported. "
            f"unsupported: {result.unsupported_claims}\n"
            f"warnings: {result.warnings}"
        )


class TestMissingDegreeFlagged:
    """Education qualification preservation: a dropped degree must be flagged."""

    def test_missing_degree_produces_warning(self):
        """Generated education omitting 'Bachelor of Entrepreneurship' must
        produce a needs_confirmation warning."""
        # Generated education keeps an evidenced qualification name but
        # drops the degree: "Business Management" appears in the training
        # section of EVIDENCE_CV, so the item itself validates fine and the
        # only finding is the missing-degree preservation warning.
        sections = [{
            "heading": "Education", "type": "education", "source": "rewritten",
            "items": [
                {"qualification": "Business Management",
                 "institution": "Mulungushi University", "dates": "2008 - 2013"},
            ],
        }]
        result = CVValidator.validate(sections, EVIDENCE_CV)
        assert result.is_valid, (
            "The omission case must warn, not block: the generated "
            "qualification is evidenced and only the degree is missing. "
            f"unsupported: {result.unsupported_claims}"
        )
        # The warning should mention the missing original degree.
        edu_warnings = [
            w for w in result.warnings
            if "entrepreneurship" in w.get("detail", "").lower()
            or "entrepreneurship" in w.get("claim", "").lower()
        ]
        assert edu_warnings, (
            "A warning must be produced when 'Bachelor of Entrepreneurship' "
            "is not present in the generated education section. "
            f"warnings: {result.warnings}"
        )

    def test_included_degree_no_warning(self):
        """Generated education that includes 'Bachelor of Entrepreneurship'
        must produce no education-qualification warnings."""
        sections = [{
            "heading": "Education", "type": "education", "source": "rewritten",
            "items": [
                {"qualification": "Bachelor of Entrepreneurship",
                 "institution": "Mulungushi University", "dates": "2008 - 2013"},
            ],
        }]
        result = CVValidator.validate(sections, EVIDENCE_CV)
        edu_missing_warnings = [
            w for w in result.warnings
            if "original qualification" in w.get("detail", "").lower()
        ]
        assert not edu_missing_warnings, (
            "No missing-qualification warning when degree is present. "
            f"warnings: {result.warnings}"
        )

