"""Unit tests for Work at a Startup (YC) content module.

These tests verify that the content from the Inertia ``data-page`` JSON
is preserved — raw field names, every section, every related job. The pages
are real captures from 2026-12-10 in ``tests/fixtures/workatastartup/``: a
posting (Middesk, job 116208), Middesk's company page, the job list and the
home page, and Edviro's posting (job 113407) from 2026-12-11 (a script carrying
the site's Google Places key trimmed from each).
"""

from pathlib import Path

from bs4 import BeautifulSoup

from fetchaller.content.html import _detect_site
from fetchaller.content.workatastartup import (
    _MARKER,
    extract_workatastartup_data,
    is_workatastartup,
    postprocess_workatastartup,
)


class TestIsWorkAtAStartup:
    def test_job_detail(self):
        assert is_workatastartup("https://www.workatastartup.com/jobs/93227")

    def test_job_detail_bare_host(self):
        assert is_workatastartup("https://workatastartup.com/jobs/93227")

    def test_listing_pages_are_on_site(self):
        # What a page *is* comes from its Inertia component, not its path:
        # these used to be excluded here and rendered only their <title>.
        assert is_workatastartup("https://www.workatastartup.com/companies/agave")
        assert is_workatastartup("https://www.workatastartup.com/jobs?role=eng")
        assert is_workatastartup("https://www.workatastartup.com/")

    def test_different_host(self):
        assert not is_workatastartup("https://example.com/jobs/93227")


class TestSiteDetection:
    def test_detected(self):
        assert (
            _detect_site("https://www.workatastartup.com/jobs/93227", False)
            == "workatastartup"
        )


FIXTURES = Path(__file__).parent / "fixtures" / "workatastartup"
JOB_URL = "https://www.workatastartup.com/jobs/116208"


def _render(name: str, url: str) -> str:
    soup = BeautifulSoup((FIXTURES / name).read_text(), "html.parser")
    extract_workatastartup_data(soup, url)
    marker = soup.find(id="waas-marker")
    assert marker is not None
    assert marker.string.startswith(_MARKER)
    return postprocess_workatastartup(soup.get_text())


class TestExtractWaasData:
    def test_preserves_raw_fields_and_sections(self):
        md = _render("job_116208.html", JOB_URL)

        # Header: job title @ company name.
        assert md.startswith("# Forward Deployed Engineer @ Middesk")

        # Apply URL rendered at the top for easy access.
        assert "**applyUrl**: https://account.ycombinator.com/authenticate?continue=" in md
        assert "**signupUrl**: https://account.ycombinator.com/authenticate?continue=" in md

        # Raw field names preserved (not translated into prettier labels).
        assert "- **id**: 116208" in md
        assert "- **salaryRange**: $148K - $255K" in md
        assert "- **jobType**: Full-time" in md
        assert "- **sponsorsVisa**: US citizen/visa only" in md
        assert "- **minExperience**: 3+ years" in md

        # Company fields.
        assert "- **batch**: W19" in md
        assert "- **teamSize**: 140" in md
        assert "- **industries**: B2B Software and Services; Operations" in md

        # Description HTML converted.
        assert "## descriptionHtml" in md
        assert "We're hiring a Forward Deployed Engineer (FDE)" in md

        # Company sections.
        assert "## company.hiringDescriptionHtml" in md
        assert "Middesk is building the trust layer between businesses." in md
        assert "## company.techDescriptionHtml" in md
        assert "React, Rails, PostgreSQL" in md

        # Founders, with what the page says about each.
        assert "## company.founders" in md
        assert (
            "- **Kurt Ruppel** (https://www.linkedin.com/in/kurtruppel/)\n"
            "  - **pastCompanies**: Engineering Manager at Checkr, Software Engineer at Pioneers of the "
            "Imminently Feasible, Software Engineer at Pioneers of the Inevitable\n"
        ) in md

        # Related jobs at the same company, and otherJobs as its own section.
        assert "## company.jobs" in md
        assert (
            "- Data Scientist — San Francisco, CA, US / New York, NY, US — Full-time — $175K - $210K"
            " — US citizen/visa only — 3+ years  \n  https://www.workatastartup.com/jobs/116211"
        ) in md
        assert "## otherJobs" in md

        # Source URL footer.
        assert f"**sourceUrl**: {JOB_URL}" in md

        # Edviro's posting (job 113407, recorded 2026-12-11) carries what
        # Middesk's lacks: an equity range and a bio for each founder.
        md = _render("job_113407.html", "https://www.workatastartup.com/jobs/113407")
        assert md.startswith("# Member of Technical Staff @ Edviro")
        assert "- **equityRange**: 0.50% - 2.00%" in md
        assert (
            "- **Hursh Shah** (https://www.linkedin.com/in/hursh-shah/)\n"
            "  - 19, Founder & CEO at Edviro. Prev. NeurIPS 2024, ChatGPT Lab."
        ) in md

    def test_missing_optional_sections_are_omitted(self):
        # This posting's interviewProcessHtml is null.
        md = _render("job_116208.html", JOB_URL)
        assert "## interviewProcessHtml" not in md

    def test_no_data_page_is_noop(self):
        other = Path(__file__).parent / "fixtures" / "bamboohr" / "avidbots_company_careers.html"
        soup = BeautifulSoup(other.read_text(), "lxml")
        before = str(soup)
        extract_workatastartup_data(soup, "https://www.workatastartup.com/jobs/1")
        # Body untouched when no data-page present.
        assert soup.find(id="waas-marker") is None
        assert str(soup) == before


class TestPostprocessNoMarker:
    def test_passthrough_when_no_marker(self):
        md = "# Something\n\nNo marker here.\n"
        assert postprocess_workatastartup(md) == md


class TestListingPages:
    """Measured 2026-10-05: /jobs rendered 86 chars for a page carrying 30 of
    2,893 jobs, a company page 62 chars. Each listing component is read now."""

    def test_job_list_page(self):
        out = _render("jobs.html", "https://www.workatastartup.com/jobs")
        assert out.startswith("# Software Engineer jobs at Y Combinator startups")
        assert "**totalJobsCount**: 2,854" in out
        assert "**shown**: 29" in out
        assert "- **Software Engineer - Backend** — Full-time — Seattle, WA — Backend — $80K - $140K — Mason — W16" in out
        assert "https://www.workatastartup.com/jobs/13302 · https://www.workatastartup.com/companies/mason" in out
        assert "- Design: https://www.workatastartup.com/jobs/l/designer" in out
        # Logos, sign-up links and navigation are not content.
        assert "small_logos" not in out and "authenticate" not in out and "flashAlertsHtml" not in out

    def test_company_page(self):
        out = _render("company_middesk.html", "https://www.workatastartup.com/companies/middesk")
        assert out.startswith("# Middesk (W19)")
        assert "- **description**: We make it easier for B2B companies to transact with one another" in out
        assert "Middesk is building the trust layer between businesses." in out
        assert "- **Kyle Mack** (https://www.linkedin.com/in/kyle-mack-587bbb4b/)" in out
        assert "- Data Scientist — San Francisco, CA, US / New York, NY, US — Full-time" in out
        assert "https://www.workatastartup.com/jobs/116211" in out
        assert "- Overlap — https://www.workatastartup.com/companies/overlap" in out

    def test_home_page_lists_jobs_and_hiring_companies_without_marketing(self):
        out = _render("home.html", "https://www.workatastartup.com/")
        assert "- **Forward Deployed Engineer** — Full-time — San Francisco, CA, US / New York, NY, US" in out
        assert "- Instacart — https://www.workatastartup.com/companies/instacart" in out
        # The slideshow, news, testimonials and founder highlights are marketing.
        assert "slideshow" not in out
        assert "The 10 Best Financial APIs for AI Coding Tools" not in out
        assert "I was contacted by Christina and Eric" not in out
        assert "Retell AI" not in out
