"""URL detection, Apollo helpers, and rendering unit tests for wellfound.com.

The pages are real captures from 2026-12-10 in ``tests/fixtures/wellfound/``:
the remote software-engineer search, the ``/jobs`` feed and Oklo's company
page (each trimmed to its ``__NEXT_DATA__`` script; the company's listed team
members, private individuals, are replaced by placeholders: their ids, names,
profiles, avatars, job titles and tenure), job 5290780, and the 404 page
wellfound answers for that job without its slug.
"""

from pathlib import Path
from unittest.mock import AsyncMock, patch

from fetchaller.wellfound import api, render
from fetchaller.wellfound.page import _search_title

FIXTURES = Path(__file__).parent / "fixtures" / "wellfound"


def _html(name: str) -> str:
    return (FIXTURES / name).read_text()


def _cache(name: str) -> dict:
    return api.apollo_cache(api.parse_next_data(_html(name)))


def _oklo() -> tuple[dict, dict]:
    cache = _cache("company_oklo_next_data.html")
    return cache, cache["Startup:5268250"]

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestUrlDetection:
    def test_job(self):
        u = "https://wellfound.com/jobs/4265927-software-engineer"
        assert api.is_wellfound(u)
        assert api.is_wellfound_job(u)
        assert not api.is_wellfound_search(u)
        assert api.extract_job_id(u) == "4265927"

    def test_jobs_feed_is_search_not_job(self):
        u = "https://wellfound.com/jobs"
        assert api.is_wellfound_search(u)
        assert not api.is_wellfound_job(u)
        assert api.extract_job_id(u) is None

    def test_role_and_location_search(self):
        for u in [
            "https://wellfound.com/role/r/software-engineer",
            "https://wellfound.com/role/l/product-manager/new-york",
            "https://wellfound.com/location/austin",
        ]:
            assert api.is_wellfound_search(u)

    def test_company(self):
        u = "https://wellfound.com/company/fayco"
        assert api.is_wellfound_company(u)
        assert not api.is_wellfound_search(u)

    def test_rejects_non_wellfound(self):
        for u in ["https://angel.co/jobs", "https://example.com/company/x"]:
            assert not api.is_wellfound(u)


# ---------------------------------------------------------------------------
# Apollo cache helpers
# ---------------------------------------------------------------------------


class TestApolloHelpers:
    def test_deref_single(self):
        cache, oklo = _oklo()
        assert api.deref(cache, oklo["badges"][0])["label"] == "Actively Hiring"

    def test_deref_list(self):
        cache, oklo = _oklo()
        out = api.deref(cache, oklo["badges"])
        assert {o["__typename"] for o in out} == {"Badge"}
        assert len(out) == 6

    def test_deref_passthrough(self):
        cache, oklo = _oklo()
        assert api.deref(cache, oklo["startupRounds"]) is oklo["startupRounds"]

    def test_entities(self):
        cache, _ = _oklo()
        assert [s["slug"] for s in api.entities(cache, "Startup")] == ["oklo"]
        assert len(api.entities(cache, "JobListing")) == 10
        assert api.entities(cache, "Nope") == []

    def test_connection_with_args(self):
        # Stored under the arg-qualified key 'jobListingsConnection({"first":10})'.
        cache, oklo = _oklo()
        conn = api.connection(oklo, "jobListingsConnection")
        assert conn["totalCount"] == 48
        nodes = api.connection_nodes(cache, oklo, "jobListingsConnection")
        assert len(nodes) == 10
        assert nodes[0]["title"] == "Senior Core Design Engineer"


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


class TestFormatHelpers:
    def test_money(self):
        assert render._money(4600000) == "$4.6M"
        assert render._money(1500000000) == "$1.5B"
        assert render._money(50000) == "$50K"
        assert render._money(0) == ""
        assert render._money(None) == ""

    def test_company_size(self):
        assert render._company_size("SIZE_51_200") == "51-200 employees"
        assert render._company_size("SIZE_10000_PLUS") == "10000+ employees"
        assert render._company_size(None) == ""

    def test_date(self):
        assert render._date(1661904000) == "Aug 31, 2022"
        assert render._date(None) == ""

    def test_clean_url(self):
        assert render._clean_url("twitter.com/https://x.com/acme") == "https://x.com/acme"
        assert render._clean_url("twitter.com/acme") == "https://twitter.com/acme"
        assert render._clean_url("https://x.com/a") == "https://x.com/a"
        assert render._clean_url("") == ""

    def test_salary_with_float_bounds(self):
        # wellfound sends the bounds as floats (110000.0).
        base = api.jsonld_jobposting(_html("job_5290780.html"))["baseSalary"]
        assert base["value"]["minValue"] == 110000.0
        assert render._salary(base) == "USD 110,000–200,000/yr"

    def test_salary_garbage(self):
        # Malformed bounds render nothing rather than raise.
        assert render._salary({"value": {"minValue": "negotiable"}}) == ""
        assert render._salary({"value": {"minValue": 0, "maxValue": 0}}) == ""


class TestSearchTitle:
    def test_titles(self):
        assert _search_title("https://wellfound.com/role/r/software-engineer") == "Software Engineer jobs (remote)"
        assert _search_title("https://wellfound.com/role/l/product-manager/new-york") == \
            "Product Manager jobs in New York"
        assert _search_title("https://wellfound.com/location/austin") == "Jobs in Austin"


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

JOB_URL = "https://wellfound.com/jobs/5290780-software-engineer-ii"


class TestRenderJob:
    def test_job_posting(self):
        out = render.render_job(api.jsonld_jobposting(_html("job_5290780.html")), JOB_URL)
        assert out.startswith("# Software Engineer II\n**Oklo**")
        assert "Full-Time · Remote (United States) · USD 110,000–200,000/yr · Posted 2026-12-10" in out
        assert "Join us in pioneering the next generation of nuclear reactors!" in out
        # The description's <strong> becomes markdown bold, inline too.
        assert "\n\n**Position Description:**\n\n" in out
        assert "\n**Collaboration**: We go further, together." in out
        assert "<p>" not in out


class TestJobPostingExtraction:
    def test_jsonld_present(self):
        job = api.jsonld_jobposting(_html("job_5290780.html"))
        assert job["title"] == "Software Engineer II"
        assert api.is_not_found_page(_html("job_5290780.html")) is False

    def test_not_found_page_detected(self):
        # wellfound's answer for /jobs/5290780 without the slug.
        html = _html("job_5290780_bare_404.html")
        assert "<title>Page not found - 404 | Wellfound</title>" in html
        assert api.jsonld_jobposting(html) is None
        assert api.is_not_found_page(html) is True

    async def test_a_real_404_for_a_bare_job_id_is_reported_as_not_found(self, monkeypatch):
        # Since at least 2026-12-10 wellfound sends that page with HTTP 404, not
        # 200, so raise_for_status() turned it into "HTTP 404 at ..." and the
        # actionable not-found message never ran.
        import wafer

        class _Recorded:
            status_code = 404
            text = _html("job_5290780_bare_404.html")
            url = "https://wellfound.com/jobs/5290780"

            def raise_for_status(self):
                raise wafer.WaferHTTPError(404, self.url, response=self)

        class _Replay:
            async def get(self, url, **kwargs):
                return _Recorded()

        async def _session(browser_solver=None):
            return _Replay()

        monkeypatch.setattr(api, "_get_session", _session)
        from fetchaller.wellfound.page import get_wellfound

        out = await get_wellfound("https://wellfound.com/jobs/5290780")
        assert "returned a 'not found' page for this job" in out["error"]
        assert "/jobs/{id}-{slug}" in out["error"]


class TestRenderSearch:
    def test_company_grouped(self):
        out = render.render_search(
            _cache("role_software_engineer_next_data.html"),
            "https://wellfound.com/role/r/software-engineer",
            "Software Engineer jobs (remote)",
        )
        assert out.startswith("# Software Engineer jobs (remote)")
        assert "37 roles across 20 startups" in out
        assert "## Oklo" in out
        assert "Making reactors people want · 201-500 employees · Actively Hiring" in out
        assert "1. **Software Engineer II**\n   $110k – $200k · Remote (United States) · full-time" in out
        assert JOB_URL in out
        assert "https://wellfound.com/company/oklo" in out

    def test_flat_job_list(self):
        out = render.render_search(_cache("jobs_next_data.html"), "https://wellfound.com/jobs", "Startup jobs")
        assert "48 roles (first page)" in out
        assert "1. **GTM Specialist (Remote)** — EcoPackables" in out
        assert "Remote (Canada, United States, Latin America)" in out
        assert "https://wellfound.com/jobs/5299482-lead-engineer-data-ai" in out


class TestRenderCompany:
    def test_company(self):
        cache, oklo = _oklo()
        out = render.render_company(cache, oklo, "https://wellfound.com/company/oklo")
        assert out.startswith("# Oklo")
        assert "_Making reactors people want_" in out
        assert "201-500 employees" in out
        assert "Actively Hiring" in out
        assert "[Twitter](https://twitter.com/oklo)" in out
        assert "## About" in out
        assert "**Markets:** Clean Energy, Renewable Energies, Renewable Tech, Nuclear Energy" in out
        assert "## Funding" in out
        assert "- **Series A** — Jun 01, 2018" in out
        assert "## Perks" in out
        assert "- **401k Program:** We match up to 4% of employee contributions." in out
        # A member's title when set, else the role's display name.
        assert "**Team:** Team Member 1 (Employee), Team Member 2 (Role 2), Team Member 3 (Role 3)" in out
        # From totalCount (48), not the 10 edges the page carries.
        assert "## Open Jobs (48)" in out
        assert "Senior Core Design Engineer" in out


class TestWaferErrorTyped:
    """get_wellfound maps typed wafer exceptions to clean messages (no str(e) scan)."""

    async def test_challenge_detected_message(self):
        import wafer

        from fetchaller.wellfound.page import get_wellfound
        with patch("fetchaller.wellfound.page.api.fetch_html", new_callable=AsyncMock,
                   side_effect=wafer.ChallengeDetected("datadome", "https://wellfound.com/", 403)):
            out = await get_wellfound("https://wellfound.com/company/foo")
        assert "datadome" in out["error"].lower()

    async def test_timeout_message(self):
        import wafer

        from fetchaller.wellfound.page import get_wellfound
        with patch("fetchaller.wellfound.page.api.fetch_html", new_callable=AsyncMock,
                   side_effect=wafer.WaferTimeout("https://wellfound.com/", 90)):
            out = await get_wellfound("https://wellfound.com/company/foo")
        assert "timed out" in out["error"].lower()

    async def test_raised_rate_limit_is_named_not_generic(self):
        import wafer

        from fetchaller.wellfound.page import get_wellfound
        with patch("fetchaller.wellfound.page.api.fetch_html", new_callable=AsyncMock,
                   side_effect=wafer.RateLimited("https://wellfound.com/", retry_after=45.0)):
            out = await get_wellfound("https://wellfound.com/company/foo")
        assert "rate limited" in out["error"].lower() and "45" in out["error"]
        assert "timed out" not in out["error"].lower()
