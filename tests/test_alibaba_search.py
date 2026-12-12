"""Alibaba.com search: URLs, the listing page's offers, the pro-search shell and the search flow.

Every Alibaba answer here is a real capture (tests/fixtures/alibaba/, see its README): the listing pages
for "usb c cable" (US$1-2 band, six offers kept) and "50 50 mix" (three kept), and the "pro search" app
shell /trade/search answered "50/50 mix" with, all on 2026-12-10, when /trade/search drew the shell on
all three tries and then the spaced listing page. Malformed and hostile offers are built inline: they
are inputs meant to break the parser or forge a link, not Alibaba's.
"""

import asyncio
import json
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import pytest

from fetchaller.alibaba.search import (
    _format_offer,
    _format_search_results,
    _has_usable_offer,
    _offer_product_url,
    _offer_title,
    _parse_search_html,
    _products_url,
    _trade_search_url,
    search_alibaba,
)
from fetchaller.content.alibaba import extract_search_data, is_pro_search_shell, is_zero_result_page

FIXTURES = Path(__file__).parent / "fixtures" / "alibaba"
USB_C = (FIXTURES / "products_usb_c_cable_pricef1_pricet2.html").read_text()
USB_C_URL = "https://www.alibaba.com/products/usb_c_cable.html?pricef=1&pricet=2"
MIX = (FIXTURES / "products_50_50_mix.html").read_text()
SHELL = (FIXTURES / "trade_search_pro_search_shell.html").read_text()

USB_C_OFFERS = extract_search_data(USB_C)["offerResultData"]["offers"]
MIX_OFFERS = extract_search_data(MIX)["offerResultData"]["offers"]
RATED = USB_C_OFFERS[0]  # ★4.8, 19 reviews, supplier service and shipping time 4.7
UNRATED = USB_C_OFFERS[4]  # every score "0.0", no reviews


def _sse10_page(offers: list) -> str:
    """Hostile or malformed offers in the page's own two assignments."""
    data = {"offerResultData": {"offers": offers, "totalCount": len(offers)}}
    return (
        "<script>window.__page__data_sse10={};</script>"
        f"<script>window.__page__data_sse10._offer_list = {json.dumps(data)}</script>"
    )


def _offer(**fields) -> dict:
    """A hostile or malformed offer."""
    return {"enPureTitle": "Substantive Widget", "price": "US$1.00", "productId": "1600123456789", **fields}


def _titles(content: str) -> list[str]:
    return [line.split(". ", 1)[1] for line in content.splitlines() if line[:1].isdigit() and ". " in line]


class TestExtractSearchData:
    """window.__page__data_sse10 extraction."""

    def test_reads_the_offer_list(self):
        result = extract_search_data(USB_C)

        assert result["keyword"] == "usb c cable"
        assert result["offerResultData"]["totalCount"] == 71050
        assert len(result["offerResultData"]["offers"]) == 6

    def test_a_page_without_search_data_has_none(self):
        assert extract_search_data(SHELL) is None

    def test_no_offer_list_returns_none(self):
        html = "<script>window.__page__data_sse10={};</script><script>window.__page__data_sse10._header = {};</script>"
        assert extract_search_data(html) is None

    def test_nested_json_with_special_chars(self):
        """Handles deeply nested JSON with escaped strings."""
        result = extract_search_data(_sse10_page([_offer(enPureTitle='Widget "Pro" {v2}')]))
        assert result["offerResultData"]["offers"][0]["enPureTitle"] == 'Widget "Pro" {v2}'


class TestFormatOffer:
    """Individual offer formatting."""

    def test_formats_a_listed_offer(self):
        result = _format_offer(1, RATED)

        assert result.splitlines()[:4] == [
            "1. Type-C Data Cable USB 3.2 To Type c 10Gbps Hard Drive Cable Car 3A 60W Fast Charge Cable",
            "   Price: $0.9962-1.15",
            "   MOQ: Min. order: 50 pieces",
            "   ★4.8 (19 reviews)",
        ]
        assert result.splitlines()[-1] == (
            "   https://www.alibaba.com/product-detail/Type-C-Data-Cable-USB-3_1600670100526.html?s=p"
        )
        assert "Customizable" not in result
        assert "Customizable" in _format_offer(3, USB_C_OFFERS[2])

    def test_shipping_time_is_a_review_score_not_a_duration(self):
        # An offer's shippingTime is its reviewers' "Shipping Time" score out of
        # 5 (the product page's latitudeType "shippingTime", 4.7 here), not a
        # number of days. It printed as "Ships: 4.7".
        assert RATED["shippingTime"] == "4.7"

        result = _format_offer(1, RATED)

        assert "Ships:" not in result
        assert (
            "   Shenzhen All-Define Electronic Technology Co., Ltd. | CN | 18 yrs | service ★4.7 | shipping time ★4.7"
            in result
        )

    def test_an_unrated_offer_shows_no_zero_star_scores(self):
        # Alibaba sends "0.0" for every score of an offer nobody has reviewed,
        # which printed as "★0.0 (0 reviews)" and "service ★0.0".
        assert (UNRATED["reviewScore"], UNRATED["reviewCount"], UNRATED["supplierService"]) == ("0.0", 0, "0.0")

        result = _format_offer(5, UNRATED)

        assert "★" not in result
        assert "reviews" not in result
        assert "   Shenzhen Wellon Technology Co., Ltd. | CN | 1 yr\n" in result

    def test_the_title_field_is_the_offer_title_without_its_markup(self):
        # Each offer's "title" bolds the matched words, inside a word too
        # ("Type-<b>C</b>"); enPureTitle is the same text plain. Stripping the
        # markup read it as "Type- C".
        assert "<b>" in RATED["title"]
        assert _offer_title({"title": RATED["title"]}) == RATED["enPureTitle"]

    def test_formats_minimal_offer(self):
        """Missing fields don't crash."""
        offer = {"enPureTitle": "Basic Widget"}
        result = _format_offer(1, offer)
        assert "1. Basic Widget" in result

    @pytest.mark.parametrize(
        "offer",
        [
            {
                "enPureTitle": "Widget",
                "price": "US$1.00",
                "productUrl": "http://www.alibaba.com/product-detail/X_1600123456789.html",
            },
            {
                "enPureTitle": "Widget",
                "price": "US$1.00",
                "productUrl": "https://alibaba.com.evil.test/product-detail/X_1600123456789.html",
            },
            {
                "enPureTitle": "Widget",
                "price": "US$1.00",
                "productUrl": "https://user@www.alibaba.com/product-detail/X_1600123456789.html",
            },
            {
                "enPureTitle": "Widget",
                "price": "US$1.00",
                "productUrl": "https://www.alibaba.com/trade/search_1600123456789.html",
            },
            {
                "enPureTitle": "Widget",
                "price": "US$1.00",
                "productId": "1600123456789",
                "productUrl": "https://www.alibaba.com/product-detail/X_1600123456790.html",
            },
        ],
    )
    def test_rejects_untrusted_or_mismatched_product_url(self, offer):
        assert _offer_product_url(offer) is None

    def test_accepts_strict_bare_product_id(self):
        assert _offer_product_url({"productId": "1600123456789"}) == (
            "https://www.alibaba.com/product-detail/_1600123456789.html"
        )

    def test_non_finite_optional_metadata_is_omitted(self):
        result = _format_offer(
            1,
            _offer(companyName=float("inf"), reviewScore=float("nan"), reviewCount=float("-inf")),
        )

        assert "inf" not in result.lower()
        assert "nan" not in result.lower()

    @pytest.mark.parametrize(
        "value",
        ["NaN", "Infinity", "1e400", "-1", "5.1"],
    )
    def test_invalid_string_numeric_metadata_is_omitted(self, value):
        result = _format_offer(1, _offer(reviewScore=value, reviewCount=value, supplierService=value, shippingTime=value))

        assert "review" not in result
        assert "★" not in result

    @pytest.mark.parametrize(
        "override",
        [
            {"enPureTitle": ""},
            {"enPureTitle": "1600123456789"},
            {"enPureTitle": "1.2"},
            {"enPureTitle": "²Ⅻ①"},
            {"enPureTitle": "..."},
            {"price": "Contact supplier"},
            {"price": "US$0.00"},
            {"price": "Minimum order 100 pieces"},
            {"price": "US$-1.00"},
            {"productId": "1234"},
            {"productUrl": ("https://evil.test/product-detail/Widget_1600123456789.html")},
        ],
    )
    def test_rejects_nonsemantic_offer_shells(self, override):
        assert not _has_usable_offer(_offer(**override))

    def test_every_listed_offer_is_usable(self):
        assert all(_has_usable_offer(offer) for offer in USB_C_OFFERS + MIX_OFFERS)


class TestFormatSearchResults:
    """Search results list formatting."""

    def test_header_includes_query_and_page(self):
        result = _format_search_results([], "waterproof switch", 1, 0)
        assert '"waterproof switch"' in result
        assert "page 1" in result

    def test_no_products_message(self):
        result = _format_search_results([], "nonexistent", 1, 0)
        assert "No products found" in result

    def test_numbers_sequentially(self):
        result = _format_search_results(USB_C_OFFERS[:2], "usb c cable", 1, 71050)

        assert _titles(result) == [USB_C_OFFERS[0]["enPureTitle"], USB_C_OFFERS[1]["enPureTitle"]]
        assert "\n2. Proove GridLine USB-A to USB-C" in result

    def test_page_2_numbering(self):
        """Page 2 continues numbering from page 1 (48 per page)."""
        result = _format_search_results(USB_C_OFFERS[:1], "usb c cable", 2, 71050)
        assert "\n49. Type-C Data Cable" in result


class TestSearchUrls:
    """Search URL construction: the keyword listing page first, /trade/search as fallback."""

    def test_listing_page_is_the_slug(self):
        assert _products_url("usb c cable") == "https://www.alibaba.com/products/usb_c_cable.html"

    def test_listing_page_encodes_what_the_slug_can_carry(self):
        url = _products_url("wireless & power")
        assert url == "https://www.alibaba.com/products/wireless_%26_power.html"
        assert _products_url("c++ book") == "https://www.alibaba.com/products/c%2B%2B_book.html"

    @pytest.mark.parametrize("query", ["50/50 mix", "usb_c", "   "])
    def test_queries_the_slug_cannot_carry_have_no_listing_page(self, query):
        # "50/50 mix" came back as the keyword "50" even percent-encoded, and an
        # underscore reads as a space (2026-11-02).
        assert _products_url(query) is None

    def test_page_sort_and_price_band_use_the_sites_names(self):
        url = _products_url("switch", page=2, sort="orders", min_price=1, max_price=10)
        query = parse_qs(urlparse(url).query)

        assert query == {"page": ["2"], "sortType": ["prodSold180"], "pricef": ["1"], "pricet": ["10"]}

    def test_page_1_and_relevance_sort_are_omitted(self):
        assert _products_url("switch", page=1, sort="default") == "https://www.alibaba.com/products/switch.html"

    @pytest.mark.parametrize("sort", ["price_asc", "price_desc"])
    def test_price_sorts_send_no_sort_type(self, sort):
        # sortType=PRICE_ASC and PRICE_DESC answered the same unsorted list.
        assert "sortType" not in _products_url("switch", sort=sort)
        assert "sortType" not in _trade_search_url("switch", sort=sort)

    def test_price_bounds_never_use_exponent_notation(self):
        url = _products_url("switch", min_price=1e20, max_price=2.5)
        query = parse_qs(urlparse(url).query)

        assert query["pricef"] == ["100000000000000000000"]
        assert query["pricet"] == ["2.5"]

    def test_trade_search_is_the_sites_own_form(self):
        url = _trade_search_url("50/50  mix", page=3, min_price=2)
        parsed = urlparse(url)
        query = parse_qs(parsed.query)

        assert parsed.path == "/trade/search"
        assert query["keywords"] == ["50/50 mix"]
        assert query["originKeywords"] == ["50/50 mix"]
        assert query["IndexArea"] == ["product_en"]
        assert query["page"] == ["3"]
        assert query["pricef"] == ["2"]
        assert "minPrice" not in query


class TestParseSearchHtml:
    """Full parse flow from HTML to formatted content."""

    def test_parses_a_listing_page(self):
        result = _parse_search_html(USB_C, "usb c cable", 1)

        assert result["content"].startswith('Search: "usb c cable" | page 1 | 71050 results\n\n1. Type-C Data Cable')
        assert _titles(result["content"]) == [offer["enPureTitle"] for offer in USB_C_OFFERS]

    def test_filters_invalid_offers_but_keeps_valid_results(self):
        offers = [
            _offer(enPureTitle="Challenge Shell", price="Contact supplier", productId="1600123456788"),
            _offer(enPureTitle="Real Switch"),
            {
                "enPureTitle": "Wrong Host",
                "price": "US$2.00",
                "productUrl": "https://evil.test/product-detail/Wrong_1600123456790.html",
            },
        ]

        result = _parse_search_html(_sse10_page(offers), "switch", 1)

        assert result is not None
        assert "Real Switch" in result["content"]
        assert "Challenge Shell" not in result["content"]
        assert "Wrong Host" not in result["content"]

    def test_returns_none_when_only_nonsemantic_offers_exist(self):
        page = _sse10_page([_offer(enPureTitle="1600123456789", price="US$0.00")])
        assert _parse_search_html(page, "switch", 1) is None

    def test_the_pro_search_shell_has_no_results(self):
        assert _parse_search_html(SHELL, "50/50 mix", 1) is None

    def test_valid_oversized_offer_array_is_capped_before_formatting(self):
        offers = [
            {
                "enPureTitle": f"Bounded Widget {index}",
                "price": "US$1.00",
                "productId": str(1600000000000 + index),
            }
            for index in range(10_000)
        ]

        result = _parse_search_html(_sse10_page(offers), "widget", 1)

        assert result is not None
        assert result["content"].count("https://www.alibaba.com/product-detail/") == 48
        assert "Bounded Widget 47" in result["content"]
        assert "Bounded Widget 48" not in result["content"]
        assert len(result["content"]) < 100_000

    def test_search_output_cap_names_any_omitted_products(self):
        slug = "s" * 3000
        offers = [
            {
                "enPureTitle": f"Large URL Widget {index}",
                "price": "US$1.00",
                "productId": str(1600000000000 + index),
                "productUrl": (
                    "https://www.alibaba.com/product-detail/"
                    f"{slug}_{1600000000000 + index}.html"
                ),
            }
            for index in range(48)
        ]

        content = _format_search_results(offers, "widget", 1, 48)

        assert len(content) <= 100_000
        assert "Additional products omitted" in content


class TestPageKinds:
    def test_the_pro_search_shell_is_recognised(self):
        assert is_pro_search_shell(SHELL)

    def test_a_listing_page_is_neither_the_shell_nor_a_zero_result(self):
        for page in (USB_C, MIX):
            assert not is_pro_search_shell(page)
            assert not is_zero_result_page(page)
        assert not is_zero_result_page(SHELL)


class TestSearchIntegration:
    """End-to-end search, fetch_url answering with the recorded pages."""

    @pytest.fixture(autouse=True)
    def _skip_rate_limit(self):
        with patch("fetchaller.alibaba.search.alibaba_limiter.wait", new_callable=AsyncMock):
            yield

    @staticmethod
    def _urls(mock_fetch) -> list[str]:
        return [call.kwargs["url"] for call in mock_fetch.await_args_list]

    @pytest.mark.asyncio
    @patch("fetchaller.alibaba.search.fetch_url", new_callable=AsyncMock)
    async def test_listing_page_is_one_request(self, mock_fetch):
        mock_fetch.return_value = {"content": USB_C}

        result = await search_alibaba("usb c cable", min_price=1, max_price=2)

        assert result["content"].startswith('Search: "usb c cable" | page 1 | 71050 results')
        assert self._urls(mock_fetch) == [USB_C_URL]
        assert 0 < mock_fetch.await_args.kwargs["timeout"] <= 180

    @pytest.mark.asyncio
    @patch("fetchaller.alibaba.search.fetch_url", new_callable=AsyncMock)
    async def test_explicit_timeout_reaches_browser_capable_fetch(self, mock_fetch):
        """Callers can budget enough time for repeated live Baxia attempts."""
        mock_fetch.return_value = {"content": USB_C}

        result = await search_alibaba("usb c cable", min_price=1, max_price=2, timeout=240)

        assert "content" in result
        assert 0 < mock_fetch.await_args.kwargs["timeout"] <= 240

    @pytest.mark.asyncio
    @patch("fetchaller.alibaba.search.fetch_url", new_callable=AsyncMock)
    async def test_limiter_wait_consumes_the_end_to_end_timeout(self, mock_fetch, virtual_clock):
        async def delayed_wait(*, extra_delay):
            assert extra_delay == 2.0
            await asyncio.sleep(0.05)

        with patch(
            "fetchaller.alibaba.search.alibaba_limiter.wait",
            side_effect=delayed_wait,
        ):
            started = time.monotonic()
            result = await search_alibaba("widget", timeout=0.01)
            elapsed = time.monotonic() - started

        assert result == {
            "error": (
                "Request timed out after 0.01s. "
                "Try increasing the timeout parameter for slow servers."
            )
        }
        assert elapsed == pytest.approx(0.01)
        mock_fetch.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("fetchaller.alibaba.search.fetch_url", new_callable=AsyncMock)
    async def test_queued_limiter_caller_expires_without_late_fetch(self, mock_fetch, virtual_clock):
        mock_fetch.return_value = {"content": USB_C}
        lock = asyncio.Lock()
        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        wait_count = 0

        async def queued_wait(*, extra_delay):
            nonlocal wait_count
            assert extra_delay == 2.0
            async with lock:
                wait_count += 1
                if wait_count == 1:
                    first_entered.set()
                    await release_first.wait()

        async def inline_to_thread(fn, *args, **kwargs):
            # The parse runs on a worker thread while the first call's deadline is pending,
            # and virtual_clock jumps to that deadline if the thread has not answered yet.
            return fn(*args, **kwargs)

        with (
            patch("fetchaller.alibaba.search.alibaba_limiter.wait", side_effect=queued_wait),
            patch("fetchaller.alibaba.search.asyncio.to_thread", side_effect=inline_to_thread),
        ):
            first = asyncio.create_task(search_alibaba("usb c cable", min_price=1, max_price=2, timeout=0.2))
            await first_entered.wait()
            second = await search_alibaba("second", timeout=0.01)
            release_first.set()
            first_result = await first

        assert "Type-C Data Cable" in first_result["content"]
        assert "timed out after 0.01s" in second["error"]
        assert self._urls(mock_fetch) == [USB_C_URL]

    @pytest.mark.asyncio
    @patch("fetchaller.alibaba.search.fetch_url", new_callable=AsyncMock)
    async def test_synchronous_parse_is_inside_end_to_end_timeout(self, mock_fetch, virtual_clock):
        mock_fetch.return_value = {"content": USB_C}
        release = threading.Event()

        def slow_parse(*_args):
            release.wait(5)
            return {"content": "too late"}

        try:
            with patch("fetchaller.alibaba.search._parse_search_html", side_effect=slow_parse):
                started = time.monotonic()
                result = await search_alibaba("usb c cable", min_price=1, max_price=2, timeout=0.01)
                elapsed = time.monotonic() - started
        finally:
            release.set()

        assert "timed out after 0.01s" in result["error"]
        assert elapsed == pytest.approx(0.01)

    @pytest.mark.asyncio
    @patch("fetchaller.alibaba.search.fetch_url", new_callable=AsyncMock)
    async def test_fetch_error_propagates(self, mock_fetch):
        """fetch_url error is returned directly."""
        mock_fetch.return_value = {"error": "Connection failed"}

        result = await search_alibaba("widget")
        assert "error" in result
        assert "Connection failed" in result["error"]

    @pytest.mark.asyncio
    @patch("fetchaller.alibaba.search.fetch_url", new_callable=AsyncMock)
    async def test_a_slash_query_tries_trade_search_then_its_spaced_listing_page_disclosed(self, mock_fetch):
        # www.alibaba.com, 2026-12-10: /trade/search answered "50/50 mix" with
        # the pro-search shell on all three tries; the listing page for
        # "50 50 mix" answered with results. The same request three times, so
        # the recorded shell answers each.
        mock_fetch.side_effect = [{"content": SHELL}] * 3 + [{"content": MIX}]

        result = await search_alibaba("50/50 mix")

        urls = self._urls(mock_fetch)
        assert urls[:3] == [_trade_search_url("50/50 mix")] * 3
        assert parse_qs(urlparse(urls[0]).query)["keywords"] == ["50/50 mix"]
        assert urls[3] == "https://www.alibaba.com/products/50_50_mix.html"
        assert result["content"].startswith('Search: "50/50 mix"')
        assert 'its listing page for "50 50 mix"' in result["content"]
        assert "Horizontal Ribbon Mixer" in result["content"]


class TestLocalPriceOrder:
    """Alibaba has no price sort; the price sorts order the returned page here."""

    def test_price_asc_orders_the_page_and_says_so(self):
        result = _parse_search_html(USB_C, "usb c cable", 1, "price_asc")

        assert [title[:24] for title in _titles(result["content"])] == [
            "Type-C Data Cable USB 3.",  # $0.9962-1.15
            "120W USB to Type-C Fast ",  # $1.16-1.59
            "USB-IF Factory Fast Char",  # $1.45
            "Proove GridLine USB-A to",  # $1.67-1.95
            "Custom High Quality Usb3",  # $1.81
            "Nylon Braided USB3.0A Ma",  # $1.85-1.88
        ]
        assert "Alibaba.com has no price sort" in result["content"]
        assert "lowest first" in result["content"]

    def test_price_desc_reads_thousands_separators(self):
        result = _parse_search_html(MIX, "50 50 mix", 1, "price_desc")

        assert [title[:20] for title in _titles(result["content"])] == [
            "Small 30-50 TH Dry M",  # $962,461.71
            "50 100 200 300 500 1",  # $2,598.65-2,887.39
            "Low Price Wholesale ",  # $93.85-108.28
        ]
        assert "highest first" in result["content"]

    @pytest.mark.parametrize("sort", ["default", "orders"])
    def test_other_sorts_keep_alibabas_order_without_a_note(self, sort):
        result = _parse_search_html(USB_C, "usb c cable", 1, sort)

        assert _titles(result["content"])[0].startswith("Type-C Data Cable")
        assert _titles(result["content"])[1].startswith("Proove GridLine")
        assert "no price sort" not in result["content"]
