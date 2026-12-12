"""AliExpress on the fetch tool's HTML path: URL detection, the search-page intercept and the clean-up.

The pages are real captures (tests/fixtures/aliexpress/, see its README): the "ld2450" search page
read with SHOPPING_COUNTRY=GB, as its init-data alone and as its markup with scripts, styles and SVG
dropped, and a product page as the browser fallback rendered it.
"""

from pathlib import Path

from fetchaller.content.aliexpress import (
    extract_product_id_from_url,
    extract_search_products,
    is_aliexpress,
    is_aliexpress_search_url,
)
from fetchaller.content.html import _html_to_markdown_sync, clean_html

FIXTURES = Path(__file__).parent / "fixtures" / "aliexpress"
LD2450_URL = "https://www.aliexpress.com/w/wholesale-ld2450.html?page=1"


class TestIsAliexpress:
    """URL detection for AliExpress domains."""

    def test_www_aliexpress_com(self):
        assert is_aliexpress("https://www.aliexpress.com/item/123.html")

    def test_aliexpress_com(self):
        assert is_aliexpress("https://aliexpress.com/item/123.html")

    def test_mobile(self):
        assert is_aliexpress("https://m.aliexpress.com/item/123.html")

    def test_regional_subdomain(self):
        assert is_aliexpress("https://ko.aliexpress.com/item/123.html")

    def test_aliexpress_ru(self):
        assert is_aliexpress("https://aliexpress.ru/item/123.html")

    def test_aliexpress_us(self):
        assert is_aliexpress("https://www.aliexpress.us/item/123.html")

    def test_not_aliexpress(self):
        assert not is_aliexpress("https://example.com/aliexpress")

    def test_not_faliexpress(self):
        assert not is_aliexpress("https://faliexpress.com/item/123")

    def test_search_page(self):
        assert is_aliexpress("https://www.aliexpress.com/w/wholesale-esp32.html")


class TestExtractProductIdFromUrl:
    """Product ID extraction from AliExpress URLs (hostname-validated)."""

    def test_standard_product_url(self):
        assert extract_product_id_from_url("https://www.aliexpress.com/item/1005006367324382.html") == "1005006367324382"

    def test_mobile_url(self):
        assert extract_product_id_from_url("https://m.aliexpress.com/item/1005006367324382.html") == "1005006367324382"

    def test_regional_url(self):
        assert extract_product_id_from_url("https://ko.aliexpress.com/item/1005006367324382.html") == "1005006367324382"

    def test_url_with_query_params(self):
        assert extract_product_id_from_url(
            "https://www.aliexpress.com/item/1005006367324382.html?spm=a2g0o.detail"
        ) == "1005006367324382"

    def test_non_aliexpress_url_rejected(self):
        """Even if path matches, non-AliExpress hosts return None."""
        assert extract_product_id_from_url("https://example.com/item/1005006367324382.html") is None

    def test_search_url_returns_none(self):
        """Search pages don't have a product ID."""
        assert extract_product_id_from_url("https://www.aliexpress.com/w/wholesale-esp32.html") is None

    def test_without_html_extension(self):
        assert extract_product_id_from_url("https://www.aliexpress.com/item/1005006367324382") == "1005006367324382"


class TestIsAliexpressSearchUrl:
    """Search URL detection."""

    def test_standard_search(self):
        assert is_aliexpress_search_url("https://www.aliexpress.com/w/wholesale-esp32.html")

    def test_search_with_params(self):
        assert is_aliexpress_search_url("https://www.aliexpress.com/w/wholesale-esp32.html?page=2&sortType=price_asc")

    def test_search_multi_word(self):
        assert is_aliexpress_search_url("https://www.aliexpress.com/w/wholesale-usb-c-hub.html")

    def test_product_url_not_search(self):
        assert not is_aliexpress_search_url("https://www.aliexpress.com/item/123456789.html")

    def test_non_aliexpress_rejected(self):
        assert not is_aliexpress_search_url("https://example.com/w/wholesale-test.html")


class TestExtractSearchProducts:
    """The fetch tool's intercept of a search page."""

    def test_extracts_products_with_the_query_from_the_url(self):
        result = extract_search_products((FIXTURES / "search_ld2450_gb.html").read_text(), LD2450_URL)

        assert result.startswith('Search: "ld2450" | page 1 | 471 results\n\n1. 24G HLK-LD2450 MM Wave')
        assert "   Price: £0.99 -74% (new-shopper price, £2.94 off)" in result

    def test_returns_none_without_init_data(self):
        page = (FIXTURES / "item_1005006121923099_browser_render_gb.html").read_text()

        assert extract_search_products(page, "https://www.aliexpress.com/item/1005006121923099.html") is None


class TestHtmlPath:
    """CSS selectors and the clean-up applied when clean_html detects AliExpress."""

    def test_the_site_footer_goes_and_the_listing_stays(self):
        page = (FIXTURES / "search_ld2450_gb_markup.html").read_text()
        assert 'class="site-footer"' in page and "Alibaba Group" in page

        soup, site = clean_html(page, url=LD2450_URL)
        markdown, _ = _html_to_markdown_sync(page, url=LD2450_URL)

        assert site == "aliexpress"
        assert soup.select(".site-footer") == []
        assert "Alibaba Group" not in markdown
        assert "### 24G HLK-LD2450 MM Wave Human Body Motion Tracking Trajectory Radar Sensor Module" in markdown
