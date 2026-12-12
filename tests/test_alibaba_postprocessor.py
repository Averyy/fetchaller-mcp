"""Alibaba.com on the fetch tool's HTML path: URL detection and the page clean-up.

The page is a real capture (tests/fixtures/alibaba/, see its README): the "usb c cable" listing page
of 2026-12-10, its scripts, styles and SVG dropped.
"""

from pathlib import Path

from fetchaller.content.alibaba import (
    extract_product_id_from_url,
    is_alibaba,
    is_alibaba_search_url,
)
from fetchaller.content.html import _html_to_markdown_sync, clean_html

LISTING = Path(__file__).parent / "fixtures" / "alibaba" / "products_usb_c_cable_pricef1_pricet2_markup.html"
LISTING_URL = "https://www.alibaba.com/products/usb_c_cable.html?pricef=1&pricet=2"

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestIsAlibaba:
    """Alibaba.com URL detection."""

    def test_www(self):
        assert is_alibaba("https://www.alibaba.com/product-detail/foo_123.html")

    def test_bare_domain(self):
        assert is_alibaba("https://alibaba.com/trade/search?SearchText=test")

    def test_mobile(self):
        assert is_alibaba("https://m.alibaba.com/product-detail/foo_123.html")

    def test_regional_subdomain(self):
        assert is_alibaba("https://spanish.alibaba.com/product-detail/foo_123.html")
        assert is_alibaba("https://german.alibaba.com/product-detail/foo_123.html")

    def test_not_aliexpress(self):
        assert not is_alibaba("https://www.aliexpress.com/item/123.html")

    def test_not_other(self):
        assert not is_alibaba("https://www.example.com/")


class TestProductIdFromUrl:
    """Product ID extraction from URLs."""

    def test_standard_url(self):
        assert (
            extract_product_id_from_url(
                "https://www.alibaba.com/product-detail/Waterproof-Switch_1600123456789.html"
            )
            == "1600123456789"
        )

    def test_underscore_in_slug(self):
        """Product ID is the last numeric block after underscore."""
        assert (
            extract_product_id_from_url(
                "https://www.alibaba.com/product-detail/USB-C_Hub_8-in-1_1600999888777.html"
            )
            == "1600999888777"
        )

    def test_non_product_url(self):
        assert extract_product_id_from_url("https://www.alibaba.com/trade/search?SearchText=test") is None

    def test_non_alibaba_url(self):
        assert extract_product_id_from_url("https://example.com/product-detail/foo_123.html") is None


class TestSearchUrlDetection:
    """Search URL detection."""

    def test_search_url(self):
        assert is_alibaba_search_url("https://www.alibaba.com/trade/search?SearchText=switch")

    def test_search_url_trailing_slash(self):
        assert is_alibaba_search_url("https://www.alibaba.com/trade/search/?SearchText=switch")

    def test_product_url_not_search(self):
        assert not is_alibaba_search_url("https://www.alibaba.com/product-detail/foo_123.html")

    def test_non_alibaba_not_search(self):
        assert not is_alibaba_search_url("https://example.com/trade/search?SearchText=test")


# ---------------------------------------------------------------------------
# The page clean-up
# ---------------------------------------------------------------------------


class TestHtmlPath:
    def test_the_header_and_chat_buttons_go_and_the_listing_stays(self):
        page = LISTING.read_text()
        assert "Sell on Alibaba.com" in page and "search-card-e-chat-now" in page

        soup, site = clean_html(page, url=LISTING_URL)
        markdown, _ = _html_to_markdown_sync(page, url=LISTING_URL)

        assert site == "alibaba"
        assert soup.select('[class*="header-wrapper"]') == []
        assert soup.select(".search-card-e-chat-now") == []
        for header_link in ("Sell on Alibaba.com", "Buyer Central", "Get the app", "Order protection"):
            assert header_link not in markdown, header_link
        assert "Shenzhen All-Define Electronic Technology Co., Ltd." in markdown
