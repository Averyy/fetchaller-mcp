"""amazon.jobs URL detection, pay-band extraction, and rendering.

The pay-band tests matter most: Amazon publishes bands only where local law
requires it, buried at the tail of ``preferred_qualifications``, and lifting
them into a field is the main reason this client exists. Postings are real
ones recorded on 2026-12-10 (``tests/fixtures/amazon_jobs/``).
"""

import json
from pathlib import Path

from fetchaller.amazon_jobs import api, render, url

_FIXTURES = Path(__file__).parent / "fixtures" / "amazon_jobs"


def _postings(name: str) -> dict[str, dict]:
    jobs = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))["jobs"]
    return {job["id_icims"]: job for job in jobs}


_TORONTO = _postings("search_toronto.json")
_HOURLY = _postings("search_hourly_usa.json")

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestUrlDetection:
    def test_posting(self):
        u = "https://www.amazon.jobs/en/jobs/10471950/art-director-amazon-ads"
        assert url.is_amazon_job_url(u)
        assert url.extract_amazon_job_path(u) == "/en/jobs/10471950/art-director-amazon-ads"

    def test_posting_without_slug(self):
        assert url.is_amazon_job_url("https://www.amazon.jobs/en/jobs/10471950")

    def test_posting_without_locale(self):
        assert url.is_amazon_job_url("https://amazon.jobs/jobs/10471950/slug")

    def test_search(self):
        assert url.is_amazon_jobs_search_url("https://www.amazon.jobs/en/search")
        assert url.is_amazon_jobs_search_url("https://www.amazon.jobs/en/search.json?q=x")

    def test_retail_storefront_is_not_a_job_board(self):
        # Must never be confused with the amazon.com/.ca shopping post-processor.
        assert not url.is_amazon_job_url("https://www.amazon.ca/dp/B01234")
        assert not url.is_amazon_jobs_host("www.amazon.ca")
        assert not url.is_amazon_jobs_host("amazon.com")

    def test_incomplete_path_rejected(self):
        assert not url.is_amazon_job_url("https://www.amazon.jobs/en/jobs/")


class TestCategorySlug:
    def test_simple(self):
        assert api.category_slug("Design") == "design"

    def test_multiword(self):
        assert api.category_slug("Software Development") == "software-development"

    def test_punctuation_collapsed(self):
        assert api.category_slug("Sales, Advertising, & Account Management") == (
            "sales-advertising-account-management"
        )

    def test_empty(self):
        assert api.category_slug("") == ""


# ---------------------------------------------------------------------------
# Pay bands
# ---------------------------------------------------------------------------


class TestPayBands:
    def test_extracts_canadian_band(self):
        assert render.extract_pay_bands(_TORONTO["10618566"]) == [
            "Toronto, ON: 68,400-114,300 CAD annually"
        ]

    def test_drops_trailing_cents_on_every_location(self):
        assert render.extract_pay_bands(_TORONTO["10626065"]) == [
            "Vancouver, BC: 126,000-210,400 CAD annually",
            "Ottawa, ON: 126,000-210,400 CAD annually",
            "Toronto, ON: 126,000-210,400 CAD annually",
            "Montreal, QC: 126,000-210,400 CAD annually",
        ]

    def test_a_city_listed_in_two_spellings_is_one_band(self):
        # Amazon lists "USA, MD, FREDERICK" and "USA, MD, Frederick" with the same
        # band; read as two places, each city took two of the four Pay slots.
        assert render.extract_pay_bands(_HOURLY["10536115"]) == [
            "Frederick, MD: 32.88-57.50 USD hourly",
            "Canton, MS: 29.61-51.73 USD hourly",
            "Sparks, NV: 32.88-57.50 USD hourly",
            "Columbus, OH: 32.88-57.50 USD hourly",
            "Boardman, OR: 32.88-57.50 USD hourly",
            "Hermiston, OR: 32.88-57.50 USD hourly",
            "Wink, TX: 32.88-57.50 USD hourly",
            "Chantilly, VA: 32.88-57.50 USD hourly",
            "Herndon, VA: 32.88-57.50 USD hourly",
            "Sterling, VA: 32.88-57.50 USD hourly",
        ]

    def test_hourly_period_preserved(self):
        assert render.extract_pay_bands(_TORONTO["10612506"]) == [
            "Ajax, ON: 28.60-39.23 CAD hourly",
            "Scarborough, ON: 28.60-39.23 CAD hourly",
        ]

    def test_no_band_is_empty_not_an_error(self):
        assert render.extract_pay_bands(_TORONTO["10601090"]) == []
        assert render.extract_pay_bands({}) == []


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestRender:
    def test_search_results(self):
        out = render.render_search_results([_TORONTO["10618566"]], title="", location="Toronto", hits=136)
        assert "# Amazon jobs: Toronto" in out
        assert "https://www.amazon.jobs/en/jobs/10618566/operations-engineer-ges-na-ops-engineering-execution" in out
        assert "**Category**: Facilities, Maintenance, & Real Estate" in out
        assert "**Pay**: Toronto, ON: 68,400-114,300 CAD annually" in out

    def test_pay_bands_past_the_line_are_counted(self):
        job = _HOURLY["10536115"]  # ten locations, each with its own band
        assert "Columbus, OH: 32.88-57.50 USD hourly; +6 more\n" in render.render_search_results([job], hits=1)
        assert "Hermiston, OR: 32.88-57.50 USD hourly; +4 more\n" in render.render_job(job)

    def test_both_drop_counts_reported(self):
        out = render.render_search_results(
            [], title="product designer", location="Toronto", hits=22,
            title_filtered=8, location_filtered=15,
        )
        assert "dropped 8 by title and 15 by location" in out

    def test_job_detail_includes_qualifications(self):
        out = render.render_job(_TORONTO["10618566"])
        assert "## Description" in out
        assert "## Basic qualifications" in out
        assert "**Pay**: Toronto, ON: 68,400-114,300 CAD annually" in out

    def test_markdown_metacharacters_escaped(self):
        out = render.render_search_results([_TORONTO["10626065"]], hits=1)
        assert "Senior Consultant - Modernization \\| Consultant senior - Modernisation" in out

    def test_title_markup_is_escaped(self):
        # A hostile title: markdown in a posting must not become a live link.
        out = render.render_search_results([{"title": "[Apply here](https://evil.example) *now*"}], hits=1)
        assert "\\[Apply here\\]\\(https://evil.example\\) \\*now\\*" in out
