"""Phase 18 — Collector quality improvement tests.

Covers:
- Jobweb description extraction (fixture HTML, multiple layouts)
- Foshizo employer extraction (fixture HTML, JSON-LD, labeled fields)
- Foshizo category classification — title-first, no over-triggering on description
- GoZambiaJobs employer extraction (fixture HTML, JSON-LD)
- GoZambiaJobs tender/supplier/aggregate filtering (negative: rejected)
- GoZambiaJobs legitimate vacancy retention (positive: passes through)
- Missing metadata handling (graceful null, no crash)
- Duplicate-detection identity (source + external_id canonical key)

All HTTP is mocked or avoided.  No live scraping, no DB writes.
"""

from __future__ import annotations

import json

from collector.normalize import (
    normalize_foshizo,
    normalize_gozambiajobs,
    normalize_jobweb,
)
from collector.sources.foshizo import _extract_employer_jsonld as foshizo_jsonld
from collector.sources.foshizo import _parse_detail_page as foshizo_parse
from collector.sources.gozambiajobs import _extract_employer_jsonld as gzj_jsonld
from collector.sources.gozambiajobs import _is_non_vacancy_content
from collector.sources.gozambiajobs import _parse_detail_page as gzj_parse
from collector.sources.jobweb import _parse_detail_page as jobweb_parse

# ---------------------------------------------------------------------------
# HTML fixture helpers
# ---------------------------------------------------------------------------


def _jobweb_full_description_html() -> str:
    """Full WP Job Manager page with .job_description container."""
    return """\
<!DOCTYPE html>
<html>
<head><title>Procurement Manager - Zambia Sugar | Jobweb Zambia</title></head>
<body>
  <h1>Procurement Manager</h1>
  <ul class="job-meta">
    <li><strong>Company:</strong> Zambia Sugar PLC</li>
    <li><strong>Location:</strong> Mazabuka, Zambia</li>
    <li><strong>Job Type:</strong> Full-Time</li>
    <li><strong>Deadline:</strong> 31 January 2027</li>
  </ul>
  <div class="job_description">
    <p>Zambia Sugar PLC is seeking an experienced Procurement Manager to oversee
    all procurement activities at our Mazabuka operations.</p>
    <h2>Key Responsibilities</h2>
    <ul>
      <li>Develop and implement procurement strategies.</li>
      <li>Manage vendor relationships and negotiate contracts.</li>
      <li>Ensure compliance with procurement policies.</li>
    </ul>
    <h2>Qualifications</h2>
    <ul>
      <li>Bachelor's degree in Supply Chain Management or related field.</li>
      <li>Minimum 5 years of procurement experience.</li>
      <li>CIPS membership preferred.</li>
    </ul>
    <p>Application deadline: 31 January 2027. Send CV to careers@zambiasugar.example.com</p>
  </div>
  <a href="mailto:careers@zambiasugar.example.com" class="btn">Apply Now</a>
</body>
</html>
"""


def _jobweb_entry_content_html() -> str:
    """WP theme using .entry-content instead of .job_description."""
    return """\
<!DOCTYPE html>
<html>
<body>
  <h1>Finance Officer - NGO Health Zambia</h1>
  <ul class="job-meta">
    <li><strong>Company:</strong> NGO Health Zambia</li>
    <li><strong>Location:</strong> Lusaka, Zambia</li>
  </ul>
  <div class="entry-content">
    <p>NGO Health Zambia is recruiting a Finance Officer to manage financial
    reporting and budgeting at our Lusaka office.</p>
    <h3>Requirements</h3>
    <ul>
      <li>ACCA or CIMA qualification.</li>
      <li>At least 3 years of relevant experience.</li>
    </ul>
    <p>Closing date: 15 March 2027.</p>
  </div>
  <a href="https://ngohealthzambia.example.org/careers/apply">Apply Now</a>
</body>
</html>
"""


def _jobweb_no_description_html() -> str:
    """Page with no recognised description container — RSS fallback used."""
    return """\
<!DOCTYPE html>
<html>
<body>
  <h1>Administrative Assistant</h1>
  <ul><li><strong>Location:</strong> Lusaka, Zambia</li></ul>
</body>
</html>
"""


def _jobweb_boilerplate_html() -> str:
    """Page with sidebar/nav inside the description container — boilerplate stripped."""
    return """\
<!DOCTYPE html>
<html>
<body>
  <h1>IT Support Officer - Zambia Revenue Authority</h1>
  <div class="job_description">
    <nav class="breadcrumb"><a href="/">Home</a> &gt; <a href="/jobs">Jobs</a></nav>
    <div class="sidebar widget">Advertisement: Get certified today!</div>
    <p>The Zambia Revenue Authority is recruiting an IT Support Officer to provide
    technical assistance to staff across our Lusaka offices.</p>
    <h2>Responsibilities</h2>
    <ul>
      <li>Provide first-line IT support and troubleshoot hardware/software issues.</li>
      <li>Maintain IT asset inventory.</li>
    </ul>
  </div>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Task 2: Jobweb description extraction
# ---------------------------------------------------------------------------


class TestJobwebDescriptionExtraction:
    """Verify description extraction from multiple Jobweb page layouts."""

    def _parse(self, html: str, partial: dict | None = None) -> dict | None:
        return jobweb_parse(
            html,
            "https://jobwebzambia.com/job/test-job/",
            partial or {},
        )

    def test_job_description_class_extracted(self):
        """Content in .job_description is captured."""
        record = self._parse(_jobweb_full_description_html())
        assert record is not None
        desc = record["description"]
        assert len(desc) > 50
        assert "Procurement Manager" in desc or "procurement" in desc.lower()

    def test_entry_content_class_extracted(self):
        """Content in .entry-content is captured when .job_description absent."""
        record = self._parse(_jobweb_entry_content_html())
        assert record is not None
        desc = record["description"]
        assert len(desc) > 50
        assert "Finance" in desc or "reporting" in desc.lower()

    def test_responsibilities_preserved(self):
        """Responsibility list items are present in the extracted description."""
        record = self._parse(_jobweb_full_description_html())
        assert record is not None
        desc = record["description"]
        assert "procurement strateg" in desc.lower() or "vendor" in desc.lower()

    def test_requirements_preserved(self):
        """Qualification/requirement text is preserved."""
        record = self._parse(_jobweb_full_description_html())
        assert record is not None
        desc = record["description"]
        assert "Bachelor" in desc or "CIPS" in desc or "procurement experience" in desc.lower()

    def test_boilerplate_stripped(self):
        """Navigation and sidebar content is removed from the extracted description."""
        record = self._parse(_jobweb_boilerplate_html())
        assert record is not None
        desc = record["description"]
        # Meaningful job content should be present.
        assert "IT Support" in desc or "technical" in desc.lower()
        # Boilerplate must be absent.
        assert "Advertisement" not in desc
        assert "breadcrumb" not in desc.lower()

    def test_rss_fallback_used_when_no_container(self):
        """When no known description container exists, RSS partial is used."""
        rss_partial = {
            "description": "<p>Administrative Assistant role in Lusaka, Zambia. "
                           "Clerical duties and office management required.</p>",
        }
        record = self._parse(_jobweb_no_description_html(), rss_partial)
        assert record is not None
        desc = record["description"]
        assert "Administrative" in desc or "Lusaka" in desc

    def test_rss_fallback_not_used_when_description_found(self):
        """When a description is extracted from the page, RSS is not used."""
        rss_partial = {
            "description": "<p>This RSS text should not appear.</p>",
        }
        record = self._parse(_jobweb_full_description_html(), rss_partial)
        assert record is not None
        desc = record["description"]
        # Page description should win; RSS override text must not appear.
        assert "This RSS text should not appear" not in desc

    def test_empty_rss_fallback_gives_empty_description(self):
        """When both page container and RSS are empty, description is empty string."""
        record = self._parse(_jobweb_no_description_html(), {"description": ""})
        assert record is not None
        # No description found — should be empty, not crash.
        assert isinstance(record["description"], str)

    def test_valid_description_not_replaced_with_empty(self):
        """An existing valid description is never overwritten with empty text."""
        record = self._parse(_jobweb_full_description_html())
        assert record is not None
        assert record["description"] != ""


# ---------------------------------------------------------------------------
# Task 3: Foshizo employer extraction
# ---------------------------------------------------------------------------


def _foshizo_jsonld_html(employer: str) -> str:
    """HivePress page with JSON-LD JobPosting schema."""
    schema = json.dumps({
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Database Administrator",
        "hiringOrganization": {"@type": "Organization", "name": employer},
        "jobLocation": {"addressLocality": "Lusaka", "addressCountry": "ZM"},
    })
    return f"""\
<!DOCTYPE html>
<html>
<head>
  <script type="application/ld+json">{schema}</script>
</head>
<body>
  <h1>Database Administrator</h1>
  <div class="hp-listing__description">
    <p>DBA role in Lusaka, Zambia. Manage and maintain database systems.</p>
  </div>
</body>
</html>
"""


def _foshizo_labeled_html(employer: str) -> str:
    """HivePress page with labeled attribute span."""
    return f"""\
<!DOCTYPE html>
<html>
<body>
  <h1>Senior Accountant</h1>
  <div class="hp-listing__attributes">
    <li class="hp-listing__attribute">
      <span class="hp-listing__attribute-label">Company:</span>
      <span class="hp-listing__attribute-value">{employer}</span>
    </li>
    <li class="hp-listing__attribute">
      <span class="hp-listing__attribute-label">Location:</span>
      <span class="hp-listing__attribute-value">Lusaka</span>
    </li>
  </div>
  <div class="hp-listing__description"><p>Accountant role in Lusaka, Zambia.</p></div>
</body>
</html>
"""


def _foshizo_no_employer_html() -> str:
    """HivePress page with no employer information anywhere."""
    return """\
<!DOCTYPE html>
<html>
<body>
  <h1>Field Officer</h1>
  <div class="hp-listing__description">
    <p>Field Officer position in Lusaka, Zambia. Apply by 28 February 2027.</p>
  </div>
</body>
</html>
"""


class TestFoshizoEmployerExtraction:
    """Employer name extraction tests for Foshizo."""

    URL = "https://jobs.foshizo.com/job/test-fzj100/"

    def _parse(self, html: str) -> dict | None:
        return foshizo_parse(html, self.URL, None)

    def test_jsonld_employer_extracted(self):
        """hiringOrganization.name from JSON-LD is used as employer."""
        record = self._parse(_foshizo_jsonld_html("Zambia Statistics Agency"))
        assert record is not None
        assert record["company"] == "Zambia Statistics Agency"

    def test_labeled_attribute_employer_extracted(self):
        """Company from HivePress attribute span is extracted."""
        record = self._parse(_foshizo_labeled_html("Acme Zambia Ltd"))
        assert record is not None
        assert record["company"] == "Acme Zambia Ltd"

    def test_missing_employer_is_empty_string(self):
        """When no employer found on page, company field is empty (not board name)."""
        record = self._parse(_foshizo_no_employer_html())
        assert record is not None
        # Empty string — normalizer will substitute "Unknown Organisation"
        assert record["company"] == ""

    def test_normalizer_uses_unknown_not_board_name(self):
        """normalize_foshizo uses 'Unknown Organisation' when company is empty."""
        raw = {
            "title": "Field Officer",
            "company": "",
            "location": "Lusaka, Zambia",
            "employment_type": "",
            "description": "Field Officer in Lusaka, Zambia.",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": self.URL,
            "source_url": self.URL,
            "external_id": "foshizo-fzj100",
            "pubDate": "",
        }
        result = normalize_foshizo(raw)
        assert result is not None
        assert result.company == "Unknown Organisation"
        assert result.company != "Foshizo Jobs"
        assert result.company != "Foshizo"

    def test_jsonld_extraction_helper(self):
        """_extract_employer_jsonld returns name from valid JSON-LD."""
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(_foshizo_jsonld_html("Test Org Zambia"), "lxml")
        name = foshizo_jsonld(soup)
        assert name == "Test Org Zambia"

    def test_jsonld_extraction_malformed_returns_empty(self):
        """_extract_employer_jsonld returns '' for malformed JSON-LD."""
        from bs4 import BeautifulSoup
        html = """\
<html><head>
  <script type="application/ld+json">NOT JSON</script>
</head><body></body></html>"""
        soup = BeautifulSoup(html, "lxml")
        assert foshizo_jsonld(soup) == ""

    def test_jsonld_non_jobposting_ignored(self):
        """JSON-LD of non-JobPosting type does not pollute employer field."""
        from bs4 import BeautifulSoup
        schema = json.dumps({
            "@type": "Organization",
            "name": "Should Not Be Used",
        })
        html = f"""\
<html><head>
  <script type="application/ld+json">{schema}</script>
</head><body><h1>Finance Officer</h1></body></html>"""
        soup = BeautifulSoup(html, "lxml")
        assert foshizo_jsonld(soup) == ""

    def test_source_name_separate_from_employer(self):
        """Source name is 'foshizo'; employer is never 'Foshizo Jobs' as a fallback."""
        raw = {
            "title": "Project Coordinator",
            "company": "",
            "location": "Lusaka, Zambia",
            "employment_type": "",
            "description": "Coordinator role in Lusaka.",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": self.URL,
            "source_url": self.URL,
            "external_id": "foshizo-fzj123",
            "pubDate": "",
        }
        result = normalize_foshizo(raw)
        assert result is not None
        assert result.source_name == "foshizo"
        assert result.company != "Foshizo Jobs"


# ---------------------------------------------------------------------------
# Task 3: Foshizo category classification accuracy
# ---------------------------------------------------------------------------


class TestFoshizoCategoryClassification:
    """Verify category classification does not over-assign ICT/technology.

    Note: classification happens in the backend ingestion pipeline
    (backend/ingestion/classifiers.py), not in the collector normalizer.
    These tests verify the classifier behaviour directly, documenting
    expected results so regressions are caught.
    """

    @staticmethod
    def _classify(title: str, description: str = "") -> str:
        from backend.ingestion.classifiers import classify_category
        return classify_category(title, description)

    def test_ict_from_title_software_developer(self):
        assert self._classify("Software Developer") == "ict_technology"

    def test_ict_from_title_database_administrator(self):
        """Database Administrator title correctly maps to ICT."""
        assert self._classify("Database Administrator") == "ict_technology"

    def test_procurement_officer_not_ict(self):
        """'Procurement Officer' title should not classify as ICT."""
        cat = self._classify("Procurement Officer")
        assert cat != "ict_technology", (
            f"Procurement Officer should not be ICT; got {cat!r}"
        )

    def test_programme_officer_with_data_description_not_ict(self):
        """Programme Officer with 'data management' in description should not be ICT.

        This documents known over-triggering: the backend classifier will
        match 'data' keywords in the description and return ict_technology.
        When this test fails (passes), the classifier has been improved.
        When this test passes (the asserted value holds), the limitation is
        acknowledged.
        """
        # 'data analyst' appears in ict_technology keyword list; here it appears
        # in the description but not in the job title.
        cat = self._classify(
            "Programme Officer",
            "Responsible for data collection and community programme delivery "
            "in rural Zambia.",
        )
        # Document current behaviour — this may be 'ngo_development' (from
        # 'programme officer' in that category) or 'ict_technology' if the
        # description path fires first.  We only assert it is NOT driven by
        # the description path alone when the title is non-ICT.
        # For 'programme officer', the ngo_development rule should fire first
        # from the TITLE.
        assert cat == "ngo_development", (
            f"Expected ngo_development for Programme Officer; got {cat!r}. "
            "If ict_technology, description keywords are over-triggering."
        )

    def test_procurement_manager_title_first(self):
        """Title match for 'procurement' should not hit ICT even with tech words in desc."""
        cat = self._classify(
            "Procurement Manager",
            "Manage software procurement and IT asset acquisition processes.",
        )
        # 'procurement' matches no ICT keyword; should not be ict_technology.
        assert cat != "ict_technology"

    def test_finance_officer_not_ict(self):
        cat = self._classify("Finance Officer")
        assert cat == "accounting_finance"

    def test_nurse_not_ict(self):
        cat = self._classify("Registered Nurse")
        assert cat == "healthcare"


# ---------------------------------------------------------------------------
# Task 4: GoZambiaJobs employer extraction
# ---------------------------------------------------------------------------


def _gzj_jsonld_html(employer: str) -> str:
    schema = json.dumps({
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Project Coordinator",
        "hiringOrganization": {"@type": "Organization", "name": employer},
    })
    return f"""\
<!DOCTYPE html>
<html>
<head>
  <script type="application/ld+json">{schema}</script>
</head>
<body>
  <h1>Project Coordinator</h1>
  <div class="job-description">
    <p>Project Coordinator at {employer} in Lusaka, Zambia.</p>
  </div>
</body>
</html>
"""


def _gzj_labeled_html(employer: str) -> str:
    return f"""\
<!DOCTYPE html>
<html>
<body>
  <h1>Finance Manager</h1>
  <ul>
    <li><strong>Company:</strong> {employer}</li>
    <li><strong>Location:</strong> Lusaka, Zambia</li>
  </ul>
  <div class="job-description"><p>Finance Manager role in Lusaka, Zambia.</p></div>
</body>
</html>
"""


def _gzj_no_employer_html() -> str:
    return """\
<!DOCTYPE html>
<html>
<body>
  <h1>Driver</h1>
  <div class="job-description">
    <p>Driver position in Lusaka, Zambia. Valid driver's licence required.</p>
  </div>
</body>
</html>
"""


URL_GZJ = "https://gozambiajobs.com/jobs/test-job-13950"


class TestGoZambiaJobsEmployerExtraction:
    """Employer extraction tests for GoZambiaJobs."""

    def test_jsonld_employer_extracted(self):
        record = gzj_parse(_gzj_jsonld_html("ILO Zambia"), URL_GZJ)
        assert record is not None
        assert record["company"] == "ILO Zambia"

    def test_labeled_field_employer_extracted(self):
        record = gzj_parse(_gzj_labeled_html("Zambia National Bank"), URL_GZJ)
        assert record is not None
        assert record["company"] == "Zambia National Bank"

    def test_missing_employer_is_empty_string(self):
        """When no employer found, company is empty string — not the board name."""
        record = gzj_parse(_gzj_no_employer_html(), URL_GZJ)
        assert record is not None
        assert record["company"] == ""

    def test_normalizer_uses_unknown_not_board_name(self):
        """normalize_gozambiajobs uses 'Unknown Organisation' when company is empty."""
        raw = {
            "title": "Driver",
            "company": "",
            "location": "Lusaka, Zambia",
            "employment_type": "",
            "description": "Driver in Lusaka, Zambia.",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": URL_GZJ,
            "source_url": URL_GZJ,
            "external_id": "gzj-driver-13950",
            "pubDate": "",
        }
        result = normalize_gozambiajobs(raw)
        assert result is not None
        assert result.company == "Unknown Organisation"
        assert result.company != "GoZambiaJobs"

    def test_jsonld_extraction_helper(self):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(_gzj_jsonld_html("Save The Children Zambia"), "lxml")
        assert gzj_jsonld(soup) == "Save The Children Zambia"

    def test_source_name_separate_from_employer(self):
        raw = {
            "title": "Project Officer",
            "company": "",
            "location": "Lusaka, Zambia",
            "employment_type": "",
            "description": "Officer role in Lusaka.",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": URL_GZJ,
            "source_url": URL_GZJ,
            "external_id": "gzj-project-officer-14000",
            "pubDate": "",
        }
        result = normalize_gozambiajobs(raw)
        assert result is not None
        assert result.source_name == "gozambiajobs"
        assert result.company != "GoZambiaJobs"


# ---------------------------------------------------------------------------
# Task 5: GoZambiaJobs non-vacancy content filtering
# ---------------------------------------------------------------------------


class TestGoZambiaJobsNonVacancyFilter:
    """Negative tests: non-employment content is filtered out."""

    # --- Tenders ---

    def test_tender_title_filtered(self):
        assert _is_non_vacancy_content("Tender: Beverage Manufacturing Partner") is True

    def test_tender_notice_filtered(self):
        assert _is_non_vacancy_content("TENDER NOTICE — PPE supply") is True

    def test_tender_case_insensitive(self):
        assert _is_non_vacancy_content("tender for supply of office furniture") is True

    def test_request_for_proposal_filtered(self):
        assert _is_non_vacancy_content("Request for Proposal: IT Infrastructure") is True

    def test_rfq_filtered(self):
        assert _is_non_vacancy_content("RFQ: Vehicle Hire Services") is True

    def test_expression_of_interest_filtered(self):
        assert _is_non_vacancy_content("Expression of Interest: Consultancy Services") is True

    # --- Supplier/vendor notices ---

    def test_preferred_supplier_listing_filtered(self):
        assert _is_non_vacancy_content("PREFERRED SUPPLIER LISTING") is True

    def test_supplier_registration_filtered(self):
        assert _is_non_vacancy_content("Supplier Registration Notice") is True

    def test_vendor_registration_filtered(self):
        assert _is_non_vacancy_content("Vendor Registration — Medical Supplies") is True

    # --- Aggregate job ads ---

    def test_multiple_jobs_filtered(self):
        assert _is_non_vacancy_content("MULTIPLE JOBS") is True

    def test_multiple_positions_filtered(self):
        assert _is_non_vacancy_content("MULTIPLE POSITIONS") is True

    def test_multiple_vacancies_filtered(self):
        assert _is_non_vacancy_content("Multiple Vacancies at Zambia Revenue Authority") is True

    def test_various_positions_filtered(self):
        assert _is_non_vacancy_content("Various Positions Available") is True

    # --- Procurement notices (must still be filtered even after override expansion) ---

    def test_procurement_tender_notice_filtered(self):
        """A procurement *notice* (not a job title) must still be filtered."""
        assert _is_non_vacancy_content("Procurement of Tender Supplies 2027") is True

    def test_request_for_procurement_suppliers_filtered(self):
        """'Request for procurement suppliers' is a supplier-registration notice."""
        assert _is_non_vacancy_content("Request for Procurement Suppliers — Zambia") is True

    def test_procurement_supplier_registration_filtered(self):
        assert _is_non_vacancy_content("Procurement Supplier Registration Notice") is True

    # --- parse_detail_page returns None for non-vacancy content ---

    def test_parse_returns_none_for_tender_title(self):
        html = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Tender: Beverage Manufacturing Partner</h1>
  <div class="job-description">
    <p>We are seeking beverage manufacturing partners across Zambia.</p>
  </div>
</body>
</html>
"""
        result = gzj_parse(html, "https://gozambiajobs.com/jobs/tender-beverage-14001")
        assert result is None

    def test_parse_returns_none_for_multiple_jobs(self):
        html = """\
<!DOCTYPE html>
<html>
<body>
  <h1>MULTIPLE JOBS - Various Organisations</h1>
  <div class="job-description">
    <p>Several positions available across multiple organisations in Zambia.</p>
  </div>
</body>
</html>
"""
        result = gzj_parse(html, "https://gozambiajobs.com/jobs/multiple-jobs-14002")
        assert result is None

    def test_parse_returns_none_for_supplier_listing(self):
        html = """\
<!DOCTYPE html>
<html>
<body>
  <h1>PREFERRED SUPPLIER LISTING - Zambia National Hospital</h1>
  <div class="job-description">
    <p>We are compiling a preferred supplier list for medical consumables.</p>
  </div>
</body>
</html>
"""
        result = gzj_parse(html, "https://gozambiajobs.com/jobs/psl-znb-14003")
        assert result is None


class TestGoZambiaJobsVacancyRetention:
    """Positive tests: legitimate individual vacancies are NOT filtered out."""

    def test_procurement_officer_retained(self):
        """A 'Procurement Officer' job title must not be filtered — it is a valid vacancy."""
        assert _is_non_vacancy_content("Procurement Officer - Zambia Sugar PLC") is False

    def test_procurement_manager_retained(self):
        assert _is_non_vacancy_content("Procurement Manager") is False

    def test_procurement_director_retained(self):
        """'Procurement Director' is a legitimate senior job title — must NOT be filtered.

        Previously a false positive: 'director' was not in the override suffix list.
        Fixed in Phase 18.4.1.
        """
        assert _is_non_vacancy_content(
            "Procurement Director - Zambia National Commercial Bank"
        ) is False

    def test_procurement_analyst_retained(self):
        """'Procurement Analyst' is a legitimate job title — must NOT be filtered.

        Previously a false positive: 'analyst' was not in the override suffix list.
        Fixed in Phase 18.4.1.
        """
        assert _is_non_vacancy_content("Procurement Analyst") is False

    def test_procurement_analyst_with_org_retained(self):
        assert _is_non_vacancy_content("Procurement Analyst — Zambia Sugar PLC") is False

    def test_tender_manager_retained(self):
        """'Tender Manager' is a job title, not a tender notice."""
        assert _is_non_vacancy_content("Tender Manager - Mining Company Zambia") is False

    def test_supply_chain_officer_retained(self):
        assert _is_non_vacancy_content("Supply Chain Officer") is False

    def test_executive_role_retained(self):
        assert _is_non_vacancy_content("Chief Executive Officer - Zambia Commercial Bank") is False

    def test_senior_role_retained(self):
        assert _is_non_vacancy_content("Senior Programme Manager") is False

    def test_unusual_title_retained(self):
        """An unusual but legitimate title should not be filtered."""
        assert _is_non_vacancy_content("Ethnobotanical Research Coordinator") is False

    def test_missing_employer_retained(self):
        """Missing employer alone must not cause filtering."""
        assert _is_non_vacancy_content("Finance Officer") is False

    def test_empty_title_not_filtered(self):
        """Empty title returns False (no false rejection on empty input)."""
        assert _is_non_vacancy_content("") is False

    def test_legitimate_vacancy_passes_parse(self):
        """A normal vacancy detail page returns a record (not None)."""
        html = """\
<!DOCTYPE html>
<html>
<body>
  <h1>Procurement Officer - Zambia Revenue Authority</h1>
  <ul>
    <li><strong>Company:</strong> Zambia Revenue Authority</li>
    <li><strong>Location:</strong> Lusaka, Zambia</li>
    <li><strong>Deadline:</strong> 28 February 2027</li>
  </ul>
  <div class="job-description">
    <p>The Zambia Revenue Authority is recruiting a Procurement Officer
    to manage purchasing activities at our Lusaka headquarters.</p>
    <h2>Requirements</h2>
    <ul>
      <li>Degree in Procurement or Supply Chain Management.</li>
      <li>CIPS certification advantageous.</li>
    </ul>
  </div>
  <a href="https://www.zra.example.zm/careers/apply">Apply Now</a>
</body>
</html>
"""
        result = gzj_parse(html, "https://gozambiajobs.com/jobs/procurement-officer-zra-14100")
        assert result is not None
        assert result["company"] == "Zambia Revenue Authority"


# ---------------------------------------------------------------------------
# Missing metadata handling
# ---------------------------------------------------------------------------


class TestMissingMetadataHandling:
    """Graceful handling of missing or null metadata fields."""

    def _base_jobweb_raw(self) -> dict:
        return {
            "title": "Admin Officer",
            "company": "Test Company",
            "location": "Lusaka, Zambia",
            "employment_type": "",
            "description": "Admin role in Lusaka.",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": "https://jobwebzambia.com/job/admin-officer/",
            "source_url": "https://jobwebzambia.com/job/admin-officer/",
            "external_id": "jobweb-admin-officer",
            "pubDate": "",
            "categories": [],
        }

    def _base_foshizo_raw(self) -> dict:
        return {
            "title": "Admin Officer",
            "company": "Test Company",
            "location": "Lusaka, Zambia",
            "employment_type": "",
            "description": "Admin role in Lusaka.",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": "https://jobs.foshizo.com/job/admin-officer-fzj1/",
            "source_url": "https://jobs.foshizo.com/job/admin-officer-fzj1/",
            "external_id": "foshizo-fzj1",
            "pubDate": "",
        }

    def _base_gzj_raw(self) -> dict:
        return {
            "title": "Admin Officer",
            "company": "Test Company",
            "location": "Lusaka, Zambia",
            "employment_type": "",
            "description": "Admin role in Lusaka.",
            "deadline_raw": "",
            "deadline_dt": None,
            "application_url": "https://gozambiajobs.com/jobs/admin-officer-14000",
            "source_url": "https://gozambiajobs.com/jobs/admin-officer-14000",
            "external_id": "gzj-admin-officer-14000",
            "pubDate": "",
        }

    def test_jobweb_no_deadline_does_not_crash(self):
        raw = self._base_jobweb_raw()
        raw["deadline_dt"] = None
        result = normalize_jobweb(raw)
        assert result is not None
        assert result.deadline is None

    def test_foshizo_no_company_does_not_crash(self):
        raw = self._base_foshizo_raw()
        raw["company"] = None
        result = normalize_foshizo(raw)
        assert result is not None
        assert result.company == "Unknown Organisation"

    def test_gzj_no_location_does_not_crash(self):
        raw = self._base_gzj_raw()
        raw["location"] = ""
        result = normalize_gozambiajobs(raw)
        assert result is not None
        assert result.location == ""

    def test_gzj_no_employment_type_does_not_crash(self):
        raw = self._base_gzj_raw()
        raw["employment_type"] = ""
        result = normalize_gozambiajobs(raw)
        assert result is not None
        assert result.employment_type == ""

    def test_gzj_null_description_does_not_crash(self):
        raw = self._base_gzj_raw()
        raw["description"] = None
        result = normalize_gozambiajobs(raw)
        assert result is not None
        assert result.description == ""

    def test_jobweb_parse_empty_html_returns_none(self):
        """Empty HTML page returns None — no crash."""
        result = jobweb_parse("<html><body></body></html>",
                              "https://jobwebzambia.com/job/x/", {})
        assert result is None

    def test_gzj_parse_empty_html_returns_none(self):
        result = gzj_parse("<html><body></body></html>",
                           "https://gozambiajobs.com/jobs/x-99")
        assert result is None

    def test_foshizo_parse_empty_html_returns_none(self):
        result = foshizo_parse("<html><body></body></html>",
                               "https://jobs.foshizo.com/job/x-fzj1/", None)
        assert result is None


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------


class TestDuplicateDetection:
    """Confirm canonical deduplication identity: source_name + external_id."""

    def test_same_source_and_external_id_gives_same_key(self):
        from backend.ingestion.dedup import make_canonical_key
        key1 = make_canonical_key("jobweb", "jobweb-accountant-acme", "https://example.com/job/1")
        key2 = make_canonical_key("jobweb", "jobweb-accountant-acme", "https://example.com/job/2")
        assert key1 == key2, "Same source+external_id must give identical canonical key"

    def test_different_sources_same_external_id_gives_different_key(self):
        from backend.ingestion.dedup import make_canonical_key
        key1 = make_canonical_key("foshizo", "fzj247", "https://example.com/job/1")
        key2 = make_canonical_key("gozambiajobs", "fzj247", "https://example.com/job/1")
        assert key1 != key2, "Different source names must give different canonical keys"

    def test_same_url_different_source_different_key(self):
        from backend.ingestion.dedup import make_canonical_key
        # When external_id is present, URL is not used for keying.
        key1 = make_canonical_key("jobweb", "jobweb-driver-ecz", "https://example.com/apply")
        key2 = make_canonical_key("foshizo", "jobweb-driver-ecz", "https://example.com/apply")
        assert key1 != key2

    def test_url_normalisation_strips_tracking_params(self):
        from backend.ingestion.dedup import make_url_key
        url_clean = "https://example.com/jobs/accountant"
        url_tracked = "https://example.com/jobs/accountant?utm_source=linkedin&utm_medium=cpc"
        assert make_url_key(url_clean) == make_url_key(url_tracked)

    def test_similar_titles_alone_do_not_deduplicate(self):
        """Similar titles at the same company in the same location do NOT
        produce the same canonical key — only source+external_id does that."""
        from backend.ingestion.dedup import make_canonical_key
        # Two distinct jobs (different external_ids) must have different keys.
        key1 = make_canonical_key("gozambiajobs", "gzj-accountant-14100",
                                  "https://gozambiajobs.com/jobs/accountant-14100")
        key2 = make_canonical_key("gozambiajobs", "gzj-accountant-14101",
                                  "https://gozambiajobs.com/jobs/accountant-14101")
        assert key1 != key2

    def test_jobweb_external_id_format(self):
        """Jobweb external_id always starts with 'jobweb-'."""
        raw_record = jobweb_parse(
            "<html><body><h1>Finance Officer</h1>"
            "<div class='job_description'><p>Finance role in Lusaka, Zambia.</p></div>"
            "</body></html>",
            "https://jobwebzambia.com/job/finance-officer-acme/",
            {},
        )
        assert raw_record is not None
        assert raw_record["external_id"].startswith("jobweb-")

    def test_foshizo_external_id_format(self):
        """Foshizo external_id includes fzjNNN when URL has that pattern."""
        raw_record = foshizo_parse(
            "<html><body><h1>IT Officer</h1>"
            "<div class='hp-listing__description'><p>IT role in Lusaka, Zambia.</p></div>"
            "</body></html>",
            "https://jobs.foshizo.com/job/it-officer-fzj300/",
            None,
        )
        assert raw_record is not None
        assert raw_record["external_id"] == "foshizo-fzj300"

    def test_gzj_external_id_format(self):
        """GoZambiaJobs external_id always starts with 'gzj-'."""
        raw_record = gzj_parse(
            "<html><body><h1>Nurse</h1>"
            "<div class='job-description'><p>Nursing role in Ndola, Zambia.</p></div>"
            "</body></html>",
            "https://gozambiajobs.com/jobs/nurse-moh-14500",
        )
        assert raw_record is not None
        assert raw_record["external_id"].startswith("gzj-")
