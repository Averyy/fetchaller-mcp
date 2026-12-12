"""Unit tests for the Ashby job board content module.

Every Ashby answer here is a real capture from 2026-12-10, in
``tests/fixtures/ashby/``: SkyWatch's public posting-API board and one of its
postings, EvenUp (public API switched off: REST 404, hosted-board GraphQL with
47 postings), an org that does not exist (REST 404, GraphQL ``null``, the
404 page), a GraphQL validation error asked for on purpose, Ashby's own
posting and its ``www.ashbyhq.com/careers`` page with the careers chunk.

The posting pages are checked to keep ``__appData.posting`` as served: raw
field names and values, the description, and the application-limit callout.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import wafer
from bs4 import BeautifulSoup

from fetchaller.content.ashby import (
    _BOARD_GRAPHQL_URL,
    _MARKER,
    BOARD_MAX_RESPONSE_BYTES,
    AshbyBoardTooLargeError,
    _extract_ashby_jid,
    _extract_org_slug_from_js,
    _find_careers_chunk_url,
    _normalise_graphql_board,
    extract_ashby_board_slug,
    extract_ashby_data,
    fetch_ashby_board,
    is_ashby,
    is_ashby_board_url,
    is_ashby_embed_url,
    postprocess_ashby,
    render_ashby_board,
)
from fetchaller.content.html import _detect_site
from fetchaller.tools.fetch import fetch_url

FIXTURES = Path(__file__).parent / "fixtures" / "ashby"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _recorded(name: str, status: int = 200) -> SimpleNamespace:
    """A recorded answer, carrying the status the server sent with it."""
    return SimpleNamespace(status_code=status, text=_text(name))


def _evenup_board() -> dict:
    return json.loads(_text("evenup_job_board_graphql.json"))["data"]["jobBoard"]


SKYWATCH_VP = "https://jobs.ashbyhq.com/skywatch/1060c44d-8ba1-49ec-9791-d31c5e0256cb"
ASHBY_EM = "https://jobs.ashbyhq.com/ashby/7458d4e9-da2e-47bd-98cb-adfda43d42b2"


class TestIsAshby:
    def test_ashby_posting(self):
        assert is_ashby(
            "https://jobs.ashbyhq.com/ramp/eca54d0e-232a-4c3e-bfcc-d6c6add393f5"
        )

    def test_ashby_org_root(self):
        assert is_ashby("https://jobs.ashbyhq.com/ramp")

    def test_not_ashby_main_site(self):
        assert not is_ashby("https://www.ashbyhq.com/")

    def test_not_ashby_different_host(self):
        assert not is_ashby("https://example.com/jobs/ashbyhq")


class TestSiteDetection:
    def test_ashby_detected(self):
        assert _detect_site("https://jobs.ashbyhq.com/ramp/abc", False) == "ashby"


class TestIsAshbyBoardUrl:
    def test_org_root(self):
        assert is_ashby_board_url("https://jobs.ashbyhq.com/openai")

    def test_org_root_with_slash(self):
        assert is_ashby_board_url("https://jobs.ashbyhq.com/openai/")

    def test_org_root_with_query(self):
        # Filtered board view (departmentId filter) is still a board URL
        assert is_ashby_board_url("https://jobs.ashbyhq.com/openai?departmentId=abc")

    def test_posting_not_board(self):
        # Two-segment URLs are postings, not boards
        assert not is_ashby_board_url(
            "https://jobs.ashbyhq.com/openai/eca54d0e-232a-4c3e-bfcc-d6c6add393f5"
        )

    def test_different_host(self):
        assert not is_ashby_board_url("https://example.com/openai")

    def test_extract_slug(self):
        assert extract_ashby_board_slug("https://jobs.ashbyhq.com/openai") == "openai"
        assert extract_ashby_board_slug("https://jobs.ashbyhq.com/ramp/") == "ramp"
        assert extract_ashby_board_slug("https://jobs.ashbyhq.com/openai?x=1") == "openai"
        assert extract_ashby_board_slug("https://jobs.ashbyhq.com/openai/abc") is None


class TestRenderAshbyBoard:
    def test_groups_by_department(self):
        data = json.loads(_text("skywatch_job_board.json"))
        out = render_ashby_board(data, "skywatch", source_url="https://jobs.ashbyhq.com/skywatch")
        assert "# skywatch — Job Board (3 open positions)" in out
        assert "**apiVersion**: 1" in out
        assert "## Engineering | Government | Defence (1)" in out
        assert "## Finance | Operations (1)" in out
        assert "- **Principal Defence Systems Engineer** — Ottawa ON | Hybrid · FullTime" in out
        # Secondary locations are kept beside the primary one.
        assert "- **Vice President, Finance & Operations** — Remote - Kitchener · + Hybrid/Kitchener" in out
        assert f"  - {SKYWATCH_VP}" in out
        # Alphabetical by department.
        assert out.index("## Engineering") < out.index("## Finance") < out.index("## General Application")


class TestFetchAshbyBoardBudget:
    """A real board must never degrade into the SPA's title.

    The board endpoint returns every posting's description inline and has no
    pagination, so large boards (openai is ~11.5MB) blow past the 10MB budget
    the other job-board interceptors share. Swallowing that as ``None`` sent the
    caller to the board's HTML, which renders as nothing but ``# <org> Jobs``.
    """

    def test_budget_exceeds_the_shared_interceptor_limit(self):
        assert BOARD_MAX_RESPONSE_BYTES > 10 * 1024 * 1024

    async def test_oversized_board_raises_instead_of_falling_through(self):
        class TooLargeSession:
            async def get(self, url):
                raise wafer.ResponseTooLarge(url, 12_071_757, 10_485_760)

        with pytest.raises(AshbyBoardTooLargeError):
            await fetch_ashby_board("openai", TooLargeSession())

    async def test_other_transport_errors_still_fall_through(self):
        class FailingSession:
            async def get(self, url):
                raise ConnectionError("boom")

        assert await fetch_ashby_board("openai", FailingSession()) is None

    async def test_fetch_url_reports_oversized_board_instead_of_empty_page(self):
        async def raise_too_large(org, session):
            raise AshbyBoardTooLargeError("too big")

        with patch(
            "fetchaller.tools.fetch.fetch_ashby_board",
            side_effect=raise_too_large,
        ):
            result = await fetch_url(
                "https://jobs.ashbyhq.com/openai",
                timeout=10,
            )

        assert "content" not in result
        assert "openai" in result["error"]
        assert "read limit" in result["error"]


class TestFetchAshbyBoardGraphqlFallback:
    """A REST 404 is ambiguous: no such org, or the org switched the public
    posting API off while keeping its hosted board (EvenUp: 404 on 2026-09-11
    and again on 2026-12-10, with 47 live postings). Returning ``None`` on the
    404 alone sent the caller to the SPA shell, which renders as
    ``# EvenUp Jobs`` — an empty board reported as a successful read. The
    hosted board's GraphQL settles the ambiguity: a null ``jobBoard`` is a
    missing org, anything else is the board.
    """

    class _Session:
        def __init__(self, rest, graphql=None, post_exc=None):
            self.rest = rest
            self.graphql = graphql
            self.post_exc = post_exc
            self.posts: list[tuple[str, dict]] = []

        async def get(self, url):
            if isinstance(self.rest, Exception):
                raise self.rest
            return self.rest

        async def post(self, url, **kwargs):
            self.posts.append((url, kwargs))
            if self.post_exc is not None:
                raise self.post_exc
            return self.graphql

    async def test_rest_200_never_asks_graphql(self):
        session = self._Session(
            rest=_recorded("skywatch_job_board.json"),
            post_exc=AssertionError("GraphQL must not be called when REST answers"),
        )
        data = await fetch_ashby_board("skywatch", session)
        assert [j["title"] for j in data["jobs"]] == [
            "General Application",
            "Vice President, Finance & Operations",
            "Principal Defence Systems Engineer",
        ]
        assert data["source"] == "https://api.ashbyhq.com/posting-api/job-board/skywatch"
        assert session.posts == []

    async def test_rest_404_with_hosted_board_returns_the_board(self):
        session = self._Session(
            rest=_recorded("evenup_job_board_404.txt", 404),
            graphql=_recorded("evenup_job_board_graphql.json"),
        )
        data = await fetch_ashby_board("evenup", session)
        assert data is not None
        assert len(data["jobs"]) == 47
        assert data["source"] == _BOARD_GRAPHQL_URL
        assert "public posting API" in data["sourceNote"]
        # The query names the org through the variable, not the URL.
        (url, kwargs), = session.posts
        assert url == _BOARD_GRAPHQL_URL
        assert kwargs["json"]["variables"] == {"organizationHostedJobsPageName": "evenup"}
        assert kwargs["json"]["operationName"] == "ApiJobBoardWithTeams"

    async def test_rest_404_and_null_board_means_no_such_org(self):
        session = self._Session(
            rest=_recorded("evenup_job_board_404.txt", 404),
            graphql=_recorded("no_such_org_graphql.json"),
        )
        assert await fetch_ashby_board("no-such-org-fetchaller-check", session) is None

    async def test_graphql_errors_fall_through(self):
        # Ashby's real validation error, asked for on purpose with a field the
        # posting-brief type does not have.
        session = self._Session(
            rest=_recorded("evenup_job_board_404.txt", 404),
            graphql=_recorded("evenup_graphql_unknown_field.json"),
        )
        assert await fetch_ashby_board("evenup", session) is None

    async def test_graphql_transport_failure_falls_through(self):
        session = self._Session(
            rest=_recorded("evenup_job_board_404.txt", 404),
            post_exc=ConnectionError("boom"),
        )
        assert await fetch_ashby_board("evenup", session) is None

    async def test_rest_transport_failure_still_tries_graphql(self):
        session = self._Session(rest=ConnectionError("boom"), graphql=_recorded("evenup_job_board_graphql.json"))
        data = await fetch_ashby_board("evenup", session)
        assert data is not None and len(data["jobs"]) == 47

    async def test_oversized_graphql_board_raises(self):
        session = self._Session(
            rest=_recorded("evenup_job_board_404.txt", 404),
            post_exc=wafer.ResponseTooLarge(_BOARD_GRAPHQL_URL, 60_000_000, 50_000_000),
        )
        with pytest.raises(AshbyBoardTooLargeError):
            await fetch_ashby_board("evenup", session)

    def test_normalised_shape_matches_rest(self):
        jobs = {j["id"]: j for j in _normalise_graphql_board(_evenup_board(), "evenup")["jobs"]}
        eng = jobs["93ee7f2d-e8ef-4989-8759-92aafa837fb9"]
        assert eng["title"] == "Backend Engineer, Cases Product"
        assert eng["department"] == "Engineering" and eng["team"] == "Engineering"
        assert eng["location"] == "Hybrid - San Francisco"
        assert eng["secondaryLocations"] == [{"location": "Hybrid - Toronto"}]
        assert eng["workplaceType"] == "Hybrid"
        assert eng["employmentType"] == "FullTime"
        assert eng["isListed"] is True
        assert eng["jobUrl"] == "https://jobs.ashbyhq.com/evenup/93ee7f2d-e8ef-4989-8759-92aafa837fb9"
        assert "compensation" not in eng
        # Department is the root of the parentTeamId chain; team is the leaf.
        csm = jobs["16e4b5c2-74cb-4a8f-820e-c85a8848ab0f"]
        assert csm["department"] == "Customer Success" and csm["team"] == "Customer Success Management"
        manager = jobs["bdacda31-3ab4-40d4-9611-cfd5a86e54d1"]
        assert manager["compensation"] == {
            "compensationTierSummary": "CA$150K – CA$211K • Offers Equity • Multiple Ranges"
        }

    def test_team_cycle_does_not_hang(self):
        # Malformed input: a parentTeamId loop must end, not spin.
        board = {
            "teams": [
                {"id": "a", "name": "A", "parentTeamId": "b"},
                {"id": "b", "name": "B", "parentTeamId": "a"},
            ],
            "jobPostings": [{"id": "1", "title": "X", "teamId": "a", "secondaryLocations": []}],
        }
        job = _normalise_graphql_board(board, "o")["jobs"][0]
        assert job["team"] == "A" and job["department"] == "B"

    def test_render_marks_the_graphql_source(self):
        data = _normalise_graphql_board(_evenup_board(), "evenup")
        out = render_ashby_board(data, "evenup", source_url="https://jobs.ashbyhq.com/evenup")
        assert "# evenup — Job Board (47 open positions)" in out
        assert f"**source**: {_BOARD_GRAPHQL_URL}" in out
        assert "**note**: this org has switched off Ashby's public posting API" in out
        assert "apiVersion" not in out
        assert "## Customer Success (2)" in out
        assert "## Engineering (11)" in out
        assert ("- **Customer Success Manager, Enterprise** — Remote - US · Remote · FullTime · "
                "team: Customer Success Management") in out
        assert ("- **Engineering Manager** — San Francisco · + Toronto · Hybrid · FullTime · "
                "CA$150K – CA$211K • Offers Equity • Multiple Ranges") in out
        assert "  - https://jobs.ashbyhq.com/evenup/93ee7f2d-e8ef-4989-8759-92aafa837fb9" in out

    async def test_fetch_url_renders_the_hosted_board_not_the_shell(self):
        data = _normalise_graphql_board(_evenup_board(), "evenup")

        async def hosted_only(org, session):
            return data

        with patch("fetchaller.tools.fetch.fetch_ashby_board", side_effect=hosted_only):
            result = await fetch_url("https://jobs.ashbyhq.com/evenup", timeout=10)

        assert "error" not in result
        assert "Backend Engineer, Cases Product" in result["content"]
        assert _BOARD_GRAPHQL_URL in result["content"]


def _render_posting(name: str, url: str) -> str:
    soup = BeautifulSoup(_text(name), "lxml")
    extract_ashby_data(soup, url)
    marker = soup.find(id="ashby-marker")
    assert marker is not None
    assert marker.string.startswith(_MARKER)
    return postprocess_ashby(marker.string)


class TestExtractAshbyData:
    def test_preserves_raw_field_names(self):
        md = _render_posting("skywatch_posting.html", SKYWATCH_VP)

        # Header: title + org.
        assert md.startswith("# Vice President, Finance & Operations @ SkyWatch\n")
        # Company anchor line uses the canonical name from the org object.
        assert "- **company**: SkyWatch (https://skywatch.com/)" in md
        # Raw field names and values, untranslated.
        assert "- **departmentExternalName**: Finance | Operations" in md
        assert "- **workplaceType**: Remote" in md
        assert "- **employmentType**: FullTime" in md  # NOT translated to "Full-time"
        assert "- **locationName**: Remote - Kitchener" in md
        assert "- **secondaryLocationNames**: Hybrid/Kitchener" in md
        assert "- **shouldAskForTextingConsent**: false" in md
        # Description HTML kept, headings at their own level.
        assert "## **Key responsibilities**" in md
        assert "**sourceUrl**: " + SKYWATCH_VP in md

    def test_no_application_form_means_no_form_section(self):
        # Ashby stopped serving the application form in __appData (absent on
        # every posting captured 2026-12-10); an empty "## applicationForm"
        # heading read as a form with no fields.
        assert '"applicationForm"' not in _text("skywatch_posting.html")
        md = _render_posting("skywatch_posting.html", SKYWATCH_VP)
        assert "applicationForm" not in md

    def test_renders_compensation_and_limit_callout(self):
        md = _render_posting("ashby_posting.html", ASHBY_EM)
        assert md.startswith("# Engineering Manager - EU @ Ashby\n")
        assert "- **compensationTierSummary**: €150K – €250K • Offers Equity • Offers Bonus" in md
        assert "- **shouldAskForTextingConsent**: true" in md  # raw value
        assert "**applicationLimitCalloutHtml**:" in md
        assert "Candidates may not apply more than 3 times in any 60 days for any job" in md
        # Skip-listed duplicates of rendered content stay out.
        assert "compensationTiers" not in md
        assert "automatedProcessingLegalNotice" not in md

    def test_no_posting_leaves_soup_alone(self):
        # The page for an org that does not exist carries __appData with a
        # null posting and no JSON-LD.
        soup = BeautifulSoup(_text("no_such_org_404.html"), "lxml")
        before = str(soup)
        extract_ashby_data(soup, "https://jobs.ashbyhq.com/no-such-org-fetchaller-check")
        assert soup.find(id="ashby-marker") is None
        assert str(soup) == before


class TestPostprocessAshby:
    def test_extracts_marker_content(self):
        md = f"# Stale\n\n{_MARKER}# Clean\n\nbody{_MARKER}\n\ntrailing"
        out = postprocess_ashby(md)
        assert out.startswith("# Clean")
        assert "Stale" not in out
        assert "trailing" not in out

    def test_no_marker_returns_unchanged(self):
        md = "# Regular\n\nbody"
        assert postprocess_ashby(md) == md


class TestIsAshbyEmbedUrl:
    def test_marketing_site_with_jid(self):
        url = (
            "https://www.ashbyhq.com/careers"
            "?ashby_jid=2373fcd5-144b-4d66-a98b-dd0efb4eb9d1"
        )
        assert is_ashby_embed_url(url)

    def test_without_jid(self):
        assert not is_ashby_embed_url("https://www.ashbyhq.com/careers")

    def test_invalid_jid(self):
        assert not is_ashby_embed_url("https://www.ashbyhq.com/careers?ashby_jid=nope")

    def test_extract_jid(self):
        assert _extract_ashby_jid(
            "https://x.com/?ashby_jid=2373fcd5-144b-4d66-a98b-dd0efb4eb9d1"
        ) == "2373fcd5-144b-4d66-a98b-dd0efb4eb9d1"


class TestEmbedResolutionHelpers:
    def test_finds_careers_chunk(self):
        assert _find_careers_chunk_url(_text("ashbyhq_careers.html"), "https://www.ashbyhq.com/careers") == (
            "https://www.ashbyhq.com/_next/static/chunks/pages/careers-514a61210e6d08e9.js"
        )

    def test_extracts_org_slug(self):
        # The chunk names the board as jobs.ashbyhq.com/ashby/embed?version=2.
        assert _extract_org_slug_from_js(_text("ashbyhq_careers_chunk.js")) == "ashby"

    def test_no_slug_returns_none(self):
        other = (Path(__file__).parent / "fixtures" / "jazzhr" / "earthdaily_job_openings.html").read_text()
        assert _extract_org_slug_from_js(other) is None


def test_every_ashby_board_call_site_handles_the_oversize_error():
    """All ``fetch_ashby_board`` callers must catch ``AshbyBoardTooLargeError``.

    ``fetch_ashby_board`` raises rather than returning ``None`` for an oversized
    board, precisely so the caller cannot fall through and render the SPA
    spinner as an empty job list. There are two call sites -- the direct
    ``jobs.ashbyhq.com/<org>`` route and the ``<script src=".../embed">``
    detection on a company career page -- and only the direct one was guarded,
    so an oversized embedded board escaped as an unhandled exception.

    The embed branch runs behind ``run_isolated`` (a subprocess), so it cannot
    be reached by patching from a test; assert the structural invariant instead.
    """

    import ast
    import pathlib

    source = pathlib.Path("src/fetchaller/tools/fetch.py").read_text()
    tree = ast.parse(source)

    def _calls_board_fetch(node: ast.AST) -> bool:
        return any(
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Name)
            and inner.func.id == "fetch_ashby_board"
            for inner in ast.walk(node)
        )

    guarded_lines = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        catches_oversize = any(
            handler.type is not None
            and "AshbyBoardTooLargeError" in ast.unparse(handler.type)
            for handler in node.handlers
        )
        if not catches_oversize:
            continue
        for stmt in node.body:
            if _calls_board_fetch(stmt):
                for inner in ast.walk(stmt):
                    if (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Name)
                        and inner.func.id == "fetch_ashby_board"
                    ):
                        guarded_lines.add(inner.lineno)

    all_lines = {
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "fetch_ashby_board"
    }

    assert len(all_lines) >= 2, "expected the direct and embed call sites"
    assert all_lines == guarded_lines, (
        "unguarded fetch_ashby_board call site(s) at line(s) "
        f"{sorted(all_lines - guarded_lines)}"
    )
