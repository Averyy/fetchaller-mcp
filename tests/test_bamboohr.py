"""URL detection + rendering unit tests for the BambooHR module.

The site answers are real captures from 2026-12-10 in
``tests/fixtures/bamboohr/``: Avidbots' ``/careers/list`` and
``/careers/304/detail`` and its company careers page with the embed widget,
whose anonymous SilverStripe form token (``SecurityID``) reads ``SCRUBBED``.
"""

import json
from pathlib import Path

from fetchaller.content import bamboohr

FIXTURES = Path(__file__).parent / "fixtures" / "bamboohr"

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

class TestUrlDetection:
    def test_board(self):
        for u in [
            "https://avidbots.bamboohr.com/careers",
            "https://avidbots.bamboohr.com/careers/",
        ]:
            assert bamboohr.is_bamboohr_board_url(u)
            assert bamboohr.extract_bamboohr_board_params(u) == "avidbots"
            assert not bamboohr.is_bamboohr_url(u)

    def test_posting(self):
        for u in [
            "https://avidbots.bamboohr.com/careers/304",
            "https://avidbots.bamboohr.com/careers/304/",
            "https://avidbots.bamboohr.com/careers/304/whatever",
        ]:
            assert bamboohr.is_bamboohr_url(u)
            assert bamboohr.extract_bamboohr_params(u) == ("avidbots", "304")

    def test_subdomain_with_hyphens(self):
        u = "https://my-org.bamboohr.com/careers/12"
        assert bamboohr.is_bamboohr_url(u)
        assert bamboohr.extract_bamboohr_params(u) == ("my-org", "12")

    def test_rejects_non_bamboohr(self):
        for u in [
            "https://avidbots.com/careers/304",
            "https://bamboohr.com/careers/304",
            "https://avidbots.bamboohr.com/jobs/embed2.php",
            "https://avidbots.bamboohr.com/careers/foo",  # non-numeric id
        ]:
            assert not bamboohr.is_bamboohr_url(u)
            assert not bamboohr.is_bamboohr_board_url(u)


# ---------------------------------------------------------------------------
# Embed widget detection
# ---------------------------------------------------------------------------

class TestEmbedDetection:
    def test_embed_on_a_careers_page(self):
        html = (FIXTURES / "avidbots_company_careers.html").read_text()
        assert '<div id="BambooHR" data-domain="avidbots.bamboohr.com"' in html
        assert bamboohr.extract_bamboohr_embed_tenant(html) == "avidbots"

    def test_no_embed(self):
        other = (Path(__file__).parent / "fixtures" / "ashby" / "skywatch_careers.html").read_text()
        assert bamboohr.extract_bamboohr_embed_tenant(other) is None
        assert bamboohr.extract_bamboohr_embed_tenant("") is None

    def test_wrong_domain(self):
        # Attack input: id="BambooHR" pointing data-domain at another host must
        # not become a tenant we fetch from.
        html = '<div id="BambooHR" data-domain="example.com"></div>'
        assert bamboohr.extract_bamboohr_embed_tenant(html) is None


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

class TestRender:
    def test_render_posting(self):
        payload = json.loads((FIXTURES / "avidbots_careers_304_detail.json").read_text())
        out = bamboohr.render_bamboohr_job(payload, source_url="https://avidbots.bamboohr.com/careers/304")
        assert out.startswith("# Technical Support Specialist\n")
        assert "- **departmentLabel**: Technical Support" in out
        assert "- **employmentStatusLabel**: Full-Time" in out
        assert "- **location**: Cali, Colombia, Cra. 58 #3-08, Colombia" in out
        assert "## description" in out
        assert "We are an Avidbots Corp branch located in Colombia" in out
        # The description's HTML list comes out as a markdown list.
        assert "\n- How you will make a difference:\n" in out
        assert "<p>" not in out
        assert "**sourceUrl**: https://avidbots.bamboohr.com/careers/304" in out

    def test_an_empty_location_record_is_not_dumped(self):
        # This posting's atsLocation is every field null; dumping it printed
        # {"country": null, "countryId": null, ...} as though it said something.
        payload = json.loads((FIXTURES / "avidbots_careers_304_detail.json").read_text())
        assert set(payload["result"]["jobOpening"]["atsLocation"].values()) == {None}
        out = bamboohr.render_bamboohr_job(payload)
        assert "atsLocation" not in out
        assert "null" not in out

    def test_render_board_groups_by_department(self):
        payload = json.loads((FIXTURES / "avidbots_careers_list.json").read_text())
        out = bamboohr.render_bamboohr_board(
            payload, "avidbots", source_url="https://avidbots.com/company/careers/"
        )
        assert out.startswith("# avidbots — Job Board (6 open positions)\n")
        assert "## Technical Support" in out
        assert "## Sales" in out
        # Posting URLs
        assert "https://avidbots.bamboohr.com/careers/304" in out
        assert "https://avidbots.bamboohr.com/careers/942" in out
        # atsLocation when it is filled in, the posting's location when it is empty.
        assert "- **Business Development Executive** — Remote, Ontario, Canada · Full-Time" in out
        assert "- **Technical Support Specialist** — Cali, Colombia · Full-Time" in out
