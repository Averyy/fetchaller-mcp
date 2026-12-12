"""Tests for the Molex content module.

``fixtures/molex/430250408.html`` is the real part page for 430250408 (Micro-Fit 3.0 receptacle housing), captured
2026-12-10 and trimmed of scripts, styles and SVG, its JSON-LD kept.
"""

from functools import cache
from pathlib import Path

from bs4 import BeautifulSoup

from fetchaller.content.html import _html_to_markdown_sync
from fetchaller.content.molex import extract_molex_jsonld, is_molex

FIXTURES = Path(__file__).parent / "fixtures" / "molex"
PART_URL = "https://www.molex.com/en-us/products/part-detail/430250408"


def _page() -> str:
    return (FIXTURES / "430250408.html").read_text()


@cache
def _jsonld_block() -> str:
    """The structured block the extractor injects, as it injects it."""
    soup = BeautifulSoup(_page(), "lxml")
    extract_molex_jsonld(soup)
    return soup.find(id="molex-jsonld-marker").string


@cache
def _markdown() -> str:
    out = _html_to_markdown_sync(_page(), url=PART_URL)
    return out[0] if isinstance(out, tuple) else out


class TestIsMolex:
    """URL detection for Molex domains."""

    def test_molex_com(self):
        assert is_molex("https://www.molex.com/en-us/products/part-detail/430250408")

    def test_molex_no_www(self):
        assert is_molex("https://molex.com/en-us/products/part-detail/430250408")

    def test_not_molex(self):
        assert not is_molex("https://example.com/molex")

    def test_not_fake_molex(self):
        assert not is_molex("https://notmolex.com/page")


class TestExtractMolexJsonld:
    """JSON-LD extraction from a Molex part page."""

    def test_extracts_product_with_specs(self):
        md = _markdown()
        assert "**Product:** Connector Housings Part 430250408" in md
        assert "**SKU:** 430250408" in md
        assert "**Brand:** Molex" in md
        assert "**Availability:** InStock" in md
        assert "- **Application:** Wire-to-Board, Wire-to-Wire" in md
        assert "- **Pitch Mating Interface:** 3.00mm" in md
        assert "- **Temperature Range Operating:** -40° to +105°C" in md
        assert "__MOLEX_JSONLD__" not in md

    def test_skips_compliance_properties(self):
        """Molex spaces the names out (``Ro H S  Display  Name``); the compliance rows must still be dropped."""
        block = _jsonld_block()
        assert "- **Circuits Maximum:** 4.0" in block
        for noise in ("Display Name", "Status", "Ro H S", "Reach", "Prop65", "Add1"):
            assert noise not in block, noise

    def test_price_range_from_an_aggregate_offer(self):
        """The page prices the part as an ``AggregateOffer`` (lowPrice/highPrice), with no ``price`` field."""
        assert "**Price:** USD 0.1503 to 2.192 (24 offers)" in _jsonld_block()

    def test_omits_description_when_same_as_name(self):
        assert "**Description:**" not in _jsonld_block()

    def test_handles_invalid_json(self):
        html = """<html><body>
        <script type="application/ld+json">not valid json</script>
        </body></html>"""
        soup = BeautifulSoup(html, "lxml")
        extract_molex_jsonld(soup)
        marker = soup.find(id="molex-jsonld-marker")
        assert marker is None


class TestPostprocessMolex:
    """Page chrome removed from the real page."""

    def test_removes_limited_information_message(self):
        md = _markdown()
        assert "Limited Information" not in md
        assert "not formally published" not in md
        assert "Part Number Found" not in md

    def test_removes_about_us_boilerplate(self):
        md = _markdown()
        assert "global electronics leader" not in md
        assert "[Careers](/en-us/about/careers)" not in md

    def test_jsonld_block_follows_the_heading(self):
        md = _markdown()
        assert md.startswith("# Connector Housings Part 430250408 | Molex")
        assert md.index("**Product:** Connector Housings Part 430250408") > 0
