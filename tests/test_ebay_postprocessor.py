"""eBay product pages: URL detection, JSON-LD extraction and the markdown cleanup, on real listings.

Fixtures: https://www.ebay.com/itm/800995339798, recorded 2026-12-10, and an auction,
https://www.ebay.com/itm/198883390867, 2026-12-25. Scripts other than JSON-LD, styles, inline SVG and comments
are trimmed, and the auction's site header and footer (the pipeline drops them all; its output is unchanged).
The visitor's IP-derived ship-to postal code and country are scrubbed.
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
            "**Price:** USD 85.00\n"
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
        assert "4 available, 7 sold" in lines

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


class TestAuctionPage:
    def test_what_an_auction_stands_at_is_not_its_price(self):
        page = (Path(__file__).parent / "fixtures" / "ebay" / "item_198883390867.html").read_text()
        markdown = _html_to_markdown_sync(page, url="https://www.ebay.com/itm/198883390867")[0]

        assert "**Brand:** Raspberry Pi\n**Current bid:** USD 130.00 (1 bid, Ends in 3d)\n" in markdown
        assert "**Price:**" not in markdown
        # "New" beside "Condition:" was taken for a sold listing's sell prompt, which left the label blank.
        assert "Condition:\n\nNew\n" in markdown

    @pytest.mark.parametrize(
        ("address", "top_line", "status"),
        [
            (
                "https://www.ebay.com/itm/407448132862",
                "**Final bid:** USD 112.50 (37 bids, Ended: Dec 26, 2026 06:58:54 PST)",
                "Item sold on Sat, Dec 26 at 6:58 AM.",
            ),
            (
                "https://www.ebay.ca/itm/307343482095",
                "**Starting bid:** CAD 1.82 (0 bids, Ended: Dec 26, 2026 08:29:13 EST)",
                "Bidding ended on Sat, Dec 26 at 8:29.",
            ),
        ],
        ids=["sold", "no bids, in another currency than the site's"],
    )
    def test_an_auction_that_is_over_gives_its_last_bid_and_end(self, address, top_line, status):
        """Recorded 2026-12-26, hours after each ended, and cut to price, condition and status."""
        page = (Path(__file__).parent / "fixtures" / "ebay" / f"item_{address.rpartition('/')[2]}.html").read_text()
        markdown = _html_to_markdown_sync(page, url=address)[0]

        assert f"\n{top_line}\n" in markdown
        assert f"\n{status}" in markdown
