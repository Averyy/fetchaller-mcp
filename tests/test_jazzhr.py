"""URL detection + rendering unit tests for the JazzHR module.

The site answers are real captures from 2026-12-10 in ``tests/fixtures/jazzhr/``:
EarthDaily's two JazzHR boards (``earthdaily`` groups by department headings,
``earthdailyagro`` has none), one posting page, and ``earthdaily.com/job-openings``,
which links both.
"""

from pathlib import Path
from types import SimpleNamespace

from fetchaller.content import jazzhr

FIXTURES = Path(__file__).parent / "fixtures" / "jazzhr"


class _Replay:
    def __init__(self, recordings: dict[str, str]):
        self.recordings = recordings

    async def get(self, url, **kwargs):
        return SimpleNamespace(status_code=200, text=(FIXTURES / self.recordings[url]).read_text(), url=url)


_BOARDS = _Replay({
    "https://earthdaily.applytojob.com/apply": "earthdaily_apply.html",
    "https://earthdailyagro.applytojob.com/apply": "earthdailyagro_apply.html",
    "https://earthdaily.applytojob.com/apply/EOBQ4K7cne": "earthdaily_job_EOBQ4K7cne.html",
})

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

class TestUrlDetection:
    def test_board(self):
        for u in [
            "https://earthdaily.applytojob.com/apply",
            "https://earthdaily.applytojob.com/apply/",
        ]:
            assert jazzhr.is_jazzhr_board_url(u)
            assert jazzhr.extract_jazzhr_tenant(u) == "earthdaily"
            assert not jazzhr.is_jazzhr_url(u)

    def test_posting_with_slug(self):
        u = "https://earthdaily.applytojob.com/apply/AcXUJLBsep/Sr-Software-Engineer"
        assert jazzhr.is_jazzhr_url(u)
        assert jazzhr.extract_jazzhr_params(u) == ("earthdaily", "AcXUJLBsep")

    def test_posting_without_slug(self):
        u = "https://earthdaily.applytojob.com/apply/AcXUJLBsep"
        assert jazzhr.is_jazzhr_url(u)

    def test_tenant_hyphens(self):
        u = "https://cb-insights.applytojob.com/apply"
        assert jazzhr.extract_jazzhr_tenant(u) == "cb-insights"

    def test_rejects_non_jazzhr(self):
        for u in [
            "https://earthdaily.com/apply",
            "https://example.applytojob.com/foo",  # wrong path prefix
            "https://example.applytojob.com/apply/short",  # id too short
        ]:
            assert not jazzhr.is_jazzhr_url(u)
            assert not jazzhr.is_jazzhr_board_url(u)


# ---------------------------------------------------------------------------
# Embed-page tenant extraction
# ---------------------------------------------------------------------------

class TestEmbedDetection:
    def test_extracts_every_tenant(self):
        html = (FIXTURES / "earthdaily_job_openings.html").read_text()
        assert jazzhr.extract_jazzhr_embed_tenants(html) == ["earthdaily", "earthdailyagro"]

    def test_empty(self):
        other = (Path(__file__).parent / "fixtures" / "bamboohr" / "avidbots_company_careers.html").read_text()
        assert jazzhr.extract_jazzhr_embed_tenants(other) == []


# ---------------------------------------------------------------------------
# Board parsing
# ---------------------------------------------------------------------------

class TestBoardParsing:
    async def test_department_headings(self):
        jobs = await jazzhr.fetch_jazzhr_board("earthdaily", _BOARDS)
        assert len(jobs) == 9
        assert jobs[1] == {
            "title": "Sr. Software Engineer (ML Researcher)",
            "posting_id": "EOBQ4K7cne",
            "slug": "Sr-Software-Engineer-ML-Researcher",
            "department": "Data / Platform Engineering",
            "location": "Vancouver, BC, Canada",
            "url": "https://earthdaily.applytojob.com/apply/EOBQ4K7cne/Sr-Software-Engineer-ML-Researcher",
        }
        # A posting under the previous heading keeps that department.
        assert (jobs[3]["title"], jobs[3]["department"]) == ("Treasury & P2P Manager", "Finance / IT / HR")

    async def test_board_without_department_headings(self):
        # earthdailyagro marks each posting's department only by its sitemap
        # icon; reading the whole line put "Sales" into the location and left
        # the department empty.
        jobs = await jazzhr.fetch_jazzhr_board("earthdailyagro", _BOARDS)
        assert [(j["title"], j["location"], j["department"]) for j in jobs] == [
            ("Account Manager ESA & EC", "Remote", "Sales"),
            ("IT Systems Administrator EUROPE", "Balma, France, France", "Infrastructure"),
        ]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

POSTING_URL = "https://earthdaily.applytojob.com/apply/EOBQ4K7cne/Sr-Software-Engineer-ML-Researcher"


class TestRender:
    async def test_render_posting(self):
        payload = await jazzhr.fetch_jazzhr_job("earthdaily", "EOBQ4K7cne", _BOARDS)
        assert payload["pageTitle"] == "Sr. Software Engineer (ML Researcher) - EarthDaily Analytics - Career Page"
        out = jazzhr.render_jazzhr_job(payload, source_url=POSTING_URL)
        assert out.startswith("# Sr. Software Engineer (ML Researcher)\n")
        assert "- **datePosted**: 2026-11-30" in out
        assert "- **validThrough**: 2027-02-28" in out
        assert "- **employmentType**: FULL_TIME" in out
        assert "## description" in out
        assert "Analytics (EDA), we strive to build a more sustainable planet" in out
        assert "<span" not in out
        # Top-level @context / @type keys are not rendered as their own bullets.
        assert "- **@context**" not in out
        assert "- **@type**" not in out
        assert f"**sourceUrl**: {POSTING_URL}" in out

    async def test_render_board_groups_by_department(self):
        jobs = await jazzhr.fetch_jazzhr_board("earthdaily", _BOARDS)
        out = jazzhr.render_jazzhr_board(jobs, "earthdaily", source_url="https://earthdaily.applytojob.com/apply")
        assert "# earthdaily — Job Board (9 open positions)" in out
        assert "## Analytics" in out
        assert "## Finance / IT / HR" in out
        assert "- **Corporate Controller** — Vancouver, BC, Canada" in out
        assert "https://earthdaily.applytojob.com/apply/zQoPMaDI1k/Corporate-Controller" in out

    async def test_render_multi_board(self):
        boards = [
            ("earthdaily", await jazzhr.fetch_jazzhr_board("earthdaily", _BOARDS)),
            ("earthdailyagro", await jazzhr.fetch_jazzhr_board("earthdailyagro", _BOARDS)),
        ]
        out = jazzhr.render_jazzhr_boards(boards, source_url="https://earthdaily.com/job-openings")
        assert "# Job Board (11 open positions across 2 JazzHR sites)" in out
        assert "## earthdaily (9 positions)" in out
        assert "## earthdailyagro (2 positions)" in out
        assert "IT Systems Administrator EUROPE" in out
