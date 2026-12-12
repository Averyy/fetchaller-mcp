"""Tests for Costco content module: URL detection and the HTML path's clean-up."""

from pathlib import Path

import pytest

from fetchaller.content.costco import (
    is_costco,
    is_costco_category_url,
    is_costco_product_url,
    is_costco_search_url,
)
from fetchaller.content.html import _html_to_markdown_sync

# ---------------------------------------------------------------------------
# URL detection (content module)
# ---------------------------------------------------------------------------


class TestIsCostco:
    def test_www_com(self):
        assert is_costco("https://www.costco.com/anything")

    def test_www_ca(self):
        assert is_costco("https://www.costco.ca/anything")

    def test_bare_com(self):
        assert is_costco("https://costco.com/anything")

    def test_bare_ca(self):
        assert is_costco("https://costco.ca/anything")

    def test_non_costco(self):
        assert not is_costco("https://www.walmart.com/")

    def test_search_subdomain(self):
        assert not is_costco("https://search.costco.com/api/apps")


class TestIsCostcoProductUrl:
    def test_product_dot_pattern(self):
        assert is_costco_product_url(
            "https://www.costco.com/kirkland-paper-towels.product.100012345.html"
        )

    def test_p_path_pattern(self):
        assert is_costco_product_url("https://www.costco.com/p/kirkland-paper-towels")

    def test_category_not_product(self):
        assert not is_costco_product_url("https://www.costco.com/dog-food.html")

    def test_search_not_product(self):
        assert not is_costco_product_url("https://www.costco.com/s?keyword=towels")

    def test_non_costco(self):
        assert not is_costco_product_url("https://example.com/thing.product.123.html")


class TestIsCostcoSearchUrlContent:
    """Tests for the content module's is_costco_search_url (distinct from costco.search)."""

    def test_s_path(self):
        assert is_costco_search_url("https://www.costco.com/s?keyword=towels")

    def test_keyword_in_query(self):
        assert is_costco_search_url("https://www.costco.com/something?keyword=test")

    def test_product_not_search(self):
        assert not is_costco_search_url(
            "https://www.costco.com/kirkland.product.123.html"
        )

    def test_non_costco(self):
        assert not is_costco_search_url("https://example.com/s?keyword=test")


class TestIsCostcoCategoryUrlContent:
    def test_c_path(self):
        assert is_costco_category_url("https://www.costco.com/c/grocery")

    def test_non_category(self):
        assert not is_costco_category_url("https://www.costco.com/s?keyword=food")

    def test_non_costco(self):
        assert not is_costco_category_url("https://example.com/c/grocery")

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.costco.com/laptops.html",
            "https://www.costco.com/dog-food.html",
            "https://www.costco.ca/computers-tablets.html",
        ],
    )
    def test_legacy_html_category_paths(self, url):
        """``/<slug>.html`` is Costco's long-standing category shape.

        Only ``/c/<slug>`` was recognized, so these skipped the working search
        API and fell through to HTML that Akamai challenges.
        """

        assert is_costco_category_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            # Product pages also end in .html -- they must not be treated as
            # categories just because of the suffix.
            "https://www.costco.com/kirkland-signature-olive-oil.product.100334841.html",
            "https://www.costco.com/p/12345",
            # Nested paths are not category slugs.
            "https://www.costco.com/warehouse-locations/foo.html",
            "https://www.costco.com/",
        ],
    )
    def test_html_suffix_alone_is_not_a_category(self, url):
        assert not is_costco_category_url(url)


# ---------------------------------------------------------------------------
# Postprocessor, on a real product page (tests/fixtures/costco/, see its README)
# ---------------------------------------------------------------------------

LINDT_URL = "https://www.costco.ca/p/-/lindt-lindor-assortiment-de-chocolats-cornet-900-g/100462299?langId=-24"


def _lindt_page() -> str:
    markdown, _ = _html_to_markdown_sync(
        (Path(__file__).parent / "fixtures" / "costco" / "ca_product_lindt_100462299.html").read_text(),
        url=LINDT_URL,
    )
    return markdown


class TestPostprocessCostco:
    def test_the_product_survives_and_the_page_chrome_does_not(self):
        out = _lindt_page()

        assert out.startswith("# Lindt Lindor Assorted Chocolates Cornet, 900 g\n")
        assert "Item 145866" in out
        assert "| Brand | Lindt |" in out
        assert "- Made in Switzerland" in out
        for chrome in (
            "| Costco",
            "[Shop Lindt]",
            "Skip Images",
            "Online Price",
            "View Product Details",
            "Member Reviews",
            "Compare region updated",
            "Built At",
        ):
            assert chrome not in out, chrome

    def test_each_gallery_image_is_listed_once_without_its_preview_label(self):
        # costco.ca, 2026-12-10: the gallery draws each image three times
        # (preview, thumbnail, zoom) from gdx-assets.costco.com, which the
        # clean-up only recognised on costco-static.com.
        out = _lindt_page()

        assert out.count("/145866-894__1.avif") == 1
        assert out.count("/145866-894__3.avif") == 1
        assert "Enlarge Product Preview" not in out
