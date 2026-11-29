"""Factual validation service for generated tailored CVs.

This module provides a **deterministic**, LLM-free validation layer that
compares each generated CV section against the original CV text.  It
classifies every claim according to whether it can be traced back to the
source document.

Claim classifications
---------------------
- ``supported``           – The claim (employer, title, date, skill, cert,
                           figure) is literally present in the original CV.
- ``reasonable_rewording`` – The substance is present but the wording has
                            been improved (checked heuristically via token
                            overlap).
- ``needs_confirmation``  – Partial match — the evidence exists but is
                            ambiguous (e.g. a skill inferred from a tool
                            name, a date range that partially matches).
- ``unsupported``         – No evidence found in the original CV text.
- ``contradicted``        – The claim directly conflicts with a verifiable
                            fact in the original (e.g. a different employer
                            name for the same date range).

The validator never calls the LLM.  It uses regular expressions and simple
string operations.  False-positive rates are acceptable for an MVP: the goal
is to catch material fabrications, not to grade every word.

Usage
-----
::

    from backend.services.cv_validator import CVValidator

    result = CVValidator.validate(generated_sections, original_cv_text)
    # result.is_valid → False if any unsupported/contradicted claim found
    # result.unsupported_claims → list[dict] with details
    # result.validation_summary → human-readable summary
    # result.findings → full per-section findings

The result dict can be stored directly under ``TailoredCV.content["validation"]``
without any schema change — the ``content`` column is ``JSON``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Regex helpers
# ---------------------------------------------------------------------------

# Years: 1960–2099
_YEAR_RE = re.compile(r"\b(19[6-9]\d|20[0-2]\d)\b")

# Quantified achievements: a number followed by %, x, $, £, K, M, or text suffixes.
# Note: \b is only placed at the start (before the digit), not the end,
# because %, $, £ are non-word characters where \b won't fire.
_QUANT_RE = re.compile(
    r"\b(\d[\d,\.]*\s*(?:%|\$|£|USD|ZMW|K|M|B|mn|bn|million|billion|times|fold))",
    re.IGNORECASE,
)

# Certification / course keywords to tighten scope
_CERT_SIGNALS = re.compile(
    r"\b(certified|certification|certificate|diploma|degree|license|licence|"
    r"AWS|Azure|GCP|PMP|PRINCE2|CISSP|CPA|ACCA|CIMA|CFA|ITIL|CompTIA|Cisco|"
    r"Oracle|Salesforce|HubSpot|Google Analytics)\b",
    re.IGNORECASE,
)


def _tokens(text: str) -> set[str]:
    """Return lowercase word tokens from *text*, removing stopwords."""
    _STOPWORDS = {
        "a", "an", "the", "and", "or", "in", "at", "of", "to", "for",
        "with", "on", "by", "from", "as", "is", "was", "were", "be",
        "been", "being", "have", "has", "had", "do", "does", "did",
        "i", "my", "we", "our", "you", "your", "their", "its",
        "this", "that", "which", "who", "how", "when", "where", "if",
    }
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if w not in _STOPWORDS and len(w) > 2}


# Generic duty/action words that are too common to serve as discriminating
# evidence for a specific employer.  Stripped before per-bullet evidence
# grounding to reduce false negatives on legitimately reworded bullets.
_DUTY_STOPWORDS: frozenset[str] = frozenset({
    "managing", "managed", "manage",
    "responsible", "responsibilities",
    "daily", "day",
    "including", "includes", "included",
    "support", "supporting", "supported",
    "assisting", "assisted", "assist",
    "ensuring", "ensured", "ensure",
    "maintaining", "maintained", "maintain",
    "overseeing", "overseen", "oversee",
    "providing", "provided", "provide",
    "handling", "handled", "handle",
    "performing", "performed", "perform",
    "conducting", "conducted", "conduct",
    "developing", "developed", "develop",
    "coordinating", "coordinated", "coordinate",
    "preparing", "prepared", "prepare",
    "implementing", "implemented", "implement",
    "monitoring", "monitored", "monitor",
    "reviewing", "reviewed", "review",
    "directing", "directed", "directs",
    "led", "leading", "spearheaded", "heading", "headed",
    "drove", "driven", "executed", "executing",
    "delivering", "delivered",
    "using", "used", "use",
    "general", "various", "multiple",
    "tasks", "task", "duties", "duty",
    "work", "working",
    "new", "current", "key", "main", "primary",
})


def _duty_tokens(text: str) -> set[str]:
    """Return meaningful lowercase tokens from a duty bullet, removing both
    standard stopwords and generic duty-action words from *_DUTY_STOPWORDS*."""
    base = _tokens(text)
    return base - _DUTY_STOPWORDS


# Generic soft-skill / career-prose words that are not verifiable factual
# claims.  A summary phrase is only flagged when its remaining meaningful
# tokens are ALL absent from the original CV.
_SOFT_SKILL_WORDS: frozenset[str] = frozenset({
    "experienced", "experience", "expertise", "experiences",
    "strong", "excellent", "exceptional", "outstanding", "proven",
    "results", "driven", "oriented", "focused", "motivated", "dedicated",
    "diligent", "proactive", "dynamic", "versatile", "adaptable",
    "communication", "communications", "interpersonal", "teamwork",
    "team", "player", "collaboration", "collaborative",
    "leadership", "organizational", "organisational", "organisation",
    "organization", "abilities", "ability", "aptitude", "skills",
    "skill", "offering", "bringing", "combining", "seeking", "looking",
    "opportunity", "career", "professional", "profile", "summary",
    "detail", "passionate", "enthusiastic", "committed", "commitment",
    "problem", "solving", "solutions", "time", "management",
    "extensive", "hands", "track", "record", "highly", "deep", "broad",
})


def _claim_tokens(text: str) -> set[str]:
    """Meaningful tokens for summary/competency claim checking: duty
    stopwords plus soft-skill prose words are removed so that only
    verifiable factual/skill content remains."""
    return _duty_tokens(text) - _SOFT_SKILL_WORDS


def _is_acronym(word: str) -> bool:
    """True when *word* looks like an acronym (NAPSA, NHIMA, TPIN, HRIS)."""
    return 3 <= len(word) <= 10 and word.isupper()


def _overlap_ratio(a: str, b: str) -> float:
    """Return Jaccard-style overlap of meaningful tokens between *a* and *b*."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    intersection = ta & tb
    union = ta | tb
    return len(intersection) / len(union)


def _present_in(value: str, text: str) -> bool:
    """Return True if *value* (case-insensitive) appears as a substring of *text*."""
    return bool(value.strip()) and value.strip().lower() in text.lower()


# Company-name suffixes that are too generic to be used as matching evidence.
# These are stripped when extracting meaningful tokens from an employer name so
# that the remaining tokens are name-specific.  "partners" is intentionally
# NOT stripped: "Laura & Partners" must keep "partners" so the 2-token
# matching threshold can be reached; the same word is equally retained on the
# evidence side, so equivalence is preserved.
_COMPANY_SUFFIXES = frozenset({
    "ltd", "limited", "inc", "incorporated", "llc", "plc", "co", "corp",
    "corporation", "group", "holdings", "services", "solutions", "consulting",
    "consultants", "agency", "enterprises", "company",
    "international", "global",
})

# Geographic/country words that are strippable during token extraction, but
# only when at least 2 non-geographic tokens remain afterwards — otherwise the
# geography may be the only distinguishing part of the name.
_GEO_WORDS = frozenset({
    "africa", "zambia", "lusaka", "kenya", "nigeria", "ghana", "malawi",
    "botswana", "zimbabwe", "tanzania", "uganda", "african",
})

# Connective words removed from employer names before token matching.
_NAME_CONNECTORS = frozenset({"and", "of", "the", "for", "at", "in", "on"})


def _normalize_employer_name(employer: str) -> str:
    """Normalize an employer name for comparison.

    - Lowercases.
    - Replaces ``&`` with ``and`` so both spellings compare equal.
    - Collapses punctuation (hyphens, commas, dots, apostrophes, slashes) to spaces.
    - Collapses runs of whitespace to a single space.
    """
    name = employer.lower()
    name = re.sub(r"\s*&\s*", " and ", name)
    name = re.sub(r"[',\./]", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name


def _employer_tokens(employer: str) -> set[str]:
    """Return meaningful lowercase tokens from an employer name.

    Strips generic company-suffix words (Ltd, Limited, Inc, Consulting, ...)
    and connectives so the remaining tokens are name-specific.  Geographic
    words (Zambia, Africa, ...) are stripped only when at least two
    non-geographic tokens remain — a name like ``Zambia Airways`` keeps its
    geography because ``airways`` alone is not enough context to strip it.
    """
    normalized = _normalize_employer_name(employer)
    words = re.findall(r"[a-z0-9]+", normalized)
    candidate = [
        w for w in words
        if len(w) >= 3 and w not in _COMPANY_SUFFIXES and w not in _NAME_CONNECTORS
    ]
    non_geo = [w for w in candidate if w not in _GEO_WORDS]
    if len(non_geo) >= 2:
        return set(non_geo)
    return set(candidate)


def _is_bullet_line(stripped: str) -> bool:
    return (
        stripped[:2] in ("ò ", "• ", "- ", "* ")
        or stripped.startswith("o ")
    )


def _extract_employment_entries(cv_text: str) -> list[list[str]]:
    """Group the employment-history lines into *entries* (blocks of lines).

    Each entry is a list of consecutive lines covering one employment record:
    the employer line, the role line, the dates line, and any detail bullets —
    regardless of which individual line carries the year.  Tokens from every
    line of an entry are valid employer evidence, so a CV that splits

        Laura & Partners
        Associate/Consultant | 2015–2017
        Managed employment contracts.

    yields one entry whose evidence includes ``laura`` and ``partners`` even
    though neither of those lines contains both the employer and a year.

    Block boundaries (a new entry starts when the current block is non-empty
    and any of the following hold):

    - the line is blank (entries separated by blank lines);
    - the line carries a 4-digit year and the current block already has one
      (one-line-entry CVs: each "Role, Employer (dates)" line is a new entry);
    - the line is a plain, short (< 60 chars) line without a year and without
      terminal sentence punctuation, and the current block already has a year
      (split-line CVs: a bare employer name following a completed entry).

    When no employment section heading exists (headingless CV), the full text
    is used but only blocks that contain a year are kept, to stay strict.
    """
    section = _extract_employment_section_text(cv_text)
    if section is None:
        source_lines = [l for l in cv_text.splitlines()]
        require_year = True
    else:
        source_lines = section.splitlines()
        require_year = False

    entries: list[list[str]] = []
    current: list[str] = []
    current_has_year = False

    def close_block() -> None:
        nonlocal current, current_has_year
        if current and (not require_year or current_has_year):
            entries.append(current)
        current = []
        current_has_year = False

    for raw in source_lines:
        stripped = raw.strip()
        if not stripped:
            close_block()
            continue

        is_bullet = _is_bullet_line(stripped)
        has_year = bool(_YEAR_RE.search(stripped))

        starts_new = False
        if current:
            if has_year and current_has_year and not is_bullet:
                starts_new = True
            elif (
                not is_bullet
                and not has_year
                and current_has_year
                and len(stripped) <= 60
                and stripped[-1] not in ".!?;,:"
            ):
                starts_new = True

        if starts_new:
            close_block()

        current.append(stripped)
        if has_year:
            current_has_year = True

    close_block()
    return entries


def _extract_employer_tokens_from_cv(cv_text: str) -> set[str]:
    """Return the union of meaningful employer tokens across all employment
    entries (blocks) of the original CV.

    Uses :func:`_extract_employment_entries`, so tokens are harvested from
    complete entries — including lines without dates — not just date-bearing
    lines.  Returns an empty set when no employment evidence exists.
    """
    tokens: set[str] = set()
    for entry in _extract_employment_entries(cv_text):
        for line in entry:
            tokens |= _employer_tokens(line)
    return tokens


def _extract_employment_section_text(cv_text: str) -> str:
    """Return only the lines that belong to identifiable employment-history
    sections of the original CV.

    Uses the same section-heading detection as the token extractor.  Returns
    an empty string when no employment section heading is found, so callers
    can fall back to the full text.
    """
    # Known employment section headings (case-insensitive match at start of line)
    _EMPLOYMENT_HEADINGS = re.compile(
        r"^(professional\s+experience|work\s+experience|employment\s+history"
        r"|career\s+history|experience)\s*$",
        re.IGNORECASE,
    )
    # Vocabulary of words allowed in non-employment section headings.
    # A short non-year non-bullet line is treated as a non-employment heading
    # ONLY if every word it contains is in this set.  This prevents employer
    # names that happen to start with a heading keyword — e.g. "Training
    # Solutions International", "Education First", "Skills Academy" — from
    # being mistaken for section headings, while still recognising real
    # headings like "EDUCATION", "RELEVANT TRAINING AND CERTIFICATES", and
    # "PROFESSIONAL DEVELOPMENT".
    _HEADING_WORDS = frozenset({
        "education", "educational", "qualifications", "qualification", "academic",
        "certification", "certifications", "certificates", "certificate",
        "training", "courses", "course",
        "professional", "development",
        "languages", "language",
        "skills", "skill",
        "references", "reference",
        "volunteer", "volunteering",
        "awards", "award",
        "publications", "publication",
        "projects", "project",
        "summary", "profile", "objective",
        "competencies", "competency",
        "interests", "interest",
        "hobbies", "hobby",
        "memberships", "membership",
        "relevant", "additional", "other",
        "core", "key", "special",
        "history", "background", "records",
    })
    _HEADING_CONNECTORS = frozenset({
        "and", "the", "of", "for", "&",
    })

    employment_lines: list[str] = []
    in_employment_section = False
    found_any_heading = False

    for line in cv_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        # Detect section headings: short lines, no year, no bullet marker.
        is_short = len(stripped) <= 60
        has_year = bool(_YEAR_RE.search(stripped))
        is_bullet = stripped[:2] in ("ò ", "• ", "- ", "* ") or stripped.startswith("o ")

        if is_short and not has_year and not is_bullet:
            # Strip a trailing colon before heading pattern matching — common
            # in free-form CVs ("Professional Experience:", "Education:").
            stripped_heading = stripped.rstrip(":").strip()
            if _EMPLOYMENT_HEADINGS.match(stripped_heading):
                in_employment_section = True
                found_any_heading = True
                continue
            # Check whether this line is a non-employment section heading.
            # A line qualifies only if EVERY word is a known heading word or
            # a common connector.  This prevents employer names like
            # "Training Solutions International" from closing the window.
            words = re.findall(r"[a-z0-9&]+", stripped_heading.lower())
            if words and all(
                w in _HEADING_WORDS or w in _HEADING_CONNECTORS
                for w in words
            ):
                in_employment_section = False
                found_any_heading = True
                continue

        if in_employment_section:
            employment_lines.append(stripped)

    if not found_any_heading:
        return None  # headingless CV — caller falls back to full text

    return "\n".join(employment_lines)


def _extract_education_section_text(cv_text: str) -> str:
    """Return only the lines belonging to the original CV's education
    (or qualifications) section.

    Uses the same short-heading detection vocabulary approach as the
    employment extractor.  Returns an empty string when no education
    section heading is found.
    """
    _EDUCATION_HEADINGS = re.compile(
        r"^(education|educational\s+background|academic\s+background"
        r"|qualifications?|academic\s+qualifications?)\s*"
        r"(:)?$",
        re.IGNORECASE,
    )
    # Vocabulary of words that can follow "education"/"qualifications" in a
    # heading without changing its meaning.
    _EDUCATION_HEADING_WORDS = frozenset({
        "education", "educational", "academic", "qualifications",
        "qualification", "background", "history", "and", "the", "&",
    })

    education_lines: list[str] = []
    in_education = False

    for line in cv_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        is_short = len(stripped) <= 60
        has_year = bool(_YEAR_RE.search(stripped))
        is_bullet = stripped[:2] in ("ò ", "• ", "- ", "* ") or stripped.startswith("o ")

        if is_short and not has_year and not is_bullet:
            stripped_heading = stripped.rstrip(":").strip()
            if _EDUCATION_HEADINGS.match(stripped_heading):
                in_education = True
                continue
            # Another section heading (e.g. RELEVANT TRAINING) closes the window.
            words = re.findall(r"[a-z0-9&]+", stripped_heading.lower())
            if words and all(w in _EDUCATION_HEADING_WORDS for w in words):
                continue  # still an education-style heading
            # Recognised non-education heading: close the window only when
            # it matches common section-heading vocabulary.
            _OTHER_HEADING_WORDS = frozenset({
                "experience", "professional", "work", "employment", "career",
                "training", "relevant", "certificates", "certifications",
                "certificates", "skills", "summary", "profile", "objective",
                "languages", "volunteer", "awards", "publications",
                "projects", "interests", "memberships", "references",
                "history", "records", "development", "courses", "course",
            })
            if all(
                w in _OTHER_HEADING_WORDS or w in {"and", "the", "of", "for", "&"}
                for w in words
            ):
                in_education = False
                continue

        if in_education:
            education_lines.append(stripped)

    return "\n".join(education_lines)


# ── Skills-section extraction (competency substitution evidence) ─────────────

# Headings that identify a skills/competencies section in the original CV.
_SKILLS_HEADINGS_RE = re.compile(
    r"^(core\s+competencies|competencies|key\s+competencies|skills"
    r"|core\s+skills|key\s+skills|technical\s+skills|professional\s+skills"
    r"|areas\s+of\s+expertise|expertise)\s*:?\s*$",
    re.IGNORECASE,
)


def _extract_skills_section_items(cv_text: str) -> list[str]:
    """Return the individual skill/competency strings from the original CV's
    skills or competencies section.

    Recognises headings like SKILLS, CORE COMPETENCIES, COMPETENCIES.  After
    the heading, items are collected until the next recognised section
    heading.  Both comma/semicolon-separated lists and bullet/line-separated
    items are supported.  Returns an empty list when no skills section
    heading is found.
    """
    # Vocabulary of words allowed in OTHER section headings — used to close
    # the skills window.  A line closes the window only when EVERY word is
    # a known heading word or connector.
    _OTHER_HEADING_WORDS = frozenset({
        "experience", "professional", "work", "employment", "career",
        "training", "relevant", "certificates", "certifications",
        "education", "qualifications", "summary", "profile", "objective",
        "languages", "volunteer", "awards", "publications",
        "projects", "interests", "memberships", "references",
        "history", "records", "development", "courses", "course",
        "academic", "background",
    })
    _CONNECTORS = frozenset({"and", "the", "of", "for", "&"})

    lines = cv_text.splitlines()
    items: list[str] = []
    in_skills = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        is_short = len(stripped) <= 60
        is_bullet = _is_bullet_line(stripped)
        has_year = bool(_YEAR_RE.search(stripped))

        if is_short and not is_bullet and not has_year:
            heading_candidate = stripped.rstrip(":").strip()
            if _SKILLS_HEADINGS_RE.match(heading_candidate):
                in_skills = True
                continue
            words = re.findall(r"[a-z0-9&]+", heading_candidate.lower())
            if words and all(
                w in _OTHER_HEADING_WORDS or w in _CONNECTORS for w in words
            ):
                in_skills = False
                continue

        if in_skills:
            # A very long line is likely body prose, not another heading —
            # treat it as skills content (split below).
            if is_bullet:
                items.append(stripped.lstrip("•*o-").strip())
            else:
                items.append(stripped)

    # Split comma/semicolon-separated entries into individual skills.
    split_items: list[str] = []
    for entry in items:
        for part in re.split(r"[;,]", entry):
            part = part.strip()
            if part and len(part) > 1:
                split_items.append(part)
    return split_items


# ── Evidence-based competency substitution ──────────────────────────────────

# Domain clusters: map an unsupported competency's topic tokens to groups of
# evidence tokens that signal a related competency area.  This is a generic
# office/business domain map, NOT a list of suggested competencies — the actual
# suggested phrases are always derived from the candidate's own CV evidence
# lines via token overlap.
_TOPIC_CLUSTERS: list[dict[str, frozenset[str]]] = [
    {
        "name": "office_communication",
        "signals": frozenset({
            "reception", "visitor", "front", "desk", "greeting", "greet",
            "receptionist", "switchboard", "telephone", "phone", "calls",
            "correspondence", "email", "inquiries", "communication",
            "communications", "clients", "client", "office",
        }),
        "evidence": frozenset({
            "inquiries", "correspondence", "email", "phone", "clients",
            "client", "communication", "communications", "office",
            "contact", "relationship", "reports", "reporting",
            "schedules", "scheduling", "operations", "logistics",
            "records", "contracts", "agreements",
        }),
    },
    {
        "name": "office_administration",
        "signals": frozenset({
            "administration", "administrative", "office", "operations",
            "reception", "filing", "records", "secretarial", "clerical",
        }),
        "evidence": frozenset({
            "operations", "records", "payroll", "filing", "office",
            "logistics", "fleet", "contracts", "agreements", "financial",
            "reporting", "reports", "schedules", "scheduling", "processes",
            "workshops", "administration",
        }),
    },
    {
        "name": "recruitment_hr",
        "signals": frozenset({
            "recruitment", "recruiting", "onboarding", "hr", "human",
            "resources", "hiring", "staffing", "personnel",
        }),
        "evidence": frozenset({
            "recruitment", "sourcing", "onboarding", "orientation",
            "employment", "contracts", "attendance", "performance",
            "staff", "grievance", "disciplinary", "safety", "hris",
        }),
    },
    {
        "name": "finance_records",
        "signals": frozenset({
            "finance", "financial", "bookkeeping", "accounts", "payroll",
            "audit", "auditing", "verification", "tax", "statutory",
        }),
        "evidence": frozenset({
            "financial", "verification", "payroll", "audit", "auditing",
            "reporting", "analysis", "internal", "controls", "records",
            "excel", "bi",
        }),
    },
    {
        "name": "coordination",
        "signals": frozenset({
            "coordination", "coordinating", "scheduling", "logistics",
            "workshops", "events", "meetings", "diary",
        }),
        "evidence": frozenset({
            "coordinate", "schedules", "scheduling", "workshops",
            "logistics", "fleet", "operations", "professional",
        }),
    },
    {
        "name": "research_analysis",
        "signals": frozenset({
            "research", "analysis", "analytics", "data", "insights",
            "reporting",
        }),
        "evidence": frozenset({
            "research", "analysis", "data", "excel", "bi", "reporting",
            "reports", "audit", "market",
        }),
    },
]

# Tokens that must NEVER appear in a suggested replacement — statutory
# registrations and job-specific duties the candidate has no evidence for.
_FORBIDDEN_REPLACEMENT_TOKENS = frozenset({
    "napsa", "nhima", "tpin", "statutory", "registration", "registrations",
    "reception", "visitor", "visitors", "front", "desk", "receptionist",
    "switchboard", "zec", "zra", "kra", "pin",
})

# Words stripped from an evidence line when building a suggested competency
# phrase — employer names, dates, and connective filler.
_PHRASE_FILLER = frozenset({
    "and", "the", "of", "for", "via", "per", "with", "in", "at", "on",
    "to", "from", "by", "a", "an", "or",
})

# Leading verb stems that should never open a competency phrase (the phrase
# reads as a duty, not a competency).  These are removed before window
# building, same as the duty stopwords but broader for phrase purposes.
_PHRASE_VERBS = frozenset({
    "draft", "drafts", "prepare", "conduct", "streamline", "streamlines",
    "use", "uses", "used", "maintain", "maintains", "manage", "manages",
    "coordinate", "coordinates", "coordinate", "provide", "provides",
    "handle", "handles", "perform", "performs", "support", "supports",
    "process", "processes", "analyse", "analyze", "review", "reviews",
    "develop", "develops", "deliver", "delivers", "run", "runs",
    "keep", "keeps", "track", "tracks", "monitor", "monitors",
    "daily", "primary", "point",
})


def _evidence_phrase_tokens(line: str) -> list[str]:
    """Extract title-able content tokens from an evidence line.

    Removes date fragments, employer tokens, and connective filler,
    keeping nouns/verbs that can form a competency phrase.
    """
    # Strip date-like fragments (e.g. "Jun 2019 - Present", "(2021 - 2022)").
    line = re.sub(
        r"\(?[A-Za-z]{3,9}\s+\d{4}\s*[-–—to]*\s*(\d{4}|[A-Za-z]{3,9})?\)?",
        " ",
        line,
    )
    line = re.sub(r"\b(19|20)\d{2}\b", " ", line)
    words = re.findall(r"[A-Za-z]+", line)
    kept: list[str] = []
    for w in words:
        lw = w.lower()
        if lw in _PHRASE_FILLER or len(lw) < 3:
            continue
        kept.append(w)
    return kept


def _phrase_supported(phrase: str, original_cv_text: str) -> bool:
    """Check whether every claim token of *phrase* is evidenced in the CV.

    This is the same standard the validator applies to competency claims, so
    a suggested replacement passes exactly the check that rejected the
    original phrase.
    """
    ptoks = _claim_tokens(phrase)
    if not ptoks:
        return False
    orig_lower = original_cv_text.lower()
    return all(t in orig_lower for t in ptoks)


class CompetencySubstitutor:
    """Deterministic, evidence-based competency substitution engine.

    Given an unsupported competency phrase and the original CV text, derives
    suggested replacement phrases from the candidate's own CV evidence
    (employment-entry lines and skills-section items).  Suggestions:

    - are generic (no employer attribution);
    - pass the same ``_claim_tokens`` evidence check that flagged the
      unsupported phrase;
    - never contain forbidden tokens (reception/visitor/statutory terms);
    - are ranked by token overlap with the unsupported phrase's topic.
    """

    MIN_EVIDENCE_TOKENS: int = 1
    MAX_SUGGESTIONS: int = 3

    @classmethod
    def _build_candidate_phrases(
        cls, original_cv_text: str
    ) -> list[tuple[str, str]]:
        """Derive (phrase, evidence) candidates from the CV's own evidence.

        Sources: every employment-entry line and every skills-section item.
        The phrase is built from the line's title-able tokens, capitalised.
        """
        evidence_sources: list[str] = []

        # Employment entry lines (role lines, duty bullets, employer lines).
        for entry in _extract_employment_entries(original_cv_text):
            for line in entry:
                stripped = line.strip()
                if stripped:
                    evidence_sources.append(stripped)

        # Skills-section items.
        for skill in _extract_skills_section_items(original_cv_text):
            evidence_sources.append(skill)

        # Collect employer tokens from employer-name lines ONLY (first
        # non-bullet, non-date line of each entry), so that duty-bullet
        # words like "operations", "contracts", "records" are NOT excluded
        # from competency phrases.
        employer_name_tokens: set[str] = set()
        for entry in _extract_employment_entries(original_cv_text):
            for line in entry:
                stripped = line.strip()
                if not stripped:
                    continue
                if _is_bullet_line(stripped):
                    continue
                # First non-bullet line of the entry is the employer/role line.
                employer_name_tokens |= _employer_tokens(stripped)
                # Also strip the role title words to avoid them in phrases.
                # Role line often looks like "Title | dates" or "Title, dates".
                role_part = re.split(r"[|,]", stripped)[0].strip()
                words = re.findall(r"[a-z]+", role_part.lower())
                employer_name_tokens |= {w for w in words if len(w) >= 3}
                break  # only the first non-bullet line

        # Tokens we should NEVER include in a competency phrase because they
        # carry no semantic competency value (company suffixes, geo words,
        # name connectors, role/employer name fragments).
        _not_phrase = (
            employer_name_tokens
            | _COMPANY_SUFFIXES
            | _GEO_WORDS
            | _NAME_CONNECTORS
        )

        candidates: list[tuple[str, str]] = []
        seen: set[str] = set()
        for line in evidence_sources:
            toks = _evidence_phrase_tokens(line)
            if not toks:
                continue
            # Drop tokens that are employer/role name fragments, company
            # suffixes, generic duty words, soft-skill prose, and leading
            # verb stems (a competency is a noun phrase, not a duty action).
            content = [
                w for w in toks if w.lower() not in _not_phrase
                and w.lower() not in _DUTY_STOPWORDS
                and w.lower() not in _SOFT_SKILL_WORDS
                and w.lower() not in _PHRASE_VERBS
            ]
            if len(content) < 2:
                continue
            # Build phrases from token windows of 2–3 consecutive content
            # tokens, title-cased.
            lower_content = [w.lower() for w in content]
            for window_size in (3, 2):
                for start in range(0, len(lower_content) - window_size + 1):
                    window = lower_content[start:start + window_size]
                    if any(t in _FORBIDDEN_REPLACEMENT_TOKENS for t in window):
                        continue
                    if any(t in _COMPANY_SUFFIXES for t in window):
                        continue
                    phrase = " ".join(
                        w.capitalize() if w not in ("bi", "hr", "hris", "crm", "erp")
                        else w.upper()
                        for w in window
                    )
                    if phrase.lower() in seen:
                        continue
                    seen.add(phrase.lower())
                    candidates.append((phrase, line))
        return candidates

    @classmethod
    def suggest_replacements(
        cls,
        unsupported_phrase: str,
        original_cv_text: str,
        existing_suggestions: list[str] | None = None,
    ) -> list[dict[str, str]]:
        """Return evidence-based replacement suggestions for *phrase*.

        Each entry: ``{"unsupported", "suggested", "evidence"}`` where
        ``evidence`` is the original CV line the suggestion was derived from.
        Returns an empty list when no evidenced replacement can be found.
        """
        if not original_cv_text or not original_cv_text.strip():
            return []

        ptoks = _claim_tokens(unsupported_phrase)
        if not ptoks:
            return []

        # Determine which topic clusters the unsupported phrase belongs to,
        # so related evidence is preferred over unrelated evidence.
        topic_signals: set[str] = set()
        for cluster in _TOPIC_CLUSTERS:
            if ptoks & cluster["signals"]:
                topic_signals |= cluster["evidence"]

        taken = {
            s.lower() for s in (existing_suggestions or [])
        }

        scored: list[tuple[float, str, str]] = []
        for phrase, evidence_line in cls._build_candidate_phrases(original_cv_text):
            if phrase.lower() in taken:
                continue
            # The suggestion must itself pass the evidence check.
            if not _phrase_supported(phrase, original_cv_text):
                continue
            # Must not contain forbidden tokens.
            ph_toks = _claim_tokens(phrase)
            if not ph_toks or (ph_toks & _FORBIDDEN_REPLACEMENT_TOKENS):
                continue
            # Must not duplicate the unsupported phrase itself.
            if ph_toks == ptoks:
                continue
            # Score: overlap between the suggestion's tokens and the topic
            # signals derived from the unsupported phrase (higher is better),
            # plus direct overlap with the unsupported phrase's tokens.
            overlap = len(ph_toks & ptoks)
            topic_overlap = len(ph_toks & topic_signals)
            # Slightly prefer multi-token phrases (more specific).
            score = 2.0 * topic_overlap + overlap + 0.2 * len(ph_toks)
            if score <= 0:
                continue
            scored.append((score, phrase, evidence_line))

        # Sort by score descending, keep the top few, and prefer distinct
        # token sets (avoid near-duplicate suggestions).
        scored.sort(key=lambda t: t[0], reverse=True)
        results: list[dict[str, str]] = []
        used_token_sets: list[set[str]] = []
        for score, phrase, evidence_line in scored:
            ph_toks = _claim_tokens(phrase)
            # Skip near-duplicates (>= 2/3 token overlap with an accepted one).
            if any(
                len(ph_toks & u) / max(1, len(ph_toks | u)) >= 0.6
                for u in used_token_sets
            ):
                continue
            used_token_sets.append(set(ph_toks))
            results.append({
                "unsupported": unsupported_phrase,
                "suggested": phrase,
                "evidence": evidence_line.strip(),
            })
            if len(results) >= cls.MAX_SUGGESTIONS:
                break
        return results


# ── Placeholder detection ────────────────────────────────────────────────────

# Common placeholder values that LLMs emit when they don't have real data.
_PLACEHOLDER_PATTERNS = [
    re.compile(r"^\[?your\s+", re.IGNORECASE),
    re.compile(r"^job\s*title\s*$", re.IGNORECASE),
    re.compile(r"^company\s*(name)?\s*$", re.IGNORECASE),
    re.compile(r"^dates?\s*$", re.IGNORECASE),
    re.compile(r"^date\s*(range)?\s*$", re.IGNORECASE),
    re.compile(r"^placeholder", re.IGNORECASE),
    re.compile(r"^n/?a\s*$", re.IGNORECASE),
    re.compile(r"^tbd\s*$", re.IGNORECASE),
    re.compile(r"^lorem\s+ipsum", re.IGNORECASE),
    re.compile(r"^\[.*\]\s*$"),  # bracket-only text like [Company Name]
    re.compile(r"^enter\s+your\s+", re.IGNORECASE),
]


def _is_placeholder(value: str) -> bool:
    """Return True if *value* looks like a placeholder rather than real data."""
    stripped = value.strip()
    if not stripped:
        return True
    return any(p.search(stripped) for p in _PLACEHOLDER_PATTERNS)


# ── Experience-duration claim detection ──────────────────────────────────────

# Matches patterns like "3+ years of experience" or "5 years of paid-search
# experience" or "3+ years of business development expertise".  Allows a
# domain keyword (one or more words/hyphens) between "of" and the final noun.
_DURATION_CLAIM_RE = re.compile(
    r"\b(\d+\+?\s*(?:years?|months?|yrs?)\s+of\s+[\w\s,-]+?(?:experience|expertise|background))",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Validation result dataclass
# ---------------------------------------------------------------------------

@dataclass
class CVValidationResult:
    """The outcome of validating one generated CV against an original."""

    is_valid: bool
    """False when any claim is classified as ``unsupported`` or ``contradicted``."""

    skipped: bool = False
    """True when validation could not run (empty/unavailable source text)."""

    unsupported_claims: list[dict[str, Any]] = field(default_factory=list)
    """Each entry: ``{section, item_index, claim, classification, detail}``."""

    warnings: list[dict[str, Any]] = field(default_factory=list)
    """``needs_confirmation`` items — not blocking but surface to the candidate."""

    findings: list[dict[str, Any]] = field(default_factory=list)
    """Full per-section finding list including ``supported`` items."""

    validation_summary: str = ""
    """One or two sentences suitable for display in the UI."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "skipped": self.skipped,
            "unsupported_claims": self.unsupported_claims,
            "warnings": self.warnings,
            "findings": self.findings,
            "validation_summary": self.validation_summary,
        }


# ---------------------------------------------------------------------------
# Main validator
# ---------------------------------------------------------------------------

class CVValidator:
    """Deterministic factual validator for generated CV sections.

    All public methods are **static** — instantiate only when you need a
    custom configuration.
    """

    # Minimum token-overlap ratio to call a claim a "reasonable rewording"
    # rather than unsupported.
    REWORDING_THRESHOLD: float = 0.35

    # ---------------------------------------------------------------------------
    # Public entry point
    # ---------------------------------------------------------------------------

    @classmethod
    def validate(
        cls,
        sections: list[dict[str, Any]],
        original_cv_text: str,
    ) -> CVValidationResult:
        """Validate *sections* against *original_cv_text*.

        Args:
            sections:          The ``sections`` list from a generated
                               :class:`TailoredCV` ``content`` dict.
            original_cv_text:  Plain text of the original uploaded CV as
                               extracted from the uploaded document.

        Returns:
            :class:`CVValidationResult`.
        """
        if not original_cv_text or not original_cv_text.strip():
            # No original to compare against — mark as skipped so the export
            # guard blocks it.  is_valid stays True (nothing was contradicted)
            # but skipped=True signals that no validation actually ran.
            return CVValidationResult(
                is_valid=True,
                skipped=True,
                validation_summary=(
                    "Original CV text is unavailable; factual validation was skipped."
                ),
            )

        orig = original_cv_text.strip()
        orig_years = set(_YEAR_RE.findall(orig))
        orig_quant = set(q.lower() for q in _QUANT_RE.findall(orig))

        all_findings: list[dict[str, Any]] = []
        unsupported: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        for sec_idx, section in enumerate(sections):
            if not isinstance(section, dict):
                continue

            sec_heading = section.get("heading") or section.get("type") or f"Section {sec_idx}"
            sec_type = section.get("type", "other")
            source = section.get("source", "rewritten")
            items = section.get("items") or []
            content = (section.get("content") or "").strip()

            # ── Contact section is always trusted (name, phone, email) ──────
            if sec_type == "contact":
                all_findings.append({
                    "section": sec_heading,
                    "section_index": sec_idx,
                    "classification": "supported",
                    "detail": "Contact section preserved from the original CV.",
                })
                continue

            # ── Experience items ─────────────────────────────────────────────
            if sec_type == "experience":
                for item_idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    finding = cls._validate_experience_item(
                        item, item_idx, sec_heading, orig, orig_years, orig_quant
                    )
                    all_findings.append(finding)
                    if finding["classification"] in ("unsupported", "contradicted"):
                        unsupported.append(finding)
                    elif finding["classification"] == "needs_confirmation":
                        warnings.append(finding)
                continue

            # ── Education items ──────────────────────────────────────────────
            if sec_type == "education":
                for item_idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    finding = cls._validate_education_item(
                        item, item_idx, sec_heading, orig, orig_years
                    )
                    all_findings.append(finding)
                    if finding["classification"] in ("unsupported", "contradicted"):
                        unsupported.append(finding)
                    elif finding["classification"] == "needs_confirmation":
                        warnings.append(finding)

                # ── Education qualification preservation check ────────────────
                # Compare generated education entries against the original CV's
                # education section.  Any qualification in the original that
                # does not appear in any generated item → needs_confirmation.
                orig_edu_text = _extract_education_section_text(orig)
                if orig_edu_text:
                    # Extract qualification-like phrases from the original
                    # education section — lines that look like degree/diploma
                    # entries (not blank lines or pure-heading lines).
                    orig_edu_qualifications: list[str] = []
                    for eline in orig_edu_text.splitlines():
                        eline = eline.strip()
                        if not eline:
                            continue
                        # Lines with years or longer lines are likely entries.
                        if len(eline) > 10:
                            orig_edu_qualifications.append(eline)

                    # Collect all qualification text from generated items.
                    gen_qual_text = " ".join(
                        (item.get("qualification") or item.get("degree") or "") + " " +
                        (item.get("institution") or "")
                        for item in items
                        if isinstance(item, dict)
                    ).lower()

                    for orig_q_line in orig_edu_qualifications:
                        q_toks = _tokens(orig_q_line)
                        # Keep only non-year, word tokens; at least 2 needed.
                        q_toks -= {t for t in q_toks if t.isdigit()}
                        if len(q_toks) < 2:
                            continue
                        # Count how many of this entry's tokens appear in
                        # the generated education text.
                        matched = sum(1 for t in q_toks if t in gen_qual_text)
                        if matched / len(q_toks) < 0.5:
                            # Likely dropped or significantly altered entry.
                            warnings.append({
                                "section": sec_heading,
                                "section_index": sec_idx,
                                "claim": f"Original qualification: {orig_q_line!r}",
                                "classification": "needs_confirmation",
                                "detail": (
                                    f"Original qualification '{orig_q_line}' appears "
                                    "to be missing from the generated CV."
                                ),
                            })
                continue

            # ── Certifications ───────────────────────────────────────────────
            if sec_type == "certifications":
                for item_idx, item in enumerate(items):
                    text = item if isinstance(item, str) else (
                        item.get("title") or item.get("name") or ""
                    ) if isinstance(item, dict) else str(item)
                    finding = cls._validate_certification(
                        text, item_idx, sec_heading, orig
                    )
                    all_findings.append(finding)
                    if finding["classification"] in ("unsupported", "contradicted"):
                        unsupported.append(finding)
                    elif finding["classification"] == "needs_confirmation":
                        warnings.append(finding)
                continue

            # ── Skills section ───────────────────────────────────────────────
            if sec_type == "skills":
                for item_idx, item in enumerate(items):
                    skill_text = item if isinstance(item, str) else str(item)
                    finding = cls._validate_skill(
                        skill_text, item_idx, sec_heading, orig
                    )
                    all_findings.append(finding)
                    if finding["classification"] in ("unsupported", "contradicted"):
                        unsupported.append(finding)
                    elif finding["classification"] == "needs_confirmation":
                        warnings.append(finding)
                continue

            # ── Summary and other sections ───────────────────────────────────
            # Check for quantified figures that don't appear in the original.
            quant_findings = cls._validate_quantified_figures(
                content, sec_heading, orig_quant
            )
            all_findings.extend(quant_findings)
            for f in quant_findings:
                if f["classification"] in ("unsupported", "contradicted"):
                    unsupported.append(f)
                elif f["classification"] == "needs_confirmation":
                    warnings.append(f)

            # ── Summary/competency factual-claim check ────────────────────────
            # A summary or competency claim may draw on ANY employer's
            # evidence, so the check is against the full CV.  Claims whose
            # meaningful tokens appear nowhere in the CV are unsupported.
            sec_identity = f"{sec_heading} {sec_type}".lower()
            is_competency_section = "competenc" in sec_identity
            is_claim_section = sec_type == "summary" or is_competency_section
            if is_claim_section:
                claim_texts: list[str] = []
                if content:
                    # Split into phrases (sentences, comma/semicolon clauses).
                    for phrase in re.split(r"[.;•]|,\s", content):
                        phrase = phrase.strip()
                        if phrase:
                            claim_texts.append(phrase)
                for c_item in items:
                    if isinstance(c_item, str) and c_item.strip():
                        claim_texts.append(c_item.strip())
                    elif isinstance(c_item, dict):
                        # Only check the competency value/name, not metadata
                        # fields like 'source', 'type', 'id', etc.
                        v = str(
                            c_item.get("value")
                            or c_item.get("name")
                            or c_item.get("text")
                            or ""
                        ).strip()
                        if v:
                            claim_texts.append(v)

                orig_lower = orig.lower()
                for phrase in claim_texts:
                    ptoks = _claim_tokens(phrase)
                    if not ptoks:
                        continue
                    found = [t for t in ptoks if t in orig_lower]
                    if found:
                        continue  # at least one token is evidenced
                    # Single-token acronym claims (NAPSA, NHIMA, TPIN) are
                    # checkable on their own.
                    words = re.findall(r"[A-Za-z]+", phrase)
                    acronyms = [w for w in words if _is_acronym(w)]
                    # Use the section-appropriate label prefix.
                    claim_label = "Competency claim" if is_competency_section else "Summary claim"
                    if acronyms and any(a.lower() not in orig_lower for a in acronyms):
                        missing = ", ".join(
                            a for a in acronyms if a.lower() not in orig_lower
                        )
                        f = {
                            "section": sec_heading,
                            "section_index": sec_idx,
                            "claim": f"{claim_label}: {phrase!r}",
                            "classification": "unsupported",
                            "detail": (
                                f"Claim mentions '{missing}' which appears nowhere "
                                "in the original CV — possible fabrication."
                            ),
                        }
                        all_findings.append(f)
                        unsupported.append(f)
                        continue
                    if len(ptoks) >= 2:
                        f = {
                            "section": sec_heading,
                            "section_index": sec_idx,
                            "claim": f"{claim_label}: {phrase!r}",
                            "classification": "unsupported",
                            "detail": (
                                f"Claim '{phrase.strip()}' has no supporting "
                                "evidence in the original CV — possible fabrication."
                            ),
                        }
                        all_findings.append(f)
                        unsupported.append(f)

            if not quant_findings and not is_claim_section:
                all_findings.append({
                    "section": sec_heading,
                    "section_index": sec_idx,
                    "classification": "supported",
                    "detail": "No verifiable claims identified; content accepted.",
                })

        # ── Build result ─────────────────────────────────────────────────────
        is_valid = len(unsupported) == 0

        if unsupported:
            summary = (
                f"{len(unsupported)} unsupported claim(s) detected — "
                "review before accepting this CV version."
            )
        elif warnings:
            summary = (
                f"{len(warnings)} claim(s) need candidate confirmation. "
                "All other content is supported by the original CV."
            )
        else:
            summary = (
                "All verifiable claims are supported by the original CV."
            )

        return CVValidationResult(
            is_valid=is_valid,
            unsupported_claims=unsupported,
            warnings=warnings,
            findings=all_findings,
            validation_summary=summary,
        )

    # ---------------------------------------------------------------------------
    # Per-claim validators
    # ---------------------------------------------------------------------------

    @classmethod
    def _validate_experience_item(
        cls,
        item: dict[str, Any],
        item_idx: int,
        section: str,
        orig: str,
        orig_years: set[str],
        orig_quant: set[str],
    ) -> dict[str, Any]:
        employer = (
            item.get("company")
            or item.get("organisation")
            or item.get("employer")
            or ""
        ).strip()
        title = (item.get("title") or item.get("role") or "").strip()
        dates = (item.get("dates") or item.get("date") or "").strip()
        details = item.get("details") or item.get("bullets") or []

        issues: list[str] = []

        # ── Placeholder detection ──────────────────────────────────────────
        for field_name, field_value in [("title", title), ("employer", employer), ("dates", dates)]:
            if field_value and _is_placeholder(field_value):
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": f"{field_name}: {field_value!r}",
                    "classification": "unsupported",
                    "detail": f"Placeholder value for {field_name} — not real candidate data.",
                }

        # Employer check
        # When the CV has recognisable employment-section headings, restrict
        # both the verbatim check and the token fallback to that section's
        # text.  This prevents an organisation appearing only in Education or
        # Training from passing as an employer.  For free-form CVs (no
        # recognised headings), fall back to full-text matching so we don't
        # break existing behaviour.
        employment_text = _extract_employment_section_text(orig)
        # None → headingless CV: fall back to full text for backward compat.
        # "" → headings found but no employment section: use empty evidence
        #       (employer claims must not pass against non-employment sections).
        # Non-empty → employment section text: use it directly.
        if employment_text is None:
            employer_evidence_text = orig
        else:
            employer_evidence_text = employment_text

        if employer and not _present_in(employer, employer_evidence_text):
            # Try normalized verbatim match: convert & ↔ and, collapse
            # punctuation on both sides before comparing.
            employer_norm = _normalize_employer_name(employer)
            evidence_norm = _normalize_employer_name(employer_evidence_text)
            if employer_norm and employer_norm in evidence_norm:
                # Normalized verbatim match — the employer is traced to the
                # original CV; nothing further to check.
                pass
            else:
                # Verbatim match in the employment section failed.  Match the
                # claim against complete employment entries (employer + role +
                # dates + bullets grouped into blocks), so names split across
                # lines without dates still count as evidence.
                employer_tokens = _employer_tokens(employer)
                entries = _extract_employment_entries(orig)
                entry_token_sets = [_employer_tokens(" ".join(e)) for e in entries]
                union_tokens: set[str] = set()
                for ets in entry_token_sets:
                    union_tokens |= ets

                if not employer_tokens:
                    return {
                        "section": section,
                        "item_index": item_idx,
                        "claim": f"Employer: {employer!r}",
                        "classification": "unsupported",
                        "detail": (
                            f"Employer '{employer}' not found in original employment history "
                            f"(no meaningful tokens to match)."
                        ),
                    }

                # Every meaningful token of the claim appears inside a single
                # employment entry → the employer is traced to the original CV.
                full_entry_match = any(
                    employer_tokens <= ets for ets in entry_token_sets
                )

                if len(employer_tokens) == 1:
                    # Single meaningful token (e.g. after suffix stripping):
                    # always issue a needs_confirmation warning, even on a
                    # match — a one-token name is too ambiguous for silent
                    # acceptance.  Reject if the token is absent entirely.
                    token = next(iter(employer_tokens))
                    if token not in union_tokens:
                        return {
                            "section": section,
                            "item_index": item_idx,
                            "claim": f"Employer: {employer!r}",
                            "classification": "unsupported",
                            "detail": (
                                f"Employer '{employer}' not found in original employment history "
                                f"(token '{token}' absent from employment entries)."
                            ),
                        }
                    issues.append(
                        f"Employer '{employer}' reduces to a single meaningful token "
                        f"('{token}') found in the employment section — please confirm "
                        "the full employer name."
                    )
                elif not full_entry_match:
                    best_match = max(
                        (len(employer_tokens & ets) for ets in entry_token_sets),
                        default=0,
                    )
                    if best_match >= 2:
                        # Multi-token partial match (e.g. 'Google Africa Developer
                        # Training Program' vs CV entry 'Google Africa Developer
                        # Program Mentor'): close but not provably identical.
                        matching_in_best = employer_tokens & max(
                            entry_token_sets,
                            key=lambda ets: len(employer_tokens & ets),
                        ) if entry_token_sets else set()
                        issues.append(
                            f"Full employer name '{employer}' not in original; "
                            f"{len(matching_in_best)}/{len(employer_tokens)} meaningful "
                            f"tokens matched within one employment entry "
                            f"({sorted(matching_in_best)}) — possible name variant; "
                            "please confirm."
                        )
                    else:
                        return {
                            "section": section,
                            "item_index": item_idx,
                            "claim": f"Employer: {employer!r}",
                            "classification": "unsupported",
                            "detail": (
                                f"Employer '{employer}' not found in original employment history "
                                f"(matched {best_match}/{len(employer_tokens)} meaningful "
                                f"tokens against employment entries)."
                            ),
                        }

        # Title check (soft — rewordings are common)
        if title and not _present_in(title, orig):
            overlap = _overlap_ratio(title, orig)
            if overlap < cls.REWORDING_THRESHOLD:
                issues.append(f"Job title '{title}' has low overlap with original ({overlap:.0%}).")

        # Date check: years in item must be a subset of original years
        if dates:
            item_years = set(_YEAR_RE.findall(dates))
            if item_years and not item_years.issubset(orig_years):
                new_years = item_years - orig_years
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": f"Dates: {dates!r}",
                    "classification": "unsupported",
                    "detail": (
                        f"Year(s) {new_years} in generated CV not found in original. "
                        "Possible fabricated date."
                    ),
                }

        # Quantified figures in detail bullets
        all_detail_text = " ".join(
            d for d in (details if isinstance(details, list) else [details])
            if isinstance(d, str)
        )
        quant_findings = cls._validate_quantified_figures(
            all_detail_text, section, orig_quant
        )
        for qf in quant_findings:
            if qf["classification"] in ("unsupported", "contradicted"):
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": qf["claim"],
                    "classification": "unsupported",
                    "detail": qf["detail"],
                }
            elif qf["classification"] == "needs_confirmation":
                issues.append(qf["detail"])

        # ── Per-bullet duty grounding ──────────────────────────────────────
        # Validate each duty bullet against the matched employer's OWN entry
        # only, so duties from a different employer cannot be transferred.
        if isinstance(details, list) and details:
            entries = _extract_employment_entries(orig)
            if entries:
                # Identify the entry that best matches this employer.
                employer_toks = _employer_tokens(employer) if employer else set()
                matched_entry_idx = None
                if employer_toks:
                    best_overlap = 0
                    for eidx, entry in enumerate(entries):
                        entry_text = " ".join(entry)
                        ets = _employer_tokens(entry_text)
                        overlap = len(employer_toks & ets)
                        if overlap > best_overlap:
                            best_overlap = overlap
                            matched_entry_idx = eidx

                if matched_entry_idx is not None:
                    matched_entry_text = " ".join(entries[matched_entry_idx]).lower()
                    # Build all-other-entries text for cross-employer detection.
                    other_entries_text = " ".join(
                        " ".join(e)
                        for i, e in enumerate(entries)
                        if i != matched_entry_idx
                    ).lower()

                    for bullet in details:
                        if not isinstance(bullet, str):
                            continue
                        btoks = _duty_tokens(bullet)
                        if not btoks:
                            # Nothing meaningful left — cannot validate.
                            continue

                        in_matched = sum(1 for t in btoks if t in matched_entry_text)
                        total = len(btoks)
                        ratio = in_matched / total

                        if len(btoks) <= 2:
                            # Short bullets: only the cross-employer check
                            # runs (a token evidenced under a DIFFERENT
                            # employer with none in the matched entry is a
                            # transfer).  Fabrication cannot be judged on
                            # two tokens without false positives.
                            if in_matched == 0:
                                cross_tokens = [
                                    t for t in btoks if t in other_entries_text
                                ]
                                if cross_tokens:
                                    return {
                                        "section": section,
                                        "item_index": item_idx,
                                        "claim": f"Duty bullet: {bullet!r}",
                                        "classification": "unsupported",
                                        "detail": (
                                            f"Duty appears in the original CV under a "
                                            f"different employer — cannot be attributed "
                                            f"to '{employer}'."
                                        ),
                                    }
                            # Otherwise skip (too generic to validate).
                            continue

                        if ratio >= 0.5:
                            # At least half the distinctive tokens are in the
                            # matched entry — this bullet is supported.
                            continue

                        # Check whether the tokens appear in a DIFFERENT entry.
                        in_other = sum(1 for t in btoks if t in other_entries_text)
                        other_ratio = in_other / total

                        if other_ratio >= 0.5 and in_other > in_matched:
                            # Majority of tokens are in a different employer's
                            # entry — cross-employer transfer detected.
                            return {
                                "section": section,
                                "item_index": item_idx,
                                "claim": f"Duty bullet: {bullet!r}",
                                "classification": "unsupported",
                                "detail": (
                                    f"Duty appears in the original CV under a different employer "
                                    f"— cannot be attributed to '{employer}'."
                                ),
                            }

                        # Check whether the tokens appear anywhere in the CV.
                        full_in_matched = sum(
                            1 for t in btoks if t in orig.lower()
                        )
                        if full_in_matched / total < 0.3:
                            # Tokens mostly absent from the entire CV.
                            return {
                                "section": section,
                                "item_index": item_idx,
                                "claim": f"Duty bullet: {bullet!r}",
                                "classification": "unsupported",
                                "detail": (
                                    "Duty not found in original CV for any employer "
                                    "— possible fabrication."
                                ),
                            }

                        if ratio < 0.3:
                            # Partial match only — surface for confirmation
                            # but don't hard-block.
                            issues.append(
                                f"Duty bullet '{bullet}' has weak evidence in matched "
                                f"employer entry ({ratio:.0%} token match)."
                            )

        # ── Duration-claim validation ──────────────────────────────────────
        # Flag fabricated experience-duration claims like "3+ years of
        # paid-search experience" that cannot be traced to the original CV.
        duration_claims = _DURATION_CLAIM_RE.findall(all_detail_text)
        if duration_claims:
            # Check if the duration claim's keywords appear in the original
            for claim in duration_claims:
                claim_lower = claim.lower()
                # Extract the domain keyword (e.g. "paid-search" from
                # "3+ years of paid-search experience")
                domain_match = re.search(
                    r"(?:years?|months?|yrs?)\s+of\s+(.+?)\s+(?:experience|expertise|background)",
                    claim_lower,
                )
                domain_keyword = domain_match.group(1) if domain_match else ""
                if domain_keyword and domain_keyword not in orig.lower():
                    issues.append(
                        f"Duration claim '{claim}' references '{domain_keyword}' "
                        "which is not found in the original CV."
                    )

        if issues:
            return {
                "section": section,
                "item_index": item_idx,
                "claim": f"{title or employer}",
                "classification": "needs_confirmation",
                "detail": "; ".join(issues),
            }

        return {
            "section": section,
            "item_index": item_idx,
            "claim": f"{title or employer}",
            "classification": "supported",
            "detail": "Employer, title, and dates traced to original CV.",
        }

    @classmethod
    def _validate_education_item(
        cls,
        item: dict[str, Any],
        item_idx: int,
        section: str,
        orig: str,
        orig_years: set[str],
    ) -> dict[str, Any]:
        institution = (
            item.get("institution")
            or item.get("organisation")
            or item.get("school")
            or item.get("university")
            or ""
        ).strip()
        qualification = (
            item.get("qualification")
            or item.get("degree")
            or item.get("title")
            or item.get("name")
            or ""
        ).strip()
        dates = (item.get("dates") or item.get("date") or "").strip()

        if institution and not _present_in(institution, orig):
            # Use the same token-overlap approach as employer and skill matching.
            # Require min(2, len(inst_tokens)) matching tokens to avoid false
            # passes on common first words like "University" or "National".
            inst_tokens = _tokens(institution)
            orig_tokens = _tokens(orig)
            if not inst_tokens:
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": f"Institution: {institution!r}",
                    "classification": "unsupported",
                    "detail": f"Institution '{institution}' not found in original CV.",
                }
            matching = inst_tokens & orig_tokens
            min_needed = min(2, len(inst_tokens))
            if len(matching) < min_needed:
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": f"Institution: {institution!r}",
                    "classification": "unsupported",
                    "detail": (
                        f"Institution '{institution}' not found in original CV "
                        f"(matched {len(matching)}/{len(inst_tokens)} meaningful tokens)."
                    ),
                }

        if qualification and not _present_in(qualification, orig):
            overlap = _overlap_ratio(qualification, orig)
            if overlap < cls.REWORDING_THRESHOLD:
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": f"Qualification: {qualification!r}",
                    "classification": "unsupported",
                    "detail": (
                        f"Qualification '{qualification}' has very low overlap with original CV "
                        f"({overlap:.0%}). Possible fabrication."
                    ),
                }

        if dates:
            item_years = set(_YEAR_RE.findall(dates))
            if item_years and not item_years.issubset(orig_years):
                new_years = item_years - orig_years
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": f"Education dates: {dates!r}",
                    "classification": "unsupported",
                    "detail": f"Year(s) {new_years} not found in original.",
                }

        return {
            "section": section,
            "item_index": item_idx,
            "claim": qualification or institution,
            "classification": "supported",
            "detail": "Institution and qualification traced to original CV.",
        }

    @staticmethod
    def _validate_certification(
        cert_text: str,
        item_idx: int,
        section: str,
        orig: str,
    ) -> dict[str, Any]:
        cert_text = cert_text.strip()
        if not cert_text:
            return {
                "section": section,
                "item_index": item_idx,
                "claim": "",
                "classification": "supported",
                "detail": "Empty certification entry — skipped.",
            }

        # Reject placeholder values
        if _is_placeholder(cert_text):
            return {
                "section": section,
                "item_index": item_idx,
                "claim": cert_text,
                "classification": "unsupported",
                "detail": f"Placeholder value '{cert_text}' — not real candidate data.",
            }

        if _present_in(cert_text, orig):
            return {
                "section": section,
                "item_index": item_idx,
                "claim": cert_text,
                "classification": "supported",
                "detail": "Certification found in original CV.",
            }

        # Check if the cert looks like a real certification (contains cert keywords)
        if _CERT_SIGNALS.search(cert_text):
            overlap = _overlap_ratio(cert_text, orig)
            if overlap < 0.2:
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": cert_text,
                    "classification": "needs_confirmation",
                    "detail": (
                        f"Certification '{cert_text}' not found verbatim in original CV. "
                        "Please confirm the candidate holds this certification."
                    ),
                }

        return {
            "section": section,
            "item_index": item_idx,
            "claim": cert_text,
            "classification": "supported",
            "detail": "Certification token overlap acceptable.",
        }

    @staticmethod
    def _validate_skill(
        skill: str,
        item_idx: int,
        section: str,
        orig: str,
    ) -> dict[str, Any]:
        skill = skill.strip()
        if not skill:
            return {
                "section": section,
                "item_index": item_idx,
                "claim": "",
                "classification": "supported",
                "detail": "Empty skill entry — skipped.",
            }

        # Reject placeholder values
        if _is_placeholder(skill):
            return {
                "section": section,
                "item_index": item_idx,
                "claim": skill,
                "classification": "unsupported",
                "detail": f"Placeholder value '{skill}' detected — not real candidate data.",
            }

        if _present_in(skill, orig):
            return {
                "section": section,
                "item_index": item_idx,
                "claim": skill,
                "classification": "supported",
                "detail": "Skill present in original CV.",
            }
        # Require at least 2 meaningful tokens to match for a "reasonable rewording"
        # classification.  The old first-token-only check was too permissive —
        # "Google Ads" would pass if "Google" appeared anywhere in the original
        # (even in "Google Analytics"), and "Microsoft Ads" would pass if
        # "Microsoft" appeared (even in "Microsoft Office").
        skill_tokens = _tokens(skill)
        orig_tokens = _tokens(orig)
        if skill_tokens:
            matching = skill_tokens & orig_tokens
            min_needed = min(2, len(skill_tokens))
            if len(matching) >= min_needed:
                return {
                    "section": section,
                    "item_index": item_idx,
                    "claim": skill,
                    "classification": "reasonable_rewording",
                    "detail": (
                        f"{len(matching)}/{len(skill_tokens)} skill tokens "
                        f"found in original CV."
                    ),
                }
        return {
            "section": section,
            "item_index": item_idx,
            "claim": skill,
            "classification": "needs_confirmation",
            "detail": (
                f"Skill '{skill}' not found in original CV text. "
                "May be a reasonable inference from role context."
            ),
        }

    @staticmethod
    def _validate_quantified_figures(
        text: str,
        section: str,
        orig_quant: set[str],
    ) -> list[dict[str, Any]]:
        """Flag quantified figures in *text* not traceable to original CV.

        Figures that appear verbatim in *orig_quant* are silently accepted.
        Figures absent from the original are classified ``unsupported`` so
        that both the experience-bullet path and the summary/other path treat
        them consistently.  The experience-item caller already escalated
        ``needs_confirmation`` quants to ``unsupported`` at the item level;
        making the classification uniform here removes that inconsistency and
        lets all callers handle the result the same way.
        """
        findings: list[dict[str, Any]] = []
        for figure in _QUANT_RE.findall(text):
            norm = figure.strip().lower()
            if norm not in orig_quant:
                findings.append({
                    "section": section,
                    "claim": f"Quantified figure: {figure!r}",
                    "classification": "unsupported",
                    "detail": (
                        f"The figure '{figure}' does not appear verbatim in the original CV. "
                        "Remove or confirm this claim before exporting."
                    ),
                })
        return findings


__all__ = [
    "CVValidator",
    "CVValidationResult",
    "CompetencySubstitutor",
    "_extract_skills_section_items",
    "_claim_tokens",
    "_phrase_supported",
]
