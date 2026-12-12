"""jobs.apple.com URL detection, API contract, hydration parsing, rendering.

The JSON API is the primary surface and the SSR hydration blob is the
fallback, so both are covered. The hydration blob is a JS string literal
handed to ``JSON.parse``, meaning it is escaped twice — the parsing tests pin
that down, including quotes inside content. Apple's answers are real ones
recorded on 2026-12-10 (``tests/fixtures/apple_jobs/``).
"""

import json
from pathlib import Path

from fetchaller.apple_jobs import api, render, url

_FIXTURES = Path(__file__).parent / "fixtures" / "apple_jobs"


def _recorded(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


_RESULTS = json.loads(_recorded("api_search_toronto.json"))["res"]["searchResults"]
_INTERN = _RESULTS[1]  # "Apple News Canada Intern", Toronto

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestUrlDetection:
    def test_details(self):
        u = "https://jobs.apple.com/en-ca/details/200674861/staff-ml-engineer"
        assert url.is_apple_job_url(u)
        assert url.extract_apple_job(u) == ("200674861", "staff-ml-engineer")
        assert url.extract_locale(u) == "en-ca"

    def test_details_without_slug(self):
        assert url.extract_apple_job("https://jobs.apple.com/en-ca/details/200674861") == (
            "200674861",
            "",
        )

    def test_search(self):
        u = "https://jobs.apple.com/en-ca/search?search=engineer&location=toronto-TOR"
        assert url.is_apple_search_url(u)
        assert url.extract_apple_search(u) == {
            "search": "engineer",
            "location": "toronto-TOR",
        }

    def test_search_without_parameters(self):
        assert url.extract_apple_search("https://jobs.apple.com/en-ca/search") == {
            "search": "",
            "location": "",
        }

    def test_incomplete_details_rejected(self):
        assert not url.is_apple_job_url("https://jobs.apple.com/en-ca/details/")

    def test_other_host_rejected(self):
        assert not url.is_apple_job_url("https://apple.com/en-ca/details/200674861/x")


class TestLocationSlug:
    def test_builds_url_form(self):
        assert api.location_slug("Toronto", "postLocation-TOR") == "toronto-TOR"

    def test_multiword_name(self):
        assert api.location_slug("Vancouver Metro Area", "postLocation-VANC") == (
            "vancouver-metro-area-VANC"
        )

    def test_missing_code_yields_nothing(self):
        assert api.location_slug("Toronto", "") == ""


class TestLocationFilterId:
    def test_url_form_to_api_form(self):
        assert api.location_filter_id("toronto-TOR") == "postLocation-TOR"

    def test_country_code(self):
        assert api.location_filter_id("canada-CANC") == "postLocation-CANC"

    def test_multiword_slug_keeps_only_the_code(self):
        assert api.location_filter_id("vancouver-metro-area-VANC") == "postLocation-VANC"

    def test_empty(self):
        assert api.location_filter_id("") == ""


class TestNormalizeLocale:
    def test_valid(self):
        assert api.normalize_locale("en-us") == "en-us"

    def test_falls_back_on_garbage(self):
        assert api.normalize_locale("nonsense") == api.DEFAULT_LOCALE
        assert api.normalize_locale("") == api.DEFAULT_LOCALE


# ---------------------------------------------------------------------------
# Hydration parsing
# ---------------------------------------------------------------------------


class TestParseHydration:
    def test_the_page_carries_the_same_postings_as_the_api(self):
        data = api.parse_hydration(_recorded("search_page_toronto.html"))
        page = data["loaderData"]["search"]
        assert page["totalRecords"] == 4
        assert [r["positionId"] for r in page["searchResults"]] == [r["positionId"] for r in _RESULTS]

    def test_survives_quotes_inside_content(self):
        # A quote inside a string is escaped twice in the literal (\\\"), and
        # must not be mistaken for the closing delimiter.
        page = _recorded("details_114438004.html")
        assert '\\\\\\"Gender\\\\\\"' in page
        parsed = api.parse_hydration(page)
        translations = parsed["loaderData"]["root"]["translations"]
        assert translations["jobsite.common.genderHelpDescription"] == (
            '<p>"Gender" in the following field refers to your self-identified gender.</p>'
        )
        assert parsed["loaderData"]["jobDetails"]["jobsData"]["postingTitle"] == "CA - Specialist"

    def test_missing_marker_returns_none(self):
        assert api.parse_hydration("<html><body>nothing here</body></html>") is None

    def test_malformed_payload_returns_none(self):
        broken = '<script>window.__staticRouterHydrationData = JSON.parse("{not json}");</script>'
        assert api.parse_hydration(broken) is None


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestRender:
    def test_search_results(self):
        out = render.render_search_results(_RESULTS, locale="en-ca", location="Toronto", total=4)
        assert "# Apple jobs: Toronto" in out
        assert "https://jobs.apple.com/en-ca/details/200696235/apple-news-canada-intern" in out
        assert "**Location**: Toronto" in out
        assert "**Team**: Students" in out

    def test_unmatched_location_is_flagged(self):
        out = render.render_search_results(
            [], locale="en-ca", location="Narnia", location_applied=False
        )
        assert "no location matching" in out

    def test_job_detail_sections(self):
        # The detail record names its body `description` and its team
        # `teamNames`; reading only `jobDescription` and `team` dropped both.
        job = api.parse_hydration(_recorded("details_114438004.html"))["loaderData"]["jobDetails"]["jobsData"]
        out = render.render_job(job, locale="en-ca")
        assert "**Team**: Apple Retail" in out
        assert "## Description\n\nDeliver excellent service to Apple customers" in out
        assert "## Minimum qualifications" in out
        assert "**Source**: https://jobs.apple.com/en-ca/details/114438004/ca-specialist" in out


class TestApiRequestContract:
    """Apple's JSON API returns 200 with totalRecords: 0 when `format` is
    missing, which reads as "no jobs" rather than "bad request". These pin the
    body shape so nobody removes the field while tidying up. Only the request
    is read, so the answer is a bare status with no body."""

    def _body(self, monkeypatch, **kwargs):
        captured = {}

        class _Resp:
            status_code = 204
            text = ""

        class _Session:
            async def post(self, url, json=None, headers=None):
                captured["url"] = url
                captured["body"] = json
                captured["headers"] = headers
                return _Resp()

        import asyncio

        asyncio.run(api.search_api_page(session=_Session(), **kwargs))
        return captured

    def test_format_is_always_sent(self, monkeypatch):
        captured = self._body(monkeypatch, search="engineer")
        assert "format" in captured["body"], "omitting `format` silently returns zero results"
        assert captured["body"]["format"]

    def test_posts_to_the_search_endpoint(self, monkeypatch):
        captured = self._body(monkeypatch, search="engineer")
        assert captured["url"].endswith("/api/v1/search")
        assert captured["headers"]["content-type"] == "application/json"

    def test_location_is_sent_in_api_form(self, monkeypatch):
        captured = self._body(monkeypatch, search="engineer", location="toronto-TOR")
        assert captured["body"]["filters"] == {"locations": ["postLocation-TOR"]}

    def test_no_location_means_no_filter(self, monkeypatch):
        captured = self._body(monkeypatch, search="engineer")
        assert captured["body"]["filters"] == {}

    def test_page_is_one_based(self, monkeypatch):
        captured = self._body(monkeypatch, search="engineer", page=0)
        assert captured["body"]["page"] == 1


class TestJobLocations:
    """Used to enforce a location the board itself could not resolve."""

    def test_flattens_every_location_field(self):
        from fetchaller.apple_jobs.search import _job_locations

        assert _job_locations(_INTERN) == "Toronto Canada"

    def test_missing_locations(self):
        from fetchaller.apple_jobs.search import _job_locations

        assert _job_locations({}) == ""
