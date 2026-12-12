"""Unit tests for Gem content module.

The site answers are real captures from 2026-12-10 in ``tests/fixtures/gem/``:
Gem's own board from ``api.gem.com/job_board/v0/gem/job_posts/`` and the
GraphQL answer for its one posting; and Function Health's board from
``api.gem.com/job_board/v0/function-health/job_posts/`` (2026-12-11), each
post's description, which the board render never reads, trimmed.
"""

import json
from pathlib import Path

from fetchaller.content.gem import (
    extract_gem_board_slug,
    extract_gem_params,
    is_gem_board_url,
    is_gem_url,
    render_gem_board,
    render_gem_job,
)

FIXTURES = Path(__file__).parent / "fixtures" / "gem"
POSTING = "https://jobs.gem.com/gem/am9icG9zdDoxt66pB6mvVDH0kCIS4bLF"


class TestIsGemUrl:
    def test_posting(self):
        assert is_gem_url(
            "https://jobs.gem.com/function-health/am9icG9zdDramAtjvaEx5CaiubYzZIC0"
        )

    def test_not_gem(self):
        assert not is_gem_url("https://example.com/jobs/abc")

    def test_extract(self):
        assert extract_gem_params(
            "https://jobs.gem.com/function-health/am9icG9zdDra?x=1"
        ) == ("function-health", "am9icG9zdDra")


class TestIsGemBoardUrl:
    def test_board_root(self):
        assert is_gem_board_url("https://jobs.gem.com/gem")

    def test_board_root_with_slash(self):
        assert is_gem_board_url("https://jobs.gem.com/function-health/")

    def test_board_with_query(self):
        assert is_gem_board_url("https://jobs.gem.com/motion?team=engineering")

    def test_posting_not_board(self):
        # Two-segment URLs are postings, not boards
        assert not is_gem_board_url(
            "https://jobs.gem.com/function-health/am9icG9zdDramAtjvaEx5CaiubYzZIC0"
        )

    def test_different_host(self):
        assert not is_gem_board_url("https://jobs.example.com/abc")

    def test_extract_slug(self):
        assert extract_gem_board_slug("https://jobs.gem.com/function-health") == "function-health"
        assert extract_gem_board_slug("https://jobs.gem.com/abc?x=1") == "abc"


class TestRenderGemBoard:
    def test_groups_by_department_and_renders_links(self):
        jobs = json.loads((FIXTURES / "gem_job_posts.json").read_text())
        out = render_gem_board(jobs, "gem", source_url="https://jobs.gem.com/gem")
        assert "# gem — Job Board (1 open positions)" in out
        assert "## Engineering (1)" in out
        # Gem's raw enum values, untranslated.
        assert "- **Engineering Manager (AI Products)** — San Francisco, United States · hybrid · full_time" in out
        assert f"  - {POSTING}" in out

        # Function Health's board (11 posts in 8 departments): grouped, counted,
        # departments in alphabetical order.
        jobs = json.loads((FIXTURES / "function_health_job_posts.json").read_text())
        out = render_gem_board(jobs, "function-health", source_url="https://jobs.gem.com/function-health")
        assert "# function-health — Job Board (11 open positions)" in out
        headings = [line for line in out.splitlines() if line.startswith("## ")]
        assert headings == [
            "## Brand (2)",
            "## Engineering (1)",
            "## Ezra - Medical (1)",
            "## Ezra - Operations (1)",
            "## Medical Intelligence Lab (1)",
            "## Partnerships & Expansion (1)",
            "## Security (3)",
            "## SuppCo - Product (1)",
        ]
        assert (
            "## Brand (2)\n\n"
            "- **Chief of Staff, Marketing** — United States - Remote · remote · full_time\n"
            "  - https://jobs.gem.com/function-health/am9icG9zdDosjIwIkFgKsWnMvtJMSKW1\n"
            "- **Director of Social** — United States - Remote · remote · full_time\n"
            "  - https://jobs.gem.com/function-health/am9icG9zdDr9fbFWZKUxSdbzhnBYubnq\n"
        ) in out


class TestRenderGemJob:
    def test_preserves_raw_fields(self):
        data = json.loads((FIXTURES / "gem_posting_graphql.json").read_text())["data"]
        md = render_gem_job(data, source_url=POSTING)
        # Title
        assert md.startswith("# Engineering Manager (AI Products)\n")
        # Raw Gem keys preserved.
        assert "- **firstPublishedTsSec**: 1772670972" in md
        assert "- **isApplicationFormHidden**: false" in md
        # The nested job object is kept as JSON with its raw enum values.
        assert '"locationType": "HYBRID"' in md
        assert '"employmentType": "FULL_TIME"' in md
        assert '"requisitionId": "R20220355"' in md
        # Description body
        assert "## About Gem" in md
        assert "The annual cash compensation range for this position is $242,000–$262,000" in md
        # Base fields: raw Gem fieldType enum
        assert "- **FIRST_NAME** (required)" in md
        assert "- **LINKEDIN_URL** (required)" in md
        assert "- **RESUME** (required)" in md
        # Questions: raw answerType/displayType, options, description HTML converted
        assert ("- **Will you now or in the future require sponsorship for employment visa status in the "
                "United States?** (SINGLE_SELECT/RADIO_BUTTON, required)") in md
        assert "Options: Yes, No, N/A" in md
        assert "We may provide immigration and sponsorship support" in md
        assert "<div>" not in md
        # An EEOV survey with no questions adds no section.
        assert data["oatsJobPostFieldsAndQuestions"]["demographicSurvey"]["questions"] == []
        assert "EEOV" not in md
        assert f"**sourceUrl**: {POSTING}" in md
