"""Unit tests for Greenhouse content module.

Tests preserve Greenhouse's raw field names and values — we don't translate
enum values or impose our own section labels on the rendered output. The site
answers are real captures from 2026-12-10 in ``tests/fixtures/greenhouse/``:
Instacart's job 8250324 from the boards API (``?questions=true``) and the
Instacart careers page that embeds its application form (inline scripts,
styles and SVGs trimmed).
"""

import json
from pathlib import Path

from bs4 import BeautifulSoup

from fetchaller.content.greenhouse import (
    extract_greenhouse_params,
    extract_greenhouse_params_from_html,
    extract_greenhouse_params_guess,
    is_greenhouse_html,
    is_greenhouse_url,
    render_greenhouse_job,
)

FIXTURES = Path(__file__).parent / "fixtures" / "greenhouse"
CAREERS_URL = "https://instacart.careers/job/?gh_jid=8250324"


class TestIsGreenhouseUrl:
    def test_direct_boards_url(self):
        assert is_greenhouse_url("https://boards.greenhouse.io/instacart/jobs/7627450")

    def test_new_job_boards_url(self):
        assert is_greenhouse_url("https://job-boards.greenhouse.io/affirm/jobs/7615046003")

    def test_embed_iframe_url(self):
        assert is_greenhouse_url(
            "https://boards.greenhouse.io/embed/job_app?for=instacart&token=7627450"
        )

    def test_gh_jid_and_src(self):
        assert is_greenhouse_url("https://careers.example.com/jobs?gh_jid=123&gh_src=acme")

    def test_non_greenhouse(self):
        assert not is_greenhouse_url("https://example.com/jobs/123")


class TestExtractGreenhouseParams:
    def test_direct(self):
        assert extract_greenhouse_params(
            "https://boards.greenhouse.io/instacart/jobs/7627450"
        ) == ("instacart", "7627450")

    def test_embed(self):
        assert extract_greenhouse_params(
            "https://boards.greenhouse.io/embed/job_app?for=instacart&token=7627450"
        ) == ("instacart", "7627450")

    def test_gh_jid(self):
        assert extract_greenhouse_params(
            "https://careers.example.com/?gh_jid=999&gh_src=acme"
        ) == ("acme", "999")


class TestExtractGreenhouseParamsGuess:
    def test_dropbox_jobs_with_gh_src(self):
        assert extract_greenhouse_params_guess(
            "https://www.dropbox.jobs/en/jobs/7416012/staff-pd/?gh_src=aonhf1"
        ) == ("dropbox", "7416012")

    def test_requires_greenhouse_hint(self):
        assert extract_greenhouse_params_guess(
            "https://www.dropbox.jobs/en/jobs/7416012/"
        ) is None

    def test_skips_greenhouse_hosts(self):
        assert extract_greenhouse_params_guess(
            "https://boards.greenhouse.io/instacart/jobs/12345?gh_src=x"
        ) is None


class TestGreenhouseHtmlDetection:
    def test_iframe_embed(self):
        soup = BeautifulSoup((FIXTURES / "instacart_careers_job_8250324.html").read_text(), "lxml")
        assert is_greenhouse_html(soup)
        assert extract_greenhouse_params_from_html(soup) == ("instacart", "8250324")

    def test_no_markers(self):
        other = Path(__file__).parent / "fixtures" / "bamboohr" / "avidbots_company_careers.html"
        assert not is_greenhouse_html(BeautifulSoup(other.read_text(), "lxml"))


def _job() -> dict:
    return json.loads((FIXTURES / "instacart_job_8250324_questions.json").read_text())


class TestRenderGreenhouseJob:
    def test_preserves_raw_fields_and_values(self):
        md = render_greenhouse_job(_job(), source_url="https://example.com/job?id=8250324")
        # Title/header
        assert md.startswith("# Account Manager @ Instacart")
        # Raw Greenhouse keys (not renamed).
        assert "**first_published**: 2026-10-02T19:10:53-04:00" in md
        assert "**updated_at**: 2026-12-04T13:43:10-05:00" in md
        assert "**requisition_id**: MH167" in md
        assert "**location**: United States - Remote" in md
        # Raw metadata entries preserved using their company-provided names.
        assert "**metadata.Employment Type**: Regular" in md
        assert "**metadata.Exemption Status**: Exempt" in md
        assert "**metadata.Time Type**: Full time" in md
        # Boolean false rendered, not dropped.
        assert "**include_ai_disclaimer**: false" in md
        # Description HTML (entity-encoded in the API) rendered
        assert "**We're transforming the grocery industry**" in md
        assert "&lt;" not in md
        # Questions with raw types
        assert "- **First Name** (input_text, required)" in md
        assert "- **Resume/CV** (input_file, textarea, optional)" in md
        # Location questions: hidden ones still appear with their type label.
        assert "- **Longitude** (input_hidden, required)" in md
        assert "- **Location** (input_text, required)" in md
        # Demographic: Greenhouse's own header and raw select types preserved.
        assert "Voluntary Self ID Questionnaire (U.S.)" in md
        # The survey's own description is rendered, its HTML converted.
        assert (
            "Voluntary Self ID Questionnaire (U.S.)\n"
            "At Instacart, we like to think of ourselves as a potluck—where everyone brings something new"
        ) in md
        assert "\n\n**Why are we asking?**\n\n" in md
        assert "- **What is your gender or gender identity?** (multi_value_single_select, required)" in md
        assert "Options: Woman, Man, Non-Conforming/Non Binary, Not Listed, I don't wish to answer" in md
        assert "(multi_value_multi_select, required)" in md
        # Compliance: raw dict dump
        assert "gdpr" in md and "requires_consent" in md
        # Apply URL
        assert "**sourceUrl**: https://example.com/job?id=8250324" in md

    def test_falls_back_to_absolute_url(self):
        md = render_greenhouse_job(_job(), source_url=None)
        assert f"**sourceUrl**: {CAREERS_URL}" in md
