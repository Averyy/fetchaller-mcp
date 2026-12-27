"""URL detection + rendering unit tests for the Workday module.

Here we cover URL parsing, HTML→markdown conversion, and the render of real
answers in ``tests/fixtures/workday/``: CAE's board (``/jobs``, 20 of 322
postings) and two of its postings, captured 2026-12-10, and Motorola
Solutions' "US REMOTE" search (20 of 269) and its posting R68209, captured
2026-12-11.
"""

import json
from pathlib import Path
from types import SimpleNamespace

from fetchaller.content import workday
from fetchaller.workday import search

FIXTURES = Path(__file__).parent / "fixtures" / "workday"
CAE_BOARD = "https://cae.wd3.myworkdayjobs.com/en-US/career"
MOTOROLA_BOARD = "https://motorolasolutions.wd5.myworkdayjobs.com/Careers"

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

class TestUrlDetection:
    def test_board_with_lang(self):
        u = "https://cae.wd3.myworkdayjobs.com/en-US/career"
        assert workday.is_workday_board_url(u)
        assert not workday.is_workday_url(u)
        assert workday.extract_workday_board_params(u) == ("cae", "en-US", "career")

    def test_board_without_lang(self):
        u = "https://cae.wd3.myworkdayjobs.com/career"
        assert workday.is_workday_board_url(u)
        assert workday.extract_workday_board_params(u) == ("cae", "", "career")

    def test_board_underscored_site(self):
        u = "https://salesforce.wd12.myworkdayjobs.com/en-US/External_Career_Site"
        assert workday.is_workday_board_url(u)
        assert workday.extract_workday_board_params(u) == (
            "salesforce", "en-US", "External_Career_Site",
        )

    def test_board_trailing_slash(self):
        u = "https://cae.wd3.myworkdayjobs.com/en-US/career/"
        assert workday.is_workday_board_url(u)

    def test_posting_with_lang(self):
        u = "https://cae.wd3.myworkdayjobs.com/en-US/career/job/Altus/KC-135-Pilot-Instructor_121984"
        assert workday.is_workday_url(u)
        assert workday.extract_workday_params(u) == (
            "cae", "en-US", "career", "/job/Altus/KC-135-Pilot-Instructor_121984",
        )

    def test_posting_without_lang(self):
        u = "https://cae.wd3.myworkdayjobs.com/career/job/Altus/KC-135-Pilot-Instructor_121984"
        assert workday.is_workday_url(u)

    def test_posting_with_nested_path(self):
        u = (
            "https://cae.wd3.myworkdayjobs.com/en-US/career/job/"
            "Montreal---8585-Cote-De-Liesse-QC-Canada/Procurement-Compliance-and-Risk-Officer-Temporary_120266"
        )
        assert workday.is_workday_url(u)

    def test_not_workday(self):
        for u in [
            "https://example.com/careers/123",
            "https://cae.example.com/career",  # not myworkdayjobs.com
            "https://cae.wd3.myworkdayjobs.com/",  # no site segment
            "https://cae.wd3.myworkdayjobs.com/en-US/job/foo/bar",  # missing site
        ]:
            assert not workday.is_workday_url(u)
            assert not workday.is_workday_board_url(u)

    def test_site_named_job_is_rejected(self):
        # A 'job' segment at the board position is actually a path, not a site.
        u = "https://cae.wd3.myworkdayjobs.com/en-US/job/Foo/Bar"
        assert not workday.is_workday_board_url(u)
        assert not workday.is_workday_url(u)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _posting(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class TestRender:
    def test_render_posting_includes_title_and_description(self):
        url = f"{CAE_BOARD}/job/Arlington-TX/Avionics-Software-Engineer_124857"
        out = workday.render_workday_job(_posting("cae_job_124857.json"), source_url=url)
        assert out.startswith("# Avionics Software Engineer\n")
        assert "- **id**: 24fb549dd8b21001aad1a761ad1a0000" in out
        assert "- **location**: Arlington, TX" in out
        assert "- **timeType**: Full time" in out
        assert "- **jobReqId**: 124857" in out
        assert "## jobDescription" in out
        assert "- **CAE Vision:** Our vision is to be the worldwide partner of choice" in out
        assert f"**sourceUrl**: {url}" in out

    def test_render_posting_names_places_instead_of_printing_their_objects(self):
        out = workday.render_workday_job(_posting("cae_job_124247.json"))
        assert "- **country**: Australia\n" in out
        assert "- **jobRequisitionLocation**: Sydney, Australia\n" in out
        assert "descriptor" not in out

        out = workday.render_workday_job(_posting("cae_job_124857.json"))
        assert (
            "- **jobRequisitionLocation**: USA-TX-Arlington-2200 Arlington Downs Rd (United States of America)\n"
        ) in out

    def test_render_strips_wkq0_layout_spans(self):
        # CAE's description carries a <span class="WKQ0"> of ~100 no-break spaces.
        payload = _posting("cae_job_124857.json")
        assert 'class="WKQ0">' + "\xa0" * 50 in payload["jobPostingInfo"]["jobDescription"]
        out = workday.render_workday_job(payload)
        assert "\xa0" * 10 not in out
        assert " " * 10 not in out

    async def test_render_board_groups_listings(self):
        class _Replay:
            async def post(self, url, **kwargs):
                assert url == "https://cae.wd3.myworkdayjobs.com/wday/cxs/cae/career/jobs"
                assert kwargs["json"]["offset"] == 0
                return SimpleNamespace(
                    status_code=200, json=lambda: json.loads((FIXTURES / "cae_jobs_limit20.json").read_text())
                )

        payload = await workday.search_workday_board(CAE_BOARD, _Replay(), limit=20)
        out = workday.render_workday_board(payload, source_url=CAE_BOARD)
        assert out.startswith("# cae — Job Board (322 open positions)\n")
        assert "- **Avionics Software Engineer** — Arlington, TX · Posted Today" in out
        assert f"- {CAE_BOARD}/job/Arlington-TX/Avionics-Software-Engineer_124857" in out
        # A repost keeps its "-1" path while bulletFields carries the bare req.
        assert f"- {CAE_BOARD}/job/Arlington-TX/System-Architect_124015-1" in out
        assert "bulletFields: 124015" in out


async def test_a_board_past_workdays_count_limit_shows_its_real_size():
    class _Replay:
        async def post(self, url, **kwargs):
            answer = json.loads((FIXTURES / "nvidia_jobs_limit1.json").read_text())
            return SimpleNamespace(status_code=200, json=lambda: answer)

    board = "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite"
    listing = await workday.fetch_workday_board(board, _Replay())
    searched = await workday.search_workday_board(board, _Replay())

    assert "2657 open positions" in workday.render_workday_board(listing)
    assert searched["total"] == 2657


def _postings(name: str) -> list[dict]:
    return _posting(name)["jobPostings"]


def _listed(postings: list[dict], path_tail: str) -> dict:
    return next(p for p in postings if p["externalPath"].endswith(path_tail))


async def _motorola_r68209_expanded() -> dict:
    """Motorola's R68209 as its board lists it, expanded from its detail."""
    posting = _listed(_postings("motorola_jobs_us_remote_limit20.json"), "_R68209")
    assert posting["locationsText"] == "Arizona Remote Work, More..."

    class _Replay:
        async def get(self, url, **kwargs):
            assert url == (
                "https://motorolasolutions.wd5.myworkdayjobs.com/wday/cxs/motorolasolutions"
                "/Careers/job/Arizona-Remote-Work/Field-Engineer---US-Remote_R68209"
            )
            return SimpleNamespace(status_code=200, json=lambda: _posting("motorola_job_R68209.json"))

    await search._expand_locations([posting], MOTOROLA_BOARD, _Replay())
    return posting


class TestMultiLocationPostings:
    """Workday's list API summarises multi-location postings.

    "2 Locations" and "Texas, US Offsite, More..." name places the caller
    cannot screen on, and geo eligibility decides whether a posting is worth
    opening at all. The real list is `additionalLocations` on the detail
    endpoint; nothing in the list response carries it.
    """

    def test_a_count_summary_is_recognised(self):
        # CAE lists four of its twenty as "2 Locations"; NVIDIA's one reads "3 Locations".
        cae = _postings("cae_jobs_limit20.json")
        assert {p["bulletFields"][0] for p in cae if search._is_location_summary(p)} == {
            "124247", "124805", "123969", "124177",
        }
        assert search._is_location_summary(_postings("nvidia_jobs_limit1.json")[0])
        # Two-digit counts, from the similar jobs Motorola's R68209 detail lists.
        similar = _posting("motorola_job_R68209.json")["similarJobs"]
        assert [p["locationsText"] for p in similar if search._is_location_summary(p)] == [
            "22 Locations", "3 Locations", "8 Locations", "50 Locations", "10 Locations",
        ]

    def test_a_truncated_list_is_recognised(self):
        # Motorola's "US REMOTE" search: 18 of 20 read "<first place>, More...".
        motorola = _postings("motorola_jobs_us_remote_limit20.json")
        assert sum(search._is_location_summary(p) for p in motorola) == 18
        assert search._is_location_summary(_listed(motorola, "_R70695"))  # "Texas, US Offsite, More..."

    def test_a_real_place_is_not_a_summary(self):
        # Commas, parentheses and "Remote Work" are all parts of real place names.
        listed = _postings("cae_jobs_limit20.json") + _postings("motorola_jobs_us_remote_limit20.json")
        assert {p["locationsText"] for p in listed if not search._is_location_summary(p)} == {
            "Arlington, TX", "Savannah, GA", "Townsville", "Tampa", "Orlando", "Moose Jaw CMAT",
            "Abu Dhabi", "Amberley", "Lake Nona, FL, USA", "Randwick Barracks (PSTC)",
            "Texas Remote Work", "New York Remote Work",
        }

    async def test_a_long_list_is_capped_with_the_remainder_named(self):
        posting = await _motorola_r68209_expanded()
        assert search._locations_of(posting) == (
            "Arizona Remote Work · Minnesota Remote Work · North Carolina Remote Work · "
            "Tennessee Remote Work · Kentucky Remote Work · Wisconsin Remote Work · "
            "Texas Remote Work · Alabama Remote Work · +2 more"
        )

    def test_a_sample_of_location_values_names_what_it_leaves_out(self):
        facets = json.loads((FIXTURES / "cae_jobs_limit20.json").read_text())["facets"]
        assert search._location_values(facets).endswith(", +92 more")

    async def test_a_summary_is_expanded_from_the_detail_endpoint(self):
        # CAE lists "Multimedia 2D Specialist" as "2 Locations"; its detail
        # names Homebush and, in additionalLocations, Brisbane.
        listing = json.loads((FIXTURES / "cae_jobs_limit20.json").read_text())["jobPostings"]
        posting = next(p for p in listing if p["title"] == "Multimedia 2D Specialist")
        assert posting["locationsText"] == "2 Locations"

        class _Replay:
            async def get(self, url, **kwargs):
                assert url == "https://cae.wd3.myworkdayjobs.com/wday/cxs/cae/career/job/Homebush/Multimedia-Designer_124247"
                return SimpleNamespace(status_code=200, json=lambda: _posting("cae_job_124247.json"))

        await search._expand_locations([posting], CAE_BOARD, _Replay())
        assert posting["allLocations"] == ["Homebush", "Brisbane"]
        assert search._locations_of(posting) == "Homebush · Brisbane"

    async def test_the_summary_survives_a_failed_expansion(self):
        # A detail fetch that fails must degrade the display, never the result.
        posting = next(p for p in _postings("cae_jobs_limit20.json") if p["title"] == "Multimedia 2D Specialist")

        class _Down:
            async def get(self, url, **kwargs):
                return SimpleNamespace(status_code=503)

        await search._expand_locations([posting], CAE_BOARD, _Down())
        assert "allLocations" not in posting
        assert search._locations_of(posting) == "2 Locations"


class TestReqId:
    """`bulletFields` is a tenant-configured column list, not an id field.

    Motorola puts the location first and the requisition second, so joining
    them rendered "Req ID: British Columbia Remote Work, R65471". Every row of
    its board does that (``motorola_jobs_us_remote_limit20.json``).
    """

    def test_the_location_column_is_not_part_of_the_id(self):
        posting = _listed(_postings("motorola_jobs_us_remote_limit20.json"), "_R70695")
        assert posting["bulletFields"] == ["Texas, US Offsite (TX999)", "R70695"]
        assert search._req_id(posting) == "R70695"

    def test_a_tenant_that_publishes_only_the_id_is_unchanged(self):
        cae = _postings("cae_jobs_limit20.json")
        assert [search._req_id(p) for p in cae] == [p["bulletFields"][0] for p in cae]

    def test_a_repost_suffix_on_the_path_still_resolves(self):
        # Workday appends "-1" to a reposted req's path; the column keeps the bare id.
        posting = _listed(_postings("motorola_jobs_us_remote_limit20.json"), "_R68768-1")
        assert posting["bulletFields"] == ["Schaumburg, IL (IL06)", "R68768"]
        assert search._req_id(posting) == "R68768"

    def test_no_bullets_is_empty_not_an_error(self):
        # Malformed input: a posting with no column list, or an empty one.
        assert search._req_id({"externalPath": "/job/x/y_R1"}) == ""
        assert search._req_id({"bulletFields": [], "externalPath": "/x"}) == ""


class TestRequestedLocationOrdering:
    async def test_matching_places_come_first(self):
        # Motorola's R68209 is open in ten states and Illinois is the tenth, so
        # in board order an Illinois search hid it behind "+2 more".
        posting = await _motorola_r68209_expanded()
        assert "Illinois" not in search._locations_of(posting)
        out = search._locations_of(posting, ["illinois"])
        assert out.startswith("Illinois Remote Work · Arizona Remote Work · ")
        assert out.endswith(" · +2 more")


class TestBoardDiagnosis:
    """Three different failures must not read as one.

    Measured: Intuit answers 401 (gated), Visa 422 (wrong site id), Thomson
    Reuters 404 (wrong host). All three rendered as "did not answer", and only
    one of them is something the caller can fix.
    """

    class FakeResponse:
        def __init__(self, status_code):
            self.status_code = status_code

    class FakeSession:
        def __init__(self, status_code=None, error=None):
            self.status_code, self.error = status_code, error

        async def post(self, *_args, **_kwargs):
            if self.error:
                raise self.error
            return TestBoardDiagnosis.FakeResponse(self.status_code)

    async def _diagnose(self, url, **kwargs):
        return await search._diagnose_board(url, self.FakeSession(**kwargs))

    async def test_a_gated_board_says_so(self):
        out = await self._diagnose(
            "https://intuit.wd1.myworkdayjobs.com/IntuitCareers", status_code=401
        )
        assert "requires a login (HTTP 401)" in out
        assert "does not publish its jobs anonymously" in out

    async def test_a_wrong_site_id_names_the_segment(self):
        out = await self._diagnose("https://visa.wd1.myworkdayjobs.com/Visa", status_code=422)
        assert "rejected the site id 'Visa' on tenant 'visa'" in out
        assert "The host is right" in out

    async def test_a_wrong_host_says_host(self):
        out = await self._diagnose(
            "https://thomsonreuters.wd5.myworkdayjobs.com/External", status_code=404
        )
        assert "No Workday board" in out and "HTTP 404" in out

    async def test_a_server_error_is_transient(self):
        out = await self._diagnose("https://x.wd1.myworkdayjobs.com/s", status_code=503)
        assert "HTTP 503" in out and "Try again shortly" in out

    async def test_an_unreachable_host_names_the_exception(self):
        out = await self._diagnose(
            "https://x.wd1.myworkdayjobs.com/s", error=OSError("no route")
        )
        assert "Could not reach x.wd1.myworkdayjobs.com (OSError)" in out

    async def test_a_url_that_is_not_a_board_never_makes_a_request(self):
        # No session call at all — the URL is wrong before the network matters.
        out = await search._diagnose_board("https://example.com/careers", None)
        assert "is not a Workday board URL" in out
