"""jobbank.gc.ca: location resolution, result parsing, and rendering.

Every board answer here is a real response recorded on 2026-12-10 (fixtures/jobbank/):
the city autocomplete for Ottawa (and for Toronto, 2026-12-11); the first two pages within 25 km of
Ottawa (877 postings); the same search for "assistant" (the board ignored it: 877,
the same page) and for "driver" (52); a nonsense keyword (none); and the national
listing with and without "assistant", read seconds apart. The pages are trimmed to
what the parser reads, and four private employers' names are scrubbed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import server
from fetchaller.jobbank import api, render, search

FIXTURES = Path(__file__).parent / "fixtures" / "jobbank"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


OTTAWA_P1 = _fixture("search_ottawa_25km_page1.html")
OTTAWA_P2 = _fixture("search_ottawa_25km_page2.html")
ASSISTANT_OTTAWA = _fixture("search_ottawa_25km_assistant.html")
DRIVER_OTTAWA = _fixture("search_ottawa_25km_driver.html")
NOTHING = _fixture("search_zzqxjv.html")
ASSISTANT_NATIONAL = _fixture("search_assistant.html")
NATIONAL = _fixture("search_all.html")

_SEARCH = "https://www.jobbank.gc.ca/jobsearch/jobsearch"
_SUGGEST = "https://www.jobbank.gc.ca/core/ta-cityprovsuggest_en/select"
_NEAR_OTTAWA = "locationparam=22409&locationstring=Ottawa%2C+ON&d=25"
OTTAWA_URL = f"{_SEARCH}?searchstring=&sort=M&{_NEAR_OTTAWA}"
NATIONAL_URL = f"{_SEARCH}?searchstring=&sort=M"

RECORDED = {
    f"{_SUGGEST}?q=Ottawa&fq=NOT+postalcode_cnt%3A0&wt=json&rows=25": _fixture("suggest_ottawa.json"),
    f"{_SUGGEST}?q=Toronto&fq=NOT+postalcode_cnt%3A0&wt=json&rows=25": _fixture("suggest_toronto.json"),
    OTTAWA_URL: OTTAWA_P1,
    f"{OTTAWA_URL}&page=2": OTTAWA_P2,
    f"{_SEARCH}?searchstring=assistant&sort=M&{_NEAR_OTTAWA}": ASSISTANT_OTTAWA,
    f"{_SEARCH}?searchstring=driver&sort=M&{_NEAR_OTTAWA}": DRIVER_OTTAWA,
    f"{_SEARCH}?searchstring=zzqxjv&sort=M": NOTHING,
    f"{_SEARCH}?searchstring=assistant&sort=M": ASSISTANT_NATIONAL,
    NATIONAL_URL: NATIONAL,
}


class Replay:
    """A session answering each request with the board's recorded answer to it, and nothing else."""

    def __init__(self, answers=None):
        self.answers = RECORDED if answers is None else answers
        self.urls: list[str] = []

    async def get(self, url, **kwargs):
        self.urls.append(url)
        if url not in self.answers:
            raise AssertionError(f"no recorded answer for {url}")
        return SimpleNamespace(status_code=200, text=self.answers[url])


@pytest.fixture
def board(monkeypatch):
    """search_jobbank on a replayed session, examining the first page only (all that was recorded)."""
    session = Replay()

    async def replayed(*_args, **_kwargs):
        return session

    monkeypatch.setattr(api, "_get_session", replayed)
    monkeypatch.setattr(search, "_EXAMINE_CEILING", api.PAGE_SIZE)
    return session


class _Counted(str):
    """A hostile body that counts the characters the parser's scans of it cover.

    The article walk finds each closing tag with ``str.find``. A walk that
    rescans per opener covers the body once per opener, so the count tells a
    linear scan from a quadratic one without a clock. Only ``str`` methods and
    slicing are counted: a regex scanning the body does its work unseen, so a
    lazy regex brought back would pass.
    """

    def __new__(cls, value):
        self = super().__new__(cls, value)
        self.covered = 0
        return self

    def find(self, sub, start=0, end=None):
        stop = len(self) if end is None else min(end, len(self))
        hit = super().find(sub, start, stop)
        self.covered += max(0, (hit + len(sub) if hit >= 0 else stop) - start)
        return hit

    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.covered += len(value)
        return value


class TestResultCount:
    def test_reads_the_results_total_not_a_facet_badge(self):
        # Every distance facet renders "<badge>632 <wb-inv>jobs found in</wb-inv>"
        # so a "N jobs found" text match returns whichever facet came first —
        # the 10km option's 632 on a search whose real total is 877.
        assert '<span class="badge">632' in OTTAWA_P1
        assert api.board_total(OTTAWA_P1) == 877

    def test_missing_count_is_zero_not_a_crash(self):
        assert api.board_total("") == 0

    def test_a_200_without_the_result_container_is_not_an_empty_search(self):
        with pytest.raises(api.JobBankUnrecognisedPageError):
            api.parse_search_page("")

    def test_a_recognised_zero_result_page_is_empty(self):
        assert api.parse_search_page(NOTHING) == ([], 0)


class TestParseResults:
    def test_finds_every_posting(self):
        jobs = api.parse_results(OTTAWA_P1)
        assert len(jobs) == 25
        assert [j["job_id"] for j in jobs[:3]] == ["50892293", "50891934", "50882834"]

    def test_fields_are_populated(self):
        assert api.parse_results(OTTAWA_P1)[0] == {
            "job_id": "50892293",
            "title": "mental health worker",
            "url": "https://www.jobbank.gc.ca/jobsearch/jobposting/50892293",
            "employer": "The Métis Nation of Ontario",
            "location": "Various locations",
            "salary": "$55,100.00 to $61,200.00 annually (to be negotiated)",
            "posted": "December 09, 2026",
            "workplace": "Hybrid",
        }

    def test_screen_reader_labels_are_not_part_of_the_value(self):
        # "Location", "Salary" and "Job number:" are wb-inv spans sharing the
        # markup with the values they label.
        for job in api.parse_results(OTTAWA_P1):
            assert not job["location"].startswith("Location")
            assert "Job number" not in job["salary"]
            assert not job["salary"].startswith("Salary")

    def test_session_id_never_leaks_into_a_shared_url(self):
        # The href carries ;jsessionid= and ?source=; a link handed to a user
        # must not carry someone else's session.
        assert ";jsessionid=" in OTTAWA_P1
        for job in api.parse_results(OTTAWA_P1):
            assert job["url"] == f"https://www.jobbank.gc.ca/jobsearch/jobposting/{job['job_id']}"

    def test_the_workplace_flag_is_captured(self):
        workplaces = {j["job_id"]: j["workplace"] for j in api.parse_results(DRIVER_OTTAWA)}
        assert workplaces["50544698"] == "On the road"
        assert workplaces["50877618"] == "On site"
        assert workplaces["50878079"] == ""  # this card carries no workplace flag

    def test_unterminated_article_openers_scan_linearly(self):
        # Each closing-tag scan must stop at the next opener; one that runs to
        # the article cap from every opener is quadratic.
        body = _Counted('<article id="article-1"' * 20_000)
        assert api.parse_results(body) == []
        assert body.covered <= 3 * len(body)


class TestLocationResolution:
    async def test_exact_name_wins_over_a_longer_prefix_match(self):
        # "Ottawa" also matches Ottawa Brook (NS), Ottawa West and Ottawa East.
        city = await api.resolve_city(Replay(), "Ottawa, ON")
        assert city["city_id"] == "22409"

    async def test_a_province_that_matches_nothing_returns_nothing(self):
        # "Toronto, BC" must not quietly resolve to Toronto, Ontario.
        assert await api.resolve_city(Replay(), "Toronto, BC") is None

    async def test_unparseable_response_is_none_not_a_crash(self):
        session = Replay({f"{_SUGGEST}?q=Anywhere&fq=NOT+postalcode_cnt%3A0&wt=json&rows=25": ""})
        assert await api.resolve_city(session, "Anywhere") is None

    def test_province_suffix_is_split_off(self):
        assert api._split_place("Ottawa, ON") == ("Ottawa", "ON")
        assert api._split_place("Toronto") == ("Toronto", "")
        # A comma that is not a province must stay part of the name.
        assert api._split_place("Sault Ste. Marie, Algoma")[1] == ""


class TestSearchRequest:
    async def test_location_is_only_sent_with_its_city_id(self):
        # The bare place name is accepted and ignored; sending it alone would
        # look like a filter and return the whole country.
        session = Replay()
        await api.search_page(session=session, city_id="", location_label="Ottawa, ON")
        assert session.urls == [NATIONAL_URL]

    async def test_city_id_and_radius_are_sent_together(self):
        session = Replay()
        await api.search_page(session=session, city_id="22409", location_label="Ottawa, ON", radius_km=25)
        assert session.urls == [OTTAWA_URL]

    async def test_paging_uses_the_page_parameter_and_keeps_the_radius(self):
        # Regression: `d` was sent on page 1 only. Live proof at the time:
        # page 2 with `d=100` reported 10,694 and without it 1,102 — the 50km
        # default. So pages 2+ silently sampled a different slice.
        session = Replay()
        jobs, total, complete = await api.search_all(
            session=session, city_id="22409", location_label="Ottawa, ON", radius_km=25, max_records=50
        )
        assert session.urls == [OTTAWA_URL, f"{OTTAWA_URL}&page=2"]
        assert (len(jobs), total, complete) == (50, 877, False)


class TestDroppedKeyword:
    """`searchstring` filters for most terms and is silently dropped for some."""

    async def test_a_keyword_the_board_ignored_is_reported(self, board):
        # "assistant" within 25 km of Ottawa: 877, the same count and the same
        # page as no keyword at all. The board's figure must not be reported
        # for a query it never ran.
        result = await search.search_jobbank(
            title="assistant", location="Ottawa, ON", radius_km=25, strict_title=False
        )
        content = result["content"]
        assert board.urls[-1] == OTTAWA_URL
        assert "Job Bank ignored the keyword “assistant”" in content
        assert "Job Bank has 877" not in content
        # Nor does it claim the window it examined was the whole of it.
        assert "All 25 postings" not in content
        assert "first 25 postings returned" in content

    async def test_a_keyword_the_board_honoured_is_left_alone(self, board):
        result = await search.search_jobbank(title="driver", location="Ottawa, ON", radius_km=25, strict_title=False)
        assert board.urls[-1] == OTTAWA_URL
        assert "ignored the keyword" not in result["content"]
        assert "Job Bank has 52" in result["content"]

    async def test_no_extra_request_when_no_title_was_given(self, board):
        await search.search_jobbank(location="Ottawa, ON", radius_km=25)
        assert board.urls == [f"{_SUGGEST}?q=Ottawa&fq=NOT+postalcode_cnt%3A0&wt=json&rows=25", OTTAWA_URL]

    async def test_title_only_search_still_checks_for_an_ignored_keyword(self, board):
        # The national listing moves between the two reads: "assistant" counted
        # 61,969 and no keyword 61,971 seconds later, the same postings in the
        # same order but for the two that arrived in between.
        result = await search.search_jobbank(title="assistant", strict_title=False)
        assert board.urls == [f"{_SEARCH}?searchstring=assistant&sort=M", NATIONAL_URL]
        assert "Job Bank ignored the keyword “assistant”" in result["content"]
        assert "national result set" in result["content"]

    def test_a_keyword_matching_most_of_a_small_area_is_not_called_ignored(self):
        # An honoured filter keeps the listing's order too: a keyword matching 24
        # of an area's 30 postings leaves a first page that is mostly the
        # unfiltered one, in order. Only the listing moving between the reads
        # explains differing counts, and 30 postings do not gain 6 in seconds.
        listing = [str(50_000_030 - n) for n in range(30)]
        unmatched = {listing[n] for n in (4, 9, 14, 19, 24, 29)}
        matched = [job_id for job_id in listing if job_id not in unmatched]

        def first_page(ids):
            return [{"job_id": job_id} for job_id in ids[: api.PAGE_SIZE]]

        assert not api.keyword_ignored(first_page(matched), 24, first_page(listing), 30)

    def test_a_keyword_dropping_one_posting_mid_page_is_not_called_ignored(self):
        # A filter that leaves out one posting from the middle of a large listing keeps the order and nearly the
        # count, but the posting is missing from inside the page: arrivals only ever add at the head of the later read.
        listing = [str(50_001_000 - n) for n in range(1000)]
        matched = listing[:10] + listing[11:]

        def first_page(ids):
            return [{"job_id": job_id} for job_id in ids[: api.PAGE_SIZE]]

        assert not api.keyword_ignored(first_page(matched), 999, first_page(listing), 1000)

    def test_arrivals_must_be_on_the_page_whose_count_rose_and_match_the_gain(self):
        listing = [str(50_001_000 - n) for n in range(1000)]

        def first_page(ids):
            return [{"job_id": job_id} for job_id in ids[: api.PAGE_SIZE]]

        newer = ["50001001", *listing]  # one posting newer than the listing's newest, on the keyword's page
        # the keyword's count is the lower one, so its page cannot be the one a new posting arrived on
        assert not api.keyword_ignored(first_page(newer), 999, first_page(listing), 1000)
        # a count one higher with two newer postings on the page is not two arrivals
        two_newer = ["50001002", "50001001", *listing]
        assert not api.keyword_ignored(first_page(listing), 1000, first_page(two_newer), 1001)
        # one arrival cannot push two postings off a page (a card the parser skipped makes a page short)
        short = first_page(["50001001", *listing])[: api.PAGE_SIZE - 1]
        assert not api.keyword_ignored(first_page(listing), 1000, short, 1001)
        # an id int() refuses (over 4,300 digits) declines the inference instead of failing the search
        huge = first_page(["9" * 5000, *listing])
        assert not api.keyword_ignored(first_page(listing), 1000, huge, 1001)


class TestUnresolvedLocation:
    async def test_unresolved_location_is_reported_and_filtered_locally(self, board):
        # The board ignores a place name it cannot resolve and answers with the
        # whole country. Saying so beats 61,000 postings under a city heading.
        result = await search.search_jobbank(location="Toronto, BC")
        assert board.urls[-1] == NATIONAL_URL
        assert "did not match a city Job Bank knows" in result["content"]
        assert "dropped 25 by location" in result["content"]


class TestRadius:
    def test_snaps_to_a_radius_the_board_offers(self):
        assert search._nearest_radius(10) == 10
        assert search._nearest_radius(30) == 25
        assert search._nearest_radius(9999) == 500

    def test_default_matches_the_boards_own(self):
        assert search.DEFAULT_RADIUS_KM == 50


class TestRender:
    def test_radius_is_reported_as_part_of_the_scope(self):
        # A city search legitimately returns postings from the towns around it
        # (Gatineau, Gloucester); saying "within 25 km" is what makes that
        # informative rather than broken.
        out = render.render_search_results(
            api.parse_results(OTTAWA_P2),
            location="Ottawa, ON",
            radius_km=25,
            board_total=877,
            examined=50,
        )
        assert "within 25 km of Ottawa, ON" in out

    def test_salary_is_shown(self):
        out = render.render_search_results(api.parse_results(OTTAWA_P1))
        assert "$55,100.00 to $61,200.00 annually \\(to be negotiated\\)" in out

    def test_empty_result_says_so(self):
        assert "No matching postings." in render.render_search_results([])

    def test_notes_are_surfaced(self):
        out = render.render_search_results([], notes=["no location filter was applied"])
        assert "no location filter was applied" in out


class TestToolSurface:
    def test_requires_a_title_or_a_location(self):
        error = server._validate_tool_arguments("search_jobbank", {})
        assert error and "at least one of" in error
        assert server._validate_tool_arguments("search_jobbank", {"title": "driver"}) is None

    def test_radius_is_bounded(self):
        assert server._validate_tool_arguments("search_jobbank", {"title": "x", "radius_km": 25}) is None
        assert server._validate_tool_arguments("search_jobbank", {"title": "x", "radius_km": 5}) is not None
        assert server._validate_tool_arguments("search_jobbank", {"title": "x", "radius_km": 900}) is not None
