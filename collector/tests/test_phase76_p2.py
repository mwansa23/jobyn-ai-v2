"""Phase 7.6B (P2) — employer/location normalization tests.

Fixtures are derived from Phase 7.5D pilot pages (description heads,
titles, portal company values).  Pure unit tests: no network, no DB.
"""

from __future__ import annotations

from collector.normalize import (
    _foshizo_head_extract,
    _gozambiajobs_head_extract,
    is_portal_identity,
    normalize_foshizo,
    normalize_gozambiajobs,
    normalize_jobweb,
)


def _foshizo_raw(**overrides) -> dict:
    payload = {
        "title": "Senior Statistician-Dissemination",
        "source_url": "https://jobs.foshizo.com/job/senior-statistician-dissemination-fzj225/",
        "application_url": "https://jobs.foshizo.com/job/senior-statistician-dissemination-fzj225/",
        "company": "",
        "location": "",
        "employment_type": "",
        "contract_raw": "",
        "description": (
            "Jobs Data Science & Analytics Senior Statistician-Dissemination "
            "Zambia Statistics Agency Lusaka Full-time Ref: Advertisement No.5 "
            "of 2026 Salary Frequency Monthly Workplace On-site About the role "
            "The Senior Statistician manages statistical publications."
        ),
        "deadline_raw": "",
        "deadline_dt": None,
        "external_id": "foshizo-fzj225",
        "pubDate": "",
    }
    payload.update(overrides)
    return payload


def _gzj_raw(**overrides) -> dict:
    payload = {
        "title": "Relationship Manager – SME Banking",
        "source_url": "https://gozambiajobs.com/jobs/831092398-project-manager",
        "application_url": "https://gozambiajobs.com/jobs/831092398-project-manager",
        "company": "",
        "location": "",
        "employment_type": "",
        "contract_raw": "",
        "description": (
            "Jobs search Relationship Manager – SME Banking Zanaco • Full-time • "
            "Lusaka • 2w ago About the role Zanaco Bank Plc is seeking a "
            "Relationship Manager within the Commercial Division."
        ),
        "deadline_raw": "",
        "deadline_dt": None,
        "external_id": "gzj-relationship-manager-sme",
        "pubDate": "",
    }
    payload.update(overrides)
    return payload


def _jobweb_raw(**overrides) -> dict:
    payload = {
        "title": "Account Executive at FedEx",
        "source_url": "https://jobwebzambia.com/jobs/account-executive-fedex/",
        "application_url": "https://jobwebzambia.com/jobs/account-executive-fedex/",
        "company": "FedEx",
        "location": "Zambia",
        "employment_type": "",
        "description": "Field Sales Account Executive role description text.",
        "deadline_raw": "",
        "deadline_dt": None,
        "external_id": "jobweb-account-executive-fedex",
        "pubDate": "",
        "categories": [],
    }
    payload.update(overrides)
    return payload


# --------------------------------------------------------------------------- #
# Portal identity guard                                                        #
# --------------------------------------------------------------------------- #


def test_portal_identity_detection():
    for value in (
        "Foshizo",
        "Foshizo Jobs",
        "GoZambiaJobs",
        "Go Zambia Jobs",
        "Jobweb",
        "Jobweb Zambia",
        "jobwebzambia.com",
    ):
        assert is_portal_identity(value), value
    for genuine in ("FedEx", "Zanaco", "Zambia Statistics Agency", "Acme Ltd"):
        assert not is_portal_identity(genuine), genuine


def test_foshizo_portal_company_rejected_as_employer():
    vacancy = normalize_foshizo(
        _foshizo_raw(company="Foshizo Jobs", description="Generic role overview only.")
    )
    assert vacancy is not None
    assert vacancy.company == "Unknown Organisation"


def test_gozambiajobs_portal_company_rejected_as_employer():
    vacancy = normalize_gozambiajobs(
        _gzj_raw(company="GoZambiaJobs", description="Generic role overview only.")
    )
    assert vacancy is not None
    assert vacancy.company == "Unknown Organisation"


def test_jobweb_portal_company_rejected_but_genuine_preserved():
    portal = normalize_jobweb(_jobweb_raw(company="Jobweb Zambia"))
    assert portal is not None
    assert portal.company == "Unknown Organisation"

    genuine = normalize_jobweb(_jobweb_raw())
    assert genuine is not None
    assert genuine.company == "FedEx"
    assert genuine.location == "Zambia"


# --------------------------------------------------------------------------- #
# Foshizo head extraction                                                      #
# --------------------------------------------------------------------------- #


def test_foshizo_head_extraction_pilot_rows():
    # Pilot row 5: Zambia Statistics Agency / Lusaka.
    employer, location = _foshizo_head_extract(
        _foshizo_raw()["description"], "Senior Statistician-Dissemination"
    )
    assert employer == "Zambia Statistics Agency"
    assert location == "Lusaka"

    # Pilot row 6: Zanaco / Lusaka.
    head6 = (
        "Jobs Accounting & Finance Relationship Manager – SME Banking Zanaco "
        "Lusaka Full-time Ref: MSS01 Salary Frequency Monthly Workplace On-site"
    )
    employer, location = _foshizo_head_extract(
        head6, "Relationship Manager – SME Banking"
    )
    assert employer == "Zanaco"
    assert location == "Lusaka"

    # Pilot row 7: First Quantum Minerals Ltd / Kalumbila.
    head7 = (
        "Jobs Engineering & Technology Senior Engineer, Planning & Strategic "
        "Projects First Quantum Minerals Ltd Kalumbila Full-time Ref: JR19372 "
        "Salary Frequency Monthly Workplace On-site"
    )
    employer, location = _foshizo_head_extract(
        head7, "Senior Engineer, Planning & Strategic Projects"
    )
    assert employer == "First Quantum Minerals Ltd"
    assert location == "Kalumbila"


def test_foshizo_normalizer_uses_recovered_values():
    vacancy = normalize_foshizo(_foshizo_raw(company="Foshizo Jobs"))
    assert vacancy is not None
    assert vacancy.company == "Zambia Statistics Agency"
    assert vacancy.location == "Lusaka"


def test_foshizo_genuine_extracted_company_not_overridden_by_recovery():
    vacancy = normalize_foshizo(_foshizo_raw(company="Zambia Sugar PLC"))
    assert vacancy is not None
    assert vacancy.company == "Zambia Sugar PLC"


def test_foshizo_ambiguous_head_falls_back_safely():
    # Employer region contains only a place token -> no unambiguous split.
    desc = (
        "Jobs Accounting Senior Accountant Lusaka Full-time Ref: X1 "
        "About the role The Senior Accountant manages ledgers."
    )
    employer, location = _foshizo_head_extract(desc, "Senior Accountant")
    assert employer == "" and location == ""

    vacancy = normalize_foshizo(
        _foshizo_raw(
            title="Senior Accountant",
            company="Foshizo Jobs",
            description=desc,
            external_id="foshizo-fzj999",
        )
    )
    assert vacancy is not None
    assert vacancy.company == "Unknown Organisation"


# --------------------------------------------------------------------------- #
# GoZambiaJobs head extraction                                                 #
# --------------------------------------------------------------------------- #


def test_gozambiajobs_head_extraction_pilot_rows():
    # Pilot row 8: Musamu Resources Limited / Mansa, Luapula Province.
    head8 = (
        "Jobs search Project Manager Musamu Resources Limited • Contract • "
        "Mansa, Luapula Province • 2w ago 1. Background Musamu Resources "
        "Limited is an emerging privately wholly owned company."
    )
    employer, location = _gozambiajobs_head_extract(head8, "Project Manager")
    assert employer == "Musamu Resources Limited"
    assert location == "Mansa, Luapula Province"

    # Pilot row 6-style bullet head: Zanaco / Lusaka.
    employer, location = _gozambiajobs_head_extract(
        _gzj_raw()["description"], "Relationship Manager – SME Banking"
    )
    assert employer == "Zanaco"
    assert location == "Lusaka"


def test_gozambiajobs_recency_and_contract_never_become_values():
    head = (
        "Jobs search Trades Supervisor Acme Mining • Contract • 2w ago "
        "Job description for the supervisor role."
    )
    employer, location = _gozambiajobs_head_extract(head, "Trades Supervisor")
    assert employer == "Acme Mining"
    assert location == ""  # recency marker must never be a location


def test_gozambiajobs_normalizer_uses_recovered_values():
    vacancy = normalize_gozambiajobs(_gzj_raw(company="GoZambiaJobs"))
    assert vacancy is not None
    assert vacancy.company == "Zanaco"
    assert vacancy.location == "Lusaka"


def test_existing_location_not_replaced_when_present():
    vacancy = normalize_gozambiajobs(_gzj_raw(location="Solwezi"))
    assert vacancy is not None
    assert vacancy.location == "Solwezi"


def test_gozambiajobs_ambiguous_head_falls_back():
    desc = "Role description without any bullet structure or closing markers."
    employer, location = _gozambiajobs_head_extract(desc, "Some Title")
    assert employer == "" and location == ""

    vacancy = normalize_gozambiajobs(
        _gzj_raw(
            title="Project Manager",
            company="GoZambiaJobs",
            description=desc,
            external_id="gzj-ambiguous",
        )
    )
    assert vacancy is not None
    assert vacancy.company == "Unknown Organisation"
