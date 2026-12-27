"""eBay search results, read from real search pages in both of its card designs.

Fixtures: https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5, recorded 2026-12-10 (the page eBay served
once wafer's browser cleared its splash challenge; ``su-item-card``), and four from 2026-12-25 (``s-card``):
https://www.ebay.de/sch/i.html?_nkw=thinkpad, https://www.ebay.com/sch/i.html?_nkw=rasbery+pie+5+8gb+bord,
https://www.ebay.fr/sch/i.html?_nkw=piles+aa+lot and https://www.ebay.com/sch/i.html?_nkw=zqxvjkwtrplm (no matches).
Scripts, styles, inline SVG and comments are trimmed (the pipeline drops them all; its output is unchanged)
and the IP-derived ship-to postal code is scrubbed. The 2026-12-25 pages are also cut: header, footer, filters
and most of their cards are left out (4 of 60 kept, 3 of 81 and 2 of 60). Their watch-list and tracking tokens are
blanked, and nothing kept is otherwise edited.
"""

from pathlib import Path

import pytest

from fetchaller.content.ebay import is_ebay_search_url
from fetchaller.content.html import _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures" / "ebay"
SEARCH_URL = "https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5"
SEARCH_HTML = (FIXTURES / "search_raspberry_pi_5.html").read_text()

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
    def test_cards_are_listed_with_what_each_says_and_a_clean_link(self, search_markdown):
        # eBay's 2026 cards (li.su-item-card) open with an image link to the item that carries no text; the
        # title is the second /itm/ link. Taking the first link's text dropped every card and the page fell
        # through to its raw markdown. The list keeps its layout through markdown conversion.
        markdown = search_markdown

        assert markdown.startswith(
            "# Raspberry Pi 5 for sale\n\n"
            "eBay Search Results | 608 results in one category that eBay chose; in all categories: "
            "https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5&_oac=1\n\n"
            "1. raspberry pi 5 8gb\n"
            "   $160.00 | Brand New | Buy It Now | +$10.95 delivery | Located in Singapore | 3 watchers | "
            "seller maxtro_0 0% positive (0)\n"
            "   https://www.ebay.com/itm/168913521389\n\n"
            "2. Raspberry Pi 5 1GB Cortex A76 Quad Core Processor 1GB LPDDR4X RAM Brand New\n"
            "   $85.00 | Brand New | or Best Offer | Shipping not specified | Located in United States | "
            "10 watchers | Save up to 13% when you buy more | seller avekhach_0 100% positive (31)\n"
            "   https://www.ebay.com/itm/800995339798\n\n"
        )
        assert (
            "4. Freenove Raspberry Pi 5 Case Kit Pro, M.2 NVMe SSD Slots, RGB Fans, OLED\n"
            "   $142.28 to $153.50 (was $180.59) | Brand New | Buy It Now | Free International Shipping | "
            "Located in China | 13+ watchers | seller nourhurshid 99.9% positive (4.2K)\n"
        ) in markdown
        assert "8 sold | 5.0 out of 5 stars (5 product ratings) | seller e-outlet-2018" in markdown
        assert markdown.endswith("\n\n[Next page: https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5&_pgn=2]")

    def test_a_carousel_among_the_results_is_not_a_result(self, search_markdown):
        # "Trending auctions" was listed as result 6: three auctions run into one, a current bid as its price.
        assert "Not Working: Raspberry Pi 5 Board" not in search_markdown
        assert "\n60. Raspberry Pi 5 PC Case with Cooling Fan & M.2 NVMe SSD Support\n" in search_markdown
        assert "\n61. " not in search_markdown

    def test_auctions_conditions_and_counts_read_on_a_site_in_another_language(self):
        """The brand stood where the condition belongs, so a listing for parts read as a working laptop; an auction's
        bid read as a price; and "10.000+" results as 10."""
        page = (FIXTURES / "search_thinkpad_de.html").read_text()
        markdown = _html_to_markdown_sync(page, url="https://www.ebay.de/sch/i.html?_nkw=thinkpad")[0]

        assert "eBay Search Results | 10.000+ results\n" in markdown
        assert (
            "3. lenovo thinkpad l14\n"
            "   EUR 30,00 | 0 Gebote · Noch 2 T (So, 07:32) | Lenovo | Nur Ersatzteile | Gewerblich | "
            "+EUR 17,49 Lieferung | seller sariates1978 98,6% positiv (702)\n"
        ) in markdown
        assert "   EUR 629,10 (was EUR 699,00) | Lenovo · Windows 11 Pro | Gebraucht | Gewerblich | " in markdown
        assert "| EUR 376,00 mit Gutschein | oder Preisvorschlag |" in markdown

    def test_ebays_notices_stand_above_the_results_they_are_about(self):
        """81 cards were listed under "28 results", with neither the spelling eBay searched for nor where its looser
        matches begin."""
        page = (FIXTURES / "search_misspelled.html").read_text()
        url = "https://www.ebay.com/sch/i.html?_nkw=rasbery+pie+5+8gb+bord"
        markdown = _html_to_markdown_sync(page, url=url)[0]

        assert (
            "eBay Search Results | 28 results\n\n"
            "## Including results for raspberry pi 5 8gb board. Search instead for rasbery pie 5 8gb bord\n\n"
            "1. Raspberry Pi 5 4GB 8GB 16GB Single Board"
        ) in markdown
        assert (
            "https://www.ebay.com/itm/227118703155\n\n"
            "## Results matching fewer words\n\n"
            "3. Raspberry Pi 5 Kit,Options for Kits"
        ) in markdown

    def test_a_unit_price_is_kept_unless_it_is_the_price(self):
        page = (FIXTURES / "search_piles_fr.html").read_text()
        markdown = _html_to_markdown_sync(page, url="https://www.ebay.fr/sch/i.html?_nkw=piles+aa+lot")[0]

        assert "\n   3,99 EUR à 29,99 EUR (0,75 EUR/Unité) | Neuf | Pro | Achat immédiat | " in markdown
        assert "\n   11,99 EUR | Neuf | Pro | Achat immédiat | +3,50 EUR pour la livraison | " in markdown

    def test_a_search_that_matches_nothing_says_so(self):
        """It read as a title over an empty "Results" heading."""
        page = (FIXTURES / "search_no_results.html").read_text()
        markdown = _html_to_markdown_sync(page, url="https://www.ebay.com/sch/i.html?_nkw=zqxvjkwtrplm")[0]

        assert markdown == "# Zqxvjkwtrplm for sale\n\neBay Search Results | 0 results"

    def test_cards_in_a_design_it_does_not_know_keep_title_price_and_link(self, monkeypatch):
        monkeypatch.setattr("fetchaller.content.ebay._CARD_ROWS", ".a-design-not-seen-yet")
        markdown = _html_to_markdown_sync(SEARCH_HTML, url=SEARCH_URL)[0]

        assert "\n1. raspberry pi 5 8gb\n   $160.00 | " in markdown
        assert "   https://www.ebay.com/itm/168913521389\n" in markdown
        assert "\n60. Raspberry Pi 5 PC Case with Cooling Fan" in markdown

    def test_only_the_extracted_results_are_returned(self, search_markdown):
        markdown = search_markdown

        assert "_skw=" not in markdown and "itmmeta" not in markdown  # tracking parameters stripped
        assert "## Results" not in markdown
        assert "![" not in markdown
