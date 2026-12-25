"""Amazon product pages on the HTML path: URL detection, page cleanup and prices.

The pages are real captures (tests/fixtures/amazon/, 2026-12-10), trimmed of
scripts, styles and SVG and scrubbed of the visitor's delivery location and IP
address; see the README there.
"""

from pathlib import Path

from bs4 import BeautifulSoup

from fetchaller.content.amazon import is_amazon, normalize_prices
from fetchaller.content.html import _html_to_markdown_sync
from tests.test_fetch_integration import (
    _PARSER_BUDGET,
    _PATCH_SSRF,
    MockWaferSession,
    _patch_wafer,
    answering,
)

FIXTURES = Path(__file__).parent / "fixtures" / "amazon"
COM_URL = "https://www.amazon.com/dp/B09B8V1LZ3"
CA_URL = "https://www.amazon.ca/dp/B0D1XD1ZV3"


def _page(name: str) -> str:
    return (FIXTURES / name).read_text()


def _render(name: str, url: str) -> str:
    return _html_to_markdown_sync(_page(name), url=url)[0]


class TestIsAmazon:
    """URL detection for all Amazon TLDs."""

    def test_amazon_ca(self):
        assert is_amazon("https://www.amazon.ca/dp/B0D1XD1ZV3")

    def test_amazon_com(self):
        assert is_amazon("https://www.amazon.com/dp/B123")

    def test_amazon_co_uk(self):
        assert is_amazon("https://www.amazon.co.uk/dp/B123")

    def test_amazon_de(self):
        assert is_amazon("https://www.amazon.de/dp/B123")

    def test_amazon_co_jp(self):
        assert is_amazon("https://www.amazon.co.jp/dp/B123")

    def test_amazon_com_au(self):
        assert is_amazon("https://www.amazon.com.au/dp/B123")

    def test_amazon_no_www(self):
        assert is_amazon("https://amazon.ca/dp/B123")

    def test_not_amazon(self):
        assert not is_amazon("https://example.com/amazon")

    def test_not_famazon(self):
        assert not is_amazon("https://famazon.com/dp/B123")


class TestProductPage:
    def test_the_product_survives_and_the_page_chrome_does_not(self):
        out = _render("amazon_ca_dp_B0D1XD1ZV3.html", CA_URL)

        assert out.startswith("# Apple AirPods Pro (2nd Generation) Wireless Ear Buds with USB-C Charging")
        assert "4.6 out of 5 stars" in out
        assert "| Brand | Apple |" in out
        assert "# About this item" in out
        assert "- CUSTOMIZABLE FIT — Includes four pairs of silicone tips (XS, S, M, L)" in out
        for chrome in (
            "Sponsored",
            "Show More",
            "Report an issue",
            "Product summary presents",
            "Sign in to continue",
            "See more reviews",
            "Update location",
        ):
            assert chrome not in out, chrome

    def test_the_paging_controls_of_a_carousel_are_dropped(self):
        out = _render("amazon_com_dp_B09B8V1LZ3.html", COM_URL)

        assert "Page 1 of" not in out
        assert "Start over" not in out

    def test_the_report_an_issue_line_that_names_the_seller_is_dropped(self):
        # amazon.com, 2026-12-10: the line reads "... with this product or
        # seller" and is not a link; only "... with this product" was matched.
        out = _render("amazon_com_dp_B09B8V1LZ3.html", COM_URL)

        assert "Report an issue" not in out
        assert "Designed to protect your privacy" in out

    @_PATCH_SSRF
    async def test_amabot_slots_are_dropped_and_their_skeleton_is_no_placeholder(self, _mock_ssrf):
        # amazon.com, 2026-12-10: #pocdAmabot_feature_div ships an empty
        # skeleton spinner the page fills after load, so fetch warned that part
        # of the page was still loading; #banyan-discover-carousel-amabot is an
        # Alexa+ promo. Amabot slots are merchandising, not the product.
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(answering("fetch_integration/amazon_com_dp_B09B8V1LZ3"))
        with _patch_wafer(session):
            result = await fetch_url(COM_URL, timeout=_PARSER_BUDGET, max_tokens=200_000)
        out = result["content"]

        assert "possibly_js_rendered" not in out
        assert "Learn more about Alexa+" not in out
        assert "# Amazon Echo Dot (5th gen), Vibrant sounding speaker" in out
        assert "Designed to protect your privacy" in out

    def test_the_verified_purchase_label_is_dropped_now_that_it_is_a_link(self):
        # amazon.ca, 2026-12-10: every review carried
        # "[Verified Purchase](/gp/help/...)"; only the bare label was matched.
        out = _render("amazon_ca_dp_B0D1XD1ZV3.html", CA_URL)

        assert "Verified Purchase" not in out
        assert "Reviewed in the United States on December 3, 2024" in out


class TestDealBadge:
    def test_the_hidden_countdown_templates_are_dropped_and_the_badge_stays(self):
        out = _render("amazon_ca_dp_B09B8V1LZ3_deal.trimmed.html", "https://www.amazon.ca/dp/B09B8V1LZ3")

        assert "NO_OF_" not in out
        assert "Limited-time deal" in out
        assert "$44.99" in out


class TestPrices:
    def test_a_carousel_price_missing_its_decimal_is_rebuilt_from_its_parts(self):
        # amazon.com ships "$4999" as the screen-reader text of $49.99, with an
        # empty a-price-decimal, on its carousel cards.
        out = _render("amazon_com_dp_B09B8V1LZ3.html", COM_URL)

        assert "[1 offer from $49.99](" in out
        assert "[5 offers from $22.07](" in out
        assert "4999" not in out
        assert "2207" not in out

    def test_a_well_formed_price_keeps_its_amount_once(self):
        soup = BeautifulSoup(_page("amazon_ca_dp_B0D1XD1ZV3.html"), "html.parser")
        normalize_prices(soup)

        texts = [price.get_text() for price in soup.select("span.a-price") if price.find(class_="a-offscreen")]
        assert "$26.95" in texts
        assert "$109.99" in texts
        assert not [text for text in texts if text.count("$") > 1]
