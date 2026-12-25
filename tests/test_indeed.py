"""ca.indeed.com client: parsing, page identity, and boundary validation.

Every Indeed answer here is a real response recorded on 2026-12-10 (fixtures/indeed/),
trimmed to the parts the parsers read: a search for nurses in Toronto (15 cards of
965), its second page (the sign-in wall), a search that matched nothing, two
postings, and the 404 for a key that does not exist. Indeed's visitor tracking keys
and the visitor's IP-derived country and city are scrubbed, as is the serving
datacentre label in the postings' ``jobResultTrackingKey`` ("5-scrubbed-3-...").

Recorded on 2026-12-24: the JSON the results page opens a posting with, for a live
posting and an expired one, cut to the fields the parser reads, and the HTTP 401
sign-in page Indeed now answers a posting page with (its request ids scrubbed). The
404 for an unknown key is the same "Not found" page at both addresses.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import wafer

from fetchaller import server
from fetchaller.indeed import api, render, search
from fetchaller.indeed.url import extract_indeed_job_key
from fetchaller.tools.fetch import fetch_url
from tests.test_fetch_integration import _PATCH_SSRF

FIXTURES = Path(__file__).parent / "fixtures" / "indeed"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


SEARCH = _fixture("search_nurse_toronto.html")
SIGN_IN_WALL = _fixture("search_nurse_toronto_start10.html")
NO_RESULTS = _fixture("search_zzqxjvqq.html")
POSTING_HOURLY = _fixture("viewjob_5251771128bda164.html")
POSTING = _fixture("viewjob_d1fedee2cc5aaf65.html")
NOT_FOUND = _fixture("viewjob_0000000000000000_404.html")
EMBEDDED = _fixture("embedded_d1fedee2cc5aaf65.json")
EMBEDDED_EXPIRED = _fixture("embedded_d6e7885e8f3efead_expired.json")
LOGIN = _fixture("viewjob_login_401.html")


def _data_url(key: str) -> str:
    return f"https://ca.indeed.com/viewjob?viewtype=embedded&jk={key}&spa=1"


RECORDED = {
    "https://ca.indeed.com/jobs?q=nurse&l=Toronto": (200, SEARCH),
    _data_url("d1fedee2cc5aaf65"): (200, EMBEDDED),
    _data_url("d6e7885e8f3efead"): (200, EMBEDDED_EXPIRED),
    _data_url("0000000000000000"): (404, NOT_FOUND),
}


class Replay:
    """A session answering each request with Indeed's recorded answer to it, and nothing else."""

    def __init__(self, answers=None):
        self.answers = RECORDED if answers is None else answers
        self.urls: list[str] = []

    async def get(self, url, **kwargs):
        self.urls.append(url)
        if url not in self.answers:
            raise AssertionError(f"no recorded answer for {url}")
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        status, text = answer
        return SimpleNamespace(status_code=status, text=text)


def _on(monkeypatch, session):
    async def replayed(*_args, **_kwargs):
        return session

    monkeypatch.setattr(api, "_get_session", replayed)
    return session


class _Counted(str):
    """A hostile body that counts the characters the parser's scans of it cover.

    These parsers walk with ``str.find`` and index the body character by
    character. A walk that restarts per opener covers the body once per
    opener, so the count tells a linear scan from a quadratic one without a clock.
    Only ``str`` methods and slicing are counted: a regex scanning the body does
    its work unseen, so a lazy regex brought back would pass.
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


def _card(key: str) -> dict:
    """One job card as the recorded search page carries it."""
    blob = json.loads(SEARCH[SEARCH.index("{", SEARCH.index("mosaic-provider-jobcards")):].rstrip().rstrip(";"))
    cards = blob["metaData"]["mosaicProviderJobCardsModel"]["results"]
    return next(card for card in cards if card["jobkey"] == key)


class TestSearchPage:
    def test_cards_and_the_boards_count(self):
        jobs, total = api.parse_search(SEARCH)
        assert total == 965 and len(jobs) == 15
        assert jobs[3] == {
            "job_key": "b3742dbddcbeb0cf",
            "title": "Clinical Nurse Educator",
            "employer": "Spectrum Health Care",
            "location": "Toronto, ON M4W 1A8",
            "salary": "$85,000 - $95,000 annually",
            "posted": "30+ days ago",
            "url": "https://ca.indeed.com/viewjob?jk=b3742dbddcbeb0cf",
        }


class TestUnrecognisedPage:
    """A 200 that is not a search page must not read as 'no jobs matched'."""

    @pytest.mark.parametrize("body", [SIGN_IN_WALL, ""], ids=["sign-in wall", "empty"])
    def test_a_page_without_the_container_raises(self, body):
        # The sign-in wall (every offset past the first page) and an empty
        # answer arrive as HTTP 200 and used to parse to jobs=[]/total=0 — a
        # confident wrong answer about a search that never ran.
        with pytest.raises(api.IndeedUnrecognisedPageError):
            api.parse_search(body)

    def test_a_genuinely_empty_result_set_is_not_an_error(self):
        # A search that matches nothing carries no job-card container at all:
        # Indeed renders "did not match any jobs" and counts 0.
        assert "mosaic-provider-jobcards" not in NO_RESULTS
        assert api.parse_search(NO_RESULTS) == ([], 0)

    def test_a_positive_total_with_a_malformed_container_is_not_empty(self):
        body = (
            '<html>mosaic-provider-jobcards "totalJobCount":12 '
            'window.mosaic.providerData["mosaic-provider-jobcards"] = {broken</html>'
        )
        with pytest.raises(api.IndeedUnrecognisedPageError):
            api.parse_search(body)


class TestSearchFlow:
    async def test_probe_failure_keeps_the_successful_primary_results(self, monkeypatch):
        # The comparison read without the location meets a challenge; the
        # located results already in hand must survive it.
        probe = wafer.ChallengeDetected("cloudflare", "https://ca.indeed.com/jobs?q=nurse", 403)
        session = _on(monkeypatch, Replay({**RECORDED, "https://ca.indeed.com/jobs?q=nurse": probe}))

        result = await search.search_indeed(title="nurse", location="Toronto", strict_title=False)

        assert session.urls == ["https://ca.indeed.com/jobs?q=nurse&l=Toronto", "https://ca.indeed.com/jobs?q=nurse"]
        assert "error" not in result
        assert "Registered Practical Nurse, Surgical Oncology" in result["content"]
        assert "could not be independently verified" in result["content"]


class TestSalaryBand:
    def test_missing_unit_does_not_double_space(self):
        out = render._band(
            {"salary_min": 19, "salary_max": 23, "salary_unit": None, "currency": "CAD"}
        )
        assert out == "$19 - $23 CAD"
        assert "  " not in out

    def test_no_salary_is_empty(self):
        assert render._band({}) == ""

    def test_negative_missing_endpoint_is_not_rendered_as_pay(self):
        # Indeed's "From $80,000 a year" and "From $36 an hour" cards carry max -1.
        assert _card("745d44974050d48c")["extractedSalary"]["max"] == -1
        assert api._salary(_card("745d44974050d48c")) == "$80,000 annually"
        assert api._salary(_card("89695ca85e9065f9")) == "$36 hourly"

    def test_malformed_numeric_endpoint_falls_back_to_the_snippet(self):
        assert api._salary(
            {
                "extractedSalary": {"min": "35", "max": float("nan")},
                "salarySnippet": {"text": "$35 hourly"},
            }
        ) == "$35 hourly"

    def test_hourly_pay_keeps_its_cents(self):
        # The card and the posting both say $37.40–$38.64 an hour; rounded to
        # whole dollars it read "$37 - $39", a ceiling the employer never set.
        assert api._salary(_card("5251771128bda164")) == "$37.40 - $38.64 hourly"
        job = api.parse_job(POSTING_HOURLY)
        assert render._band(job) == "$37.40 - $38.64 hourly CAD"

    @pytest.mark.parametrize("value", [-1, 0, True, "74000", None, float("nan"), float("inf")])
    def test_missing_or_malformed_pay_is_not_pay(self, value):
        assert api._pay_amount(value) is None


class TestBooleanBoundary:
    """Schema-declared booleans are validated by TYPE, not truthiness."""

    @pytest.mark.parametrize("value", ["false", "true", 0, 1, [], None])
    def test_non_booleans_are_rejected(self, value):
        # "false" is Python-truthy: before this, writing it turned the filter ON.
        error = server._validate_tool_arguments(
            "search_indeed", {"title": "x", "strict_title": value}
        )
        assert error and "must be a boolean" in error

    @pytest.mark.parametrize("value", [True, False])
    def test_real_booleans_pass(self, value):
        assert (
            server._validate_tool_arguments(
                "search_indeed", {"title": "x", "strict_title": value}
            )
            is None
        )

    def test_every_schema_boolean_is_covered(self):
        # The set is derived from the schemas; if a tool adds a boolean and this
        # drifts, the guarantee silently stops applying to it.
        assert {"strict_title", "strict_location", "raw", "remote_only"} <= server._BOOLEAN_ARGS


class TestHostileInput:
    """Parsers run over remote bodies up to 16MB, synchronously.

    Measured before the fixes: 20,000 unterminated openers cost 35s of
    synchronous CPU, blocking the event loop for every concurrent MCP request.
    A lazy `(.*?)</script>` rescanned the body per candidate; these counted
    checks guard the ``str.find`` walks that replaced it, not a regex.
    """

    @pytest.mark.parametrize(
        ("label", "body"),
        [
            ("ld+json openers", '<script type="application/ld+json">' * 20000),
            ("ld+json pairs", '<script type="application/ld+json">x</script>' * 20000),
        ],
    )
    def test_unterminated_openers_scan_linearly(self, label, body):
        body = _Counted(body)
        assert api.parse_job(body) is None
        assert body.covered <= 3 * len(body), label

    def test_unterminated_mosaic_assignments_scan_linearly(self):
        body = _Counted('window.mosaic.providerData["mosaic-provider-jobcards"] = {' * 2_000)
        assert api.parse_search(body) == ([], 0)
        assert body.covered <= 3 * len(body)

    def test_unterminated_tags_scan_linearly(self):
        body = _Counted("<" * 20_000)
        assert api._plain(body) == "<" * 20_000
        assert body.covered <= 3 * len(body)

    def test_unterminated_root_props_scan_linearly(self):
        body = _Counted("<script>window._rootProps = {" + '"a":"' * 200_000)
        assert api.parse_job(body) is None
        assert body.covered <= 3 * len(body)

    @pytest.mark.parametrize(
        "key",
        ["x) [click](javascript:alert(1))", "a" * 500, "../../etc/passwd", "a b", ""],
    )
    def test_a_hostile_jobkey_never_becomes_a_url(self, key):
        # jobkey is remote JSON and is interpolated into a markdown link.
        card = json.dumps({"jobkey": key, "title": "T", "company": "C"})
        body = (
            "mosaic-provider-jobcards\n"
            'window.mosaic.providerData["mosaic-provider-jobcards"] = '
            '{"metaData":{"mosaicProviderJobCardsModel":{"results":['
            + card
            + "]}}};\n"
        )
        jobs, _ = api.parse_search(body)
        assert jobs == [], f"hostile key accepted: {key!r}"

    def test_plain_description_cannot_create_an_active_markdown_link(self):
        out = render.render_job(
            {
                "title": "Example",
                "description": "Apply [here](javascript:alert(1))",
            }
        )

        assert "[here](javascript:" not in out
        assert r"\[here\]\(javascript:alert\(1\)\)" in out

    def test_a_long_description_says_it_was_cut(self):
        # The parser also cut at 20,000, silently, so the render's own cut
        # (the one that says so) never fired.
        posting = {"@type": "JobPosting", "title": "T", "description": "word " * 6000}
        body = f'<script type="application/ld+json">{json.dumps(posting)}</script>'

        out = render.render_job(api.parse_job(body))

        assert out.endswith(" word … (cut: 10,000 more characters)")


class TestPostingPageData:
    """/viewjob carries no JSON-LD: the posting comes from window._rootProps.preloadedVJData."""

    def test_live_shape_parses(self):
        assert "application/ld+json" not in POSTING
        job = api.parse_job(POSTING)

        assert job["title"] == "Software Engineer I (entry level)"
        assert job["employer"] == "Identity Digital"
        assert job["location"] == "Toronto, ON M2N 6L4"
        assert job["employment_type"] == "Full-time"
        assert job["posted"] == "30+ days ago"
        assert (job["salary_min"], job["salary_max"], job["salary_unit"], job["currency"]) == (74000, 95000, "YEAR", "CAD")
        assert job["description"].startswith("Summary / Objective As a Software Engineer I, you will contribute")
        assert job["valid_through"] == ""
        assert job["expired"] is False

    def test_rendered_without_inventing_an_expiry(self):
        job = api.parse_job(POSTING)
        job["url"] = "https://ca.indeed.com/viewjob?jk=d1fedee2cc5aaf65"

        rendered = render.render_job(job)

        assert "- **Salary:** $74,000 - $95,000 annually CAD" in rendered
        assert "- **Posted:** 30+ days ago" in rendered
        assert "valid through" not in rendered.lower()
        assert "expired" not in rendered.lower()

    def test_page_without_a_posting_is_none(self):
        assert api.parse_job(NOT_FOUND) is None
        assert api.parse_job(SIGN_IN_WALL) is None


class TestGetJob:
    async def test_a_posting_is_read_from_its_json(self, monkeypatch):
        session = _on(monkeypatch, Replay())
        content = (await search.get_indeed_job("d1fedee2cc5aaf65"))["content"]
        assert content.startswith("# Software Engineer I \\(entry level\\)")
        assert "- **Salary:** $74,000 - $95,000 annually CAD" in content
        assert "- **URL:** https://ca.indeed.com/viewjob?jk=d1fedee2cc5aaf65" in content
        assert session.urls == [_data_url("d1fedee2cc5aaf65")]

    async def test_an_expired_posting_is_marked(self, monkeypatch):
        _on(monkeypatch, Replay())
        content = (await search.get_indeed_job("d6e7885e8f3efead"))["content"]
        assert content.startswith("# AD HEOR")
        assert "Indeed marks this posting expired" in content

    async def test_an_unknown_key_is_not_found_rather_than_declined(self, monkeypatch):
        session = _on(monkeypatch, Replay())
        error = (await search.get_indeed_job("0000000000000000"))["error"]
        assert "may have been removed" in error
        assert "declined" not in error
        assert session.urls == [_data_url("0000000000000000")]

    async def test_a_refused_json_read_falls_back_to_the_posting_page(self, monkeypatch):
        session = _on(monkeypatch, Replay({
            _data_url("d1fedee2cc5aaf65"): (401, LOGIN),
            "https://ca.indeed.com/viewjob?jk=d1fedee2cc5aaf65": (200, POSTING),
        }))
        content = (await search.get_indeed_job("d1fedee2cc5aaf65"))["content"]
        assert content.startswith("# Software Engineer I")
        assert session.urls == [_data_url("d1fedee2cc5aaf65"), "https://ca.indeed.com/viewjob?jk=d1fedee2cc5aaf65"]

    async def test_when_both_are_refused_the_error_says_what_each_answered(self, monkeypatch):
        challenge = wafer.ChallengeDetected("cloudflare", _data_url("d1fedee2cc5aaf65"), 403)
        _on(monkeypatch, Replay({
            _data_url("d1fedee2cc5aaf65"): challenge,
            "https://ca.indeed.com/viewjob?jk=d1fedee2cc5aaf65": (401, LOGIN),
        }))
        error = (await search.get_indeed_job("d1fedee2cc5aaf65"))["error"]
        assert "cloudflare" in error and "401" in error
        assert "may have been removed" not in error

    @pytest.mark.parametrize("host", ["ca.indeed.com", "www.indeed.com"])
    async def test_fetch_reads_a_posting_link(self, monkeypatch, host):
        """fetch returned the sign-in page's HTTP 401 for the link this tool prints."""
        session = _on(monkeypatch, Replay())
        with _PATCH_SSRF:
            result = await fetch_url(f"https://{host}/viewjob?jk=d1fedee2cc5aaf65&from=serp", max_tokens=10_000)
        assert result["content"].startswith("# Software Engineer I")
        assert session.urls == [_data_url("d1fedee2cc5aaf65")]

    async def test_fetch_keeps_the_first_answer_when_the_page_runs_out_of_time(self, monkeypatch, virtual_clock):
        """fetch's own timer went off first, and "timed out" replaced what Indeed had answered."""
        class SilentPage(Replay):
            async def get(self, url, **kwargs):
                if url not in self.answers:
                    await asyncio.sleep(3600)
                return await super().get(url, **kwargs)

        _on(monkeypatch, SilentPage({_data_url("d1fedee2cc5aaf65"): (401, LOGIN)}))
        with _PATCH_SSRF:
            result = await fetch_url("https://ca.indeed.com/viewjob?jk=d1fedee2cc5aaf65", timeout=20)
        assert "Indeed returned 401" in result["error"]

    @pytest.mark.parametrize("url", [
        "https://ca.indeed.com/jobs?q=nurse&l=Toronto&vjk=d1fedee2cc5aaf65",
        "https://ca.indeed.com/viewjob",
        "https://indeed.com.evil.example/viewjob?jk=d1fedee2cc5aaf65",
        "https://notindeed.com/viewjob?jk=d1fedee2cc5aaf65",
    ])
    def test_other_addresses_are_no_posting_link(self, url):
        assert extract_indeed_job_key(url) is None
