"""Tests for the DigiKey HTML path.

``fixtures/digikey/lm358p.html`` is the real LM358P product page, captured 2026-12-10 and trimmed of scripts,
styles and SVG (its JSON-LD kept), the visitor's country scrubbed.
"""

from functools import cache
from pathlib import Path

from fetchaller.content.digikey import is_digikey
from fetchaller.content.html import _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures" / "digikey"
PRODUCT_URL = "https://www.digikey.com/en/products/detail/texas-instruments/LM358P/277042"


@cache
def _markdown() -> str:
    out = _html_to_markdown_sync((FIXTURES / "lm358p.html").read_text(), url=PRODUCT_URL)
    return out[0] if isinstance(out, tuple) else out


class TestIsDigikey:
    """URL detection for DigiKey domains."""

    def test_digikey_com(self):
        assert is_digikey("https://www.digikey.com/en/products/detail/part/12345")

    def test_digikey_ca(self):
        assert is_digikey("https://www.digikey.ca/en/products/detail/part/12345")

    def test_digikey_co_uk(self):
        assert is_digikey("https://www.digikey.co.uk/en/products/detail/part/12345")

    def test_digikey_de(self):
        assert is_digikey("https://www.digikey.de/en/products/detail/part/12345")

    def test_digikey_no_www(self):
        assert is_digikey("https://digikey.com/en/products/detail/part/12345")

    def test_digikey_jp(self):
        assert is_digikey("https://www.digikey.jp/en/products/detail/part/12345")

    def test_not_digikey(self):
        assert not is_digikey("https://example.com/digikey")

    def test_not_fake_digikey(self):
        assert not is_digikey("https://notdigikey.com/page")


class TestProductPage:
    def test_site_header_and_footer_are_dropped(self):
        """DigiKey's header (a ~900-line category mega-menu) and footer are ``data-testid`` header-test/footer-test."""
        md = _markdown()
        assert "[Automation & Control](/en/products/category/industrial-automation-and-controls/34)" not in md
        assert "Request a Quote" not in md
        assert "Thief River Falls" not in md
        assert md.splitlines()[2] == "LM358P is out of stock and can be placed on backorder."

    def test_add_to_cart_is_removed(self):
        assert "Add to Cart" not in _markdown()

    def test_part_details_are_kept(self):
        md = _markdown()
        assert "| DigiKey Part Number | 296-1395-5-ND |" in md
        assert "| Description | IC OP AMP 2CH 8-PDIP |" in md
        assert "| Number of Circuits  2 | Mounting Type  Through Hole |" in md
        assert "| 1 | $0.33000 | $0.33 |" in md
