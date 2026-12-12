"""Unit tests for Lever content module.

The site answers are real captures from 2026-12-10 in ``tests/fixtures/lever/``:
Included Health's posting from ``api.lever.co/v0/postings/...?mode=json`` and
its ``/apply`` page (its two inline ``<style>`` blocks, 700 KB of fonts,
trimmed).
"""

import json
from pathlib import Path

from fetchaller.content.lever import (
    extract_lever_params,
    is_lever_url,
    parse_lever_apply_form,
    render_lever_job,
)

FIXTURES = Path(__file__).parent / "fixtures" / "lever"
POSTING_URL = "https://jobs.lever.co/includedhealth/9b76562f-8355-4d20-8e15-48feefe1ce93"
EEO = (
    "U.S. Equal Employment Opportunity information "
    "(Completion is voluntary and will not subject you to adverse treatment)"
)


def _form() -> list[dict]:
    return parse_lever_apply_form((FIXTURES / "includedhealth_apply.html").read_text())


class TestIsLeverUrl:
    def test_posting(self):
        assert is_lever_url(
            "https://jobs.lever.co/includedhealth/8cf2e124-00b8-4aba-a7b0-56a1b5fd0000"
        )

    def test_apply(self):
        assert is_lever_url(
            "https://jobs.lever.co/includedhealth/8cf2e124-00b8-4aba-a7b0-56a1b5fd0000/apply"
        )

    def test_not_lever(self):
        assert not is_lever_url("https://example.com/jobs/123")

    def test_extract(self):
        assert extract_lever_params(
            "https://jobs.lever.co/includedhealth/8cf2e124-00b8-4aba-a7b0-56a1b5fd0000"
        ) == ("includedhealth", "8cf2e124-00b8-4aba-a7b0-56a1b5fd0000")


class TestParseLeverApplyForm:
    def test_sections_preserved(self):
        sections = _form()
        assert [s["title"] for s in sections] == [
            "Submit your application",
            "Links",
            "Zip Code",
            "Work Authorization Questions",
            "Legal Disclosure and Confidentiality Confirmation",
            "SMS/Text Messaging Consent",
            EEO,
        ]
        main = {q["label"]: q for q in sections[0]["questions"]}
        assert main["Resume/CV"]["field_types"] == ["resume", "input[file]"]
        assert main["Resume/CV"]["required"] is True
        assert main["Current location"]["required"] is False
        work = sections[3]["questions"]
        assert work[1]["label"].startswith("Will you now or in the future require sponsorship")
        assert work[1]["options"] == ["Yes", "No"]
        assert work[1]["required"] is True
        eeo = {q["label"]: q for q in sections[-1]["questions"]}
        assert eeo["Gender"]["field_types"] == ["select"]
        assert eeo["Gender"]["options"] == ["Male", "Female", "Decline to self-identify"]
        assert eeo["Gender"]["required"] is False


class TestRenderLeverJob:
    def test_preserves_raw_fields_and_lists(self):
        posting = json.loads((FIXTURES / "includedhealth_posting.json").read_text())
        md = render_lever_job({"posting": posting, "form": _form()}, source_url=POSTING_URL)
        # Title (no company in source — just title).
        assert md.startswith("# Analyst, Client Analytics")
        # Raw field names preserved.
        assert "**workplaceType**: remote" in md  # NOT normalized to "Remote"
        assert "**country**: US" in md
        assert '"commitment": "Full-Time"' in md
        # Description
        assert "The Insight Enablement & Scale team helps Client Analytics" in md
        # Raw list titles preserved as-is, with their items.
        assert "### What you’ll do" in md
        assert "- Build and improve automated client reporting workflows using SQL and Python." in md
        # Additional content
        assert "The base salary range for this full-time position $74,810-$140,000" in md
        # Form sections with their own titles.
        assert "### Work Authorization Questions" in md
        assert f"### {EEO}" in md
        # Every question present with its raw field-type labels.
        assert "- **Resume/CV** (resume, input[file], required)" in md
        assert "(multiple-choice, input[radio], required)" in md
        assert "Options: Yes, No" in md
        assert "- **Gender** (select, optional)" in md
        assert "Options: Male, Female, Decline to self-identify" in md
        # Source URL
        assert f"**sourceUrl**: {POSTING_URL}" in md
