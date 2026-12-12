"""Tests for The Home Depot: homedepot.com through its gateway, homedepot.ca
through its page state.

Most of what can go wrong here renders something plausible rather than failing:
a review page whose statistics belong to a sibling variant, a sale shown
without its was-price, a search that the site redirects rendered as an empty
result, a row with no online price shown as "unpriced". Each test below pins
one of those.

Every answer of the sites' here is a real capture (tests/fixtures/homedepot/,
2026-12-10, see its README), replayed for the request it answered. Fakes carry
a status alone, or raise a wafer exception.
"""

import json
from pathlib import Path

import pytest
import wafer

from fetchaller.config import get_wafer_cache_dir, set_wafer_cache_dir
from fetchaller.homedepot import ca, com, page
from fetchaller.homedepot.render import (
    ca_price_line,
    ca_reviews_from_seo,
    com_fulfillment_lines,
    com_price_line,
    render_ca_listing,
    render_ca_product,
    render_com_listing,
    render_com_product,
    render_com_reviews,
    render_com_store,
)
from fetchaller.homedepot.urls import ComTarget, ca_target, com_target, is_homedepot, with_param

FIXTURES = Path(__file__).parent / "fixtures" / "homedepot"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text()


def _json(name: str):
    return json.loads(_text(name))


PRODUCT_URL = "https://www.homedepot.com/p/204279858"
PRODUCT = _json("com_product_204279858.json")["data"]["product"]
REVIEWS_URL = (
    "https://www.homedepot.com/p/reviews/DEWALT-20V-MAX-Cordless-1-2-in-Drill-Driver-2-20V-1-3Ah-Batteries-"
    "Charger-and-Bag-DCD771C2/204279858/2"
)
REVIEWS = _json("com_reviews_204279858_page2.json")["data"]
STORE_URL = "https://www.homedepot.com/l/Cumberland/GA/Atlanta/30339/121"
SEARCH_URL = "https://www.homedepot.com/s/dewalt?NCNI-5&Nao=24"
LISTING = _json("com_listing_dewalt_brand_nao24.json")["data"]["searchModel"]
LISTING_ROWS = {row["itemId"]: row for row in LISTING["products"]}

CA_PRODUCT_URL = (
    "https://www.homedepot.ca/product/milwaukee-tool-m12-12v-lithium-ion-brushless-cordless-3-8-in-drill-driver-w-"
    "2-2-0-ah-batteries/1001918582"
)
CA_STATE = ca.parse_state(_text("ca_product_1001918582_en.html"))
CA_PRODUCT = ca.state_product(CA_STATE, "1001918582")
CA_LOCALIZED = {row["productId"]: row for row in _json("ca_product_1001918582_localized_en.json")}["1001918582"]


class _NoWait:
    async def wait(self, extra_delay: float = 0.0) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_spacing(monkeypatch):
    from fetchaller import ratelimit

    monkeypatch.setattr(ratelimit, "homedepot_com_limiter", _NoWait())
    monkeypatch.setattr(ratelimit, "homedepot_ca_limiter", _NoWait())
    monkeypatch.setattr(ca, "_last_page_at", None)


@pytest.fixture(autouse=True)
def _gateway_hold_released():
    """A refusal held in one test must not leak into the next."""
    com._release()
    com._hold_started = 0.0
    yield
    com._release()
    com._hold_started = 0.0


class _Recorded:
    """A recorded answer: status, headers and body as the site sent them."""

    def __init__(self, text: str = "", status: int = 200, headers: dict | None = None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}

    def json(self):
        return json.loads(self.text)


class _StatusOnly(_Recorded):
    """A status with an empty body."""

    def __init__(self, status: int):
        super().__init__("", status)

    def json(self):
        raise ValueError("empty body")


async def _resolve(value):
    return value


def _gateway(*answers):
    """A gateway session that answers each POST with the next recorded answer."""

    class _Session:
        def __init__(self):
            self.calls = []
            self.answers = list(answers)

        async def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return self.answers.pop(0)

    return _Session()


# ---------------------------------------------------------------------------
# URL classification
# ---------------------------------------------------------------------------


class TestComUrls:
    def test_product(self):
        t = com_target("https://www.homedepot.com/p/DEWALT-20V-MAX-Drill-DCD771C2/204279858")
        assert t == ComTarget(kind="product", item_id="204279858")

    def test_bare_product_id(self):
        assert com_target("https://www.homedepot.com/p/204279858").item_id == "204279858"

    def test_reviews_page_number(self):
        t = com_target("https://www.homedepot.com/p/reviews/DEWALT-Drill/204279858/3")
        assert (t.kind, t.item_id, t.review_page) == ("reviews", "204279858", 3)

    def test_reviews_without_page_is_page_one(self):
        t = com_target("https://www.homedepot.com/p/reviews/DEWALT-Drill/204279858")
        assert t.review_page == 1

    def test_store(self):
        t = com_target("https://www.homedepot.com/l/Cumberland/GA/Atlanta/30339/121")
        assert (t.kind, t.store_id, t.store_zip) == ("store", "121", "30339")

    def test_search_with_paging_sort_and_price(self):
        t = com_target(
            "https://www.homedepot.com/s/cordless%20drill?NCNI-5&Nao=48&sortby=price&sortorder=desc"
            "&lowerBound=50&upperbound=150"
        )
        assert t.kind == "listing"
        assert t.keyword == "cordless drill"
        assert t.start_index == 48
        assert (t.sort_field, t.sort_order) == ("PRICE", "desc")
        assert (t.lower_bound, t.upper_bound) == (50, 150)

    def test_browse_with_keyword(self):
        t = com_target("https://www.homedepot.com/b/Tools/N-5yc1vZc1xy/Ntk-elasticplus/Ntt-drill?NCNI-5")
        assert (t.nav_param, t.keyword) == ("5yc1vZc1xy", "drill")

    def test_unknown_sort_has_no_field(self):
        t = com_target("https://www.homedepot.com/s/drill?sortby=deliverydate")
        assert t.sort_by == "deliverydate"
        assert t.sort_field is None

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.homedepot.com/",
            "https://www.homedepot.com/c/Return_Policy",
            "https://www.homedepot.com/p/questions/DEWALT-Drill/204279858",
            "https://www.homedepot.com/b/Tools",
            "https://www.homedepot.ca/search?q=drill",
        ],
    )
    def test_not_read_here(self, url):
        assert com_target(url) is None


class TestCaUrls:
    def test_product_english_and_french(self):
        assert ca_target("https://www.homedepot.ca/product/m12-drill/1001918582").code == "1001918582"
        fr = ca_target("https://www.homedepot.ca/produit/m12-perceuse/1001918582")
        assert (fr.kind, fr.lang) == ("product", "fr")

    def test_search(self):
        t = ca_target("https://www.homedepot.ca/search?q=hammer%20drill%20bit&page=2&sort=price-asc&filter=9wh")
        assert (t.kind, t.query, t.page, t.sort, t.filter) == ("search", "hammer drill bit", 2, "price-asc", "9wh")

    def test_french_search(self):
        t = ca_target("https://www.homedepot.ca/rechercher?q=perceuse")
        assert (t.kind, t.lang) == ("search", "fr")

    def test_category_and_refinement(self):
        url = "https://www.homedepot.ca/en/home/categories/tools/power-tools/drills/drill-drivers.html/f/milwaukee-tool/boj-9wh"
        assert ca_target(url).kind == "category"

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.homedepot.ca/",
            "https://www.homedepot.ca/en/home.html",
            "https://www.homedepot.ca/search",
            "https://www.homedepot.com/s/drill",
        ],
    )
    def test_not_read_here(self, url):
        assert ca_target(url) is None

    def test_is_homedepot(self):
        assert is_homedepot("https://homedepot.ca/x")
        assert is_homedepot("https://www.homedepot.com/x")
        assert not is_homedepot("https://www.homedepot.com.evil.example/x")


def test_with_param_replaces_only_the_named_parameter():
    url = "https://www.homedepot.com/s/drill?NCNI-5&sortby=price&Nao=24"
    out = with_param(url, "Nao", 48)
    assert "Nao=48" in out and "Nao=24" not in out
    assert "sortby=price" in out and "NCNI-5" in out


# ---------------------------------------------------------------------------
# homedepot.com pricing, fulfilment and rendering
# ---------------------------------------------------------------------------


class TestComPrice:
    def test_original_equal_to_value_is_not_a_sale(self):
        assert com_price_line(LISTING_ROWS["316251424"]["pricing"]) == "$219.00"

    def test_sale_names_the_was_price(self):
        assert com_price_line(PRODUCT["pricing"]) == "$129.00 (was $179.00, save $50.00 (28%), ends 01/31/2027)"

    def test_unit_price(self):
        assert com_price_line(LISTING_ROWS["207135402"]["pricing"]) == "$199.00 · $33.17 per Amp Hour"


def test_fulfillment_lines():
    assert com_fulfillment_lines(PRODUCT["fulfillment"]) == [
        "- Ship to store (Cumberland, GA #121): arrives 2026-12-14 – 2026-12-17, free",
        "- Ship to home: arrives 2026-12-17, free",
        "- Does not ship to: AK, GU, HI, PR, VI",
    ]


def test_images_beyond_the_cap_are_counted_not_dropped_silently():
    # The recorded product lists 14 images; eight are shown.
    out = render_com_product(PRODUCT, PRODUCT_URL)
    images = out.split("## Images\n")[1].split("\n\n")[0].splitlines()

    assert len(images) == 9
    assert images[-1] == f"- +{len(PRODUCT['media']['images']) - 8} more"


def test_product_names_its_store_and_keeps_link_bullets():
    out = render_com_product(PRODUCT, PRODUCT_URL)
    assert out.startswith("# DEWALT 20V MAX Cordless 1/2 in. Drill/Driver, (2) 20V 1.3Ah Batteries, Charger and Bag")
    assert "**Store:** #121 Cumberland, GA (no store selected)" in out
    assert "- [Shop All Dewalt Tools](https://www.homedepot.com/b/DEWALT/N-5yc1vZ4j2?cm_sp=vanity-_-dewalt-_-APR20)" in out
    assert "- Chuck Size (In.): 1/2 In." in out
    assert "**Rating:** ★4.6/5 from 11,472 reviews" in out
    assert "/p/reviews/DEWALT-20V-MAX-Cordless-1-2-in-Drill-Driver-2-20V-1-3Ah-Batteries-Charger-and-Bag-DCD771C2/204279858/1" in out


class TestComListing:
    def _render(self, url=SEARCH_URL, **kwargs):
        return render_com_listing(LISTING, com_target(url), url, **kwargs)

    def test_filters_are_listed_and_rows_carry_their_store_prices(self):
        out = self._render()
        assert "**2,929 products** · showing 25–48 · sorted by Top Sellers · prices for store #121 Cumberland" in out
        assert "**Filters applied:** Brand: DEWALT" in out
        assert (
            "27. **DEWALT** 1600-Peak Amp Portable Jump Starter with Digital Compressor and USB Power Bank — $129.00 "
            "(was $169.00, save $40.00 (24%))" in out
        )

    def test_next_page_moves_nao_by_a_full_page(self):
        (next_page,) = [line for line in self._render().splitlines() if line.startswith("Next page: ")]
        assert next_page.startswith("Next page: https://www.homedepot.com/s/dewalt?")
        assert next_page.endswith("&Nao=48")

    def test_unknown_sort_is_said(self):
        # An unknown sort sends the gateway the same request as no sort.
        out = self._render(url=SEARCH_URL + "&sortby=deliverydate")
        assert "`sortby=deliverydate` is not a sort homedepot.com offers" in out

    def test_redirect_is_disclosed(self):
        out = self._render(redirected_to="https://www.homedepot.com/b/DEWALT/N-5yc1vZ4j2")
        assert 'sends the search "dewalt" to https://www.homedepot.com/b/DEWALT/N-5yc1vZ4j2' in out


def test_a_listing_row_offers_pickup_from_the_stores_stock():
    from fetchaller.homedepot.render import _com_row_availability

    assert _com_row_availability(LISTING_ROWS["316251424"]).startswith("pickup (9 at store)")


def test_reviews_use_the_urls_own_statistics_and_mark_sibling_variants():
    # The page pools reviews across the variant family: the URL's own entry
    # counts 11,473, its siblings 7,794 and 1,732.
    out = render_com_reviews(REVIEWS["product"], REVIEWS["reviews"], com_target(REVIEWS_URL), REVIEWS_URL)
    assert "**★4.6/5 from 11,473 reviews** · 2,408 recommend, 286 don't" in out
    assert "7,794" not in out and "1,732" not in out
    assert "5★ 9,139 | 4★ 1,410 | 3★ 294 | 2★ 213 | 1★ 417" in out
    assert "RICHARD · 2026-11-19 · review of variant Internet # 203164237 · Verified purchaser" in out
    assert "DIYer42 · 2026-11-24 · Recommends" in out
    assert REVIEWS_URL.removesuffix("/2") + "/3" in out


def test_store_renders_services_as_present_or_absent():
    store = _json("com_store_search_121_30339.json")["data"]["storeSearch"]["stores"][0]
    out = render_com_store(store, STORE_URL)
    assert out.startswith("# The Home Depot — Cumberland (#0121)")
    assert "- Tool rental: ✓" in out
    assert "- Moving supplies: —" in out
    assert "- Monday: 6:00–22:00" in out
    assert "- Sunday: 8:00–20:00" in out


# ---------------------------------------------------------------------------
# homedepot.com gateway
# ---------------------------------------------------------------------------


class TestGateway:
    async def test_session_does_not_share_the_solver_cookie_cache(self, monkeypatch, tmp_path):
        """A failed page solve's flagged Akamai cookies must never reach the gateway."""
        made = []
        monkeypatch.setattr(com.wafer, "AsyncSession", lambda **kwargs: made.append(kwargs) or object())
        monkeypatch.setattr(com, "_session", None)
        previous = get_wafer_cache_dir()
        set_wafer_cache_dir(str(tmp_path))
        try:
            await com.get_session()
        finally:
            set_wafer_cache_dir(previous)
        assert len(made) == 1
        assert made[0].get("cache_dir") is None

    async def test_store_ids_compare_without_zero_padding(self, monkeypatch):
        session = _gateway(_Recorded(_text("com_store_search_121_30339.json")))
        monkeypatch.setattr(com, "get_session", lambda: _resolve(session))
        store, note = await com.fetch_store("121", "30339", timeout=5)
        assert (store["storeId"], store["name"], note) == ("0121", "Cumberland", None)

    async def test_pages_it_does_not_read_fall_through(self):
        assert await page.get_homedepot("https://www.homedepot.com/c/Return_Policy", timeout=5) is None

    async def test_a_refusal_holds_the_gateway_and_answered_reads_release_it(self, monkeypatch):
        """Reads during a hold fail at once; the probe after it doubles or releases the hold."""
        session = _gateway(_StatusOnly(403), _StatusOnly(403), _Recorded(_text("com_product_204279858.json")))
        monkeypatch.setattr(com, "get_session", lambda: _resolve(session))
        clock = [1000.0]
        monkeypatch.setattr(com, "_clock", lambda: clock[0])

        with pytest.raises(com.GatewayError) as excinfo:
            await com.fetch_product("204279858", timeout=5)
        assert str(excinfo.value) == (
            "homedepot.com's data gateway returned HTTP 403. Not calling it again for 10 minutes"
        )
        with pytest.raises(com.GatewayError, match="not calling it again for 10 minutes"):
            await com.fetch_product("204279858", timeout=5)
        assert len(session.calls) == 1  # the held read never reached the gateway

        clock[0] += 601
        with pytest.raises(com.GatewayError, match="20 minutes"):
            await com.fetch_product("204279858", timeout=5)
        assert len(session.calls) == 2

        clock[0] += 1201
        product = await com.fetch_product("204279858", timeout=5)
        assert product["itemId"] == "204279858"
        assert (com._hold_until, com._hold_length) == (0.0, 0.0)

    @pytest.mark.parametrize(
        ("exc", "status"),
        [
            pytest.param("challenge", 403, id="ChallengeDetected"),
            pytest.param("ratelimited", 429, id="RateLimited"),
        ],
    )
    async def test_a_refusal_wafer_raises_holds_the_gateway_too(self, monkeypatch, exc, status):
        """wafer raising the refusal, instead of returning it, must not skip the hold."""
        posts = []
        url = f"{com.GATEWAY}?opname=productClientOnlyProduct"

        class _Session:
            async def post(self, *args, **kwargs):
                posts.append(1)
                if exc == "challenge":
                    raise wafer.ChallengeDetected("akamai", url, status, response=_StatusOnly(status))
                raise wafer.RateLimited(url, retry_after=None, response=_StatusOnly(status))

        monkeypatch.setattr(com, "get_session", lambda: _resolve(_Session()))
        with pytest.raises(com.GatewayError) as excinfo:
            await com.fetch_product("204279858", timeout=5)
        assert str(excinfo.value) == (
            f"homedepot.com's data gateway returned HTTP {status}. Not calling it again for 10 minutes"
        )
        with pytest.raises(com.GatewayError, match="not calling it again for 10 minutes"):
            await com.fetch_product("204279858", timeout=5)
        assert len(posts) == 1  # held: the second read never reached the gateway

    async def test_a_raised_refusal_without_a_response_still_holds(self, monkeypatch):
        class _Session:
            async def post(self, *args, **kwargs):
                raise wafer.ChallengeDetected("akamai", com.GATEWAY, 403)

        monkeypatch.setattr(com, "get_session", lambda: _resolve(_Session()))
        with pytest.raises(com.GatewayError) as excinfo:
            await com.fetch_product("1", timeout=5)
        assert str(excinfo.value) == (
            "homedepot.com's data gateway was refused (HTTP 403). Not calling it again for 10 minutes"
        )
        assert com._hold_until > com._clock()

    async def test_the_hold_stops_doubling_at_its_cap(self, monkeypatch):
        clock = [0.0]
        monkeypatch.setattr(com, "_clock", lambda: clock[0])
        for _ in range(6):
            held = com._hold()
            clock[0] += held + 1  # each probe comes after the hold ran out
        assert held == com._REFUSAL_HOLD_MAX

    async def test_a_burst_of_refusals_in_flight_is_one_hold(self, monkeypatch):
        """Reads already sent when the edge starts refusing join one hold.

        Each doubling it would have jumped straight to the 30-minute cap, and a
        read sent before the hold began must not release it by answering.
        """
        clock = [100.0]
        monkeypatch.setattr(com, "_clock", lambda: clock[0])
        sent_before = clock[0]
        assert com._hold() == com._REFUSAL_HOLD
        clock[0] += 1
        assert com._hold() == com._REFUSAL_HOLD - 1  # joined, not doubled
        assert com._hold_length == com._REFUSAL_HOLD
        clock[0] += 1
        com._release(sent_before - 1)  # an older in-flight read answered
        assert com._hold_until > clock[0]
        com._release(clock[0])  # the probe, sent after the hold began
        assert com._hold_until == 0.0

    async def test_a_non_json_failure_keeps_the_bare_status(self, monkeypatch):
        session = _gateway(_StatusOnly(503))
        monkeypatch.setattr(com, "get_session", lambda: _resolve(session))
        with pytest.raises(com.GatewayError, match=r"^homedepot.com's data gateway returned HTTP 503$"):
            await com.fetch_product("204279858", timeout=5)
        assert com._hold_until == 0.0  # a gateway error is not an edge refusal


class TestGatewayReferer:
    """A gateway call names the page it is made for, as the site's pages do."""

    async def _read(self, monkeypatch, url, *answers):
        session = _gateway(*(_Recorded(_text(name)) for name in answers))
        monkeypatch.setattr(com, "get_session", lambda: _resolve(session))
        result = await page.get_homedepot(url, timeout=5)
        return [call[1]["headers"]["Referer"] for call in session.calls], result

    async def test_a_product_read_names_its_product_page(self, monkeypatch):
        referers, result = await self._read(monkeypatch, PRODUCT_URL, "com_product_204279858.json")
        assert referers == [PRODUCT_URL]
        assert "**Price:** $129.00 (was $179.00" in result["content"]

    async def test_a_store_read_names_its_store_page(self, monkeypatch):
        referers, result = await self._read(monkeypatch, STORE_URL, "com_store_search_121_30339.json")
        assert referers == [STORE_URL]
        assert result["content"].startswith("# The Home Depot — Cumberland (#0121)")

    async def test_a_followed_redirect_keeps_the_callers_paging_and_names_the_page_it_was_sent_to(
        self, monkeypatch
    ):
        session = _gateway(
            _Recorded(_text("com_search_dewalt_nao24.json")), _Recorded(_text("com_listing_dewalt_brand_nao24.json"))
        )
        monkeypatch.setattr(com, "get_session", lambda: _resolve(session))
        result = await page.get_homedepot(SEARCH_URL + "#results", timeout=5)

        sent = [call[1]["json"]["variables"] for call in session.calls]
        assert [(v.get("navParam"), v.get("keyword"), v["startIndex"]) for v in sent] == [
            (None, "dewalt", 24), ("5yc1vZ4j2", "", 24),
        ]
        # The fragment is not sent, as a browser does not send it.
        assert [call[1]["headers"]["Referer"] for call in session.calls] == [
            SEARCH_URL, "https://www.homedepot.com/b/DEWALT/N-5yc1vZ4j2?NCNI-5",
        ]
        assert 'sends the search "dewalt" to https://www.homedepot.com/b/DEWALT/N-5yc1vZ4j2' in result["content"]
        assert "showing 25–48" in result["content"]

    @pytest.mark.parametrize(
        ("page_url", "expected"),
        [
            (None, "https://www.homedepot.com/"),
            ("", "https://www.homedepot.com/"),
            # The gateway is on www; a bare-host or http URL names the same page there.
            ("http://homedepot.com/p/204279858", "https://www.homedepot.com/p/204279858"),
            ("https://www.homedepot.com", "https://www.homedepot.com/"),
            ("https://www.homedepot.com/p/x%20y/1?a=1&b=2", "https://www.homedepot.com/p/x%20y/1?a=1&b=2"),
            # Anything unprintable on the wire falls back to the root.
            ("https://www.homedepot.com/p/a b/1", "https://www.homedepot.com/"),
            ("https://www.homedepot.com/p/é/1", "https://www.homedepot.com/"),
        ],
    )
    def test_the_referer_is_the_page_on_the_gateways_origin(self, page_url, expected):
        assert com._referer(page_url) == expected


async def test_reviews_ask_the_paginated_reviews_experience(monkeypatch):
    session = _gateway(_Recorded(_text("com_reviews_204279858_page2.json")))
    monkeypatch.setattr(com, "get_session", lambda: _resolve(session))
    product, reviews = await com.fetch_reviews(
        ComTarget(kind="reviews", item_id="204279858", review_page=2), timeout=5
    )

    # general-merchandise answered "Field 'reviews' in type 'Query' is
    # undefined" on 2026-11-03.
    (url, kwargs), = session.calls
    assert url.endswith("?opname=reviews")
    assert kwargs["headers"]["x-experience-name"] == "paginated-product-reviews"
    assert kwargs["json"]["variables"]["startIndex"] == 11
    assert reviews["TotalResults"] == 11473
    assert product["itemId"] == "204279858"


def test_overflowing_numbers_in_the_url_are_ignored_not_raised():
    target = com_target("https://www.homedepot.com/b/Tools/N-5yc1vZc298?Nao=inf&lowerbound=1e999")
    assert target is not None
    assert target.start_index == 0 and target.lower_bound is None


def test_a_search_keyword_that_starts_like_a_nav_value_stays_a_keyword():
    target = com_target("https://www.homedepot.com/s/N-95%20mask")
    assert target is not None
    assert target.keyword == "N-95 mask"
    assert target.nav_param is None


def test_a_missing_upper_price_bound_is_left_out_not_sent_as_zero():
    target = com_target("https://www.homedepot.com/b/Tools-Power-Tools-Drills/N-5yc1vZc27f?lowerbound=100")
    variables = com._search_variables(target, "5yc1vZc27f", None)
    assert variables["filter"] == {"rangefilter": "price", "lowerBound": 100}
    target = com_target("https://www.homedepot.com/b/Tools-Power-Tools-Drills/N-5yc1vZc27f?upperbound=50")
    assert com._search_variables(target, "5yc1vZc27f", None)["filter"] == {
        "rangefilter": "price", "lowerBound": 0, "upperBound": 50,
    }


def test_shopper_text_cannot_become_markdown_structure_or_unsafe_links():
    from fetchaller.homedepot.render import _text as render_text

    out = render_text(
        '<p># Great drill</p><p>&gt; quoted</p><a href="javascript:alert(1)">bad</a> '
        '<a href="/b/X/N-1">Shop (all)</a> <a href="https://x.example/a(b)">p]x</a>'
    )
    assert out == "\\# Great drill\n\\> quoted\nbad [Shop (all)](/b/X/N-1) [p\\]x](https://x.example/a%28b%29)"


# ---------------------------------------------------------------------------
# homedepot.ca
# ---------------------------------------------------------------------------


def test_a_not_found_product_page_is_not_a_product():
    # The page answers 200; its product-<code> entry is the catalogue's error, with no code.
    state = ca.parse_state(_text("ca_product_1001398390_not_found.html"))
    assert "product-1001398390" in state
    assert ca.state_product(state, "1001398390") is None


def test_a_department_page_has_no_listing():
    assert ca.state_listing(ca.parse_state(_text("ca_category_tools_department.html"))) is None


class TestCaPrice:
    def test_each_is_not_a_unit_in_english_or_french(self):
        french = _json("ca_product_1001918582_localized_fr.json")[0]["optimizedPrice"]
        assert french["displayPrice"]["unitOfMeasure"] == "chaque"
        assert ca_price_line(CA_LOCALIZED["optimizedPrice"]) == "$198.00 CAD"
        assert ca_price_line(french) == "$198.00 CAD"

    def test_a_row_with_no_price_is_no_online_price(self):
        rows = {row["code"]: row for row in _json("ca_search_api_drill_page2.json")["products"]}
        assert ca_price_line(rows["1000805538"]["pricing"]) == "no online price"


class TestCaProduct:
    def _render(self, **kwargs):
        return render_ca_product(CA_PRODUCT, CA_PRODUCT_URL, **{"localized": CA_LOCALIZED, **kwargs})

    def test_price_stock_and_rating_come_from_the_page_and_its_price_service(self):
        out = self._render()
        assert out.startswith("# Milwaukee Tool M12 12V Lithium-Ion Brushless Cordless 3/8 in. Drill/Driver")
        assert "**Price:** $198.00 CAD — online price (no store selected)" in out
        assert "**Availability:** out of stock online" in out
        assert "**Rating:** ★4.8/5 from 139 reviews" in out

    def test_unreadable_price_service_is_said(self):
        out = self._render(localized=None)
        assert "**Price:** $198.00 CAD" in out
        assert "any sale or was-price is not shown" in out

    def test_breadcrumb_drops_home_and_the_product_itself(self):
        assert "**Category:** Tools > Power Tools > Drills > Drill/Drivers\n" in self._render()

    def test_units_are_not_stated_twice(self):
        assert "- Assembled Weight (in lbs): 1.58\n" in self._render()


def test_seo_reviews_keep_title_and_author_apart():
    review = ca_reviews_from_seo(CA_PRODUCT["bvReviews"])[0]
    assert (review["rating"], review["title"], review["author"], review["date"]) == (
        "5", "Great all purpose house tool", "Ktauh", "2026-05-18",
    )
    # The whole body, with neither the title nor the author run into it.
    assert review["body"] == (
        "Bought this for general work around the house.  This one does it all.  Lots of power to drill, "
        "screw, tighten things, almost everything around the house.  Gentle enough to screw sheet metal "
        "screws without overdriving.  Small enough to get into most places.  Great control.  Instead of "
        "buying a electric screwdriver, that never satisfy, this is a great variable speed screwdriver, a "
        "powerful drill, and its clutch lets you gently screw into anything.  Yep, this is the one.  Some "
        "considerations: the included 2A battery is great, but when more power is needed, you should get a "
        "4A or 5A battery (not included).  The chuck is 3/8, you may want 1/2 to fit bigger drills, etc."
    )


def test_ca_listing_counts_pages_from_the_report():
    data = _json("ca_search_api_drill_page2.json")
    out = render_ca_listing(data, "https://www.homedepot.ca/search?q=drill&page=2", title="drill", is_search=True)
    assert "**6,893 products** · page 2 of 173 (40 per page) · sorted by Recommended" in out
    assert "43. **RYOBI** 8V Cordless Drill Kit with Charger — no online price" in out
    assert "Milwaukee Tool (1600) [9wh]" in out
    assert "Next page: https://www.homedepot.ca/search?q=drill&page=3" in out


def test_redirect_target_stays_on_site():
    data = _json("ca_search_api_drill_page2.json")
    assert ca.redirect_target(data) == (
        "https://www.homedepot.ca/en/home/categories/tools/power-tools/drills.html?searchterm=drill"
    )
    assert ca.redirect_target({"searchReport": {"keywordRedirectUrl": "https://evil.example/x"}}) is None


def _ca_session(answers: dict):
    """A homedepot.ca session answering each URL with its recorded answer; records (url, Referer)."""

    class _Session:
        def __init__(self):
            self.calls = []

        async def get(self, url, headers=None, timeout=None):
            self.calls.append((url, (headers or {}).get("Referer")))
            answer = answers[url]
            if isinstance(answer, list):
                answer = answer.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer

    return _Session()


LOCALIZED_URL = (
    "https://www.homedepot.ca/api/productsvc/v1/products-localized-basic?products=1001918582&store=7274&lang=en"
)


class TestCaSequence:
    async def test_a_product_is_read_from_its_page_then_its_price_and_promotion_services(self, monkeypatch):
        redirect = _json("ca_product_1001918582_redirects.json")["en"]
        session = _ca_session({
            "https://www.homedepot.ca/product/m12-drill/1001918582": _Recorded(
                status=redirect["status"], headers={"location": redirect["location"]}
            ),
            CA_PRODUCT_URL: _Recorded(_text("ca_product_1001918582_en.html")),
            LOCALIZED_URL: _Recorded(_text("ca_product_1001918582_localized_en.json")),
            "https://www.homedepot.ca/api/promosvc/v1/promotions?products=1001918582&store=7274&lang=en": _Recorded(
                _text("ca_product_1001918582_promotions_en.json")
            ),
        })
        monkeypatch.setattr(ca, "get_session", lambda: _resolve(session))
        result = await page.get_homedepot("https://www.homedepot.ca/product/m12-drill/1001918582", timeout=5)

        assert "**Price:** $198.00 CAD — online price (no store selected)" in result["content"]
        # The services follow the page and name it as Referer.
        assert [referer for _, referer in session.calls] == [None, None, CA_PRODUCT_URL, CA_PRODUCT_URL]

    async def test_a_challenge_reloads_the_page_and_retries_once(self, monkeypatch):
        session = _ca_session({
            CA_PRODUCT_URL: _Recorded(_text("ca_product_1001918582_en.html")),
            LOCALIZED_URL: [
                wafer.ChallengeDetected("akamai", LOCALIZED_URL, 403),
                _Recorded(_text("ca_product_1001918582_localized_en.json")),
            ],
        })
        monkeypatch.setattr(ca, "get_session", lambda: _resolve(session))
        rows = await ca.fetch_localized(["1001918582"], lang="en", page_url=CA_PRODUCT_URL, timeout=5)

        assert rows["1001918582"]["optimizedPrice"]["displayPrice"]["value"] == 198.0
        assert [url for url, _ in session.calls] == [CA_PRODUCT_URL, LOCALIZED_URL, CA_PRODUCT_URL, LOCALIZED_URL]

    async def test_unanswered_price_service_is_none_not_empty(self, monkeypatch):
        session = _ca_session({
            CA_PRODUCT_URL: _Recorded(_text("ca_product_1001918582_en.html")),
            LOCALIZED_URL: wafer.ChallengeDetected("akamai", LOCALIZED_URL, 403),
        })
        monkeypatch.setattr(ca, "get_session", lambda: _resolve(session))
        assert await ca.fetch_localized(["1001918582"], lang="en", page_url=CA_PRODUCT_URL, timeout=5) is None

    async def test_off_site_redirect_is_not_followed(self, monkeypatch):
        class _Session:
            async def get(self, url, headers=None, timeout=None):
                return _Recorded(status=301, headers={"location": "http://169.254.169.254/latest"})

        monkeypatch.setattr(ca, "get_session", lambda: _resolve(_Session()))
        with pytest.raises(ca.CaReadError, match="off-site"):
            await ca.fetch_page_state("https://www.homedepot.ca/product/x/1", timeout=5)

    async def test_a_search_whose_redirect_target_cannot_be_read_shows_the_search_results(self, monkeypatch):
        # homedepot.ca, 2026-12-10: "drill" page 2 sends the search to the Drills
        # category, whose page answered {"message":"OK"} with no page data, with
        # and without the search page as Referer. The read failed with "the page
        # carried no data state" although the search had answered 40 products.
        search_page = "https://www.homedepot.ca/search?q=drill&page=2"
        target = "https://www.homedepot.ca/en/home/categories/tools/power-tools/drills.html?searchterm=drill&page=2"
        session = _ca_session({
            search_page: _Recorded(_text("ca_search_drill_page2.html")),
            "https://www.homedepot.ca/api/search/v1/search?q=drill&pageSize=40&lang=en&page=2": _Recorded(
                _text("ca_search_api_drill_page2.json")
            ),
            target: _Recorded(_text("ca_drills_searchterm_drill_page2.json")),
        })
        monkeypatch.setattr(ca, "get_session", lambda: _resolve(session))
        result = await page.get_homedepot(search_page, timeout=5)

        assert [url for url, _ in session.calls][-1] == target
        content = result["content"]
        assert f"homedepot.ca would send this search to {target}" in content
        assert "could not be read" in content
        assert "41. **Milwaukee Tool** M18 FUEL 18V Brushless Cordless 1-1/2 -inch Magnetic Drill High Demand Kit" in content

    async def test_department_page_without_a_listing_falls_through(self, monkeypatch):
        url = "https://www.homedepot.ca/en/home/categories/tools.html"
        session = _ca_session({url: _Recorded(_text("ca_category_tools_department.html"))})
        monkeypatch.setattr(ca, "get_session", lambda: _resolve(session))
        assert await page.get_homedepot(url, timeout=5) is None


async def test_the_first_service_call_loads_a_page_even_just_after_boot(monkeypatch):
    """time.monotonic() counts from boot. A zero "last page" time read as fresh
    on a host up under 30 minutes (a new CI runner, a rebooted server), and the
    first service call went out cold."""
    calls = []

    async def fake_get_page(url, *, timeout):
        calls.append(("page", url))

    async def fake_get(url, *, timeout, referer=None):
        calls.append(("service", url))
        return "ok"

    monkeypatch.setattr(ca.time, "monotonic", lambda: 5.0)
    monkeypatch.setattr(ca, "_get_page", fake_get_page)
    monkeypatch.setattr(ca, "_get", fake_get)
    assert await ca._service("https://www.homedepot.ca/api/x", page_url="https://www.homedepot.ca/product/x/1", timeout=5) == "ok"
    assert calls[0] == ("page", "https://www.homedepot.ca/product/x/1")
