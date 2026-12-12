"""gojobs.gov.on.ca: WebForms protocol, result parsing, and rendering.

Every board answer here is a real response recorded on 2026-12-10 (fixtures/gojobs/),
trimmed to the parts the parsers read, in the order one session drew them: the
search form a session's first GET serves (all 984 cities), the lighter form every
later GET serves, an Ottawa search (nine postings, one page), a Kenora search at
the Executive career level (none), and three postings, two of them filled
competitions.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import server
from fetchaller.gojobs import api, render, search

FIXTURES = Path(__file__).parent / "fixtures" / "gojobs"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


FIRST_FORM = _fixture("search_form_first_get.html")
OTTAWA_FORM = _fixture("search_form_ottawa.html")
OTTAWA_RESULTS = _fixture("search_ottawa.html")
KENORA_FORM = _fixture("search_form_kenora_executive.html")
KENORA_RESULTS = _fixture("search_kenora_executive.html")
POSTING = _fixture("preview_250575.html")
FILLED = _fixture("preview_232882.html")
FILLED_PLAIN_BODY = _fixture("preview_247849.html")

VOCAB = api.vocabularies(FIRST_FORM)
SEARCH = api.SEARCH_URL

# The facets each recorded search posted, as the board received them.
OTTAWA_FACETS = {"ctl00$MainContent$ucCity$hiddenSelected": '["CITY-OTTW"]'}
KENORA_FACETS = {
    "ctl00$MainContent$ucCity$hiddenSelected": '["CITY-KNR"]',
    "ctl00$MainContent$ucCareers$hiddenSelected": '["CAREERLEVEL-EXEC"]',
}


class Conversation:
    """A session answering one recorded exchange, step by step.

    Each step is ``("GET", url, body)`` or ``("POST", url, facets, body)``. A
    WebForms search is a conversation, so the steps must be asked for in order,
    and a POST's facet fields must be the ones that drew the recorded answer.
    """

    def __init__(self, *steps):
        self.steps = list(steps)
        self.asked: list[str] = []

    async def get(self, url, **kwargs):
        return self._answer("GET", url, None)

    async def post(self, url, form=None, **kwargs):
        return self._answer("POST", url, form or {})

    def _answer(self, method, url, form):
        self.asked.append(method)
        assert self.steps, f"no recorded answer left for {method} {url}"
        step = self.steps.pop(0)
        assert (step[0], step[1]) == (method, url), (step[:2], method, url)
        if method == "POST":
            facets = {k: v for k, v in form.items() if k.endswith("hiddenSelected") and v}
            assert facets == step[2], facets
        status, body = step[-1] if isinstance(step[-1], tuple) else (200, step[-1])
        return SimpleNamespace(status_code=status, text=body)


def ottawa_search_steps():
    return [("GET", SEARCH, OTTAWA_FORM), ("POST", SEARCH, OTTAWA_FACETS, OTTAWA_RESULTS)]


def kenora_search_steps():
    return [("GET", SEARCH, KENORA_FORM), ("POST", SEARCH, KENORA_FACETS, KENORA_RESULTS)]


@pytest.fixture
def fresh_state(monkeypatch):
    monkeypatch.setattr(api, "_exchange_lock", asyncio.Lock())
    monkeypatch.setattr(api, "_vocab_lock", asyncio.Lock())
    monkeypatch.setattr(api, "_vocab_cache", None)


@pytest.fixture
def board(monkeypatch, fresh_state):
    """Install a recorded conversation as the process's session."""

    def install(*steps):
        session = Conversation(*steps)

        async def replayed(_browser_solver=None):
            return session

        monkeypatch.setattr(api, "_get_session", replayed)
        return session

    return install


class _Counted(str):
    """A hostile body that counts the characters the parser's scans of it cover.

    The parsers find tags with ``str.find`` walks. A walk that restarts per
    opener covers the body once per opener, so the count tells a linear scan
    from a quadratic one without a clock. Only ``str`` methods and slicing are
    counted: a regex scanning the body does its work unseen, so a lazy regex
    brought back would pass.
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

    def rfind(self, sub, start=0, end=None):
        stop = len(self) if end is None else min(end, len(self))
        hit = super().rfind(sub, start, stop)
        self.covered += max(0, stop - (hit if hit >= 0 else start))
        return hit

    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.covered += len(value)
        return value


# --------------------------------------------------------------------------
# WebForms protocol
# --------------------------------------------------------------------------


class TestFormState:
    def test_reads_the_three_state_fields(self):
        state = api.form_state(OTTAWA_FORM)
        assert state["__VIEWSTATE"].startswith("/wEPDwULLTE0MzAwMzcxNDUPFgIeDF")
        assert len(state["__VIEWSTATE"]) == 4820
        assert state["__VIEWSTATEGENERATOR"] == "BBBC20B8"
        assert state["__EVENTVALIDATION"].startswith("/wEdAB0bk+4ZfYVq4ewdWG7h50vaFA")

    def test_missing_viewstate_is_an_error_not_an_empty_search(self):
        # Posting without __VIEWSTATE returns the bare form, which parses as
        # zero postings. Failing loudly is the difference between "the layout
        # changed" and "no jobs matched".
        with pytest.raises(api.GoJobsProtocolError):
            api.form_state("")

    def test_facets_are_json_arrays_not_bare_strings(self):
        # A bare string is accepted and silently ignored by the board: the
        # response comes back with the full unfiltered count.
        form = api.build_form(OTTAWA_FORM, regions=["REGION-TRNT"], submit=True)
        assert form["ctl00$MainContent$ucRegion$hiddenSelected"] == '["REGION-TRNT"]'
        assert json.loads(form["ctl00$MainContent$ucRegion$hiddenSelected"]) == ["REGION-TRNT"]

    def test_empty_facet_is_empty_string_not_empty_array(self):
        form = api.build_form(OTTAWA_FORM, submit=True)
        assert form["ctl00$MainContent$ucCity$hiddenSelected"] == ""

    def test_submit_button_only_on_a_search(self):
        assert "ctl00$MainContent$btnSearch" in api.build_form(OTTAWA_FORM, submit=True)
        assert "ctl00$MainContent$btnSearch" not in api.build_form(OTTAWA_FORM)

    def test_paging_is_an_event_target(self):
        form = api.build_form(OTTAWA_FORM, event_target=api.page_event_target(2))
        assert form["__EVENTTARGET"] == "ctl00$MainContent$lnkButton_Page2"


class TestVocabularies:
    def test_parses_each_facet(self):
        assert VOCAB["region"]["REGION-TRNT"] == "Toronto"
        assert VOCAB["category"]["JOBCATGY-IT"] == "Information Technology"
        assert VOCAB["career_level"]["CAREERLEVEL-EXEC"] == "Executive"
        assert VOCAB["city"]["CITY-OTTW"] == "Ottawa"
        assert len(VOCAB["city"]) == 984

    def test_drops_the_all_entry(self):
        # The "All regions" option has an empty value and is not a filter.
        assert "" not in VOCAB["region"]

    def test_a_later_get_carries_every_facet_but_the_cities(self):
        light = api.vocabularies(OTTAWA_FORM)
        assert light["city"] == {}
        assert light["region"] == VOCAB["region"] and light["career_level"] == VOCAB["career_level"]


# --------------------------------------------------------------------------
# Result parsing
# --------------------------------------------------------------------------

OTTAWA_IDS = ["250575", "245598", "249451", "253303", "251370", "251355", "250135", "250142", "224642"]


class TestParseResults:
    def test_board_total(self):
        assert api.board_total(OTTAWA_RESULTS) == 9
        assert api.board_total(KENORA_RESULTS) == 0

    def test_every_row_is_found(self):
        assert [job["job_id"] for job in api.parse_results(OTTAWA_RESULTS)] == OTTAWA_IDS

    def test_bilingual_row_keeps_its_fields(self):
        # Regression: splitting on the repeater id cut this row at its French
        # title anchor, leaving every field empty while its neighbours parsed.
        assert "rptSearchResult_ctl03_lnkJobTitleFR" in OTTAWA_RESULTS
        row = next(j for j in api.parse_results(OTTAWA_RESULTS) if j["job_id"] == "249451")
        assert row["organization"] == "Ministry of the Solicitor General"
        assert row["salary"] == "$1,352.75 - $1,717.58 Per week"
        assert row["location"] == "Ottawa, East Region"
        assert row["closing_date"] == "Monday, December 21, 2026 11:59 pm EST"

    def test_bilingual_row_reports_the_english_title(self):
        row = next(j for j in api.parse_results(OTTAWA_RESULTS) if j["job_id"] == "249451")
        assert row["title"] == "Social Worker - Bilingual (English/French) (1)"

    def test_no_field_carries_the_next_rows_counter(self):
        # Regression: the row number sits before the next title, so the last
        # field ended "...11:59 pm EDT 17."
        for job in api.parse_results(OTTAWA_RESULTS):
            assert not job["closing_date"].rstrip().endswith(".")

    def test_last_row_does_not_swallow_the_page_footer(self):
        # Nine postings fit one page, so no paging control bounds the last row
        # and the footer follows it directly. It ran to the script after the
        # footer: "…11:59 pm EST Home Accessibility Privacy Terms of use …".
        last = api.parse_results(OTTAWA_RESULTS)[-1]
        assert last["closing_date"] == "Thursday, December 31, 2026 11:59 pm EST"

    def test_urls_are_absolute(self):
        for job in api.parse_results(OTTAWA_RESULTS):
            assert job["url"] == f"https://www.gojobs.gov.on.ca/Preview.aspx?JobID={job['job_id']}"

    def test_the_boards_zero_count_is_a_recognised_empty_result(self):
        # Kenora at the Executive level. Empty pages omit the usual "1 - 10"
        # range and render "Results 0 of 0" instead.
        assert api.parse_search_response(KENORA_RESULTS) == ([], 0)

    def test_a_bare_200_form_is_not_an_empty_result_page(self):
        with pytest.raises(api.GoJobsUnrecognisedPageError):
            api.parse_search_response(OTTAWA_FORM)

    def test_unterminated_comments_scan_linearly(self):
        # Remote pages are parsed synchronously; a scan that restarts at every
        # unterminated "<!--" is quadratic. The trailing " >" survives _text's
        # partial-tag trim without closing a comment ("<!-->" would contain
        # "-->"), so every opener reaches the comment scan unterminated.
        body = _Counted("<!--" * 20_000 + " >")
        assert api._text(body) == ""
        assert body.covered <= 3 * len(body)


class TestParseJob:
    def test_extracts_the_fields(self):
        job = api.parse_job(FILLED)
        assert job["job_id"] == "232882"
        assert job["title"] == "Conservation Officer"
        assert job["fields"]["Organization"] == "Ministry of Natural Resources"
        assert job["fields"]["Division"] == "Enforcement Branch"
        assert job["fields"]["Job code"] == "41106 - Resource Tech 4-Conserv Officer"

    def test_apply_by_stops_at_the_competition_block(self):
        # Regression: "Competition Status" was not a boundary label, so Apply By
        # swallowed the entire competition block.
        assert api.parse_job(FILLED)["fields"]["Apply By"] == "Tuesday, September 2, 2025 11:59 pm EDT"

    def test_competition_status_is_captured_separately(self):
        # The board reports "Posting status: Open" on a filled competition, so
        # the status field alone would present a closed job as live.
        job = api.parse_job(FILLED)
        # Whole, and bounded by the page's own status block: it once stopped at
        # 200 characters, mid-word and unmarked ("...To look for other job").
        assert job["competition_status"] == (
            "Position Filled Approximately 2064 individuals applied for this opportunity. We have completed "
            "the recruitment process and successfully hired the top candidate into the position. To look for "
            "other job opportunities that match your skills and experience go to Job Search. You may also "
            "subscribe to our Job Alert service to receive emails when new jobs open up that match your "
            "determined search criteria. Thank you for your interest in the Ontario Public Service."
        )
        assert job["fields"]["Posting status"] == "Open"

    def test_a_page_that_is_not_a_posting_is_none(self):
        assert api.parse_job("") is None

    def test_last_fact_does_not_run_into_the_job_description(self):
        # Regression: Salary is the last labelled fact and nothing follows it,
        # so it absorbed 600 characters of the posting body.
        salary = api.parse_job(FILLED)["fields"]["Salary"]
        assert salary == "$39.08 - $43.56 Per hour* *Indicates the salary listed as per the OPSEU Collective Agreement."

    def test_markup_inside_the_facts_block_does_not_reach_a_field(self):
        # The block carries its Apply/Accessibility buttons inside a comment,
        # and a stray `<!--</div>-->` whose `-->` once landed on a field.
        assert "<!--</div>-->" in FILLED
        for value in api.parse_job(FILLED)["fields"].values():
            assert "Apply now" not in value
            assert "Accessibility support" not in value
            assert "-->" not in value


class TestSplitJobPage:
    def test_body_is_found_when_copy_opens_on_a_tag(self):
        body = render.job_body_markdown(api.parse_job(FILLED)["body_html"])
        assert body.startswith("****The Job****")
        assert "Our Enforcement Branch is looking for motivated individuals" in body

    def test_body_is_found_when_copy_opens_on_plain_text(self):
        # Regression: a `<hr>` lookahead requiring <b>/<strong>/<p> produced an
        # empty body for this shape while working for the other.
        body = render.job_body_markdown(api.parse_job(FILLED_PLAIN_BODY)["body_html"])
        assert body.startswith("Do you have experience working in a routine, high throughput environment?")

    def test_body_stops_at_the_footer(self):
        body = render.job_body_markdown(api.parse_job(FILLED)["body_html"])
        assert body.endswith("**Strengthening Ontario, together**")
        assert "King's Printer" not in body

    def test_unsafe_description_links_are_unwrapped(self):
        body = (
            '<p>Apply <a href="javascript:alert(1)">here</a> or '
            '<a href="https://jobs.example/apply">on the employer site</a>.</p>'
        )

        out = render.job_body_markdown(body)

        assert "javascript:" not in out
        assert "Apply here" in out
        assert "[on the employer site](https://jobs.example/apply)" in out


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


class TestRender:
    def test_filled_competition_is_stated_before_the_fields(self):
        out = render.render_job(api.parse_job(FILLED))
        assert out.index("Competition status:** Position Filled") < out.index("Posting status:")
        # whole, as the page bounds it: rendering once cut it at 300 characters, mid-sentence and unmarked
        assert "match your determined search criteria. Thank you for your interest in the Ontario Public Service.\n" in out

    def test_a_long_detail_field_is_never_cut_silently(self):
        # Literal text, not a board answer: no recorded field is this long.
        # Rendering once cut every field at 400 characters with no marker.
        whole = " ".join(f"word{i}" for i in range(100))
        huge = " ".join(f"word{i}" for i in range(1000))
        out = render.render_job({"title": "T", "fields": {"City": whole, "Salary": huge}})
        assert f"- **City:** {whole}\n" in out
        salary = next(line for line in out.splitlines() if line.startswith("- **Salary:**"))
        shown, marker = salary.removeprefix("- **Salary:** ").split(" … ")
        assert huge.startswith(shown + " ")
        assert marker == f"(cut: {len(huge) - len(shown):,} more characters)"

    def test_job_body_is_included(self):
        out = render.render_job(api.parse_job(POSTING))
        assert "Help Keep Ontario Parks Clean, Safe, and Welcoming" in out

    def test_search_counts_reconcile(self):
        out = render.render_search_results(
            api.parse_results(OTTAWA_RESULTS)[:2],
            title="talent pool",
            board_total=9,
            title_filtered=7,
            examined=9,
            truncated_by_limit=0,
        )
        assert "2 jobs shown" in out
        assert "dropped 7 by title" in out

    def test_empty_result_says_so(self):
        out = render.render_search_results([], title="nothing")
        assert "No matching postings." in out

    def test_notes_are_surfaced(self):
        out = render.render_search_results([], notes=["the filter was not applied."])
        assert "the filter was not applied." in out


# --------------------------------------------------------------------------
# Filter resolution
# --------------------------------------------------------------------------


class TestLocationResolution:
    def test_city_wins_over_an_identically_named_region(self):
        # "Toronto" is both. The city is the more specific reading: 32 postings
        # against the region's 35.
        assert search._resolve_location("Toronto", VOCAB) == (["CITY-TRNT"], [], False)

    def test_a_region_name_is_not_hijacked_by_similarly_named_cities(self):
        # Measured: "North" fuzzily matched North Bay / North York /
        # Northbrook, so the board was asked for ~10 postings when the North
        # *region* has 39 — and the 29 the client filter would have kept were
        # never fetched. A board filter that can EXCLUDE a valid posting is not
        # an optimisation, it is a wrong answer.
        assert {"CITY-NRTHB", "CITY-NRTHRK"} <= set(VOCAB["city"])  # North Bay, North York
        assert search._resolve_location("North", VOCAB) == ([], ["REGION-NRTH"], False)

    def test_unrecognised_place_applies_no_board_filter(self):
        # Falling back to a loose match could narrow the pool below what the
        # client filter would keep. No filter is the safe answer; the client
        # filter still guarantees the result.
        assert search._resolve_location("Nowheresville", VOCAB) == ([], [], False)

    def test_ontario_is_the_whole_board_not_a_filter(self):
        # Every posting is in Ontario and no row names the province, so
        # filtering on it matched nothing and emptied the result set.
        assert search._resolve_location("Ontario", VOCAB) == ([], [], True)

    def test_canada_is_also_board_wide(self):
        assert search._resolve_location("Canada", VOCAB)[2] is True

    @pytest.mark.parametrize("value", ["Ontario, Canada", "Canada, Ontario"])
    def test_punctuated_province_country_is_board_wide(self, value):
        assert search._resolve_location(value, VOCAB) == ([], [], True)

    def test_blank_location_is_not_board_wide(self):
        assert search._resolve_location("", VOCAB) == ([], [], False)


class TestPunctuationInsensitiveLocations:
    def test_a_full_stop_does_not_defeat_the_match(self):
        # Regression: the board spells some city names without the full stop a
        # caller naturally types ("St" for "St."). A plain casefold comparison
        # missed it, so no board filter was applied and the search silently
        # degraded to a text match over the whole board.
        assert VOCAB["city"]["CITY-STTHMS"] == "St Thomas"
        for typed in ("St. Thomas", "St Thomas", "st. thomas"):
            assert search._resolve_location(typed, VOCAB)[0] == ["CITY-STTHMS"], typed

    def test_an_apostrophe_is_folded_too(self):
        # The board's city list writes it with an HTML entity, "L&#39;Orignal".
        for typed in ("L'Orignal", "LOrignal", "L’Orignal"):
            assert search._resolve_location(typed, VOCAB)[0] == ["CITY-LRGNL"], typed


class TestFacetResolution:
    def test_matches_a_human_label(self):
        assert search._resolve_facet("Information Technology", VOCAB["category"]) == ["JOBCATGY-IT"]

    def test_accepts_a_raw_code(self):
        assert search._resolve_facet("JOBCATGY-IT", VOCAB["category"]) == ["JOBCATGY-IT"]

    def test_unknown_value_resolves_to_nothing(self):
        # The caller is told the filter was not applied rather than silently
        # getting the whole board under a narrowed heading.
        assert search._resolve_facet("Underwater Basket Weaving", VOCAB["category"]) == []

    def test_blank_is_no_filter(self):
        assert search._resolve_facet("", VOCAB["category"]) == []

    def test_partial_label_does_not_narrow_to_an_arbitrary_subset(self):
        # "Information Technology" and "Inspections and Investigations" both
        # start like this; a prefix match would pick one of them.
        assert search._resolve_facet("Information", VOCAB["category"]) == []


# --------------------------------------------------------------------------
# Search flow
# --------------------------------------------------------------------------


class TestSearchFlow:
    async def test_a_city_search_sends_the_city_and_keeps_province_wide_postings(self, board):
        # The conversation checks the POST carried ["CITY-OTTW"].
        session = board(("GET", SEARCH, FIRST_FORM), *ottawa_search_steps())
        content = (await search.search_gojobs(location="Ottawa"))["content"]
        assert session.steps == []
        # Five of the nine are open "Any City, Anywhere in Ontario": matches for Ottawa too.
        assert "_9 jobs shown_" in content and "dropped" not in content
        assert "Talent Pool - Ontario Parks Maintenance" in content

    async def test_a_board_only_filter_is_visible_and_applied(self, board):
        # The session's second search, as it ran: the city vocabulary is
        # already cached and the form the board serves now is a later GET's.
        session = board(("GET", SEARCH, FIRST_FORM), *ottawa_search_steps(), *kenora_search_steps())
        await search.search_gojobs(location="Ottawa")
        content = (await search.search_gojobs(location="Kenora", career_level="Executive"))["content"]
        assert session.steps == []
        assert "career level: Executive" in content
        assert content.endswith("No matching postings.")

    def test_category_is_also_part_of_the_board_count_scope(self):
        out = render.render_search_results(
            [],
            category="Information Technology",
            board_total=12,
            examined=12,
        )
        assert "has 12 in category “Information Technology”" in out

    async def test_unrecognised_200_is_not_reported_as_an_empty_search(self, board):
        board(("GET", SEARCH, FIRST_FORM), ("GET", SEARCH, OTTAWA_FORM), ("POST", SEARCH, {}, ""))
        result = await search.search_gojobs(title="nurse")
        assert "answered 200" in result["error"]
        assert "No empty-search conclusion" in result["error"]


class TestExamineCeiling:
    def test_is_a_constant_not_a_multiple_of_limit(self):
        # Deriving the examined pool from `limit` makes the answer depend on
        # how many rows the caller asked to see.
        assert isinstance(search._EXAMINE_CEILING, int)
        assert search._EXAMINE_CEILING >= 100


class TestGetJob:
    async def test_non_numeric_job_id_is_rejected_before_any_request(self):
        result = await search.get_gojobs_job("not-a-number")
        assert "numeric" in result["error"]

    async def test_a_filled_competition_is_read(self, board):
        board(("GET", f"{api.PREVIEW_URL}?JobID=232882", FILLED))
        content = (await search.get_gojobs_job("232882"))["content"]
        assert content.startswith("# Conservation Officer\n\n> **Competition status:** Position Filled")


class TestJobIdBoundaryRules:
    """`job_id` is validated per board, not by one shared LinkedIn rule."""

    def test_short_ops_job_ids_are_accepted(self):
        # Regression: the shared rule required 6-20 digits, so real OPS
        # postings — 2799 and 13473 are both live — were rejected at the MCP
        # boundary before the tool ran.
        for job_id in ("1", "2799", "13473", "232882"):
            assert server._validate_tool_arguments("get_gojobs_job", {"job_id": job_id}) is None

    def test_error_names_the_right_board(self):
        error = server._validate_tool_arguments("get_gojobs_job", {"job_id": "abc"})
        assert "Ontario Public Service" in error
        assert "LinkedIn" not in error

    def test_linkedin_rule_is_unchanged(self):
        assert server._validate_tool_arguments("get_linkedin_job", {"job_id": "4171234567"}) is None
        # LinkedIn ids really are long; a short one is still a mistake there.
        assert server._validate_tool_arguments("get_linkedin_job", {"job_id": "2799"}) is not None


class TestExchangeSerialisation:
    """A WebForms search is a conversation; two cannot share a session at once."""

    async def test_concurrent_searches_do_not_interleave(self, fresh_state):
        # Measured against the live board: a Toronto and a Thunder Bay search
        # run concurrently came back 35 and 127, where run one after another
        # they return 32 and 17. Both wrong answers were well-formed and
        # plausible, and nothing in either said a filter had been dropped.
        events: list[str] = []

        class Tagged(Conversation):
            def __init__(self, tag):
                super().__init__(*ottawa_search_steps())
                self.tag = tag

            async def get(self, url, **kwargs):
                events.append(f"{self.tag}:get")
                await asyncio.sleep(0)
                return await super().get(url, **kwargs)

            async def post(self, url, form=None, **kwargs):
                events.append(f"{self.tag}:post")
                await asyncio.sleep(0)
                return await super().post(url, form=form, **kwargs)

        await asyncio.gather(
            api.search_all(session=Tagged("A"), cities=["CITY-OTTW"], max_records=3),
            api.search_all(session=Tagged("B"), cities=["CITY-OTTW"], max_records=3),
        )
        assert events in (["A:get", "A:post", "B:get", "B:post"], ["B:get", "B:post", "A:get", "A:post"])

    async def test_uncached_vocabulary_get_waits_for_an_active_exchange(self, fresh_state):
        session = Conversation(("GET", SEARCH, FIRST_FORM))
        await api._exchange_lock.acquire()
        try:
            task = asyncio.create_task(api.get_vocabularies(session))
            await asyncio.sleep(0)
            assert session.asked == []
        finally:
            api._exchange_lock.release()

        vocab = await task
        assert session.asked == ["GET"]
        assert vocab["city"]["CITY-TRNT"] == "Toronto"

    async def test_recognised_zero_stops_after_the_search_postback(self, fresh_state):
        session = Conversation(*kenora_search_steps())
        result = await api.search_all(
            session=session, cities=["CITY-KNR"], career_levels=["CAREERLEVEL-EXEC"], max_records=200
        )
        assert result == ([], 0, True)
        assert session.asked == ["GET", "POST"]


class TestVocabularyCache:
    async def test_form_is_fetched_once_per_process(self, fresh_state):
        # The lists change when Ontario reorganises its ministries. Fetching
        # them on every search costs a request per call for nothing, and put a
        # second GET of Search.aspx alongside the locked exchange.
        session = Conversation(("GET", SEARCH, FIRST_FORM))
        first = await api.get_vocabularies(session)
        second = await api.get_vocabularies(session)
        assert session.asked == ["GET"]
        assert first is second

    async def test_close_session_clears_the_cache(self):
        await api.close_session()
        assert api._vocab_cache is None

    async def test_a_page_without_cities_is_not_cached(self, fresh_state):
        # Search.aspx serves ~499KB with all 984 cities on a session's FIRST
        # GET and ~65KB with no city declaration on every one after. Caching
        # the light page leaves the process permanently unable to resolve a
        # city, which silently degrades "Toronto" to the region filter. The
        # two pages in the order one session drew them.
        session = Conversation(("GET", SEARCH, FIRST_FORM), ("GET", SEARCH, OTTAWA_FORM))
        await api.fetch_search_form(session)
        vocab = await api.get_vocabularies(session)
        assert vocab["city"] == {}
        assert api._vocab_cache is None, "the city-less page must not be cached"

        # A later call on a fresh session (wafer rotated the jar, or the
        # process reopened it) draws the cold page again, and must use it.
        fresh = Conversation(("GET", SEARCH, FIRST_FORM))
        second = await api.get_vocabularies(fresh)
        assert fresh.asked == ["GET"]
        assert second["city"]["CITY-OTTW"] == "Ottawa", "a later call must be able to recover the cities"
        assert api._vocab_cache is second


class TestToolSurface:
    def test_search_requires_at_least_one_filter(self):
        # An unfiltered listing is a dozen sequential postbacks.
        error = server._validate_tool_arguments("search_gojobs", {})
        assert error and "at least one of" in error

    def test_category_is_spelled_job_category(self):
        # `category` is bound to the marketplace enum by a global by-name
        # fallback, which would reject every real OPS category.
        assert server._validate_tool_arguments("search_gojobs", {"category": "cars"}) is not None
        assert (
            server._validate_tool_arguments(
                "search_gojobs", {"job_category": "Information Technology"}
            )
            is None
        )


class TestProvinceWidePostings:
    """A posting open across Ontario is available in every Ontario city."""

    def test_province_wide_location_is_recognised(self):
        for value in (
            "Any City, Anywhere in Ontario",
            "any city",
            "Anywhere in Ontario",
            "Province-wide",
        ):
            assert search._location_is_open_to_anywhere(value), value

    def test_an_ordinary_location_is_not(self):
        for value in ("Toronto, Toronto Region", "Kenora, North Region", ""):
            assert not search._location_is_open_to_anywhere(value), value

    def test_a_city_filter_keeps_a_province_wide_posting(self):
        # Regression: every Toronto search reported an unexplained "dropped 1 by
        # location". It was "Any City, Anywhere in Ontario" — a real match for
        # Toronto being thrown away by the strict city check.
        from fetchaller.jobfilter import location_matches, tokens

        wanted = tokens("Toronto")
        row = "Any City, Anywhere in Ontario"
        assert not location_matches(row, wanted)
        assert search._location_is_open_to_anywhere(row)


class TestResultUrlIsRebuilt:
    def test_url_never_comes_from_the_remote_href(self):
        # Accepting any href starting with "http" let the board's own markup
        # steer a caller off-site and preserved its query string.
        hostile = (
            '<a id="ctl00_MainContent_rptSearchResult_ctl01_lnkJobTitleEN" '
            'href="https://evil.example/Preview.aspx?JobID=999&csrf=SECRET">Job</a>'
        )
        jobs = api.parse_results(hostile)
        assert jobs, "row should still parse"
        assert jobs[0]["url"] == "https://www.gojobs.gov.on.ca/Preview.aspx?JobID=999"
        assert "evil.example" not in jobs[0]["url"]
        assert "SECRET" not in jobs[0]["url"]
