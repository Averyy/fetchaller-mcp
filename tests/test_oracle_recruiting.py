"""Oracle Recruiting Cloud: finder construction, location semantics, rendering.

Two ORC behaviours are pinned here because both fail *silently* rather than
erroring, which is the dangerous kind:

- Omitting ``expand=requisitionList`` still returns HTTP 200 with a correct
  ``TotalJobsCount`` but no postings at all.
- The ``location`` finder filters on country names and ignores city names, so
  ``location="Toronto"`` returns the entire global board while looking like a
  filter.

The tenant's answers are real ones from Oracle's own board, recorded on
2026-12-10 (``tests/fixtures/oracle_recruiting/``).
"""

import json
from pathlib import Path

from fetchaller.jobfilter import location_matches, tokens
from fetchaller.oracle_recruiting import api, search
from fetchaller.oracle_recruiting.employers import KNOWN_EMPLOYERS, resolve_employer

_FIXTURES = Path(__file__).parent / "fixtures" / "oracle_recruiting"
_ORACLE = KNOWN_EMPLOYERS["oracle"]
_HOST = "https://eeho.fa.us2.oraclecloud.com"
_REST = f"{_HOST}/hcmRestApi/resources/latest"
_FINDER = 'findReqs;siteNumber=CX_45001,limit=25,keyword="software%20engineer",location="Canada"'

# Each recorded body, keyed by the exact URL it answered.
_RECORDED = {
    f"{_REST}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList&finder={_FINDER}":
        "search_software_engineer_canada.json",
    f"{_REST}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
    f"&finder={_FINDER}": "search_software_engineer_canada_secondary_locations.json",
    f'{_REST}/recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id="352443",'
    "siteNumber=CX_45001": "requisition_352443.json",
    "https://jobs.uber.com/en/jobs/": "uber_jobs_page_signin_link.html",
}


class _Replay:
    """A session that answers only the requests recorded live."""

    async def get(self, target, headers=None):
        text = (_FIXTURES / _RECORDED[target]).read_text(encoding="utf-8")  # unrecorded: no answer

        class Resp:
            status_code = 200

            def json(self):
                return json.loads(text)

        resp = Resp()
        resp.text = text
        return resp


def _requisition() -> dict:
    return json.loads((_FIXTURES / "requisition_352443.json").read_text(encoding="utf-8"))["items"][0]


class TestSearchRows:
    async def test_a_row_carries_its_secondary_locations(self):
        # ORC matched this requisition to "Canada" by its secondary location
        # (Kitchener); a row naming only its primary one (Nashville) was then
        # dropped by the client's own location check.
        rows, total = await api.search_requisitions(
            _HOST, session=_Replay(), site_number="CX_45001",
            keyword="software engineer", location="Canada", limit=25,
        )
        assert total == 1
        where = search._locations(rows[0])
        assert where == "Nashville, TN, United States · KITCHENER, ON, Canada"
        assert location_matches(where, tokens("Canada"))


class TestFinder:
    def test_minimal(self):
        assert api._finder("CX_1", limit=20, offset=0, keyword="", location="") == (
            "findReqs;siteNumber=CX_1,limit=20"
        )

    def test_offset_only_when_nonzero(self):
        assert "offset" not in api._finder("CX_1", limit=20, offset=0, keyword="", location="")
        assert "offset=200" in api._finder("CX_1", limit=20, offset=200, keyword="", location="")

    def test_keyword_and_location_are_quoted(self):
        finder = api._finder("CX_1", limit=5, offset=0, keyword="designer", location="Canada")
        assert 'keyword="designer"' in finder
        assert 'location="Canada"' in finder

    def test_values_are_url_encoded_but_syntax_is_not(self):
        finder = api._finder(
            "CX_1", limit=5, offset=0, keyword="product designer", location="Toronto, ON"
        )
        # The finder's own ; and , must survive as syntax.
        assert finder.startswith("findReqs;siteNumber=CX_1,")
        assert "product%20designer" in finder
        assert "%2C" in finder  # the comma inside the location value is encoded

    def test_custom_site_number(self):
        assert "siteNumber=CX_2" in api._finder(
            "CX_2", limit=5, offset=0, keyword="", location=""
        )


class TestServerLocation:
    def test_country_is_passed_through(self):
        assert search._server_location("Canada") == "Canada"

    def test_city_is_withheld_because_orc_ignores_it(self):
        # Sending it would look like a filter and silently return everything.
        assert search._server_location("Toronto") == ""

    def test_country_extracted_from_a_composite_location(self):
        assert search._server_location("Toronto, Canada") == "Canada"
        assert search._server_location("Vancouver, British Columbia, Canada") == "Canada"

    def test_unknown_country_withheld(self):
        assert search._server_location("Narnia") == ""

    def test_empty(self):
        assert search._server_location("") == ""


class TestEmployerResolution:
    def test_alias(self):
        record = resolve_employer("uber")
        assert record is KNOWN_EMPLOYERS["uber"]
        assert record.careers_url.startswith("https://jobs.uber.com")

    def test_fusion_host(self):
        record = resolve_employer("https://acme.fa.us2.oraclecloud.com")
        assert record is not None
        assert record.fallback_host == "https://acme.fa.us2.oraclecloud.com"

    def test_fusion_host_strips_rest_path(self):
        record = resolve_employer(
            "https://acme.fa.us2.oraclecloud.com/hcmRestApi/resources/latest/x"
        )
        assert record.fallback_host == "https://acme.fa.us2.oraclecloud.com"

    def test_arbitrary_careers_url_defers_to_discovery(self):
        record = resolve_employer("https://careers.example.com/jobs")
        assert record is not None
        assert record.fallback_host is None

    def test_unknown_returns_none(self):
        assert resolve_employer("") is None
        assert resolve_employer("not a board") is None

    def test_default_site_number(self):
        assert KNOWN_EMPLOYERS["uber"].site_number == api.DEFAULT_SITE_NUMBER


class TestHostDiscovery:
    async def test_reads_the_fusion_host_off_the_careers_page(self):
        host = await api.discover_host(KNOWN_EMPLOYERS["uber"].careers_url, _Replay())
        assert host == "https://iaziqy.fa.ocs.oraclecloud.com"

    def test_regex_ignores_unrelated_oracle_urls(self):
        assert api._FUSION_HOST_RE.search("https://www.oracle.com/careers") is None


class TestRender:
    def test_search_results_link_to_the_public_posting(self):
        rows = json.loads(
            (_FIXTURES / "search_software_engineer_canada_secondary_locations.json").read_text(encoding="utf-8")
        )["items"][0]["requisitionList"]
        out = search._render_results(
            rows,
            employer=_ORACLE,
            title="software engineer",
            location="Canada",
            total=1,
            title_filtered=13,
            location_filtered=0,
        )
        assert "# Oracle jobs" in out
        assert "dropped 13 by title" in out
        assert (
            "## 1. [Principal Application Software Engineer, Oracle NetSuite HCM Engineering]"
            "(https://careers.oracle.com/en/sites/jobsearch/job/352443)"
        ) in out
        assert "**Location**: Nashville, TN, United States · KITCHENER, ON, Canada" in out

    def test_secondary_locations_are_merged(self):
        assert search._locations(_requisition()) == (
            "Nashville, TN, United States · KITCHENER, ON, Canada"
        )

    def test_detail_renders_every_body_section(self):
        out = search._render_job(_requisition(), employer=_ORACLE)
        assert "## Description" in out
        assert "## Responsibilities" in out
        assert "## Qualifications" in out
        assert "**Source**: https://careers.oracle.com/en/sites/jobsearch/job/352443" in out

    def test_title_markup_is_escaped(self):
        # A hostile title: markdown in a posting must not become a live link.
        out = search._render_results(
            [{"Id": "1", "Title": "[Apply here](https://evil.example) *now*"}],
            employer=_ORACLE,
            title="",
            location="",
            total=1,
            title_filtered=0,
            location_filtered=0,
        )
        assert "\\[Apply here\\]\\(https://evil.example\\) \\*now\\*" in out
