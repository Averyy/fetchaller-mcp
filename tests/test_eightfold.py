"""URL detection, generation normalisation, and rendering for Eightfold boards.

Live tenant calls are exercised manually; this covers the parsing and shaping
that has to stay stable — in particular that the two Eightfold generations
(PCS-X and classic) come out of the client with one field vocabulary. Records
are Netflix's (classic), recorded on 2026-12-10 (``tests/fixtures/eightfold/``);
no PCS-X tenant was recorded.
"""

import json
from pathlib import Path

from fetchaller.eightfold import api, render, url

_FIXTURES = Path(__file__).parent / "fixtures" / "eightfold"
_NETFLIX_BOARD = "https://explore.jobs.netflix.net/careers"
_NETFLIX_ROOT = "https://explore.jobs.netflix.net"


def _recorded(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


_SEARCH = json.loads(_recorded("netflix_search_canada.json"))
_CLASSIC = {p["id"]: p for p in _SEARCH["positions"]}  # as Netflix sends them
_HOUDINI = 790319635726  # "Technical Director PaFX (Houdini)", Vancouver
_REMOTE = 790319032635  # "Game Director, SPIN", "Canada - Remote"


class _Replay:
    """A session that answers only the classic search recorded live."""

    async def get(self, target, params=None, headers=None):
        assert target == f"{_NETFLIX_ROOT}/api/apply/v2/jobs", target
        assert params == {
            "domain": "netflix.com", "query": "", "location": "Canada",
            "start": "0", "num": "10", "sort_by": "relevance",
        }, params
        text = _recorded("netflix_search_canada.json")

        class Resp:
            status_code = 200

            def json(self):
                return json.loads(text)

        return Resp()


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestUrlDetection:
    def test_eightfold_ai_board(self):
        u = "https://paypal.eightfold.ai/careers"
        assert url.is_eightfold_board_url(u)
        assert not url.is_eightfold_job_url(u)

    def test_vanity_host_board(self):
        u = "https://apply.careers.microsoft.com/careers"
        assert url.is_eightfold_board_url(u)
        assert url.board_root(u) == "https://apply.careers.microsoft.com"

    def test_job_path(self):
        u = "https://apply.careers.microsoft.com/careers/job/1970393556750546"
        assert url.is_eightfold_job_url(u)
        assert url.extract_position_id(u) == "1970393556750546"
        assert not url.is_eightfold_board_url(u)

    def test_job_as_board_query_parameter(self):
        # The board links a selected posting as ?pid=, which is still a posting.
        u = "https://apply.careers.microsoft.com/careers?pid=1970393556750546&query=x"
        assert url.extract_position_id(u) == "1970393556750546"
        assert not url.is_eightfold_board_url(u)

    def test_board_with_query_but_no_pid(self):
        u = "https://apply.careers.microsoft.com/careers?query=engineer"
        assert url.is_eightfold_board_url(u)

    def test_unrelated_host_rejected(self):
        assert not url.is_eightfold_board_url("https://example.com/careers")
        assert not url.is_eightfold_job_url("https://example.com/careers/job/123")

    def test_lookalike_host_rejected(self):
        # Must not match a host that merely ends with the brand name.
        assert not url.is_eightfold_host("noteightfold.ai.evil.com")

    def test_non_http_scheme_rejected(self):
        assert not url.is_eightfold_board_url("ftp://paypal.eightfold.ai/careers")


class TestResolveEmployer:
    def test_alias(self):
        assert url.resolve_employer("microsoft") == url.KNOWN_EMPLOYERS["microsoft"]

    def test_alias_is_case_insensitive(self):
        assert url.resolve_employer("Microsoft") == url.KNOWN_EMPLOYERS["microsoft"]

    def test_bare_hostname_gets_careers_path(self):
        assert url.resolve_employer("acme.eightfold.ai") == "https://acme.eightfold.ai/careers"

    def test_full_board_url_preserved(self):
        u = "https://acme.eightfold.ai/careers"
        assert url.resolve_employer(u) == u

    def test_unknown_returns_none(self):
        assert url.resolve_employer("not-a-board") is None
        assert url.resolve_employer("") is None


# ---------------------------------------------------------------------------
# Classic -> PCS-X normalisation
# ---------------------------------------------------------------------------


class TestNormalizeClassic:
    def test_renames_fields_to_pcsx_names(self):
        classic = _CLASSIC[_HOUDINI]
        out = api._normalize_classic(classic)
        assert out["displayJobId"] == classic["display_job_id"] == "JR43810"
        assert out["atsJobId"] == "JR43810"
        assert out["creationTs"] == classic["t_create"]
        assert out["postedTs"] == classic["t_update"]
        assert out["workLocationOption"] == "onsite"
        assert out["jobDescription"] == classic["job_description"]
        assert out["publicUrl"] == "https://explore.jobs.netflix.net/careers/job/790319635726"
        assert out["name"] == "Technical Director PaFX (Houdini) - Netflix Animation Studios"

    def test_repairs_missing_space_after_comma(self):
        # Classic writes "Vancouver,Canada"; PCS-X writes "Vancouver, BC, CA".
        assert _CLASSIC[_HOUDINI]["locations"] == ["Vancouver,Canada"]
        assert api._normalize_classic(_CLASSIC[_HOUDINI])["locations"] == ["Vancouver, Canada"]

    def test_unknown_fields_survive(self):
        out = api._normalize_classic(_CLASSIC[_HOUDINI])
        assert out["businessUnit"] == "Animation"
        assert out["department"] == "Feature Animation"


class TestClassicSearch:
    async def test_count_is_the_boards_total(self):
        # Netflix answered count 37 on page 1 and again on page 2 (start=10),
        # ten different positions each time: a total, not start + len(page).
        positions, total, _facets = await api.search_positions(
            _NETFLIX_BOARD, session=_Replay(), group_id="netflix.com",
            generation=api.CLASSIC, location="Canada",
        )
        assert len(positions) == 10
        assert total == 37


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _positions() -> list[dict]:
    return [api._normalize_classic(p) for p in _SEARCH["positions"]]


class TestRender:
    def test_search_results_include_link_and_metadata(self):
        out = render.render_search_results(
            _positions(),
            employer="Netflix",
            board_root=_NETFLIX_ROOT,
            location="Canada",
            total=37,
        )
        assert "# Netflix jobs: Canada" in out
        assert "_10 jobs shown_" in out
        assert "This board has 37 in Canada" in out
        assert "https://explore.jobs.netflix.net/careers/job/790319635726" in out
        assert "- **Location**: Vancouver, Canada" in out
        assert "- **Req ID**: JR43810" in out

    def test_title_filter_count_is_reported_not_hidden(self):
        out = render.render_search_results(
            [],
            employer="Microsoft",
            board_root="https://apply.careers.microsoft.com",
            query="product designer",
            total=9,
            title_filtered=9,
        )
        assert "dropped 9 by title" in out
        assert "No postings matched." in out

    def test_position_renders_its_description(self):
        position = api._normalize_classic(json.loads(_recorded("netflix_position_790319635726.json")))
        out = render.render_position(position, employer="Netflix", board_root=_NETFLIX_ROOT)
        assert "- **Department**: Feature Animation" in out
        assert "## Description" in out
        assert "Netflix Animation Studios is on a mission to entertain the world" in out

    def test_public_url_wins_over_a_built_link(self):
        position = api._normalize_classic(json.loads(_recorded("netflix_position_790319635726.json")))
        assert render.posting_url(position, _NETFLIX_ROOT) == (
            "https://explore.jobs.netflix.net/careers/job/790319635726?microsite=netflix.com"
        )

    def test_markdown_metacharacters_escaped(self):
        out = render.render_search_results(_positions(), employer="Netflix", board_root=_NETFLIX_ROOT)
        assert "Technical Director PaFX \\(Houdini\\) - Netflix Animation Studios" in out

    def test_title_markup_is_escaped(self):
        # A hostile title: markdown in a posting must not become a live link.
        out = render.render_search_results(
            [{"name": "[Apply here](https://evil.example) *now*"}],
            employer="Netflix",
            board_root=_NETFLIX_ROOT,
        )
        assert "\\[Apply here\\]\\(https://evil.example\\) \\*now\\*" in out


def _engineer_listing() -> dict:
    """Netflix's ten "engineer" postings, as its board page fetched them on 2026-12-10."""
    capture = json.loads((_FIXTURES.parent / "discovery" / "netflix_careers_engineer.json").read_text(encoding="utf-8"))
    body = next(e["body"] for e in capture["exchanges"] if e["order"] == 13)
    return {p["id"]: api._normalize_classic(p) for p in json.loads(body)["positions"]}


def _rendered(position: dict) -> str:
    return render.render_search_results([position], employer="Netflix", board_root=_NETFLIX_ROOT)


class TestWorkType:
    """`workLocationOption` on the classic generation can contradict the location.

    Netflix's board writes "onsite" on postings whose own location reads
    "Canada - Remote" or "Remote, United States", next to postings it does mark
    "remote_local". Work mode is a hard screen, so a field that contradicts the
    location is worse than an absent one.
    """

    def test_a_remote_location_overrides_a_contradicting_onsite(self):
        position = api._normalize_classic(_CLASSIC[_REMOTE])
        assert position["workLocationOption"] == "onsite"
        assert position["locations"] == ["Canada - Remote"]
        assert (
            "- **Work type**: remote (from the posting's location; this board's work-type field is unreliable)"
        ) in _rendered(position)

    def test_a_genuine_onsite_posting_is_untouched(self):
        position = api._normalize_classic(_CLASSIC[_HOUDINI])
        assert position["locations"] == ["Vancouver, Canada"]
        assert "- **Work type**: onsite\n" in _rendered(position)

    def test_a_populated_remote_field_is_kept_as_the_board_wrote_it(self):
        # "Machine Learning Scientist 5 - Bidding & Pacing", "Remote, United States".
        position = _engineer_listing()[790319479902]
        assert position["workLocationOption"] == "remote_local"
        assert position["locations"] == ["Remote, United States"]
        # `_clean` escapes the underscore for markdown; the value is untouched.
        assert "- **Work type**: remote\\_local\n" in _rendered(position)

    def test_an_absent_field_with_a_remote_location_still_reports_remote(self):
        assert render._work_type({}, "Remote, United States").startswith("remote")

    def test_an_absent_field_with_no_signal_stays_absent(self):
        assert render._work_type({}, "Vancouver, Canada") == ""

    def test_the_word_must_stand_alone(self):
        # "Remotely" or a street called "Remote Park" should not trigger it.
        assert render._work_type({"workLocationOption": "onsite"}, "Remoteness Rd") == "onsite"


def test_location_hint_counts_what_it_left_out():
    from fetchaller.eightfold.search import _location_hint

    facets = {"locations": [[f"City {n}", 1] for n in range(15)]}
    hint = _location_hint(facets)
    assert hint.startswith("City 0, City 1") and "City 11" in hint and "City 12" not in hint
    assert hint.endswith(", +3 more")
