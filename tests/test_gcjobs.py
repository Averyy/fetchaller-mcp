"""GC Jobs (emploisfp-psjobs.cfp-psc.gc.ca): protocol, parsing, and rendering.

Every board answer here is a real response recorded on 2026-12-10 (fixtures/gcjobs/),
trimmed to the parts the parsers read and replayed for the request that drew it: the
listing for Ottawa (186 postings, ten pages) on a fresh session, its second page, a
filtered search built from one of its rows, an empty search, a posting that closed in
September and a posting hosted on its organization's own site. The location
autocomplete's answer for "Toronto" was recorded on 2026-12-11,
as was a search for "Ottawa Ontario", which the autocomplete does not know: its
empty answer and the first two pages of the unfiltered board (456 postings)
that followed.
"""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import server
from fetchaller.gcjobs import api, render, search, url

FIXTURES = Path(__file__).parent / "fixtures" / "gcjobs"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


PAGE_ONE = _fixture("search_ottawa_page1.html")
PAGE_TWO = _fixture("search_ottawa_page2.html")
FILTERED = _fixture("search_ottawa_cmhc_specialist.html")
EMPTY = _fixture("search_ontario_zzqx.html")
UNFILTERED_ONE = _fixture("search_unfiltered_page1.html")
UNFILTERED_TWO = _fixture("search_unfiltered_page2.html")
POSTING = _fixture("posting_2432896.html")
EXTERNAL = _fixture("posting_2481959_external.html")

_PAGE = "https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page2440"
_POSTER = "https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page1800"
OTTAWA_SEARCH = (
    f"{_PAGE}?toggleLanguage=en&tab=1&addedLocation=W268&search=Search+jobs"
    "&isSecondPartOfPage=1&isInitialNetworkCheck=1"
)
OTTAWA_PAGE_TWO = f"{_PAGE}?requestedPage=2&fromPage=1&tab=1&log=false&isSecondPartOfPage=1"
FILTERED_SEARCH = (
    f"{_PAGE}?toggleLanguage=en&tab=1&title=spec&addedLocation=W268&department=351"
    "&jobSalaryRange=6&jobSalaryRange=7&jobSalaryRange=8&officialLanguage=1"
    "&variousLocation=variousLocation&search=Search+jobs&isSecondPartOfPage=1&isInitialNetworkCheck=1"
)
EMPTY_SEARCH = (
    f"{_PAGE}?toggleLanguage=en&tab=1&title=zzqx&addedLocation=P4&search=Search+jobs"
    "&isSecondPartOfPage=1&isInitialNetworkCheck=1"
)
UNFILTERED_SEARCH = (
    f"{_PAGE}?toggleLanguage=en&tab=1&search=Search+jobs&isSecondPartOfPage=1&isInitialNetworkCheck=1"
)

# Each request the board answered, with what it answered.
RECORDED = {
    f"{_PAGE}?ajaxFilter=Ottawa": _fixture("ajaxfilter_ottawa.json"),
    f"{_PAGE}?ajaxFilter=Ontario": _fixture("ajaxfilter_ontario.json"),
    f"{_PAGE}?ajaxFilter=sault+ste+marie": _fixture("ajaxfilter_sault_ste_marie.json"),
    # Recorded 2026-12-11.
    f"{_PAGE}?ajaxFilter=Toronto": _fixture("ajaxfilter_toronto.json"),
    OTTAWA_SEARCH: PAGE_ONE,
    OTTAWA_PAGE_TWO: PAGE_TWO,
    FILTERED_SEARCH: FILTERED,
    EMPTY_SEARCH: EMPTY,
    f"{_POSTER}?toggleLanguage=en&poster=2432896": POSTING,
    f"{_POSTER}?toggleLanguage=en&poster=2481959": EXTERNAL,
}


class Replay:
    """A session answering each request with the board's recorded answer to it, and nothing else."""

    def __init__(self, answers=None):
        self.answers = RECORDED if answers is None else answers
        self.urls: list[str] = []

    async def get(self, url, **kwargs):
        self.urls.append(url)
        await asyncio.sleep(0)
        if url not in self.answers:
            raise AssertionError(f"no recorded answer for {url}")
        answer = self.answers[url]
        status, text = answer if isinstance(answer, tuple) else (200, answer)
        return SimpleNamespace(status_code=status, text=text)


@pytest.fixture
def fresh_locks(monkeypatch):
    monkeypatch.setattr(api, "_exchange_lock", asyncio.Lock())
    monkeypatch.setattr(api, "_department_lock", asyncio.Lock())
    monkeypatch.setattr(api, "_department_cache", None)


@pytest.fixture
def board(monkeypatch, fresh_locks):
    """search_gcjobs / get_gcjobs_job on a replayed session; returns the session."""
    session = Replay()

    async def replayed(_browser_solver=None):
        return session

    monkeypatch.setattr(api, "_get_session", replayed)
    return session


ROWS = api.parse_results(PAGE_ONE) + api.parse_results(PAGE_TWO)


# --------------------------------------------------------------------------
# Protocol
# --------------------------------------------------------------------------


class TestSearchUrls:
    def test_a_search_carries_both_flags_and_the_forms_own_names(self):
        params = api.search_params(
            title_term="anal",
            locations=["W268", "P4"],
            departments=["75"],
            salary_bands=[7, 8],
            language="1",
            exclude_various=True,
        )
        assert ("isSecondPartOfPage", "1") in params
        assert ("isInitialNetworkCheck", "1") in params
        assert ("title", "anal") in params
        assert params.count(("addedLocation", "W268")) == 1
        assert ("addedLocation", "P4") in params
        assert ("department", "75") in params
        assert ("jobSalaryRange", "7") in params and ("jobSalaryRange", "8") in params
        assert ("officialLanguage", "1") in params
        assert ("variousLocation", "variousLocation") in params
        # The submit button's name is what makes the query a search.
        assert ("search", "Search jobs") in params
        assert "wLocation" not in dict(params)

    def test_a_page_request_omits_the_init_flag(self):
        # With it, the board resets the stored search to the whole board and
        # pages that: page 2 of a 13-page Ontario search came back as page 2
        # of the 21-page national listing.
        page = api.page_url(3)
        assert "requestedPage=3" in page and "fromPage=2" in page
        assert "isSecondPartOfPage=1" in page
        assert "isInitialNetworkCheck" not in page


class TestUnrecognisedPage:
    def test_a_200_without_a_result_page_is_not_an_empty_search(self):
        with pytest.raises(api.GCJobsUnrecognisedPageError):
            api.parse_search_response("")


# --------------------------------------------------------------------------
# Result parsing
# --------------------------------------------------------------------------


class TestParseResults:
    def test_fields_are_read_positionally_from_the_two_cells(self):
        jobs = api.parse_results(PAGE_ONE)
        assert [j["poster_id"] for j in jobs[:3]] == ["2481959", "2484870", "2487141"]
        assert jobs[2] == {
            "poster_id": "2487141",
            "title": "Specialist, Treasury (Ottawa)",
            "url": f"{api.POSTING_URL}?poster=2487141",
            "closing_date": "2026-12-10",
            "organization": "Canada Mortgage and Housing Corporation",
            "location": "Ottawa (Ontario)",
            "language": "English essential",
            "salary": "$86,816 to $108,520",
            "note": "",
        }

    def test_a_branch_continuation_line_stays_with_its_organization(self):
        row = next(j for j in ROWS if j["poster_id"] == "2263723")
        assert row["organization"] == "Indigenous Services Canada - First Nations and Inuit Health Branch"
        assert row["location"] == (
            "Brantford (Ontario), Ottawa (Ontario), Sioux Lookout (Ontario), Sudbury (Ontario), "
            "Thunder Bay (Ontario), Toronto (Ontario), London (Ontario), Parry Sound (Ontario), "
            "Sault St. Marie (Ontario), Kenora (Ontario) or Timmins (Ontario)."
        )

    def test_the_first_response_of_a_fresh_session_still_parses(self):
        # Regression: before a cookie exists the board rewrites every href
        # with ;jsessionid=, and anchoring on "page1800?" found zero rows on
        # the first search a process ever ran. This page is that response.
        assert "page1800;jsessionid=" in PAGE_ONE
        jobs, total, pages = api.parse_search_response(PAGE_ONE)
        assert len(jobs) == 20
        assert total == 186 and pages == 10
        assert not any("jsessionid" in j["url"] for j in jobs)

    def test_count_and_page_count(self):
        jobs, total, pages = api.parse_search_response(PAGE_ONE)
        assert (len(jobs), total, pages) == (20, 186, 10)
        assert api.parse_search_response(PAGE_TWO)[1:] == (186, 10)

    def test_a_genuine_empty_search_is_recognised(self):
        assert api.parse_search_response(EMPTY) == ([], 0, 1)


class TestAppliedCriteria:
    def test_a_city_is_echoed_with_a_quoted_id_and_a_province_bare(self):
        # Two spellings of the same echo; both must resolve to the code sent.
        assert api.applied_criteria(PAGE_ONE)["wLocation"] == ["W268"]
        assert api.applied_criteria(EMPTY)["wLocation"] == ["P4"]

    def test_title_salary_organization_and_language_echoes(self):
        applied = api.applied_criteria(FILTERED)
        assert applied["salary"] == ["6", "7", "8"]
        assert "organization" in applied and "lang" in applied and "jobTtile" in applied
        # "Exclude various locations" is echoed under wLocation, without a code.
        assert applied["wLocation"] == ["W268", ""]
        # A search sent with no criteria echoes none, so nothing reads as applied.
        assert api.applied_criteria(UNFILTERED_ONE) == {}


class TestDepartments:
    def test_parses_id_name_and_abbreviation(self):
        vocab = api.parse_departments(PAGE_ONE)
        assert vocab["75"] == ("Transport Canada", "TC")
        assert vocab["351"] == ("Canada Mortgage and Housing Corporation", "CMHC")
        assert vocab["1135"] == ("Accessibility Standards Canada", "CASDO")


# --------------------------------------------------------------------------
# Paging
# --------------------------------------------------------------------------


class TestSearchAll:
    async def test_pages_follow_the_strip_until_the_window_is_full(self, fresh_locks):
        session = Replay()
        jobs, total, complete, applied = await api.search_all(
            session=session, params=api.search_params(locations=["W268"]), max_records=40
        )
        assert [j["poster_id"] for j in jobs] == [j["poster_id"] for j in ROWS]
        assert total == 186 and applied["wLocation"] == ["W268"]
        # Eight more pages were left unread, so the window is not the whole answer.
        assert complete is False
        # Only the first request carries the init flag; page 2 walks the stored search.
        assert session.urls == [OTTAWA_SEARCH, OTTAWA_PAGE_TWO]

    async def test_the_ceiling_stops_paging_once_reached(self, fresh_locks):
        session = Replay()
        jobs, _total, complete, _applied = await api.search_all(
            session=session, params=api.search_params(locations=["W268"]), max_records=2
        )
        assert len(jobs) == 2
        assert session.urls == [OTTAWA_SEARCH]
        assert complete is False

    async def test_concurrent_searches_do_not_interleave(self, fresh_locks):
        # Paging reads the search the session stores, so an overlapping
        # search would page the other's results — and get a well-formed page.
        events: list[str] = []

        class Tagged(Replay):
            def __init__(self, tag):
                super().__init__()
                self.tag = tag

            async def get(self, url, **kwargs):
                events.append(self.tag)
                return await super().get(url, **kwargs)

        params = api.search_params(locations=["W268"])
        await asyncio.gather(
            api.search_all(session=Tagged("A"), params=params, max_records=40),
            api.search_all(session=Tagged("B"), params=params, max_records=40),
        )
        assert events in (["A", "A", "B", "B"], ["B", "B", "A", "A"])


# --------------------------------------------------------------------------
# Job detail
# --------------------------------------------------------------------------


class TestParseJob:
    def test_a_posting_yields_its_facts_and_eligibility(self):
        job = api.parse_job(POSTING, "2432896")
        assert job["kind"] == "posting"
        assert job["title"] == "Intelligence Case Analyst"
        assert job["organization"] == "Financial Transactions and Reports Analysis Centre of Canada"
        assert job["closing_date"] == date(2026, 9, 11)
        # The board still serves it, with nothing on the page saying it closed.
        assert job["closed"] is True
        assert job["facts"] == {
            "Reference number": "CFC26J-094095-000007",
            "Selection process number": "CFC-INTEL-2026-02",
            "Location": "Ottawa (Ontario)",
            "Salary": "$88,955 to $110,940",
            "Who can apply": "Canadian Citizens",
        }

    def test_classification_is_split_out_of_the_salary(self):
        assert api.parse_job(POSTING, "2432896")["classification"] == "FC-05"

    def test_the_body_keeps_sections_and_drops_page_furniture(self):
        body = render.job_body_markdown(api.parse_job(POSTING, "2432896")["body_html"])
        assert body.startswith("## About the position")
        assert "Join the Fight Against Financial Crime!" in body
        assert "## You need (essential for the job)" in body
        for furniture in ("On this page", "Return to top", "Apply", "somcAnchor", "Date modified"):
            assert furniture not in body

    def test_an_interstitial_is_external_with_its_outbound_link(self):
        # Eleven of twenty postings enumerated on 2026-09-11 were this page;
        # parsed as a posting it yields a row with every field empty.
        job = api.parse_job(EXTERNAL, "2481959")
        assert job["kind"] == "external"
        assert job["title"] == "Bilingual Senior Specialist, IT Operations Monitoring & Service Insights"
        assert job["external_url"].startswith("https://careers.cmhc-schl.gc.ca/job/")

    def test_a_page_that_is_none_of_the_three_shapes_is_none(self):
        assert api.parse_job("", "1") is None
        # The board's own pages that are not postings: an empty search and a listing.
        assert api.parse_job(EMPTY, "1") is None
        assert api.parse_job(PAGE_ONE, "1") is None

    def test_closing_dates_in_both_spellings(self):
        assert api.parse_closing_date(api.parse_job(POSTING, "1")["closing_text"]) == date(2026, 9, 11)
        assert api.parse_closing_date(ROWS[0]["closing_date"]) == date(2026, 12, 10)
        assert api.parse_closing_date("no date here") is None


class TestRenderJob:
    def test_a_closed_posting_says_so_before_anything_else(self):
        md = render.render_job(api.parse_job(POSTING, "2432896"))
        lines = md.splitlines()
        assert lines[0] == "# Intelligence Case Analyst"
        assert lines[2].startswith("> **Closed.** This posting's closing date was September 11, 2026")
        assert "- **Classification:** FC-05" in md

    def test_a_posting_on_its_closing_day_is_not_marked_closed(self, monkeypatch):
        # It closes at 23:59 Pacific on September 11, so that day it is open.
        monkeypatch.setattr(api, "board_today", lambda: date(2026, 9, 11))
        job = api.parse_job(POSTING, "2432896")
        assert job["closed"] is False
        assert "**Closed.**" not in render.render_job(job)

    def test_eligibility_comes_next_and_a_citizens_only_process_is_flagged(self):
        # The search caveat names "open only to ... Canadian citizens" as a
        # restriction; this posting is one, and it was printed unflagged.
        lines = render.render_job(api.parse_job(POSTING, "2432896")).splitlines()
        assert lines[4] == "> **Who can apply:** ⚠ Canadian Citizens"

    def test_an_external_posting_gives_the_outbound_url_not_empty_fields(self):
        md = render.render_external(api.parse_job(EXTERNAL, "2481959"))
        assert "Hosted outside GC Jobs" in md
        assert "https://careers.cmhc-schl.gc.ca/job/" in md
        assert "Closing date" not in md


# --------------------------------------------------------------------------
# Query construction
# --------------------------------------------------------------------------


class TestBoardTitleTerm:
    def test_a_multi_word_title_is_never_sent_as_typed(self):
        # The board matches a substring in the given order: "policy analyst"
        # returned 3 and "analyst policy" returned 0.
        assert search.board_title_term("policy analyst") == "anal"

    @pytest.mark.parametrize(
        ("query", "titles"),
        [
            ("engineering", ["Engine Mechanic", "Engineer", "Engineering Technologist"]),
            ("designer", ["Design Lead", "Designers", "Senior Designer"]),
            ("nurses", ["Nurse Practitioner", "Senior Nurse"]),
            ("policy analyst", ["Junior Policy Analyst EC-02", "Analyst, Policy"]),
        ],
    )
    def test_the_term_is_contained_in_every_title_the_client_filter_accepts(
        self, query, titles
    ):
        # The board filter may only ever be an optimisation over the pool the
        # client filter then checks, so nothing the client would keep may be
        # excluded server-side.
        from fetchaller.jobfilter import title_matches, tokens

        term = search.board_title_term(query)
        for title in titles:
            assert title_matches(title, tokens(query)), title
            assert term in title.casefold(), (term, title)

    def test_a_short_word_is_sent_whole(self):
        assert search.board_title_term("IT") == "it"
        assert search.board_title_term("") == ""


class TestSalary:
    def test_bands_are_those_whose_top_reaches_the_minimum(self):
        assert search.salary_bands_for(70_000) == [5, 6, 7, 8]
        assert search.salary_bands_for(75_000) == [5, 6, 7, 8]
        assert search.salary_bands_for(100_000) == [8]
        assert search.salary_bands_for(1) == [1, 2, 3, 4, 5, 6, 7, 8]

    def test_the_floor_of_an_annual_range_and_none_for_hourly(self):
        salary = {j["poster_id"]: j["salary"] for j in ROWS}
        assert search.annual_floor(salary["2490583"]) == 71_425  # "(GROUP and LEVEL: FC-03)" after it
        assert search.annual_floor(salary["2482100"]) is None  # "$19.24 to $19.25 per hour"
        assert search.annual_floor("") is None


class TestLocationResolution:
    async def test_exact_name_only_and_province_scoping(self):
        session = Replay()
        assert (await search._resolve_location(session, "Ottawa"))[0] == ["W268"]
        assert (await search._resolve_location(session, "Ottawa, ON")) == (["W268"], ["Ottawa (Ontario)"], False)
        # A province that contradicts the name is a contradiction, not a hint.
        assert (await search._resolve_location(session, "Ottawa, BC"))[0] == []
        # A punctuation difference is not a different place.
        assert (await search._resolve_location(session, "sault ste marie"))[0] == ["W186"]
        assert (await search._resolve_location(session, "Ontario"))[0] == ["P4"]
        # The autocomplete is a substring search; the airport must not ride along.
        assert (await search._resolve_location(session, "Toronto"))[0] == ["W244"]
        assert (await search._resolve_location(session, "Toronto, ON"))[0] == ["W244"]

    async def test_canada_is_the_whole_board(self):
        assert await search._resolve_location(None, "Canada") == ([], [], True)


class TestOrganizationResolution:
    VOCAB = api.parse_departments(PAGE_ONE)

    def test_name_abbreviation_and_id_resolve_exactly(self):
        assert search._resolve_organization("transport canada", self.VOCAB) == (["75"], "Transport Canada")
        assert search._resolve_organization("TC", self.VOCAB) == (["75"], "Transport Canada")
        assert search._resolve_organization("75", self.VOCAB) == (["75"], "Transport Canada")

    def test_a_partial_name_does_not_resolve(self):
        # A loose match would filter to an organization the caller never named.
        assert search._resolve_organization("Transport", self.VOCAB) == ([], "")


# --------------------------------------------------------------------------
# Search flow
# --------------------------------------------------------------------------


@pytest.fixture
def two_page_window(monkeypatch):
    # The recorded walk is the listing's first two pages.
    monkeypatch.setattr(search, "_EXAMINE_CEILING", 40)


class TestSearchFlow:
    async def test_an_echoed_location_scopes_the_boards_count(self, board, two_page_window):
        content = (await search.search_gcjobs(location="Ottawa, ON"))["content"]
        assert board.urls == [f"{_PAGE}?ajaxFilter=Ottawa", OTTAWA_SEARCH, OTTAWA_PAGE_TWO]
        assert "GC Jobs has 186 in Ottawa \\(Ontario\\)" in content
        # Various Locations rows are kept and counted, not silently included.
        assert "6 of the matches list “Various Locations”" in content
        assert "the board counts those as matches for “Ottawa, ON”" in content
        # A row naming Ottawa among eleven places is a match and kept.
        assert "Environmental Public Health Officer – Inventory" in content
        assert "reported more postings than this window pulled" in content

    async def test_a_row_whose_location_does_not_match_is_dropped_and_counted(
        self, monkeypatch, fresh_locks, two_page_window
    ):
        # "Ottawa Ontario" (no comma) is not a place the autocomplete knows, so
        # no location went to the board and it answered its whole listing.
        # Paging walks the stored search, so page two's URL carries no criteria.
        session = Replay({
            f"{_PAGE}?ajaxFilter=Ottawa+Ontario": _fixture("ajaxfilter_ottawa_ontario.json"),
            UNFILTERED_SEARCH: UNFILTERED_ONE,
            OTTAWA_PAGE_TWO: UNFILTERED_TWO,
        })

        async def replayed(_browser_solver=None):
            return session

        monkeypatch.setattr(api, "_get_session", replayed)
        content = (await search.search_gcjobs(location="Ottawa Ontario"))["content"]
        assert session.urls == [f"{_PAGE}?ajaxFilter=Ottawa+Ontario", UNFILTERED_SEARCH, OTTAWA_PAGE_TWO]
        assert "_16 jobs shown; dropped 24 by location_" in content
        assert "GC Jobs reported 456 loose matches for this query" in content
        assert "“Ottawa Ontario” is not a place GC Jobs knows, so no location filter was applied" in content
        # Kept: a row in Ottawa, a row naming Ottawa among eleven places, and
        # one open in Various Locations.
        assert "[Advisor, Labour & Employee Relations]" in content
        assert "poster=2263723" in content
        assert "[Disability Adjudicator]" in content
        assert "1 of the matches list “Various Locations”" in content
        # Dropped: the same inventory posted for other provinces, and a
        # posting across the river in Gatineau.
        assert "poster=2263508" not in content and "poster=2263754" not in content
        assert "Head, Facilities Rentals" not in content
        assert content.count("Poster ID:") == 16

    async def test_limit_sizes_the_output_not_the_pool(self, board, two_page_window):
        content = (await search.search_gcjobs(location="Ottawa, ON", limit=2))["content"]
        assert board.urls[-1] == OTTAWA_PAGE_TWO
        assert "2 jobs shown of 40 matched" in content

    async def test_the_eligibility_caveat_is_always_printed_with_results(self, board, two_page_window):
        content = (await search.search_gcjobs(location="Ottawa, ON"))["content"]
        assert "Who can apply" in content
        assert "soonest closing first" in content

    async def test_an_unresolved_organization_is_matched_on_the_row(self, board, two_page_window, monkeypatch):
        monkeypatch.setattr(api, "_department_cache", api.parse_departments(PAGE_ONE))
        content = (await search.search_gcjobs(location="Ottawa, ON", organization="Treasury"))["content"]
        # Not an organization's name, so no department went to the board.
        assert board.urls == [f"{_PAGE}?ajaxFilter=Ottawa", OTTAWA_SEARCH, OTTAWA_PAGE_TWO]
        assert "did not match an organization name" in content
        assert content.count("Poster ID:") == 2
        assert "Security Analyst" in content and "Technical Advisor, IT Security" in content

    async def test_every_filter_is_sent_as_the_form_sends_it_and_echoed(self, board, monkeypatch):
        # One real row's own title, organization, salary floor and language.
        monkeypatch.setattr(api, "_department_cache", api.parse_departments(PAGE_ONE))
        content = (
            await search.search_gcjobs(
                title="Specialist, Treasury (Ottawa)",
                location="Ottawa, ON",
                organization="CMHC",
                min_salary=86_816,
                language="english",
                exclude_various_locations=True,
            )
        )["content"]
        # The title goes as four letters of its longest word, the organization
        # by id, the salary as every band whose top reaches the floor.
        assert board.urls == [f"{_PAGE}?ajaxFilter=Ottawa", FILTERED_SEARCH]
        assert content.startswith(
            "# GC Jobs (federal public service): “Specialist, Treasury \\(Ottawa\\)” · Ottawa, ON · "
            "organization: Canada Mortgage and Housing Corporation · minimum salary: $86,816 · language: english"
        )
        # The board echoed each one back, so none is reported as dropped.
        assert "did not echo" not in content and "_1 job shown_" in content
        assert "### [Specialist, Treasury \\(Ottawa\\)]" in content

    async def test_an_empty_search_says_so(self, board):
        content = (await search.search_gcjobs(title="zzqxjv", location="Ontario"))["content"]
        assert board.urls == [f"{_PAGE}?ajaxFilter=Ontario", EMPTY_SEARCH]
        assert content.endswith("No matching postings.")

    async def test_an_unrecognised_answer_is_not_an_empty_search(self, monkeypatch, fresh_locks):
        session = Replay({api.search_url(api.search_params(title_term="nurs")): ""})

        async def replayed(_browser_solver=None):
            return session

        monkeypatch.setattr(api, "_get_session", replayed)
        result = await search.search_gcjobs(title="nurse")
        assert "answered 200" in result["error"]
        assert "No empty-search conclusion" in result["error"]


class TestExamineCeiling:
    def test_is_a_constant_not_a_multiple_of_limit(self):
        assert isinstance(search._EXAMINE_CEILING, int)
        assert search._EXAMINE_CEILING >= 100


class TestGetJob:
    async def test_non_numeric_id_is_rejected_before_any_request(self):
        result = await search.get_gcjobs_job("not-a-number")
        assert "numeric poster ID" in result["error"]

    async def test_each_page_shape_renders(self, board):
        assert "**Who can apply:**" in (await search.get_gcjobs_job("2432896"))["content"]
        assert "Hosted outside GC Jobs" in (await search.get_gcjobs_job("2481959"))["content"]

    async def test_a_404_is_not_found_rather_than_declined(self, monkeypatch, fresh_locks):
        # Measured: poster=0 and poster=999999999 both answer a plain 404
        # page, unlike gojobs, which answers 200 with its shell.
        session = Replay({f"{_POSTER}?toggleLanguage=en&poster=999999999": (404, "")})

        async def replayed(_browser_solver=None):
            return session

        monkeypatch.setattr(api, "_get_session", replayed)
        assert "was not found" in (await search.get_gcjobs_job("999999999"))["error"]


# --------------------------------------------------------------------------
# URL routing and the tool boundary
# --------------------------------------------------------------------------


class TestUrls:
    def test_poster_ids_survive_a_session_path_parameter(self):
        assert url.extract_gcjobs_poster(
            "https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page1800;jsessionid=ABC?poster=2432896"
        ) == "2432896"
        assert url.extract_gcjobs_poster(
            "https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page1800?toggleLanguage=en"
        ) == ""
        assert url.extract_gcjobs_poster("https://example.com/page1800?poster=1") == ""

    def test_search_url_and_its_title(self):
        board = "https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page2440?tab=1&title=policy+analyst"
        assert url.is_gcjobs_search_url(board)
        assert url.gcjobs_search_criteria(board) == {"title": "policy analyst"}
        assert not url.is_gcjobs_search_url("https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page1800?poster=1")


class TestToolSurface:
    def test_search_requires_at_least_one_filter(self):
        error = server._validate_tool_arguments("search_gcjobs", {})
        assert error and "at least one of" in error
        assert server._validate_tool_arguments("search_gcjobs", {"title": "", "location": ""})

    def test_each_filter_has_its_published_type(self):
        ok = server._validate_tool_arguments
        assert ok("search_gcjobs", {"min_salary": 70000}) is None
        assert ok("search_gcjobs", {"min_salary": "70000"}) is not None
        assert ok("search_gcjobs", {"language": "english"}) is None
        assert ok("search_gcjobs", {"language": "German"}) is not None
        assert ok("search_gcjobs", {"organization": "CRA"}) is None
        assert ok("search_gcjobs", {"title": "x", "exclude_various_locations": "yes"}) is not None
        assert ok("search_gcjobs", {"title": "x", "exclude_various_locations": True}) is None

    def test_poster_ids_of_any_realistic_length_are_accepted(self):
        for job_id in ("1", "2432896"):
            assert server._validate_tool_arguments("get_gcjobs_job", {"job_id": job_id}) is None
        error = server._validate_tool_arguments("get_gcjobs_job", {"job_id": "abc"})
        assert "GC Jobs poster ID" in error


class TestRenderSearch:
    def test_header_counts_and_rows(self):
        md = render.render_search_results(
            ROWS[1:3], title="specialist", location="Ottawa", board_total=2, examined=2, board_scope="in Ottawa"
        )
        assert md.startswith("# GC Jobs (federal public service): “specialist” · Ottawa")
        assert "_2 jobs shown_" in md
        assert (
            "### [Specialist, Treasury \\(Ottawa\\)]"
            "(https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page1800?poster=2487141)"
        ) in md
        assert "English essential · $86,816 to $108,520 · closes 2026-12-10" in md
        assert "Poster ID: 2484870" in md

    def test_no_results(self):
        md = render.render_search_results([], title="zzqxjv", board_total=0)
        assert md.endswith("No matching postings.")


class TestCompleteness:
    def test_an_exhausted_walk_does_not_tell_the_reader_to_narrow_the_query(self):
        from fetchaller.jobfilter import counts_line

        lines = counts_line(5, dropped_by_location=78, board_total=84, examined=83, exhausted=True)
        text = "\n".join(lines)
        assert "counted 84 for this query but its pages served 83 distinct postings" in text
        assert "not examined" not in text
        # Without the flag the same numbers still describe a real window cut.
        text = "\n".join(counts_line(5, dropped_by_location=78, board_total=84, examined=83))
        assert "The remaining 1 were not examined" in text

