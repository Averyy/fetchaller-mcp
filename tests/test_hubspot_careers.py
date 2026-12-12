"""Unit tests for HubSpot careers content module.

The HubSpot career site is a JS SPA backed by a single GraphQL endpoint at
``wtcfns.hubspot.com/careers/graphql``. URLs carry a ``?gh_jid=`` parameter
that's HubSpot's own job id (not Greenhouse's), so dispatch must intercept
before the greenhouse hostname guess. The GraphQL answers are real captures
from 2026-12-10 in ``tests/fixtures/hubspot/``: job 8195046, and the answer
for 7530523, a job that is gone.
"""

import json
from pathlib import Path
from types import SimpleNamespace

from fetchaller.content.hubspot_careers import (
    extract_hubspot_job_id,
    fetch_hubspot_job,
    is_hubspot_careers_url,
    render_hubspot_job,
)

FIXTURES = Path(__file__).parent / "fixtures" / "hubspot"
JOB_URL = "https://www.hubspot.com/careers/jobs/8195046"


class _Replay:
    def __init__(self, name):
        self.name = name
        self.posts = []

    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return SimpleNamespace(status_code=200, text=(FIXTURES / self.name).read_text())


class TestIsHubspotCareersUrl:
    def test_canonical_path(self):
        assert is_hubspot_careers_url("https://www.hubspot.com/careers/jobs/7530523")

    def test_with_vestigial_gh_jid(self):
        assert is_hubspot_careers_url(
            "https://www.hubspot.com/careers/jobs/7530523?gh_jid=7530523"
        )

    def test_apex_domain(self):
        assert is_hubspot_careers_url("https://hubspot.com/careers/jobs/7530523")

    def test_trailing_slash(self):
        assert is_hubspot_careers_url("https://www.hubspot.com/careers/jobs/7530523/")

    def test_careers_index_not_a_job(self):
        assert not is_hubspot_careers_url("https://www.hubspot.com/careers/")

    def test_non_careers_path(self):
        assert not is_hubspot_careers_url("https://www.hubspot.com/products")

    def test_other_host(self):
        assert not is_hubspot_careers_url("https://example.com/careers/jobs/7530523")

    def test_non_numeric_id(self):
        assert not is_hubspot_careers_url("https://www.hubspot.com/careers/jobs/abc")


class TestExtractHubspotJobId:
    def test_basic(self):
        assert extract_hubspot_job_id(
            "https://www.hubspot.com/careers/jobs/7530523?gh_jid=7530523"
        ) == "7530523"

    def test_no_query(self):
        assert extract_hubspot_job_id(
            "https://www.hubspot.com/careers/jobs/12345"
        ) == "12345"

    def test_other_host_returns_none(self):
        assert extract_hubspot_job_id("https://example.com/careers/jobs/12345") is None


class TestFetchHubspotJob:
    async def test_job(self):
        session = _Replay("job_8195046_graphql.json")
        job = await fetch_hubspot_job("8195046", session)
        assert job["title"] == "Principal Software Engineer"
        (url, kwargs), = session.posts
        assert url == "https://wtcfns.hubspot.com/careers/graphql"
        assert kwargs["json"]["variables"] == {"id": "8195046"}

    async def test_a_job_that_is_gone_is_none(self):
        # GraphQL answers 200 with an error and "job": null.
        assert await fetch_hubspot_job("7530523", _Replay("job_7530523_graphql_not_found.json")) is None


def _job() -> dict:
    return json.loads((FIXTURES / "job_8195046_graphql.json").read_text())["data"]["job"]


class TestRenderHubspotJob:
    def test_renders_title_and_metadata(self):
        md = render_hubspot_job(_job(), source_url=JOB_URL + "?gh_jid=8195046")
        assert md.startswith("# Principal Software Engineer")
        assert "**id**: 8195046" in md
        assert "**department**: Engineering" in md
        assert "**location**: Remote - Ireland" in md

    def test_decodes_double_encoded_content(self):
        job = _job()
        assert job["content"].startswith("&lt;h2&gt;About the Team&lt;/h2&gt;")
        md = render_hubspot_job(job, source_url=None)
        # No leftover entity refs from the double-encoded payload.
        assert "&lt;" not in md
        assert "&gt;" not in md
        assert "&nbsp;" not in md
        # Markdownified content present.
        assert "## About the Team" in md
        assert "HubSpot's Adaptive Monetization group owns the systems" in md
        # Its bold lead-ins and list items survive the double decoding too.
        assert (
            "## What You'll Do\n\n**Architect the future of HubSpot's contract and monetization layer**\n\n"
            "- Lead the technical strategy for moving HubSpot from a fixed SaaS subscription model"
        ) in md

    def test_renders_questions_with_types(self):
        md = render_hubspot_job(_job(), source_url=None)
        assert "## questions" in md
        assert "- **First Name** (input_text, required)" in md
        assert "- **Resume/CV** (input_file, textarea, optional)" in md

    def test_renders_location_questions(self):
        md = render_hubspot_job(_job(), source_url=None)
        assert "## location_questions" in md
        assert "- **Longitude** (input_hidden, required)" in md
        assert "- **Location** (input_text, required)" in md

    def test_source_url_prefers_passed_value(self):
        md = render_hubspot_job(_job(), source_url=JOB_URL + "?gh_jid=8195046")
        assert f"**sourceUrl**: {JOB_URL}?gh_jid=8195046" in md

    def test_source_url_falls_back_to_canonical(self):
        md = render_hubspot_job(_job(), source_url=None)
        assert f"**sourceUrl**: {JOB_URL}" in md
