"""eBay search results, read from a real search page.

Fixture: https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5, recorded 2026-12-10 (the page eBay served
once wafer's browser cleared its splash challenge). Scripts, styles, inline SVG and comments are trimmed
(the pipeline drops them all; its output is unchanged) and the IP-derived ship-to postal code is scrubbed.
"""

from pathlib import Path

import pytest

from fetchaller.content.ebay import is_ebay_search_url
from fetchaller.content.html import _html_to_markdown_sync

SEARCH_URL = "https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5"
SEARCH_HTML = (Path(__file__).parent / "fixtures" / "ebay" / "search_raspberry_pi_5.html").read_text()

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestIsEbaySearchUrl:
    def test_standard_search(self):
        assert is_ebay_search_url("https://www.ebay.com/sch/i.html?_nkw=bicycle")

    def test_category_search(self):
        assert is_ebay_search_url("https://www.ebay.com/sch/Bikes/177831/bn_1865546")

    def test_ebay_ca(self):
        assert is_ebay_search_url("https://www.ebay.ca/sch/i.html?_nkw=bicycle")

    def test_product_page_not_search(self):
        assert not is_ebay_search_url("https://www.ebay.com/itm/123456789")

    def test_non_ebay(self):
        assert not is_ebay_search_url("https://example.com/sch/i.html?_nkw=bicycle")


# ---------------------------------------------------------------------------
# The search page through the pipeline
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def search_markdown() -> str:
    return _html_to_markdown_sync(SEARCH_HTML, url=SEARCH_URL)[0]


class TestSearchPage:
    def test_cards_are_listed_with_price_condition_delivery_and_a_clean_link(self, search_markdown):
        # eBay's 2026 cards (li.su-item-card) open with an image link to the item that carries no text; the
        # title is the second /itm/ link. Taking the first link's text dropped every card and the page fell
        # through to its raw markdown. Delivery is one span in a row of them, and a "Freenove" title is not
        # free shipping. The list keeps its layout through markdown conversion.
        markdown = search_markdown

        assert markdown.startswith(
            "# Raspberry Pi 5 for sale\n\n"
            "eBay Search Results | 608 results\n\n"
            "1. raspberry pi 5 8gb\n"
            "   $160.00 | Brand New | +$10.95 delivery\n"
            "   https://www.ebay.com/itm/168913521389\n\n"
            "2. Raspberry Pi 5 1GB Cortex A76 Quad Core Processor 1GB LPDDR4X RAM Brand New\n"
            "   $85.00 | Brand New | Shipping not specified\n"
            "   https://www.ebay.com/itm/800995339798\n\n"
        )
        assert (
            "4. Freenove Raspberry Pi 5 Case Kit Pro, M.2 NVMe SSD Slots, RGB Fans, OLED\n"
            "   $142.28 to $153.50 | Brand New | Free International Shipping\n"
        ) in markdown
        assert "62. Raspberry Pi 5 PC Case with Cooling Fan & M.2 NVMe SSD Support\n" in markdown

    def test_only_the_extracted_results_are_returned(self, search_markdown):
        markdown = search_markdown

        assert "_skw=" not in markdown and "itmmeta" not in markdown  # tracking parameters stripped
        assert "## Results" not in markdown
        assert "![" not in markdown
