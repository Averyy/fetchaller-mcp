"""Soylent's Shopify stores, from real captures (tests/fixtures/soylent/README.md)."""

from pathlib import Path

import pytest

from fetchaller.content.html import _html_to_markdown_sync
from fetchaller.content.soylent import is_soylent

FIXTURES = Path(__file__).parent / "fixtures" / "soylent"
CA_PRODUCT = ("ca_product_soylent-drink-creamy-chocolate.html",
              "https://www.soylent.ca/products/soylent-drink-creamy-chocolate")
COM_PRODUCT = ("com_product_soylent-complete-energy-chocolate.html",
               "https://soylent.com/products/soylent-complete-energy-chocolate")
CA_COLLECTION = ("ca_collections_all.html", "https://www.soylent.ca/collections/all")


def _render(page: tuple[str, str]) -> str:
    name, url = page
    return _html_to_markdown_sync((FIXTURES / name).read_text(encoding="utf-8"), url=url)[0]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.soylent.ca/products/soylent-drink-creamy-chocolate", True),
        ("https://soylent.ca/collections/all", True),
        ("https://www.soylent.com/products/soylent-drink", True),
        ("https://soylent.com/collections/all", True),
        ("https://example.com/soylent", False),
        ("https://notsoylent.com/products", False),
    ],
)
def test_soylent_hosts(url, expected):
    assert is_soylent(url) is expected


class TestProductPage:
    def test_stock_count_is_read_from_the_store_data(self):
        """soylent.ca's gsf_conversion_data carries the variant's inventory; it is shown under the product."""
        md = _render(CA_PRODUCT)

        assert "# complete meal\n\n**Stock: 2459 units**" in md
        assert "__SOYLENT_" not in md

    def test_without_a_count_the_variant_availability_is_shown(self):
        md = _render(COM_PRODUCT)

        assert "# complete energy\n\n**Out of stock**" in md
        assert "this product is currently out of stock." in md
        assert "__SOYLENT_" not in md

    @pytest.mark.parametrize("page", [CA_PRODUCT, COM_PRODUCT], ids=["ca", "com"])
    def test_purchase_widget_and_review_ui_are_removed(self, page):
        md = _render(page)

        assert "20g plant protein" in md or "15g protein, 12 brain boosting nutrients" in md
        for noise in (
            "subscribe & save",
            "one-time purchase",
            "prepaid subscription",
            "why subscribe",
            "(/)",
            "sold out",
            "add to cart",
            "shop now",
            "view details",
            "duration:",
            "was this helpful",
            "write a review",
            "sort most recent",
            "verified buyer",
            "loading...",
            "things to consider",
            "us vs them",
            "best seller",
            "\ntitle\n",
        ):
            assert noise not in md.lower(), noise
        # The mobile and desktop copies of the benefits section collapse to one.
        assert md.lower().count("benefits of drinking soylent") == 1


def test_a_collection_page_claims_no_stock():
    """A collection page's gsf_conversion_data lists every product in it. The first one's quantity -- a blender
    bottle's 71 -- was printed under the collection heading as "Stock: 71 units" (2026-12-10)."""
    md = _render(CA_COLLECTION)

    assert "Stock:" not in md
    assert "In stock" not in md
    assert "Out of stock" not in md
