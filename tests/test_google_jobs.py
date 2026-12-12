"""Google careers: batchexecute wire format, URL detection, rendering.

Google's careers data comes from an internal BOQ RPC whose request and
response are both positional and doubly encoded. Nothing has field names, so
the slot indices are pinned here — a silent off-by-one would surface as
missing data rather than an error. Google's answers are real ones recorded on
2026-12-10 (``tests/fixtures/google_jobs/``).
"""

import json
from pathlib import Path

from fetchaller.google_jobs import api, search, url

_FIXTURES = Path(__file__).parent / "fixtures" / "google_jobs"
_RPC_URL = f"{api.SITE}{api._RPC_PATH}"


def _recorded(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


_SEARCH = _recorded("search_product_designer_canada.txt")
_JOBS = api.decode_response(_SEARCH)[0]
_JOB = _JOBS[0]  # 106279857268105926, Waterloo


def _job(job_id: str) -> list:
    return next(job for job in _JOBS if job[api.JOB_ID] == job_id)


class _Replay:
    """A session that answers only the batchexecute calls recorded live."""

    def __init__(self, answers: dict[str, str]):
        self.answers = answers  # f.req -> recorded body

    async def post(self, target, form=None, headers=None):
        assert target == _RPC_URL, target
        body = self.answers[form["f.req"]]  # an unrecorded request has no answer
        return type("Resp", (), {"status_code": 200, "text": body})()


# ---------------------------------------------------------------------------
# Wire format
# ---------------------------------------------------------------------------


class TestFReq:
    def test_envelope_shape(self):
        raw = api.build_f_req("r06xKb", [["engineer"]])
        parsed = json.loads(raw)
        assert parsed[0][0][0] == "r06xKb"
        assert parsed[0][0][3] == "generic"

    def test_arguments_are_json_encoded_inside_the_envelope(self):
        # The args are a JSON *string* nested in the outer JSON, not an object.
        parsed = json.loads(api.build_f_req("r06xKb", [["engineer"]]))
        assert isinstance(parsed[0][0][1], str)
        assert json.loads(parsed[0][0][1]) == [["engineer"]]


class TestDecodeResponse:
    def test_strips_xssi_guard_and_double_encoding(self):
        assert _SEARCH.startswith(")]}'")
        inner = api.decode_response(_SEARCH)
        assert len(inner[0]) == 20  # one page of postings
        assert inner[2] == 27  # Google's own total
        assert _JOB[api.JOB_TITLE] == "Software Developer, Google Workspace, Web and Back-End Developer"

    async def test_an_unknown_posting_is_reported_not_found(self, monkeypatch):
        # Google answers an id it does not know with an empty list payload.
        unknown = _recorded("job_1_unknown.txt")
        assert api.decode_response(unknown) == []
        session = _Replay({api.build_f_req(api.DETAIL_RPC, ["1"]): unknown})

        async def get_session(_solver=None):
            return session

        monkeypatch.setattr(api, "_get_session", get_session)
        result = await search.get_google_job("1")
        assert result == {"error": "Google posting 1 was not found (it may be closed)."}

    def test_garbage_returns_none(self):
        assert api.decode_response("not a response") is None
        assert api.decode_response("") is None


class TestBuildSearchArgs:
    def test_wraps_slots_in_one_more_array(self):
        # The RPC rejects a bare slot list: it expects [[slots]].
        args = api.build_search_args(query="engineer")
        assert isinstance(args, list) and len(args) == 1
        assert isinstance(args[0], list)

    def test_query_locale_and_page_positions(self):
        slots = api.build_search_args(query="engineer", page=3)[0]
        assert slots[api._ARG_QUERY] == "engineer"
        assert slots[api._ARG_LOCALE] == "en-US"
        assert slots[api._ARG_PAGE] == 3

    def test_page_is_one_based(self):
        assert api.build_search_args(page=0)[0][api._ARG_PAGE] == 1

    def test_locations_are_arrays_of_arrays(self):
        # Comma-joining locations makes Google treat them as one fuzzy string.
        slots = api.build_search_args(locations=["Canada", "United States"])[0]
        assert slots[api._ARG_LOCATIONS] == [["Canada"], ["United States"]]

    def test_empty_query_is_null_not_empty_string(self):
        assert api.build_search_args()[0][api._ARG_QUERY] is None

    def test_optional_filters_stay_null_when_unset(self):
        slots = api.build_search_args(query="x")[0]
        assert slots[api._ARG_REMOTE] is None
        assert slots[api._ARG_SORT] is None
        assert slots[api._ARG_EMPLOYMENT] is None

    def test_sort_and_remote_codes(self):
        slots = api.build_search_args(query="x", sort="date", remote_only=True)[0]
        assert slots[api._ARG_SORT] == api.SORT_CODES["date"]
        assert slots[api._ARG_REMOTE] == 1

    def test_employment_codes_are_numeric(self):
        slots = api.build_search_args(query="x", employment_types=["full_time", "intern"])[0]
        assert slots[api._ARG_EMPLOYMENT] == [1, 2]

    def test_unknown_enum_values_are_dropped_not_passed_through(self):
        slots = api.build_search_args(query="x", employment_types=["nonsense"])[0]
        assert slots[api._ARG_EMPLOYMENT] is None


# ---------------------------------------------------------------------------
# Job record accessors
# ---------------------------------------------------------------------------

class TestAccessors:
    def test_locations(self):
        assert api.locations(_job("98641467311825606")) == [
            "Waterloo, ON, Canada",
            "Mountain View, CA, USA",
        ]

    def test_locations_missing(self):
        assert api.locations([None] * 21) == []

    def test_html_field_reads_the_second_slot(self):
        assert _JOB[api.JOB_DESCRIPTION][0] is None
        description = api.html_field(_JOB, api.JOB_DESCRIPTION)
        assert description == _JOB[api.JOB_DESCRIPTION][1]
        assert description.startswith(
            "<p>Google Cloud's software developers develop the next-generation technologies"
        )

    def test_html_field_missing(self):
        assert api.html_field([None] * 21, api.JOB_DESCRIPTION) == ""

    def test_timestamp_formats_seconds(self):
        assert api.timestamp(_JOB, api.JOB_CREATED_TS) == "2026-11-26"
        assert api.timestamp(_JOB, api.JOB_UPDATED_TS) == "2026-11-30"

    def test_timestamp_missing(self):
        assert api.timestamp([None] * 21, api.JOB_CREATED_TS) == ""

    def test_posting_url_needs_no_slug(self):
        assert api.posting_url("92025237427626694").endswith(
            "/jobs/results/92025237427626694"
        )


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

_BASE = "https://www.google.com/about/careers/applications"


class TestUrlDetection:
    def test_posting_with_slug(self):
        assert url.extract_google_job_id(f"{_BASE}/jobs/results/92025237427626694-product-x") == (
            "92025237427626694"
        )

    def test_posting_bare_id(self):
        assert url.extract_google_job_id(f"{_BASE}/jobs/results/92025237427626694") == (
            "92025237427626694"
        )

    def test_search(self):
        assert url.extract_google_search(f"{_BASE}/jobs/results?q=engineer&location=Canada") == {
            "title": "engineer",
            "location": "Canada",
        }

    def test_search_without_parameters(self):
        assert url.extract_google_search(f"{_BASE}/jobs/results") == {
            "title": "",
            "location": "",
        }

    def test_google_is_mostly_not_a_job_board(self):
        # Nothing outside the careers prefix may ever route here.
        for other in (
            "https://www.google.com/",
            "https://www.google.com/search?q=jobs",
            "https://www.google.com/about/",
            "https://mail.google.com/jobs/results/123456",
        ):
            assert not url.is_google_job_url(other), other
            assert not url.is_google_search_url(other), other


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestRender:
    def test_search_results(self):
        out = search._render_results(
            [_JOB], title="product designer", location="Canada",
            google_total=38, title_filtered=22, location_filtered=0,
        )
        assert "# Google jobs" in out
        assert "1 job shown; dropped 22 by title" in out
        assert "/jobs/results/106279857268105926" in out
        assert "Waterloo, ON, Canada" in out

    def test_googles_loose_count_is_labelled_not_presented_as_the_answer(self):
        # Google ranks far more than one search can page through, so the
        # window is stated alongside its count rather than implied.
        out = search._render_results(
            [_JOB], title="product designer", location="Canada",
            google_total=1326, title_filtered=22, location_filtered=0, examined=200,
        )
        assert "1326 loose matches" in out
        assert "after re-checking the first 200 examined" in out
        assert "remaining 1126 were not examined" in out

    def test_a_fully_examined_google_query_claims_no_window(self):
        out = search._render_results(
            [_JOB], title="product designer", location="Canada",
            google_total=23, title_filtered=22, location_filtered=0, examined=23,
        )
        assert "All 23 postings the board ranked" in out
        assert "not examined" not in out

    def test_no_loose_count_note_when_nothing_was_dropped(self):
        out = search._render_results(
            [_JOB], title="", location="", google_total=1,
            title_filtered=0, location_filtered=0,
        )
        assert "loose matches" not in out

    def test_a_summary_ends_on_a_word_and_says_how_much_follows(self):
        out = search._render_results(
            [_JOB], title="", location="", google_total=1,
            title_filtered=0, location_filtered=0,
        )
        assert (
            "including information retrieval, distributed … (cut: 1,618 more characters)\n"
        ) in out

    def test_detail_sections(self):
        detail = api.decode_response(_recorded("job_106279857268105926.txt"))[0]
        out = search._render_job(detail)
        assert "## About the job" in out
        assert "## Minimum qualifications" in out
        assert "**Source**: https://www.google.com/about/careers/applications/jobs/results/106279857268105926" in out

    def test_title_markup_is_escaped(self):
        # A hostile title: markdown in a posting must not become a live link.
        job = [None] * 21
        job[api.JOB_ID] = "1"
        job[api.JOB_TITLE] = "[Apply here](https://evil.example) *now*"
        out = search._render_results(
            [job], title="", location="", google_total=1,
            title_filtered=0, location_filtered=0,
        )
        assert "\\[Apply here\\]\\(https://evil.example\\) \\*now\\*" in out
