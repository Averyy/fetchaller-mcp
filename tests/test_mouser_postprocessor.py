"""Tests for the Mouser HTML path.

``fixtures/mouser/lm358p.html`` is the real 595-LM358P product page, captured 2026-12-10 and trimmed of scripts,
styles and SVG (its JSON-LD kept) and of its "Select Your Location" modal, which offers the country Mouser placed
the visitor in.
"""

from pathlib import Path

from fetchaller.content.html import _html_to_markdown_sync
from fetchaller.content.mouser import is_mouser
from fetchaller.tools.fetch import default_timeout

FIXTURES = Path(__file__).parent / "fixtures" / "mouser"


class TestIsMouser:
    """URL detection for Mouser domains."""

    def test_mouser_com(self):
        assert is_mouser("https://www.mouser.com/ProductDetail/12345")

    def test_mouser_ca(self):
        assert is_mouser("https://www.mouser.ca/ProductDetail/12345")

    def test_mouser_co_uk(self):
        assert is_mouser("https://www.mouser.co.uk/ProductDetail/12345")

    def test_mouser_de(self):
        assert is_mouser("https://www.mouser.de/ProductDetail/12345")

    def test_mouser_no_www(self):
        assert is_mouser("https://mouser.com/ProductDetail/12345")

    def test_mouser_jp(self):
        assert is_mouser("https://www.mouser.jp/ProductDetail/12345")

    def test_not_mouser(self):
        assert not is_mouser("https://example.com/mouser")

    def test_not_fake_mouser(self):
        assert not is_mouser("https://notmouser.com/page")


PRODUCT_URL = "https://www.mouser.com/en/ProductDetail/595-LM358P"


class TestProductPage:
    def _markdown(self):
        out = _html_to_markdown_sync((FIXTURES / "lm358p.html").read_text(), url=PRODUCT_URL)
        return out[0] if isinstance(out, tuple) else out

    def test_messages_the_page_keeps_hidden_are_left_out(self):
        md = self._markdown()
        for hidden in (
            "An unexpected error",
            "The link could not be generated",
            "we experienced an issue",
            "select at least one checkbox",
            "$-.--",
            "No Image",
        ):
            assert hidden.lower() not in md.lower(), hidden
        assert "## Environmental Documents\n\nThis functionality requires JavaScript to be enabled." in md

    def test_a_first_read_has_time_for_several_browser_sessions(self):
        assert default_timeout(PRODUCT_URL, 10) == 90
        assert default_timeout(PRODUCT_URL, 120) == 120

    def test_part_details_survive_the_cleanup(self):
        md = self._markdown()
        assert md.startswith("# LM358P")
        assert "Mouser #:\n\n595-LM358P" in md
        assert "## Description: Operational Amplifiers - Op Amps Dual Op Amp" in md
        assert "| Number of Channels: | 2 Channel |" in md
        assert "| Package / Case: | PDIP-8 |" in md
        assert "## In Stock: 6,039" in md
        assert "| **1** | $0.43 | $0.43 |" in md
