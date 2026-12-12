"""eBay product pages: URL detection, JSON-LD extraction and the markdown cleanup, on a real listing.

Fixture: https://www.ebay.com/itm/800995339798, recorded 2026-12-10. Scripts other than JSON-LD, styles,
inline SVG and comments are trimmed (the pipeline drops them all; its output is unchanged). The visitor's
IP-derived ship-to postal code and country are scrubbed.
"""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from fetchaller.content.ebay import extract_ebay_jsonld, is_ebay
from fetchaller.content.html import _html_to_markdown_sync

ITEM_URL = "https://www.ebay.com/itm/800995339798"
ITEM_HTML = (Path(__file__).parent / "fixtures" / "ebay" / "item_800995339798.html").read_text()
TITLE = "Raspberry Pi 5 1GB Cortex A76 Quad Core Processor 1GB LPDDR4X RAM Brand New"


@pytest.fixture(scope="module")
def item_markdown() -> str:
    return _html_to_markdown_sync(ITEM_HTML, url=ITEM_URL)[0]


class TestIsEbay:
    """URL detection for eBay domains."""

    def test_ebay_com(self):
        assert is_ebay("https://www.ebay.com/itm/123456789")

    def test_ebay_ca(self):
        assert is_ebay("https://www.ebay.ca/itm/123456789")

    def test_ebay_co_uk(self):
        assert is_ebay("https://www.ebay.co.uk/itm/123456789")

    def test_ebay_de(self):
        assert is_ebay("https://www.ebay.de/itm/123456789")

    def test_ebay_com_au(self):
        assert is_ebay("https://www.ebay.com.au/itm/123456789")

    def test_ebay_fr(self):
        assert is_ebay("https://www.ebay.fr/itm/123456789")

    def test_ebay_no_www(self):
        assert is_ebay("https://ebay.com/itm/123456789")

    def test_not_ebay(self):
        assert not is_ebay("https://example.com/ebay")

    def test_not_fake_ebay(self):
        assert not is_ebay("https://notebay.com/page")


class TestExtractEbayJsonld:
    def test_malformed_json_ld_is_skipped(self):
        soup = BeautifulSoup(
            '<html><body><script type="application/ld+json">not valid json</script></body></html>', "lxml"
        )
        extract_ebay_jsonld(soup)
        assert soup.find(id="ebay-jsonld-marker") is None


class TestProductPage:
    def test_product_json_ld_sits_under_the_one_title_heading(self, item_markdown):
        # The page carries an ItemPage block before the Product one; only the Product is read. The title
        # heading eBay repeats above the price appears once.
        assert item_markdown.startswith(
            f"# {TITLE}\n\n"
            "**Brand:** Raspberry Pi\n"
            "**Price:** USD 85.0\n"
            "**Condition:** New\n"
            "**Availability:** InStock\n\n"
        )
        assert item_markdown.count(f"# {TITLE}") == 1

    def test_page_chrome_is_removed_and_the_listing_kept(self, item_markdown):
        lines = item_markdown.splitlines()
        for noise in (
            "SAVE UP TO", "Picture 1 of 3", "Have one to sell?", "Sell one like this", "Seller's other items",
            "Quantity:", "4 available7 sold", "Buy It Now", "Add to cart", "Make offer", "Add to Watchlist",
            "People want this", "See details", "Special financing", "Shop with confidence",
            "eBay Money Back Guarantee", "About this item", "Seller assumes all responsibility",
            "eBay item number", "Last updated on", "Read more", "More to explore", "Shop Top Sellers",
            "Best Sellers", "Top Rated", "Related searches",
        ):
            assert noise not in item_markdown, noise
        assert "Share" not in lines and "10" not in lines

        assert "Seller does not accept returns.\n" in item_markdown
        assert "Located in: Glendale, California, United States" in item_markdown
        assert "## Item specifics\n\nCondition\n:   New: A brand-new, unused, unopened" in item_markdown
        assert "Graphics Processing Type\n:   Integrated/On-Board Graphics" in item_markdown
        assert "Country of Origin\n:   United Kingdom" in item_markdown

    def test_the_condition_beside_the_price_keeps_its_value(self, item_markdown):
        # A bare "New" line was dropped as a sold listing's sell prompt, taking the item's condition with it.
        assert "Condition\n\nNew\n\nHard Drive Capacity\n\n1 GB" in item_markdown

    def test_payments_keeps_its_label_when_it_lists_a_method(self, item_markdown):
        # "Payments:" was removed whenever a blank line followed it, which is always: the payment method
        # then read as part of the returns policy.
        assert "Returns:\n\nSeller does not accept returns.\n\nPayments:\n\nMoney Order." in item_markdown
