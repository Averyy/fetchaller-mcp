"""Teamtailor career sites: detection, the two-feed board read, and posting pages.

Every site answer here is a real capture from 2026-12-10, in
``tests/fixtures/teamtailor/``: Wagepoint (``wagepoint.teamtailor.com``, salary
bands, a fully remote posting whose JSON-LD carries a Calgary office address,
an empty ``fr-CA`` board), Oatly on its own domain (``careers.oatly.com``:
board page, feeds and two postings), SATS filtered to ``department=Gym`` (four
pages of each feed), Uniflex unfiltered (193 postings over two JSON pages) and
Deepki (a monthly salary). The feeds are trimmed only: each posting's
description is removed, since the board never reads it.
"""

import json
from pathlib import Path
from urllib.parse import urlparse

import pytest

from fetchaller.content import teamtailor as tt
from fetchaller.content.html_preflight import inspect_html_preflight
from fetchaller.tools.fetch import _fetch_url_impl

FIXTURES = Path(__file__).parent / "fixtures" / "teamtailor"

_CONTENT_TYPES = {
    ".json": "application/feed+json; charset=utf-8",
    ".rss": "application/rss+xml; charset=utf-8",
    ".html": "text/html; charset=utf-8",
}


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _feed_items(name: str) -> list[dict]:
    return json.loads(_fixture(name))["items"]


def _item(name: str, numeric_id: str) -> dict:
    return next(i for i in _feed_items(name) if i["_jobposting"]["identifier"]["value"] == numeric_id)


class _Recorded:
    """A recorded answer: the captured body, or a status alone."""

    def __init__(self, url, status=200, name=None):
        self.url = url
        self.status_code = status
        self.content = _fixture(name) if name else b""
        self.text = self.content.decode("utf-8")
        suffix = Path(name).suffix if name else ""
        self.headers = {"content-type": _CONTENT_TYPES.get(suffix, "text/plain")}

    def json(self):
        return json.loads(self.text)


class _Replay:
    """Answers each URL with its recording; any URL not recorded fails the test."""

    def __init__(self, routes: dict[str, tuple[int, str | None]]):
        self.routes = routes
        self.seen: list[str] = []

    async def get(self, url, **kwargs):
        self.seen.append(url)
        assert url in self.routes, f"unexpected request {url}"
        status, name = self.routes[url]
        return _Recorded(url, status, name)


OATLY_FEEDS = {
    "https://careers.oatly.com/jobs.json": (200, "oatly_jobs.json"),
    "https://careers.oatly.com/jobs.rss": (200, "oatly_jobs.rss"),
}
WAGEPOINT_FEEDS = {
    "https://wagepoint.teamtailor.com/jobs.json": (200, "wagepoint_jobs.json"),
    "https://wagepoint.teamtailor.com/jobs.rss": (200, "wagepoint_jobs.rss"),
}
UNIFLEX_JSON_P1 = "https://uniflex.teamtailor.com/jobs.json"
UNIFLEX_JSON_P2 = "https://uniflex.teamtailor.com/jobs.json?page=2&per_page=100"
UNIFLEX_RSS = "https://uniflex.teamtailor.com/jobs.rss?per_page=193"


@pytest.fixture
def inline_rss(monkeypatch):
    """Parse RSS in-process; the isolation itself is covered by the pipeline test."""

    async def _inline(function, *args, timeout=20.0):
        return function(*args)

    monkeypatch.setattr(tt, "run_isolated", _inline)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


class TestDetection:
    @pytest.mark.parametrize("url", [
        "https://wagepoint.teamtailor.com/jobs",
        "https://wagepoint.teamtailor.com/jobs/",
        "https://wagepoint.teamtailor.com/fr-CA/jobs",
        "https://meteor-1691488970.na.teamtailor.com/jobs",
        "https://career.teamtailor.com/jobs",  # Teamtailor's own board is a tenant
        "https://sats.teamtailor.com/jobs?department=Gym",
    ])
    def test_board_on_a_teamtailor_host(self, url):
        assert tt.is_teamtailor_board_url(url)
        assert tt.teamtailor_job_id(url) is None

    @pytest.mark.parametrize("url", [
        "https://www.teamtailor.com/jobs",
        "https://app.teamtailor.com/jobs",
        "https://careers.oatly.com/jobs",  # custom domain: only the page can tell
        "https://wagepoint.teamtailor.com/",
        "https://wagepoint.teamtailor.com/jobs/8384421-staff-ux-designer",
        "https://wagepoint.teamtailor.com/departments/product",
        "https://teamtailor.com.evil.example/jobs",
        "ftp://wagepoint.teamtailor.com/jobs",
    ])
    def test_not_a_board_url(self, url):
        assert not tt.is_teamtailor_board_url(url)

    def test_custom_domain_board_path_is_recognised_for_the_page_check(self):
        assert tt.is_teamtailor_board_path("https://careers.oatly.com/jobs")
        assert tt.is_teamtailor_board_path("https://careers.oatly.com/en-GB/jobs/")
        assert not tt.is_teamtailor_board_path("https://careers.oatly.com/jobs/8427035-lab")

    @pytest.mark.parametrize("url,expected", [
        ("https://careers.oatly.com/jobs/8427035-laboratory-technician-at-oatly", "8427035"),
        ("https://careers.oatly.com/jobs/8427035", "8427035"),
        ("https://wagepoint.teamtailor.com/fr-CA/jobs/8384421-staff-ux-designer", "8384421"),
        ("https://careers.oatly.com/jobs/abc", None),
        ("https://careers.oatly.com/jobs/8427035-x/apply", None),
    ])
    def test_job_id(self, url, expected):
        assert tt.teamtailor_job_id(url) == expected

    def test_page_markers(self):
        # Oatly's board and a posting on its own domain are career-site pages.
        assert tt.is_teamtailor_html(_fixture("oatly_jobs.html").decode())
        assert tt.is_teamtailor_html(_fixture("oatly_job_8779585.html").decode())
        # Another company's careers page (EarthDaily, JazzHR links) is not.
        other = (Path(__file__).parent / "fixtures" / "jazzhr" / "earthdaily_job_openings.html").read_text()
        assert not tt.is_teamtailor_html(other)


class TestParams:
    def test_filters_are_forwarded_and_named(self):
        got = tt._classify_params(
            "https://careers.oatly.com/jobs?department=People&split_view=true&query=&location="
            "&foo=bar&page=3&country=United%20States"
        )
        assert got["forward"] == [("department", "People"), ("foo", "bar"), ("country", "United States")]
        assert got["applied"] == [("department", "People"), ("country", "United States")]
        assert got["unknown"] == [("foo", "bar")]
        assert got["paging"] == [("page", "3")]


# ---------------------------------------------------------------------------
# Salary
# ---------------------------------------------------------------------------


class TestSalary:
    def test_yearly_range_with_currency(self):
        # Wagepoint sends the bounds as strings.
        base = _item("wagepoint_jobs.json", "8784961")["_jobposting"]["baseSalary"]
        assert base["value"]["minValue"] == "95000"
        assert tt.format_salary(base) == "CAD 95,000–120,000 / year"

    def test_monthly_range(self):
        base = _item("deepki_jobs.json", "8571154")["_jobposting"]["baseSalary"]
        assert tt.format_salary(base) == "EUR 1,200–1,400 / month"

    def test_absent(self):
        posting = _item("oatly_jobs.json", "8779585")["_jobposting"]
        assert "baseSalary" not in posting
        assert tt.format_salary(posting.get("baseSalary")) is None


# ---------------------------------------------------------------------------
# RSS
# ---------------------------------------------------------------------------


class TestRss:
    def test_fields_the_json_feed_lacks(self):
        got = tt.parse_teamtailor_rss(_fixture("oatly_jobs.rss"))
        json_ids = [i["id"] for i in _feed_items("oatly_jobs.json")]
        assert {g["guid"] for g in got} == set(json_ids)  # joined on the posting UUID
        first = next(g for g in got if g["link"].endswith("/8779585-global-equity-and-ltip-manager-at-oatly"))
        assert first["locations"] == ["Malmö HQ"]
        assert first["remoteStatus"] == "onsite"
        assert first["department"] == "People"
        assert first["role"] == "Total Reward"

    def test_every_location_of_a_posting_is_kept(self):
        got = tt.parse_teamtailor_rss(_fixture("sats_gym_jobs_p1.rss"))
        multi = [g for g in got if len(g["locations"]) > 1]
        assert multi
        assert ["SATS Aquarama", "SATS Vågsbygd"] in [g["locations"] for g in multi]

    def test_pasted_narrow_space_is_collapsed(self):
        # Wagepoint's role field carries a U+202F between two words of the
        # title it repeats; read raw, the role looks like a different job.
        raw = _fixture("wagepoint_jobs.rss").decode()
        assert "Software Development Engineer - Mobile" in raw
        got = tt.parse_teamtailor_rss(_fixture("wagepoint_jobs.rss"))
        roles = {g["role"] for g in got}
        assert "Software Development Engineer - Mobile" in roles
        assert not any(" " in r for r in roles)

    def test_not_a_feed(self):
        assert tt.parse_teamtailor_rss(_fixture("oatly_jobs.html")) is None
        assert tt.parse_teamtailor_rss(b"not xml") is None


# ---------------------------------------------------------------------------
# Board fetch: paging modes
# ---------------------------------------------------------------------------


class TestBoardFetch:
    async def test_unfiltered_follows_next_url_and_sizes_rss_to_json(self, inline_rss):
        session = _Replay({
            UNIFLEX_JSON_P1: (200, "uniflex_jobs_p1.json"),
            UNIFLEX_JSON_P2: (200, "uniflex_jobs_p2.json"),
            # RSS stops at 100 by default and ignores page; per_page past 100 works.
            UNIFLEX_RSS: (200, "uniflex_jobs_per_page_193.rss"),
        })
        board = await tt.fetch_teamtailor_board("https://uniflex.teamtailor.com/jobs", session)

        assert len(board["items"]) == 193
        assert len(board["rss"]) == 193
        assert (board["json_pages"], board["rss_pages"]) == (2, 1)
        assert board["json_stop"] is None and board["rss_stop"] is None
        assert session.seen == [UNIFLEX_JSON_P1, UNIFLEX_JSON_P2, UNIFLEX_RSS]

    async def test_filtered_walks_page_n_because_next_url_never_comes(self, inline_rss):
        base = "https://sats.teamtailor.com"
        routes = {}
        for page in range(1, 5):
            suffix = "" if page == 1 else f"&page={page}"
            routes[f"{base}/jobs.json?department=Gym{suffix}"] = (200, f"sats_gym_jobs_p{page}.json")
            routes[f"{base}/jobs.rss?department=Gym{suffix}"] = (200, f"sats_gym_jobs_p{page}.rss")
        session = _Replay(routes)

        board = await tt.fetch_teamtailor_board(f"{base}/jobs?department=Gym&split_view=true&query=", session)

        assert len(board["items"]) == 61
        assert len(board["rss"]) == 61
        # 20 + 20 + 20 + 1: the short page ends the walk, so no page 5.
        assert (board["json_pages"], board["rss_pages"]) == (4, 4)
        assert not any("page=5" in u for u in session.seen)

    async def test_unfiltered_board_without_next_url_costs_two_requests(self, inline_rss):
        session = _Replay(OATLY_FEEDS)
        board = await tt.fetch_teamtailor_board("https://careers.oatly.com/jobs", session)
        assert len(board["items"]) == 21
        assert session.seen == list(OATLY_FEEDS)

    async def test_next_url_to_another_host_is_not_followed(self, inline_rss):
        # Attack input: Oatly's real first page with a next_url pointing off-site.
        hostile = json.loads(_fixture("oatly_jobs.json"))
        hostile["next_url"] = "https://attacker.example/jobs.json?page=2"

        class _Hostile(_Replay):
            async def get(self, url, **kwargs):
                if url == "https://careers.oatly.com/jobs.json":
                    self.seen.append(url)
                    resp = _Recorded(url, 200, "oatly_jobs.json")
                    resp.text = json.dumps(hostile)
                    return resp
                return await super().get(url, **kwargs)

        session = _Hostile(OATLY_FEEDS)
        board = await tt.fetch_teamtailor_board("https://careers.oatly.com/jobs", session)
        assert len(board["items"]) == 21
        assert not any("attacker" in u for u in session.seen)

    async def test_no_json_feed_means_not_a_board(self, inline_rss):
        session = _Replay({"https://careers.oatly.com/jobs.json": (404, None)})
        assert await tt.fetch_teamtailor_board("https://careers.oatly.com/jobs", session) is None

    async def test_locale_prefix_reads_that_languages_feeds(self, inline_rss):
        host = "wagepoint.teamtailor.com"
        session = _Replay({
            f"https://{host}/fr-CA/jobs.json": (200, "wagepoint_fr-CA_jobs.json"),
            f"https://{host}/fr-CA/jobs.rss": (200, "wagepoint_fr-CA_jobs.rss"),
        })
        board = await tt.fetch_teamtailor_board(f"https://{host}/fr-CA/jobs", session)
        out = tt.render_teamtailor_board(board)
        assert "# Wagepoint — Teamtailor job board (0 open positions)" in out
        assert "No postings are listed in the `fr-CA` language" in out
        assert f"https://{host}/jobs." in out


# ---------------------------------------------------------------------------
# Board render
# ---------------------------------------------------------------------------


async def _read(feeds: dict, board_url: str) -> str:
    return tt.render_teamtailor_board(await tt.fetch_teamtailor_board(board_url, _Replay(feeds)))


class TestBoardRender:
    async def test_join_location_remote_and_role(self, inline_rss):
        out = await _read(OATLY_FEEDS, "https://careers.oatly.com/jobs")

        assert "# Oatly AB — Teamtailor job board (21 open positions)" in out
        assert ("- **Global Equity and LTIP Manager at Oatly** (8779585) — Malmö HQ · remote: onsite · "
                "salary not published · posted 2026-11-23 · closes 2026-12-15 · role: Total Reward") in out
        # `none` is the default, not a statement that the job is on-site.
        assert ("- **Senior Manager, Transportation** (8852042) — United States - Remote · "
                "remote: none (not set)") in out
        assert "No Remote Work" in out
        # The office street address on the JSON-LD is never the job's location.
        assert "Ångfärjekajen" not in out
        assert "**salary published**: 0 of 21 postings in jobs.json" in out
        assert "· Supply Chain (3) · No department (1)" in out
        assert out.index("## Supply Chain") < out.index("## No department")

    async def test_salary_and_a_remote_posting_with_an_office_address(self, inline_rss):
        # Every Wagepoint posting is "Canada - REMOTE" while its JSON-LD names
        # the Calgary office.
        assert "Shawville" in _fixture("wagepoint_jobs.json").decode()
        out = await _read(WAGEPOINT_FEEDS, "https://wagepoint.teamtailor.com/jobs")

        assert ("- **Customer Lifecycle Marketing Manager** (8784961) — Canada - REMOTE · remote: fully · "
                "CAD 95,000–120,000 / year · posted 2026-11-23") in out
        assert "**salary published**: 9 of 9 postings in jobs.json" in out
        assert "Shawville" not in out and "Calgary" not in out
        # The role repeats the title (once its U+202F is collapsed), so it is not shown again.
        row = next(line for line in out.splitlines() if "(8288018)" in line)
        assert "role:" not in row

    async def test_republished_date_shows_both(self, inline_rss):
        out = await _read(OATLY_FEEDS, "https://careers.oatly.com/jobs")
        assert "posted 2026-11-28 (RSS: 2026-11-26)" in out
        assert "posted 2025-12-22 (RSS: 2025-11-06)" in out

    async def test_incomplete_read_is_said(self, inline_rss):
        session = _Replay({
            UNIFLEX_JSON_P1: (200, "uniflex_jobs_p1.json"),
            UNIFLEX_JSON_P2: (500, None),
            "https://uniflex.teamtailor.com/jobs.rss": (503, None),
        })
        out = tt.render_teamtailor_board(
            await tt.fetch_teamtailor_board("https://uniflex.teamtailor.com/jobs", session)
        )
        assert "(100 open positions)" in out
        assert "**incomplete**: jobs.json page 2 failed (HTTP 500); postings after it are missing." in out
        assert ("**jobs.rss**: jobs.rss page 1 failed (HTTP 503); department, location and remote status "
                "are unknown for the 100 postings it did not cover.") in out

    def test_filters_are_reported(self):
        out = tt.render_teamtailor_board({
            "title": "Oatly AB",
            "board_url": "https://careers.oatly.com/jobs?department=People&foo=bar&page=2",
            "feed_base": "https://careers.oatly.com",
            "locale": "",
            "params": tt._classify_params("https://careers.oatly.com/jobs?department=People&foo=bar&page=2"),
            "items": [],
            "json_pages": 1,
            "json_stop": None,
            "rss": {},
            "rss_order": [],
            "rss_pages": 1,
            "rss_stop": None,
        })
        assert "**filters applied by the board**: department=People" in out
        assert "**forwarded, not a known Teamtailor filter**: foo=bar" in out
        assert "**ignored**: page=2 (every page is read)" in out
        assert "No postings match these filters." in out


# ---------------------------------------------------------------------------
# Posting page
# ---------------------------------------------------------------------------

_ONSITE_URL = "https://careers.oatly.com/jobs/8779585-global-equity-and-ltip-manager-at-oatly"
_NONE_URL = "https://careers.oatly.com/jobs/8706803-quality-control-technician"
_REMOTE_URL = "https://wagepoint.teamtailor.com/jobs/8784961-customer-lifecycle-marketing-manager"


class TestJobPage:
    def test_onsite_badge_absent_from_the_facts_is_added(self):
        page = _fixture("oatly_job_8779585.html").decode()
        out = tt.render_teamtailor_job(page, _ONSITE_URL)
        assert out.startswith("# Global Equity and LTIP Manager at Oatly\n")
        assert "**Oatly AB** · Teamtailor posting 8779585" in out
        assert "> Own Oatly’s global equity and long-term incentive programs" in out
        assert "- **Department**: People" in out
        assert "- **Remote status**: Onsite" in out
        # The related-jobs card's "Hybrid" belongs to a different posting.
        assert "Hybrid" in page
        assert "Hybrid" not in out
        assert "- **Closes**: 2026-12-15" in out
        assert "- **Salary**: not published" in out
        # The page's JSON-LD is escaped once more than the feed's.
        assert "The purpose of the Global Equity & LTIP Manager role" in out
        assert "&amp;" not in out
        assert "Ångfärjekajen" not in out

    def test_badge_already_in_the_facts_is_not_repeated(self):
        out = tt.render_teamtailor_job(_fixture("wagepoint_job_8784961.html").decode(), _REMOTE_URL)
        assert "- **Remote status**: Fully Remote" in out
        assert out.count("Fully Remote") == 1

    def test_no_badge_is_not_set_rather_than_onsite(self):
        out = tt.render_teamtailor_job(_fixture("oatly_job_8706803.html").decode(), _NONE_URL)
        assert "- **Remote status**: not set (Teamtailor's default; the posting shows none)" in out
        assert "Onsite" not in out

    def test_structured_fields(self):
        out = tt.render_teamtailor_job(_fixture("wagepoint_job_8784961.html").decode(), _REMOTE_URL)
        assert "- **Salary**: CAD 95,000–120,000 / year" in out
        assert "- **Employment type**: FULL_TIME" in out
        assert "- **Applicants must be in**: Canada" in out
        assert "- **Location type**: TELECOMMUTE" in out
        assert "Shawville" not in out

    def test_page_without_a_posting(self):
        # The board page carries the markers but no JobPosting.
        assert tt.render_teamtailor_job(_fixture("oatly_jobs.html").decode(), "https://careers.oatly.com/jobs") is None


class TestPreflight:
    def _run(self, html, url):
        return inspect_html_preflight(html, url, False, False, False, False)

    def test_board_page_on_a_custom_domain(self):
        got = self._run(_fixture("oatly_jobs.html").decode(), "https://careers.oatly.com/jobs")
        assert got.teamtailor_board is True
        assert got.teamtailor_job is None

    def test_posting_page_is_rendered_in_the_worker(self):
        got = self._run(_fixture("oatly_job_8779585.html").decode(), _ONSITE_URL)
        assert got.teamtailor_board is False
        assert got.teamtailor_job.startswith("# Global Equity and LTIP Manager at Oatly")

    def test_other_sites_are_untouched(self):
        other = (Path(__file__).parent / "fixtures" / "jazzhr" / "earthdaily_job_openings.html").read_text()
        got = self._run(other, "https://earthdaily.com/job-openings")
        assert (got.teamtailor_board, got.teamtailor_job) == (False, None)


# ---------------------------------------------------------------------------
# Pipeline: a custom-domain board through _fetch_url_impl
# ---------------------------------------------------------------------------


async def _allow_host(hostname):
    from fetchaller.security.ssrf import HostVerdict

    return HostVerdict(hostname, False, ["93.184.216.34"])


class TestPipeline:
    @staticmethod
    def _install(monkeypatch, json_status=200):
        seen = []
        recorded = {"/jobs": "oatly_jobs.html", "/jobs.json": "oatly_jobs.json", "/jobs.rss": "oatly_jobs.rss"}

        async def _fake_get(self, target, **kwargs):
            seen.append(target)
            path = urlparse(target).path
            if path == "/jobs.json" and json_status != 200:
                return _Recorded(target, json_status)
            return _Recorded(target, 200, recorded[path])

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        return seen

    async def test_custom_domain_board_is_read_from_its_feeds(self, monkeypatch):
        seen = self._install(monkeypatch)
        result = await _fetch_url_impl("https://careers.oatly.com/jobs", timeout=20)

        assert seen == [
            "https://careers.oatly.com/jobs",
            "https://careers.oatly.com/jobs.json",
            "https://careers.oatly.com/jobs.rss",
        ]
        assert "# Oatly AB — Teamtailor job board (21 open positions)" in result["content"]
        assert "**Quality Control Technician** (8706803)" in result["content"]

    async def test_unreadable_feed_is_said_over_the_page(self, monkeypatch):
        self._install(monkeypatch, json_status=500)
        result = await _fetch_url_impl("https://careers.oatly.com/jobs", timeout=20)

        assert result["content"].startswith("[Teamtailor job board, but its jobs.json feed could not be read.")
        # What the HTML page itself shows follows the notice.
        assert "Global Equity and LTIP Manager at Oatly" in result["content"]
