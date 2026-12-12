"""metacareers.com URL detection, SSR extraction, and search-input shaping.

Two behaviours are pinned here because getting them wrong fails silently
rather than loudly: the office name must be the *display* name (Meta answers
an unrecognised office with the unfiltered board, not an error), and the
persisted-query ids must stay discoverable rather than hardcoded. Meta's
answers are real ones recorded on 2026-12-10 (``tests/fixtures/meta_careers/``
and the discovery capture of its board).
"""

import json
from pathlib import Path

from fetchaller.meta_careers import api, search, url

_FIXTURES = Path(__file__).parent / "fixtures"
_JOB_ID = "1409421377908491"
_PAGE = (_FIXTURES / "meta_careers" / f"job_details_{_JOB_ID}.html").read_text(encoding="utf-8")


def _results_body() -> str:
    """The board's own search answer, as its page fetched it (CareersJobSearchResultsDataQuery)."""
    capture = json.loads((_FIXTURES / "discovery" / "meta_jobs_engineer.json").read_text(encoding="utf-8"))
    return next(e["body"] for e in capture["exchanges"] if e["order"] == 11)


class _Resp:
    def __init__(self, status: int, text: str = ""):
        self.status_code = status
        self.text = text


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestUrlDetection:
    def test_job(self):
        u = "https://www.metacareers.com/jobs/733224206480023/"
        assert url.is_meta_job_url(u)
        assert url.extract_meta_job_id(u) == "733224206480023"

    def test_job_without_trailing_slash(self):
        assert url.extract_meta_job_id("https://www.metacareers.com/jobs/733224206480023") == (
            "733224206480023"
        )

    def test_apex_host(self):
        assert url.is_meta_job_url("https://metacareers.com/jobs/733224206480023/")

    def test_index(self):
        assert url.is_meta_jobs_index_url("https://www.metacareers.com/jobs")
        assert url.is_meta_jobs_index_url("https://www.metacareers.com/jobsearch/")
        assert not url.is_meta_job_url("https://www.metacareers.com/jobs")

    def test_other_host_rejected(self):
        assert not url.is_meta_job_url("https://www.facebook.com/jobs/123456789")


# ---------------------------------------------------------------------------
# Search input
# ---------------------------------------------------------------------------


class TestBuildSearchInput:
    def test_carries_every_key_the_board_sends(self):
        payload = api.build_search_input(query="engineer", offices=["Vancouver, Canada"])
        assert payload["q"] == "engineer"
        assert payload["offices"] == ["Vancouver, Canada"]
        # Meta's client always sends the full key set; omitting keys changes
        # the persisted query's shape.
        for key in (
            "divisions",
            "roles",
            "leadership_levels",
            "saved_jobs",
            "saved_searches",
            "sub_teams",
            "teams",
            "is_leadership",
            "is_remote_only",
            "sort_by_new",
            "results_per_page",
        ):
            assert key in payload

    def test_defaults_are_empty_not_missing(self):
        payload = api.build_search_input()
        assert payload["q"] == ""
        assert payload["offices"] == []
        assert payload["is_remote_only"] is False


# ---------------------------------------------------------------------------
# Embedded JSON extraction
# ---------------------------------------------------------------------------


class TestExtractJsonObject:
    def _internal(self) -> dict | None:
        marker = _PAGE.index(api._JOB_DESCRIPTION_KEY)
        return api._extract_json_object(_PAGE, _PAGE.index("{", marker + len(api._JOB_DESCRIPTION_KEY)))

    def test_reads_one_balanced_object(self):
        internal = self._internal()
        assert internal["id"] == _JOB_ID
        assert internal["title"] == "Software Engineer, Machine Learning"
        assert internal["locations"] == ["Bellevue, WA"]

    def test_braces_and_quotes_inside_strings_do_not_confuse_it(self):
        # The description is itself JSON in a string: '{"__html":"..."}',
        # with escaped quotes inside it, and the object still closes where it should.
        internal = self._internal()
        assert internal["description"].startswith('{"__html":')
        assert '\\"' in _PAGE[_PAGE.index(api._JOB_DESCRIPTION_KEY):]
        assert internal["departments"] == ["Software Engineering"]
        assert internal["internal_departments"] == ["Machine Learning"]

    def test_unbalanced_returns_none(self):
        assert api._extract_json_object('{"a": 1', 0) is None


class TestDocIdDiscovery:
    def test_known_ids_exist_as_a_starting_guess(self):
        # These are a starting point only — a miss triggers rediscovery — but
        # every operation the client uses must have one.
        for operation in (api.SEARCH_OPERATION, api.FILTERS_OPERATION, api.LOCATIONS_OPERATION):
            assert api._KNOWN_DOC_IDS[operation].isdigit()


class TestJobPostingJsonLd:
    """Meta publishes schema.org JobPosting on posting pages for search engines.

    That surface is far less build-coupled than the internal
    xcp_requisition_job_description blob, so it is preferred for the standard
    fields; the internal object still supplies teams and compensation.
    """

    def test_extracts_the_jobposting_object(self):
        posting = api._parse_job_posting_ld(_PAGE)
        assert posting["title"] == "Software Engineer, Machine Learning"
        assert posting["datePosted"]

    def test_malformed_ld_is_skipped_not_fatal(self):
        # A malformed block ahead of the real posting page's own JSON-LD.
        html = '<script type="application/ld+json">{not json}</script>' + _PAGE
        assert api._parse_job_posting_ld(html)["title"] == "Software Engineer, Machine Learning"

    def test_absent_returns_none(self):
        assert api._parse_job_posting_ld("<html><body>nothing</body></html>") is None


class TestLocationsFromLd:
    def test_builds_readable_locations(self):
        assert api._locations_from_ld(api._parse_job_posting_ld(_PAGE)) == ["Bellevue, Washington, US"]

    def test_missing_returns_empty(self):
        assert api._locations_from_ld({}) == []


class TestJobDetail:
    async def test_compensation_reads_as_a_pay_range(self, monkeypatch):
        # `public_compensation` is a list of objects; it was printed as their repr.
        class Session:
            async def get(self, target, headers=None):
                assert target == f"{api.SITE}/profile/job_details/{_JOB_ID}/", target
                return _Resp(200, _PAGE)

        async def get_session(_solver=None):
            return Session()

        monkeypatch.setattr(api, "_get_session", get_session)
        out = (await search.get_meta_job(_JOB_ID))["content"]
        assert "# Software Engineer, Machine Learning" in out
        assert "- **Location**: Bellevue, WA" in out
        assert "- **Team**: Software Engineering" in out
        assert "- **Compensation**: $215,084/year to $250,250/year + bonus + equity" in out
        assert "{'" not in out
        assert f"**Source**: https://www.metacareers.com/jobs/{_JOB_ID}/" in out


class TestRateLimitHandling:
    """Being throttled must never trigger a bundle scan.

    Meta answers a throttled search with ``HTTP 200`` and an ``errors`` list.
    That reads like a rotated ``doc_id`` unless the error is read — and
    rediscovery fetches the board page *and walks every JS bundle*, so answering
    "slow down" with a bundle scan turns one throttle into a lasting one.
    """

    def test_a_healthy_payload_is_not_a_rate_limit(self):
        payload = api._parse_graphql(_results_body())
        assert len(payload["data"]["job_search_with_featured_jobs_v2"]["all_jobs"]) == 1162
        assert not api._rate_limited(payload)

    def test_malformed_payloads_do_not_raise(self):
        for value in (None, [], "text", {"errors": "nope"}, {"errors": [None]}):
            assert api._rate_limited(value) is False

    async def test_an_unknown_doc_id_rediscovers_instead_of_backing_off(self, monkeypatch):
        # Meta's answer to a doc_id it does not know (recorded 2026-12-10): 404, empty body.
        deferred: list[float] = []
        monkeypatch.setattr(api.meta_careers_limiter, "defer", deferred.append)
        monkeypatch.setattr(api, "_lsd_cache", "lsd-token-value")
        rediscovered: list[str] = []

        async def discover(_session, operation):
            rediscovered.append(operation)
            return None

        monkeypatch.setattr(api, "discover_doc_id", discover)

        class Session:
            async def post(self, *_a, **_k):
                return _Resp(404)

        assert await api.graphql(Session(), api.SEARCH_OPERATION, {"search_input": {}}) is None
        assert rediscovered == [api.SEARCH_OPERATION]
        assert deferred == []
