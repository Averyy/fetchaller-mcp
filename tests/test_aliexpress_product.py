"""AliExpress product reads: MTop's product modules, the reviews service, the browser fallback and the
merged output.

Every AliExpress answer here is a real capture (tests/fixtures/aliexpress/, see its README): MTop's
product read for 1005006121923099 in USD and in GBP, its answer for a delisted item and for a withheld
one, the reviews
service for that product and for one with no reviews, a search page and the product page as the
browser fallback rendered it. Our own records (what extraction returns) are built inline, and so are
malformed and oversized inputs meant to break the parser.
"""

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fetchaller.aliexpress.product import (
    _display_price,
    _extract_from_chrome_html,
    _extract_product_data,
    _fetch_browser_product,
    _fetch_mtop,
    _format_output,
    _format_rating_breakdown,
    _format_reviews,
    _has_useful_product_data,
    _normalized_mtop_price,
    extract_product_id,
    get_product,
)
from fetchaller.aliexpress.search import _clear_product_snapshots, _parse_search_html, get_recent_product_snapshot

FIXTURES = Path(__file__).parent / "fixtures" / "aliexpress"
PRODUCT_ID = "1005006121923099"
MISSING_ID = "1005000000000001"


def _mtop(name: str) -> dict:
    """A recorded MTop answer, parsed as the client returns it."""
    return json.loads(json.loads((FIXTURES / name).read_text())["body"])


def _feedback(name: str) -> dict:
    """A recorded reviews-service answer, as fetch_reviews returns it (its ``data``)."""
    return json.loads((FIXTURES / name).read_text())["data"]


READ_USD = _mtop("mtop_pdp_1005006121923099.json")
READ_GBP = _mtop("mtop_pdp_1005006121923099_gbp.json")
READ_MISSING = _mtop("mtop_pdp_1005000000000001_not_exist.json")
REVIEWS = _feedback("feedback_1005006121923099.json")
NO_REVIEWS = _feedback("feedback_1005000000000001.json")
RENDERED = (FIXTURES / "item_1005006121923099_browser_render_gb.html").read_text()
PRODUCT_URL = f"https://www.aliexpress.com/item/{PRODUCT_ID}.html"


def _search_snapshot() -> dict:
    """The snapshot the recorded "ld2450" search page leaves for 1005006121923099."""
    _clear_product_snapshots()
    try:
        assert _parse_search_html((FIXTURES / "search_ld2450_gb.html").read_text(), "ld2450") is not None
        return get_recent_product_snapshot(PRODUCT_ID)
    finally:
        _clear_product_snapshots()


@pytest.fixture
def gbp(monkeypatch):
    monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
    monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")


class TestExtractProductId:
    """Product ID extraction from URLs and bare IDs."""

    def test_bare_numeric_id(self):
        assert extract_product_id("1005006367324382") == "1005006367324382"

    def test_full_url(self):
        assert extract_product_id("https://www.aliexpress.com/item/1005006367324382.html") == "1005006367324382"

    def test_url_with_params(self):
        assert extract_product_id(
            "https://www.aliexpress.com/item/1005006367324382.html?spm=a2g0o.detail.1000060.1"
        ) == "1005006367324382"

    def test_mobile_url(self):
        assert extract_product_id("https://m.aliexpress.com/item/1005006367324382.html") == "1005006367324382"

    def test_regional_url(self):
        assert extract_product_id("https://ko.aliexpress.com/item/1005006367324382.html") == "1005006367324382"

    def test_invalid_url(self):
        assert extract_product_id("https://example.com/page") is None

    def test_short_number_rejected(self):
        """Numbers shorter than 8 digits are not valid product IDs."""
        assert extract_product_id("1234567") is None

    def test_too_long_number_rejected(self):
        """Numbers longer than 20 digits are not valid product IDs."""
        assert extract_product_id("123456789012345678901") is None


class TestExtractProductData:
    """Product data extraction from MTop's product modules."""

    def test_reads_a_recorded_product(self):
        data = _extract_product_data(READ_USD)

        assert data["product_id"] == PRODUCT_ID
        assert data["title"].startswith("24G HLK-LD2450 MM Wave Human Body Motion Tracking Trajectory Radar")
        # MTop was asked for USD, and the search beside it prices in the egress
        # IP's currency: a bare "$" would read as that currency.
        assert (data["sale_price"], data["original_price"]) == ("US $1.09", "US $6.15")
        assert "  SKU 12000035851121219: US $60.75" in data["sku_prices"].splitlines()
        assert (data["rating"], data["review_count"]) == ("4.8", "173")
        assert (data["store_name"], data["positive_rate"]) == ("Shenzhen Hi-Link module Store", "97.6")
        assert data["stock"] == "80"
        assert "  Color: 1pcs, 2pcs, 5pcs, 10pcs" in data["variants"].splitlines()
        assert "  Model Number: HLK-LD2450" in data["specs"].splitlines()
        assert _has_useful_product_data(data, expected_product_id=PRODUCT_ID)

    def test_gbp_prices_use_the_standard_pound_sign(self, gbp):
        # MTop asked for GBP formats every price with the fullwidth "￡".
        assert '"salePriceString": "￡0.87"' in json.dumps(READ_GBP["data"]["result"]["PRICE"], ensure_ascii=False)

        data = _extract_product_data(READ_GBP)

        assert (data["sale_price"], data["original_price"]) == ("£0.87", "£4.90")
        assert "  SKU 12000035851121219: £48.42" in data["sku_prices"].splitlines()
        assert "￡" not in _format_output(PRODUCT_ID, data, None)

    def test_shipping_is_the_fee_mtop_formatted_for_its_destination(self, monkeypatch):
        # acs.aliexpress.com, 2026-12-10/11: the first delivery option's bizData
        # carries displayAmount 1.99, shippingFee "charge" (a word, not a fee)
        # and formattedAmount "$1.99" ("￡1.99" when asked for GBP), shipped to
        # the United States both times. Shipping was never shown.
        usd = _format_output(PRODUCT_ID, _extract_product_data(READ_USD), None)
        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        gbp_output = _format_output(PRODUCT_ID, _extract_product_data(READ_GBP), None)

        assert "Shipping to United States: US $1.99 (est. 14 days)" in usd
        assert "Shipping to United States: £1.99 (est. 13 days)" in gbp_output

    def test_free_shipping_in_the_delivery_layout_is_read(self):
        """Asked for CA on 2026-12-11, pdp.pc.query put its shipping in
        deliveryLayoutInfo with shippingFee "free"; the output had no shipping line."""
        data = _extract_product_data(_mtop("mtop_pdp_1005012376145506_ca.json"))

        assert data["shipping"] == "Free shipping"
        assert data["ship_to"] == "Canada"
        assert data["delivery_days"] == "14"

    def test_the_sold_count_is_read_from_the_rating_module(self):
        # MTop's PC_RATING carries "4,000+ sold" as otherText; it has no TRADE module.
        assert READ_USD["data"]["result"]["PC_RATING"]["otherText"] == "4,000+ sold"

        data = _extract_product_data(READ_USD)

        assert data["orders"] == "4,000+"
        assert "★4.8 (173 reviews) | 4,000+ sold | 80 in stock" in _format_output(PRODUCT_ID, data, None)

    def test_conflicting_embedded_product_ids_fail_closed(self):
        data = _extract_product_data(
            {
                "data": {
                    "result": {
                        "itemId": "1005006367324382",
                        "GLOBAL_DATA": {
                            "globalData": {"productId": "1005006367324383"}
                        },
                    }
                }
            }
        )

        assert data["product_id"] == ""

    @pytest.mark.parametrize(
        ("given", "shown"),
        [
            ("$1.09", "US $1.09"),
            ("$1.09 - $9.81", "US $1.09 - US $9.81"),
            ("US $1.09", "US $1.09"),
            ("C$ 38.02", "C$ 38.02"),
            ("CAD $17.50", "CAD $17.50"),
            ("A$12.00", "A$12.00"),
            ("￡0.84", "£0.84"),
        ],
    )
    def test_a_bare_dollar_is_named_but_a_labelled_one_is_left_alone(self, given, shown):
        assert _display_price(given) == shown

    def test_a_bare_dollar_keeps_its_sign_when_another_currency_was_requested(self, monkeypatch):
        # Only a USD request makes a bare "$" the US dollar.
        monkeypatch.setenv("SHOPPING_COUNTRY", "CA")
        monkeypatch.setenv("SHOPPING_CURRENCY", "CAD")

        assert _display_price("$17.50") == "$17.50"

    def test_a_bare_amount_is_labelled_with_the_requested_currency(self, monkeypatch):
        assert _normalized_mtop_price(raw_value=12.99) == "USD 12.99"
        assert _normalized_mtop_price(raw_value="12.99") == "USD 12.99"
        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        assert _normalized_mtop_price(raw_value=0.84) == "GBP 0.84"

    @pytest.mark.parametrize(
        "raw_shipping",
        [0, -1, float("inf"), "Infinity", "Minimum order 100 pieces"],
    )
    def test_rejects_invalid_raw_shipping(self, raw_shipping):
        result = {
            "data": {
                "result": {
                    "SHIPPING": {
                        "originalLayoutResultList": [
                            {"bizData": {"shippingFee": raw_shipping}}
                        ]
                    }
                }
            }
        }

        assert _extract_product_data(result)["shipping"] == ""

    def test_handles_empty_response(self):
        """Empty response should produce empty fields, not crash."""
        data = _extract_product_data({"data": {"result": {}}})
        assert data["title"] == ""
        assert data["sale_price"] == ""

    @pytest.mark.parametrize(
        ("module_name", "value"),
        [
            ("PRODUCT_TITLE", []),
            ("PRICE", "bad"),
            ("PC_RATING", 1),
            ("SHOP_CARD_PC", []),
            ("QUANTITY_PC", "bad"),
            ("TRADE", []),
            ("SHIPPING", {"generalFreightInfo": []}),
            ("SKU", {"skuProperties": [None, "bad", {"skuPropertyValues": {}}]}),
            ("PRODUCT_PROP_PC", {"showedProps": [None, "bad"]}),
        ],
    )
    def test_malformed_nested_modules_do_not_raise(self, module_name, value):
        result = {"data": {"result": {module_name: value}}}

        assert isinstance(_extract_product_data(result), dict)

    @pytest.mark.parametrize(
        "sale_price",
        [
            "Minimum order 100 pieces",
            "US$-5",
            float("inf"),
            "US$0",
            "NaN",
        ],
    )
    def test_invalid_sale_price_is_removed_during_extraction(self, sale_price):
        result = {
            "data": {
                "result": {
                    "PRICE": {
                        "targetSkuPriceInfo": {"salePriceString": sale_price}
                    }
                }
            }
        }

        assert _extract_product_data(result)["sale_price"] == ""


class TestBrowserProductFallback:
    def test_the_rendered_page_is_substantive_product_detail(self):
        # The page as wafer's browser rendered it with the GB/GBP cookie (2026-12-11).
        data = _extract_from_chrome_html(RENDERED)
        data["product_id"] = PRODUCT_ID

        assert data["title"].startswith("24G HLK-LD2450 MM Wave Human Body Motion Tracking")
        assert data["sale_price"] == "GBP 0.99"
        assert (data["rating"], data["review_count"], data["orders"]) == ("4.8", "173", "4,000+")
        assert data["specs"].splitlines()[0] == "  Brand: bibikoo"
        assert _has_useful_product_data(data, expected_product_id=PRODUCT_ID)

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.wafer.AsyncSession")
    async def test_browser_fallback_rejects_redirected_product_identity(
        self,
        session_factory,
    ):
        session = AsyncMock()
        session.__aenter__.return_value = session
        session.__aexit__.return_value = None
        session.add_cookie = MagicMock()  # wafer's add_cookie is synchronous
        session.render.return_value.status_code = 200
        session.render.return_value.url = (
            "https://www.aliexpress.com/item/1005006367324383.html"
        )
        session_factory.return_value = session

        result = await _fetch_browser_product(
            "1005006367324382",
            browser_solver=object(),
            deadline=asyncio.get_running_loop().time() + 10,
        )

        assert result is None

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.wafer.AsyncSession")
    async def test_browser_fallback_renders_in_the_configured_currency(
        self,
        session_factory,
        gbp,
    ):
        # MTop is asked for SHOPPING_CURRENCY; the browser fallback must be too.
        # wafer >= 0.7.11 seeds add_cookie() cookies into the render's browser.
        session = AsyncMock()
        session.__aenter__.return_value = session
        session.__aexit__.return_value = None
        session.add_cookie = MagicMock()
        session.render.return_value.status_code = 200
        session.render.return_value.url = "https://www.aliexpress.com/item/1005006367324383.html"
        session_factory.return_value = session

        await _fetch_browser_product(
            "1005006367324382",
            browser_solver=object(),
            deadline=asyncio.get_running_loop().time() + 10,
        )

        url = "https://www.aliexpress.com/item/1005006367324382.html"
        session.add_cookie.assert_called_once_with(
            "aep_usuc_f=site=glo&c_tp=GBP&region=GB&b_locale=en_US; Domain=.aliexpress.com; Path=/",
            url,
        )
        session.render.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.wafer.AsyncSession")
    async def test_browser_fallback_product_is_marked_as_browser_rendered(
        self,
        session_factory,
        gbp,
    ):
        session = AsyncMock()
        session.__aenter__.return_value = session
        session.__aexit__.return_value = None
        session.add_cookie = MagicMock()
        session.render.return_value.status_code = 200
        session.render.return_value.url = PRODUCT_URL
        session.render.return_value.text = RENDERED
        session_factory.return_value = session

        result = await _fetch_browser_product(
            PRODUCT_ID,
            browser_solver=object(),
            deadline=asyncio.get_running_loop().time() + 10,
        )

        assert result is not None
        assert result["_source"] == "browser_render"
        assert "Source: the product page as AliExpress rendered it" in _format_output(PRODUCT_ID, result, None)

    @pytest.mark.asyncio
    async def test_the_product_read_names_the_ship_to_country_in_its_language_too(self, monkeypatch):
        """MTop takes the location from ``_lang``'s region: on 2026-12-11 item
        1005012376145506 asked with country CA and _lang en_US answered the
        SITEM_BAN_NO_AVAIL_SKU stub, and with _lang en_CA the whole product."""
        monkeypatch.setenv("SHOPPING_COUNTRY", "CA")
        monkeypatch.setenv("SHOPPING_CURRENCY", "CAD")
        sent = []

        async def _request(api_name, version, data, deadline=None):
            sent.append(data)
            return _mtop("mtop_pdp_1005012376145506_ca.json")  # what en_CA was answered

        client = MagicMock(request=_request)
        with patch("fetchaller.aliexpress.product._get_client", AsyncMock(return_value=client)):
            await _fetch_mtop("1005012376145506", deadline=time.monotonic() + 10)

        assert sent[0]["country"] == "CA"
        assert sent[0]["_lang"] == "en_CA"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("trouble", ["none", "reviews cancelled", "reviews still waiting", "browser timed out"])
    async def test_a_withheld_product_is_named_and_no_other_api_is_asked(self, trouble, virtual_clock):
        """MTop's SUCCESS for 1005012376145506, which is not sold to the US, held
        only a stub (SITEM_BAN_NO_AVAIL_SKU) on 2026-12-11. The next API answered
        FAIL_SYS_TRAFFIC_LIMIT, and the output blamed that instead of the stub;
        with no browser render to fall back on it said "MTop API may be blocked"."""
        withheld = _mtop("mtop_pdp_1005012376145506_unavailable.json")
        asked = []

        async def _request(api_name, version, data, deadline=None):
            asked.append(api_name)
            return withheld

        client = MagicMock(request=_request)
        with (
            patch("fetchaller.aliexpress.product._get_client", AsyncMock(return_value=client)),
            patch("fetchaller.aliexpress.product.aliexpress_limiter.wait", new_callable=AsyncMock),
            patch("fetchaller.aliexpress.product._get_recent_search_product", return_value=None),
            patch("fetchaller.aliexpress.product._fetch_browser_product", AsyncMock(
                side_effect=TimeoutError if trouble == "browser timed out" else None, return_value=None)),
            patch("fetchaller.aliexpress.product.fetch_reviews", AsyncMock(
                side_effect={"reviews cancelled": asyncio.CancelledError,
                             "reviews still waiting": _never_answers}.get(trouble),
                return_value={"error": "x"})),
        ):
            timeout = 1 if trouble == "reviews still waiting" else 180
            result = await get_product("1005012376145506", browser_solver=object(), timeout=timeout)

        assert asked == ["mtop.aliexpress.pdp.pc.query"]
        assert "SITEM_BAN_NO_AVAIL_SKU" in result["error"]
        assert "Sorry, this item's currently unavailable in your location." in result["error"]
        assert "blocked" not in result["error"] and "FAIL_SYS_TRAFFIC_LIMIT" not in result["error"]


class TestThroughFetch:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("timeout", [5, 1])  # one second leaves the read under a second: it must still finish
    async def test_a_refusal_is_reported_before_fetchs_own_timeout_cuts_the_read(
            self, virtual_clock, monkeypatch, timeout):
        """fetch's timeout started first and was handed whole to get_product, so with the reviews still out it
        cancelled the read before the completed refusal could be reported."""
        from fetchaller.security.ssrf import HostVerdict
        from fetchaller.tools.fetch import fetch_url

        async def _allow(hostname):
            return HostVerdict(hostname, False, ["93.184.216.34"])

        async def _request(api_name, version, data, deadline=None):
            return _mtop("mtop_pdp_1005012376145506_unavailable.json")

        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow)
        client = MagicMock(request=_request)
        with (
            patch("fetchaller.aliexpress.product._get_client", AsyncMock(return_value=client)),
            patch("fetchaller.aliexpress.product.aliexpress_limiter.wait", new_callable=AsyncMock),
            patch("fetchaller.aliexpress.product._get_recent_search_product", return_value=None),
            patch("fetchaller.aliexpress.product.fetch_reviews", AsyncMock(side_effect=_never_answers)),
        ):
            result = await fetch_url("https://www.aliexpress.com/item/1005012376145506.html", timeout=timeout)

        assert "SITEM_BAN_NO_AVAIL_SKU" in result["error"]

    @pytest.mark.asyncio
    async def test_time_spent_resolving_a_brave_link_comes_out_of_the_products_allowance(
            self, virtual_clock, monkeypatch):
        from fetchaller.security.ssrf import HostVerdict
        from fetchaller.tools.fetch import fetch_url

        async def _allow(hostname):
            return HostVerdict(hostname, False, ["93.184.216.34"])

        async def _resolve(url, browser_solver=None):
            await asyncio.sleep(2)
            return {"url": "https://www.aliexpress.com/item/1005012376145506.html"}

        async def _request(api_name, version, data, deadline=None):
            return _mtop("mtop_pdp_1005012376145506_unavailable.json")

        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow)
        monkeypatch.setattr("fetchaller.search.is_brave_result_link", lambda url: "search.brave.com" in url)
        monkeypatch.setattr("fetchaller.search.resolve_brave_link", _resolve)
        client = MagicMock(request=_request)
        with (
            patch("fetchaller.aliexpress.product._get_client", AsyncMock(return_value=client)),
            patch("fetchaller.aliexpress.product.aliexpress_limiter.wait", new_callable=AsyncMock),
            patch("fetchaller.aliexpress.product._get_recent_search_product", return_value=None),
            patch("fetchaller.aliexpress.product.fetch_reviews", AsyncMock(side_effect=_never_answers)),
        ):
            result = await fetch_url("https://search.brave.com/go/v1/x", timeout=5)

        assert "SITEM_BAN_NO_AVAIL_SKU" in result["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("first_answer", [None, {}], ids=["null", "empty object"])
    async def test_a_product_read_whose_reviews_did_not_come_back_is_not_cached(
            self, virtual_clock, monkeypatch, first_answer):
        from fetchaller.cache.response_cache import ResponseCache
        from fetchaller.security.ssrf import HostVerdict
        from fetchaller.tools.fetch import fetch_url

        async def _allow(hostname):
            return HostVerdict(hostname, False, ["93.184.216.34"])

        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow)
        reviews = AsyncMock(side_effect=[first_answer, REVIEWS])  # no reviews in the first answer, then the reviews
        with (
            patch("fetchaller.aliexpress.product._fetch_mtop", AsyncMock(return_value=_extract_product_data(READ_USD))),
            patch("fetchaller.aliexpress.product.aliexpress_limiter.wait", new_callable=AsyncMock),
            patch("fetchaller.aliexpress.product.fetch_reviews", reviews),
        ):
            cache = ResponseCache()
            first = await fetch_url(PRODUCT_URL, timeout=30, cache=cache)
            second = await fetch_url(PRODUCT_URL, timeout=30, cache=cache)

        assert "Reviews: unavailable" in first["content"] and "Reviews: unavailable" not in second["content"]


class TestDeadlineAlreadyPast:
    @pytest.mark.asyncio
    async def test_a_spent_deadline_returns_the_timeout_and_starts_nothing(self, virtual_clock):
        mtop, limiter_wait = AsyncMock(), MagicMock()
        with (
            patch("fetchaller.aliexpress.product._fetch_mtop", mtop),
            patch("fetchaller.aliexpress.product.fetch_reviews", AsyncMock()),
            patch("fetchaller.aliexpress.product.aliexpress_limiter.wait", limiter_wait),
        ):
            result = await get_product(PRODUCT_ID, finish_by=time.monotonic() - 1)
        assert result == {"error": "AliExpress product retrieval timed out."}
        assert not mtop.called and not limiter_wait.called  # no limiter coroutine was made to be left unawaited


async def _never_answers(*args, **kwargs):
    await asyncio.Event().wait()


class TestUsefulProductData:
    """The gate on our own extracted records."""

    def test_rejects_title_only_shell_data(self):
        assert not _has_useful_product_data(
            {"title": "Cable title", "sale_price": "", "stock": ""}
        )

    def test_accepts_bound_price_with_store(self):
        assert _has_useful_product_data(
            {
                "product_id": "1005006367324382",
                "title": "Cable title",
                "sale_price": "US $9.99",
                "store_name": "Cable Store",
            },
            expected_product_id="1005006367324382",
        )

    def test_accepts_bound_price_with_specs_without_store(self):
        assert _has_useful_product_data(
            {
                "product_id": "1005006367324382",
                "title": "Cable title",
                "sale_price": "US $9.99",
                "specs": "  Length: 1 m",
            },
            expected_product_id="1005006367324382",
        )

    @pytest.mark.parametrize(
        "data",
        [
            {"title": "Cable title", "sale_price": "US $9.99"},
            {
                "product_id": "1005006367324382",
                "title": "Cable title",
                "sale_price": "US $9.99",
            },
            {
                "product_id": "1005006367324382",
                "title": "Cable title",
                "sale_price": "US $9.99",
                "store_name": "  ",
                "variants": "",
                "specs": "",
            },
        ],
    )
    def test_rejects_title_price_shells_without_binding_and_detail(self, data):
        assert not _has_useful_product_data(
            data, expected_product_id="1005006367324382"
        )

    def test_rejects_embedded_product_id_mismatch(self):
        assert not _has_useful_product_data(
            {
                "product_id": "1005006367324383",
                "title": "Cable title",
                "sale_price": "US $9.99",
                "store_name": "Cable Store",
            },
            expected_product_id="1005006367324382",
        )

    @pytest.mark.parametrize(
        "data",
        [
            {"title": "Cable title", "sale_price": "N/A"},
            {"title": "Cable title", "sale_price": "unavailable"},
            {"title": "Cable title", "sale_price": "US $0.00"},
            {"title": "Cable title", "sale_price": 0},
            {"title": "1005006727707575", "sale_price": "US $9.99"},
            {"title": "Cable title", "stock": 12},
            {"title": "Cable title", "stock": "0"},
            {"title": "Cable title", "stock": "out of stock"},
        ],
    )
    def test_rejects_placeholder_price_and_nonpositive_stock(self, data):
        assert not _has_useful_product_data(data)

    @pytest.mark.parametrize(
        "sale_price",
        [
            "Minimum order 100 pieces",
            "US$-5",
            float("inf"),
            "US$0",
            "NaN",
        ],
    )
    def test_rejects_false_sale_prices(self, sale_price):
        assert not _has_useful_product_data(
            {
                "product_id": "1005006367324382",
                "title": "Real Cable",
                "sale_price": sale_price,
                "store_name": "Cable Store",
            },
            expected_product_id="1005006367324382",
        )

    @pytest.mark.parametrize("title", ["1.2", "① ² Ⅻ"])
    def test_rejects_numeric_category_title_shells(self, title):
        assert not _has_useful_product_data(
            {
                "product_id": "1005006367324382",
                "title": title,
                "sale_price": "US $9.99",
                "store_name": "Cable Store",
            },
            expected_product_id="1005006367324382",
        )

    def test_rejects_numeric_only_detail_modules(self):
        assert not _has_useful_product_data(
            {
                "product_id": "1005006367324382",
                "title": "Real Cable",
                "sale_price": "US $9.99",
                "store_name": "1.2",
                "variants": "1: 2",
                "specs": "①: ²",
            },
            expected_product_id="1005006367324382",
        )


class TestReviews:
    """The reviews service's answer as the output shows it."""

    def test_rating_breakdown(self):
        result = _format_rating_breakdown(REVIEWS["productEvaluationStatistic"])

        assert result == "★5: 90.2% | ★4: 4.0% | ★3: 1.7% | ★2: 0.6% | ★1: 3.5%"

    def test_the_first_five_reviews_are_shown(self):
        result = _format_reviews(REVIEWS["evaViewList"])

        assert result.count("★") == 5
        assert result.startswith(
            "  ★5 | US | 20 Aug 2026 | Color:2pcs Bundle:LD2450 Ships From:China Mainland\n"
            "  Items were delivered quick and received everything a described."
        )
        assert "Good [1 photo]" in result
        assert "Working perfect for my project" in result
        assert "I never received the order" not in result

    def test_a_translated_review_is_shown_in_its_translation(self):
        ukrainian = next(r for r in REVIEWS["evaViewList"] if r["buyerCountry"] == "UA")

        result = _format_reviews([ukrainian])

        assert "Cool module. I wrote the firmware" in result
        assert "Крутий" not in result
        assert "[3 photos]" in result

    def test_a_long_review_is_cut(self):
        long_review = next(r for r in REVIEWS["evaViewList"] if len(r.get("buyerTranslationFeedback") or "") > 300)
        text = " ".join(long_review["buyerTranslationFeedback"].split())

        result = _format_reviews([long_review])

        assert result.splitlines()[1] == (
            f"  {text[:198]} … (cut: 104 more characters) [1 photo]"
        )
        assert text[:198].endswith("That just")

    def test_a_review_longer_than_a_field_is_cut_not_dropped(self):
        result = _format_reviews([{"buyerEval": 100, "buyerFeedback": "good " * 300}])

        assert result.splitlines()[1].endswith(" good … (cut: 1,300 more characters)")


class TestFormatOutput:
    """Merged output formatting."""

    def test_reviews_beyond_the_cap_are_counted_not_dropped_silently(self):
        # The recorded reviews answer carries 20; five are shown.
        shown = len(_format_reviews(REVIEWS["evaViewList"][:5]).split("\n\n"))
        result = _format_output(PRODUCT_ID, _extract_product_data(READ_USD), REVIEWS)

        assert shown == 5
        assert result.endswith(f"  +{len(REVIEWS['evaViewList']) - 5} more")

    def test_full_output_with_product_and_reviews(self):
        result = _format_output(PRODUCT_ID, _extract_product_data(READ_USD), REVIEWS)

        assert result.startswith("24G HLK-LD2450 MM Wave Human Body Motion Tracking")
        assert "Price: US $1.09 (was US $6.15)" in result
        assert "Store: Shenzhen Hi-Link module Store (97.6% positive)" in result
        assert "Rating: ★4.8 (173 reviews)" in result
        assert "Rating breakdown: ★5: 90.2%" in result
        assert "Recent reviews:" in result

    def test_search_snapshot_new_shopper_price_is_labelled(self):
        result = _format_output(PRODUCT_ID, _search_snapshot(), None)

        assert "Price: £0.99 -74% (new-shopper price, £2.94 off)" in result
        assert "Source: verified AliExpress search listing snapshot" in result

    def test_search_snapshot_keeps_its_abbreviated_sold_count(self):
        # The UK search page (2026-12-10) gives "4K+ sold"; its snapshot keeps
        # "4K+", which the product output dropped as not a number.
        snapshot = _search_snapshot()

        assert snapshot["orders"] == "4K+"
        assert "★4.8 | 4K+ sold" in _format_output(PRODUCT_ID, snapshot, None)

    def test_search_snapshot_new_shopper_price_without_saving_keeps_bare_label(self):
        product_data = {
            "_source": "search_listing",
            "product_id": "1005006121923099",
            "title": "LD2450 radar module",
            "sale_price": "£0.99",
            "new_shopper_price": True,
            "new_shopper_saving": "",
        }

        result = _format_output("1005006121923099", product_data, None)

        assert "Price: £0.99 (new-shopper price)" in result

    def test_reviews_only_returns_reviews_section(self):
        """When no product data, format reviews standalone."""
        result = _format_output(PRODUCT_ID, None, REVIEWS)

        assert result.startswith("Rating: ★4.8 (173 reviews)")

    def test_unreviewed_item_is_not_a_zero_star_rating(self):
        # The reviews service for an item with none: totalNum 0, evarageStar 0.0.
        assert NO_REVIEWS["productEvaluationStatistic"]["evarageStar"] == 0.0

        result = _format_output(MISSING_ID, {"title": "Antenna mast"}, NO_REVIEWS)

        assert "Rating: no reviews yet" in result
        assert "★0.0" not in result
        assert "Rating breakdown" not in result

    def test_both_none_returns_empty(self):
        result = _format_output("123456789", None, None)
        assert result == ""

    def test_reviews_error_returns_empty(self):
        result = _format_output("123456789", None, {"error": "API error"})
        assert result == ""

    def test_failed_reviews_call_is_disclosed_next_to_a_product(self):
        # "No reviews shown" must not read as "no reviews exist".
        product_data = {
            "title": "LD2450 radar module",
            "sale_price": "US $4.99",
            "store_name": "Radar Store",
        }

        result = _format_output(
            "1005006121923099",
            product_data,
            {"error": "Reviews API returned HTTP 503"},
        )

        assert "Reviews: unavailable" in result
        assert "HTTP 503" not in result

    def test_unreviewed_item_and_working_reviews_carry_no_unavailable_line(self):
        product_data = {"title": "Antenna mast", "sale_price": "US $4.99", "store_name": "Mast Store"}

        assert "unavailable" not in _format_output(MISSING_ID, product_data, NO_REVIEWS)
        assert "unavailable" not in _format_output(MISSING_ID, product_data, None)

    def test_browser_rendered_product_names_its_source(self):
        product_data = {
            "_source": "browser_render",
            "product_id": "1005006121923099",
            "title": "LD2450 radar module",
            "sale_price": "US $4.99",
            "store_name": "Radar Store",
        }

        result = _format_output("1005006121923099", product_data, None)

        assert "Source: the product page as AliExpress rendered it in a browser" in result
        assert "MTop" in result
        assert "search listing snapshot" not in result

    def test_mtop_product_has_no_source_line(self):
        product_data = {"title": "LD2450 radar module", "sale_price": "US $4.99", "store_name": "Radar Store"}

        assert "Source:" not in _format_output("1005006121923099", product_data, None)

    def test_invalid_optional_numeric_metadata_is_omitted(self):
        product_data = {
            "title": "USB Hub",
            "sale_price": "US $12.99",
            "original_price": "US $-5",
            "discount": "Infinity",
            "rating": "NaN",
            "review_count": "Infinity",
            "store_name": "Test Store",
            "positive_rate": "Infinity",
            "stock": "NaN",
            "orders": "Infinity",
            "shipping": "Minimum order 100 pieces",
            "delivery_days": "Infinity",
            "sku_prices": "  SKU 1: US $-5",
            "specs": "  Interface: USB-C",
        }

        result = _format_output("1005006367324382", product_data, None)

        assert "Price: US $12.99" in result
        assert "US $-5" not in result
        assert "Infinity" not in result
        assert "NaN" not in result
        assert "SKU Pricing:" not in result

    def test_untrusted_fields_and_total_output_are_bounded(self):
        huge_line = "  Attribute: " + ("x" * 5_000)
        product_data = {
            "title": "x" * 100_000,
            "sale_price": "US $12.99",
            "store_name": "x" * 100_000,
            "variants": "\n".join([huge_line] * 1_000),
            "sku_prices": "\n".join(
                [f"  SKU {index}: US $1.00" for index in range(1_000)]
            ),
            "specs": "\n".join([huge_line] * 1_000),
        }

        result = _format_output("1005006367324382", product_data, None)

        assert len(result) <= 100_000
        assert "x" * 1_000 not in result


class TestFetchMtop:
    """MTop reads, with the client answering what MTop answered."""

    @staticmethod
    def _client(answer: dict):
        client = AsyncMock()
        client.request.return_value = answer
        return client

    @pytest.mark.asyncio
    async def test_a_delisted_product_is_product_not_found(self):
        from fetchaller.aliexpress.product import _fetch_mtop

        with patch("fetchaller.aliexpress.product._get_client", return_value=self._client(READ_MISSING)):
            assert await _fetch_mtop(MISSING_ID) == {"_error": "product_not_found"}

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.aliexpress_limiter.wait", new_callable=AsyncMock)
    async def test_delisted_product_returns_clear_error(self, _mock_limiter):
        with (
            patch("fetchaller.aliexpress.product._get_client", return_value=self._client(READ_MISSING)),
            patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock, return_value=NO_REVIEWS),
        ):
            result = await get_product(MISSING_ID)

        assert "error" in result
        assert "not found" in result["error"]

    @pytest.mark.asyncio
    async def test_locale_params_sent_in_request(self):
        """MTop request includes _lang, _currency, country, clientType."""
        from fetchaller.aliexpress.product import _fetch_mtop

        client = self._client(READ_USD)
        with patch("fetchaller.aliexpress.product._get_client", return_value=client):
            product = await _fetch_mtop(PRODUCT_ID)

        data = client.request.call_args[0][2]
        assert data == {"productId": PRODUCT_ID, "_lang": "en_US", "_currency": "USD", "country": "US", "clientType": "pc"}
        assert product["product_id"] == PRODUCT_ID

    @pytest.mark.asyncio
    async def test_shopping_locale_sets_mtop_currency_and_ship_to(self, gbp):
        from fetchaller.aliexpress.product import _fetch_mtop

        client = self._client(READ_GBP)
        with patch("fetchaller.aliexpress.product._get_client", return_value=client):
            product = await _fetch_mtop(PRODUCT_ID)

        data = client.request.call_args[0][2]
        assert (data["_currency"], data["country"]) == ("GBP", "GB")
        assert product["sale_price"] == "£0.87"


class TestGetProductMTopFailure:
    """get_product when MTop gives no product: our own records stand in for the fallbacks."""

    @pytest.fixture(autouse=True)
    def _skip_rate_limit(self):
        with (
            patch(
                "fetchaller.aliexpress.product.aliexpress_limiter.wait",
                new_callable=AsyncMock,
            ),
            patch(
                "fetchaller.aliexpress.product._get_recent_search_product",
                return_value=None,
            ),
        ):
            yield

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_mtop_failure_returns_error(self, mock_mtop, mock_reviews):
        """MTop blocked + no browser solver → error."""
        mock_mtop.return_value = None
        mock_reviews.return_value = {"error": "no reviews"}

        result = await get_product("1005006367324382")
        assert "error" in result

    @pytest.mark.asyncio
    @patch(
        "fetchaller.aliexpress.product._fetch_browser_product",
        new_callable=AsyncMock,
    )
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_mtop_failure_uses_exact_browser_product(
        self,
        mock_mtop,
        mock_reviews,
        mock_browser_product,
    ):
        mock_mtop.return_value = None
        mock_reviews.return_value = {"error": "no reviews"}
        mock_browser_product.return_value = {
            "product_id": "1005006367324382",
            "title": "Braided USB C Cable",
            "sale_price": "USD 9.99",
            "specs": "  Brand: CableCo",
        }

        result = await get_product(
            "1005006367324382",
            browser_solver=object(),
        )

        assert result["content"].startswith("Braided USB C Cable")
        assert "Price: USD 9.99" in result["content"]
        assert "Brand: CableCo" in result["content"]
        # The reviews call failed too: the read says so rather than showing none.
        assert "Reviews: unavailable" in result["content"]

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_mtop_product_with_failed_reviews_says_reviews_are_unavailable(
        self,
        mock_mtop,
        mock_reviews,
    ):
        mock_mtop.return_value = {
            "product_id": "1005006367324382",
            "title": "Braided USB C Cable",
            "sale_price": "USD 9.99",
            "store_name": "Cable Store",
        }
        mock_reviews.return_value = {"error": "Reviews API returned HTTP 503"}

        result = await get_product("1005006367324382")

        assert "Store: Cable Store" in result["content"]
        assert "Reviews: unavailable" in result["content"]
        assert "Source:" not in result["content"]

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product._get_recent_search_product")
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_mtop_failure_uses_verified_search_snapshot_before_browser(
        self,
        mock_mtop,
        mock_reviews,
        recent_snapshot,
    ):
        mock_mtop.return_value = None
        mock_reviews.return_value = {"error": "no reviews"}
        recent_snapshot.return_value = {
            "_source": "search_listing",
            "product_id": "1005006367324382",
            "title": "Braided USB C Cable",
            "sale_price": "USD 9.99",
            "rating": "4.8",
            "orders": "5000+",
        }

        result = await get_product(
            "1005006367324382",
            browser_solver=object(),
        )

        assert result["content"].startswith("Braided USB C Cable")
        assert "Price: USD 9.99" in result["content"]
        assert "5000+ sold" in result["content"]
        assert "verified AliExpress search listing snapshot" in result["content"]

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_provider_self_cancellation_is_a_product_failure(
        self, mock_mtop, mock_reviews
    ):
        mock_mtop.side_effect = asyncio.CancelledError
        mock_reviews.return_value = {"error": "no reviews"}

        result = await get_product("1005006367324382")

        assert result == {
            "error": "Could not retrieve product details. MTop API may be blocked."
        }

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_mtop_failure_with_reviews_is_still_an_error(
        self, mock_mtop, mock_reviews
    ):
        """Reviews cannot be reported as a successful product detail result."""
        mock_mtop.return_value = None
        mock_reviews.return_value = REVIEWS

        result = await get_product(PRODUCT_ID)

        assert "error" in result
        assert "content" not in result

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_title_only_product_shell_is_not_reported_as_detail(
        self, mock_mtop, mock_reviews
    ):
        mock_mtop.return_value = {"title": "Cable"}
        mock_reviews.return_value = {"error": "no reviews"}

        result = await get_product("1005006367324382")

        assert "error" in result
        assert "content" not in result

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_title_price_shell_is_not_reported_as_detail(
        self, mock_mtop, mock_reviews
    ):
        mock_mtop.return_value = {
            "product_id": "1005006367324382",
            "title": "Cable title",
            "sale_price": "US $9.99",
        }
        mock_reviews.return_value = {"error": "no reviews"}

        result = await get_product("1005006367324382")

        assert "error" in result
        assert "content" not in result

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_tool_rejects_a_mismatched_embedded_product_id(
        self, mock_mtop, mock_reviews
    ):
        mock_mtop.return_value = {
            "product_id": "1005006367324383",
            "title": "Wrong cable",
            "sale_price": "US $9.99",
            "store_name": "Cable Store",
        }
        mock_reviews.return_value = {"error": "no reviews"}

        result = await get_product("1005006367324382")

        assert "error" in result
        assert "content" not in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "sale_price",
        [
            "Minimum order 100 pieces",
            "US$-5",
            float("inf"),
        ],
    )
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_tool_rejects_false_product_prices_end_to_end(
        self, mock_mtop, mock_reviews, sale_price
    ):
        mock_mtop.return_value = {
            "product_id": "1005006367324382",
            "title": "Real Cable",
            "sale_price": sale_price,
            "store_name": "Cable Store",
        }
        mock_reviews.return_value = {"error": "no reviews"}

        result = await get_product("1005006367324382")

        assert "error" in result
        assert "content" not in result

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews", new_callable=AsyncMock)
    @patch("fetchaller.aliexpress.product._fetch_mtop", new_callable=AsyncMock)
    async def test_tool_omits_invalid_optional_metadata_end_to_end(
        self, mock_mtop, mock_reviews
    ):
        mock_mtop.return_value = {
            "product_id": "1005006367324382",
            "title": "Real Cable",
            "sale_price": "US $9.99",
            "original_price": "US $-5",
            "discount": "Infinity",
            "rating": "NaN",
            "review_count": "Infinity",
            "store_name": "Cable Store",
            "positive_rate": "Infinity",
            "orders": "Infinity",
            "stock": "Infinity",
        }
        mock_reviews.return_value = {"error": "no reviews"}

        result = await get_product("1005006367324382")

        assert result["content"].startswith("Real Cable")
        assert "Price: US $9.99" in result["content"]
        assert "US $-5" not in result["content"]
        assert "Infinity" not in result["content"]
        assert "NaN" not in result["content"]

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews")
    @patch("fetchaller.aliexpress.product._fetch_mtop")
    async def test_operation_deadline_cancels_and_drains_both_fetches(
        self, mock_mtop, mock_reviews, virtual_clock
    ):
        """Timeout is a single operation deadline, not orphaned background work."""
        mtop_cancelled = asyncio.Event()
        reviews_cancelled = asyncio.Event()

        async def wait_for_cancel(event):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                event.set()
                raise

        async def wait_mtop(*_args, **_kwargs):
            return await wait_for_cancel(mtop_cancelled)

        async def wait_reviews(*_args, **_kwargs):
            return await wait_for_cancel(reviews_cancelled)

        mock_mtop.side_effect = wait_mtop
        mock_reviews.side_effect = wait_reviews
        started = time.monotonic()

        result = await get_product("1005006367324382", timeout=1)

        assert result == {"error": "AliExpress product retrieval timed out."}
        assert time.monotonic() - started == pytest.approx(1)
        await asyncio.wait_for(mtop_cancelled.wait(), timeout=0.2)
        await asyncio.wait_for(reviews_cancelled.wait(), timeout=0.2)

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.product.fetch_reviews")
    @patch("fetchaller.aliexpress.product._fetch_mtop")
    async def test_operation_deadline_detaches_noncooperative_fetches(
        self, mock_mtop, mock_reviews, virtual_clock
    ):
        """A child suppressing cancellation cannot extend the tool deadline."""
        release = asyncio.Event()
        started = [asyncio.Event(), asyncio.Event()]
        finished = [asyncio.Event(), asyncio.Event()]

        async def noncooperative(index, *_args, **_kwargs):
            started[index].set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            finally:
                finished[index].set()
            return None

        async def noncooperative_mtop(*args, **kwargs):
            return await noncooperative(0, *args, **kwargs)

        async def noncooperative_reviews(*args, **kwargs):
            return await noncooperative(1, *args, **kwargs)

        mock_mtop.side_effect = noncooperative_mtop
        mock_reviews.side_effect = noncooperative_reviews
        begun = time.monotonic()

        caller = asyncio.create_task(
            get_product("1005006367324382", timeout=1)
        )
        await asyncio.gather(*(event.wait() for event in started))
        done, _ = await asyncio.wait({caller}, timeout=1.25)
        try:
            assert caller in done
            assert caller.result() == {
                "error": "AliExpress product retrieval timed out."
            }
            assert time.monotonic() - begun == pytest.approx(1)
            assert not all(event.is_set() for event in finished)
        finally:
            release.set()
            await asyncio.gather(*(event.wait() for event in finished))

    @pytest.mark.asyncio
    async def test_timeout_range_is_enforced_at_product_layer(self):
        assert await get_product("1005006367324382", timeout=0) == {
            "error": "timeout must be an integer from 1 to 180."
        }
