"""Mercatus banner sites (Save-On-Foods, Urban Fare, PriceSmart Foods, Quality Foods): URL matching,
product pages, category and search listings.

Product pages (tests/fixtures/food/mercatus_site_product_*.html) are real pages, trimmed: each keeps the page's own
doctype, head opening, first title, body and state script, and its ``window.__PRELOADED_STATE__`` cut to the product,
the active store and the product-error flag. Members are dropped (recommendations, images, the rest of the state),
never rewritten: every byte kept is the page's own. The state's script keeps the statements the page runs after it
(``window.__GROWTHBOOK_FEATURE_FLAGS__`` cut to its ``status``, then ``__NONCE__`` and ``REQUEST_ID``), so the state
must be read to its own end, not to the script's. Captured with plain wafer: ``product_cheerios`` (Save-On
product x-id-00065633132818 at rsid 907, 2026-12-07), ``product_artichoke`` (Save-On /product/x-id-4084,
2026-12-07), ``product_miss`` (Save-On product x-id-00000000000017 at rsid 907, 2026-12-07),
``product_muffins`` (Save-On /product/bake-shop-banana-nut-muffins-4-pack-id-00020466000000, 2026-12-06).
Captured through fetch: ``product_wonder`` (PriceSmart /product/x-id-00063400020405 on the .com host, 2026-12-09),
``product_annies`` (Urban Fare /product/x-id-00065633220683, 2026-12-09), ``product_muesli`` (Urban Fare
/product/x-id-1032, 2026-12-09) and ``product_404`` (Save-On /sm/pickup/rsid/99999/product/x-id-00065633132818,
answered HTTP 404, 2026-12-10).

Listing files (mercatus_site_*.json) are storefront-gateway answers captured with plain wafer on 2026-12-07 and
cut to a few items with the site's real totals. ``recommendation_multibuy`` keeps one recommended item (a real
multi-buy) from a product page's state, captured 2026-12-09. Captured 2026-12-09 through fetch:
``search_cheerios_p2`` (Save-On's "cheerios" rows 101-200 cut to four, fields the listing does not read dropped) and
Save-On's "cheerios" answers at its default store: ``search_page2`` (the site's own next-page URL,
``page=2&skip=30``, cut to four rows), ``search_past_end`` (``skip=300``) and ``search_filter_none``
(``f=Brand:Nobody``). ``search_bake_shop`` is Save-On's answer for /results?q=bake%20shop (2026-12-10, through
fetch), cut to its one row with an accented name. ``search_bake_shop_muffins`` is Save-On's answer for
/results?q=bake%20shop%20muffins (2026-12-10, through fetch), cut to its count, total and two of its rows, every field of
each kept: Blueberry Muffins 6 Pack (row 1) and Blueberry Bagels (row 29).
"""

import copy
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import wafer

from fetchaller.food import page as food_page
from fetchaller.food.sites import mercatus
from fetchaller.food.sites.mercatus import BANNERS, parse_url

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SAVEON = BANNERS["saveon"]
CHEERIOS = "https://www.saveonfoods.com/sm/pickup/rsid/907/product/general-mills-cheerios-cereal-id-00065633132818"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"mercatus_site_{name}.json").read_text())


def page_html(name: str) -> str:
    """A recorded product page (trimmed real page), as the site sent it."""
    return (FIXTURES / f"mercatus_site_{name}.html").read_text(encoding="utf-8")


def _resp(status=200, text="", challenge_type=None):
    return SimpleNamespace(status_code=status, text=text, challenge_type=challenge_type)


class _Session:
    """A fake wafer session; ``get`` records each request (an exception in ``responses`` is raised)."""

    def __init__(self, *responses):
        self.get = AsyncMock(side_effect=list(responses))

    async def request(self, method, url, **kw):
        return await self.get(url, **kw)


@pytest.fixture(autouse=True)
def _fresh_transports():
    for transport in mercatus.TRANSPORTS.values():
        transport.reset()
    yield
    for transport in mercatus.TRANSPORTS.values():
        transport.reset()


def _install(sessions: dict):
    """Every banner's page and gateway transport answers from ``sessions`` (solver -> session)."""
    for transport in mercatus.TRANSPORTS.values():
        transport.sessions.update(sessions)


async def _handle(url, session, solver=None):
    _install({None: session})
    return await mercatus.handle(url, timeout=60, browser_solver=solver)


def _json_resp(name: str) -> SimpleNamespace:
    return _resp(200, (FIXTURES / f"mercatus_site_{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _reset_limiters():
    for banner in BANNERS.values():
        for limiter in (banner.page_limiter, banner.gateway_limiter):
            limiter._backoff_until = 0.0
            limiter._last_time = 0.0
    yield


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url,kind,rsid",
    [
        (CHEERIOS, "product", "907"),
        ("https://www.saveonfoods.com/product/x-id-00065633132818", "product", None),
        ("https://www.saveonfoods.com/sm/delivery/rsid/1982/product/a-b-id-4084/", "product", "1982"),
        ("https://saveonfoods.com/product/x-id-4084", "product", None),
        ("https://www.urbanfare.com/sm/pickup/rsid/7615/product/x-id-00065633132818", "product", "7615"),
        ("https://www.pricesmartfoods.com/product/x-id-00065633132818", "product", None),
        ("https://www.pricesmartfoods.ca/product/x-id-00065633132818", "product", None),
        ("https://www.qualityfoods.com/product/x-id-00065633132818", "product", None),
        ("https://www.saveonfoods.com/sm/pickup/rsid/907/categories/breakfast/cereal-id-30482", "category", "907"),
        ("https://www.saveonfoods.com/categories/pantry-id-31475", "category", None),
        ("https://www.saveonfoods.com/categories/category/canadian-products-id-1202042915", "category", None),
        ("https://www.urbanfare.com/results?q=cheerios", "search", None),
        ("https://www.qualityfoods.com/sm/pickup/rsid/4700/results?q=cheerios&sort=price", "search", "4700"),
    ],
)
def test_served_urls(url, kind, rsid):
    target = parse_url(url)
    assert target is not None and target.kind == kind and target.rsid == rsid


@pytest.mark.parametrize(
    "url",
    [
        "https://www.saveonfoods.com/",
        "https://www.saveonfoods.com/sm/pickup/rsid/907/circular",
        "https://www.saveonfoods.com/sm/pickup/rsid/907/product-alerts",
        "https://www.saveonfoods.com/categories",
        "https://www.saveonfoods.com/categories/pantry",  # no id
        "https://www.saveonfoods.com/product/no-id-here",
        "https://www.saveonfoods.com/sitemap.xml",
        "https://www.saveonfoods.com/robots.txt",
        "https://www.shoprite.com/recipes",
        "https://www.shoprite.com/sm/pickup/rsid/3000/store",
        "https://www.costco.ca/results?q=a",
        "ftp://www.saveonfoods.com/product/x-id-1",
    ],
)
def test_unserved_urls_fall_through(url):
    assert parse_url(url) is None
    assert not mercatus.matches(url)


def test_a_results_page_without_a_term_is_an_error_not_a_fall_through():
    target = parse_url("https://www.saveonfoods.com/results")
    assert target.kind == "unserved" and "without a search term" in target.problem
    assert parse_url("https://www.saveonfoods.com/results?q=*").problem


def test_paging_parameters():
    target = parse_url("https://www.urbanfare.com/results?q=a+b&take=30&page=3&sort=price+desc&f=Brand%3aKellogg%27s")
    assert (target.query, target.take, target.skip, target.sort, target.filters) == (
        "a b", 30, 60, "price desc", ("Brand:Kellogg's",))
    assert parse_url("https://www.urbanfare.com/results?q=a&skip=200").skip == 200
    for bad in ("take=0", "take=101", "skip=-1", "skip=x", "page=0", "sort=sneaky"):
        assert parse_url(f"https://www.urbanfare.com/results?q=a&{bad}").problem


def test_registered_and_dispatched_by_the_grocery_registry():
    assert food_page.is_grocery(CHEERIOS)
    assert not food_page.is_grocery("https://www.saveonfoods.com/circular")
    assert any(site.name == "mercatus" for site in food_page.SITES)


# ------------------------------------------------------------------ product pages


def render(name: str, url: str = CHEERIOS) -> str:
    target = parse_url(url)
    return mercatus.render_product_page(target.banner, target, url, page_html(name))


def test_product_page_has_every_field():
    out = render("product_cheerios")
    assert out.startswith("# General Mills - Cheerios Cereal")
    for fragment in (
        "- **Brand:** General Mills", "- **Size:** 350 g", "- **UPC:** 065633132818", "- **SKU:** 00065633132818",
        "Category:** Grocery > Pantry > Breakfast > Cereal",
        "- **Price:** $3.99 (CAD)", "- **Was:** $6.29", "- **Unit price:** $1.14/100g",
        "- **Store:** HighGate Village, Burnaby, British Columbia (store 907)", "- **Availability:** Available",
        "Sale price (temporary price reduction) from 2026-12-03 to 2026-12-09 (America/Vancouver).",
        "WHOLE GRAIN OATS, CORN STARCH", "**Allergens:** Contains: OAT INGREDIENTS.",
        "| Calories | 100 | - |", "| Sodium | 170 mg | 7% |", "| Fibre | 3 g | 12% |", "| Iron | - | 30% |",
        "## Description", "General Mills Original Cheerios Cereal provides",
    ):
        assert fragment in out
    assert f"- **URL:** {CHEERIOS}" in out
    assert "Price is per store and left out" not in out


def test_a_page_without_a_sale_prints_no_was_price():
    # Urban Fare, 2026-12-09: a regular-priced cereal (priceSource "regular", no wasPrice) at its default store.
    out = render("product_annies", "https://www.urbanfare.com/product/x-id-00065633220683")
    assert "- **Price:** $8.29 (CAD)" in out
    assert "- **Store:** Coal Harbour, Vancouver, British Columbia (store 7615)" in out
    assert "**Was:**" not in out and "temporary price reduction" not in out


def test_product_without_a_label_says_so_and_has_no_upc_for_a_plu():
    out = render("product_artichoke", "https://www.saveonfoods.com/product/x-id-4084")
    assert "Save-On-Foods gives no ingredients or Nutrition Facts for this item." in out
    assert "4084 is a produce PLU" in out and "**UPC:**" not in out
    assert "- **Store:** Save-on-Foods, Langley Twp, British Columbia (store 1982)" in out
    assert "No store in the URL" in out
    assert "**Unit price:** -" in out


def test_a_miss_is_an_error_naming_the_store():
    target = parse_url("https://www.saveonfoods.com/sm/pickup/rsid/907/product/x-id-00000000000017")
    with pytest.raises(mercatus.PageError, match="no product 00000000000017 at HighGate Village"):
        mercatus.render_product_page(target.banner, target, "u", page_html("product_miss"))


def test_an_item_the_store_cannot_sell_is_said_to_be_not_available():
    # Save-On, 2026-12-06: the 4-pack of banana nut muffins at store 1982 has "available": false beside its $5.99.
    url = "https://www.saveonfoods.com/product/bake-shop-banana-nut-muffins-4-pack-id-00020466000000"
    out = render("product_muffins", url)
    assert "- **Price:** $5.99 (CAD)" in out and "- **Availability:** Not available\n" in out


def test_an_in_store_bakery_sku_is_not_shown_as_a_upc():
    # Its SKU 00020466000000 is the in-store bakery shape 0002IIII00000C: the page shows the SKU, no UPC, and says why
    # once.
    out = render("product_muffins", "https://www.saveonfoods.com/product/bake-shop-banana-nut-muffins-4-pack-id-00020466000000")
    assert "- **UPC:**" not in out and "- **SKU:** 00020466000000" in out
    assert out.count("is an in-store bakery code, laid out 0002IIII00000C") == 1


async def test_a_bake_shop_sku_with_a_five_digit_item_is_not_shown_as_a_upc():
    # Save-On's "bake shop muffins", 2026-12-10: Blueberry Muffins 6 Pack is SKU 00097200000008, the Bake Shop layout
    # 000IIIII00000C with an item not starting 2 (35 of the 73 Bake Shop rows). Blueberry Bagels, Bake Shop too, carry
    # a real GTIN.
    session = _Session(_json_resp("search_bake_shop_muffins"))
    out = (await _handle("https://www.saveonfoods.com/results?q=bake%20shop%20muffins", session))["content"]
    assert session.get.await_args.args[0] == ("https://storefrontgateway.saveonfoods.com/api/stores/1982/search?"
                                              "q=bake+shop+muffins&take=100&skip=0&sort=relevance")
    muffins = next(line for line in out.splitlines() if "Blueberry Muffins, 6 Pack" in line)
    assert "| 097200000008 |" not in muffins
    assert ("SKU 00097200000008 is an in-store bakery code, laid out 000IIIII00000C (UPC-A 0IIIII00000C: item 97200, "
            "a zeroed price, a check digit), not a UPC") in muffins
    assert "Blueberry Bagels" in _row(out, "062639419226")


# ------------------------------------------------------------------ product transport


async def test_handle_product_ok_reads_the_page_of_the_stated_store():
    session = _Session(_resp(200, page_html("product_cheerios")))
    result = await _handle(CHEERIOS, session)
    assert result["content"].startswith("# General Mills - Cheerios Cereal")
    assert session.get.await_args.args[0] == "https://www.saveonfoods.com/sm/pickup/rsid/907/product/x-id-00065633132818"


async def test_the_ca_alias_is_read_on_the_com_host_and_says_so():
    session = _Session(_resp(200, page_html("product_wonder")))
    url = "https://www.pricesmartfoods.ca/product/wonder-texas-toast-white-bread-id-00063400020405"
    result = await _handle(url, session)
    assert session.get.await_args.args[0] == "https://www.pricesmartfoods.com/product/x-id-00063400020405"
    assert result["content"].startswith("www.pricesmartfoods.ca redirects to www.pricesmartfoods.com; that site was read.")


async def test_an_error_on_the_ca_alias_says_the_com_site_was_read():
    session = _Session()
    result = await _handle("https://www.pricesmartfoods.ca/results?q=crackers&skip=9950", session)
    assert result["error"].startswith("www.pricesmartfoods.ca redirects to www.pricesmartfoods.com; that site was read.")
    assert "serves rows only up to 10000" in result["error"]
    session.get.assert_not_called()


async def test_handle_miss_is_an_error():
    session = _Session(_resp(200, page_html("product_miss")))
    result = await _handle("https://www.saveonfoods.com/sm/pickup/rsid/907/product/x-id-00000000000017", session)
    assert "no product 00000000000017" in result["error"]


async def test_a_product_page_answering_404_is_an_error():
    # Save-On, 2026-12-10: a product page at a store id the site does not have (99999) answered HTTP 404.
    url = "https://www.saveonfoods.com/sm/pickup/rsid/99999/product/x-id-00065633132818"
    result = await _handle(url, _Session(_resp(404, page_html("product_404"))))
    assert result == {"error": f"Save-On-Foods has no product page at {url} (HTTP 404)"}


async def test_timeout_is_reported():
    session = _Session(wafer.WaferTimeout("t", 30.0))
    assert "no answer within 30s" in (await _handle(CHEERIOS, session))["error"]


async def test_a_limiter_wait_that_cannot_fit_the_deadline_fails_at_once(virtual_clock):
    SAVEON.page_limiter._last_time = time.monotonic()
    with patch.object(SAVEON.page_limiter, "_min_interval", 30.0):
        _install({None: _Session()})
        result = await mercatus.handle(CHEERIOS, timeout=5, browser_solver=None)
    assert "allows one request every 30s" in result["error"]


# ------------------------------------------------------------------ gateway requests


def test_gateway_urls():
    cat = parse_url("https://www.saveonfoods.com/sm/pickup/rsid/907/categories/breakfast/cereal-id-30482?skip=100")
    assert mercatus._gateway_url(cat) == (
        "https://storefrontgateway.saveonfoods.com/api/stores/907/categories/30482/search"
        "?take=100&skip=100&sort=relevance")
    search = parse_url("https://www.pricesmartfoods.ca/results?q=corn+flakes&sort=price+desc&f=Brand%3aKellogg%27s")
    assert mercatus._gateway_url(search) == (
        "https://storefrontgateway.pricesmartfoods.com/api/stores/2274/search"
        "?q=corn+flakes&take=100&skip=0&sort=price+desc&f=Brand%3AKellogg%27s")
    # with no rsid, each banner's gateway is asked for the store the site assigns, and that store is named
    for key, host, store in (
        ("urbanfare", "urbanfare.com", "7615"), ("pricesmart", "pricesmartfoods.com", "2274"),
        ("qualityfoods", "qualityfoods.com", "4700"),
    ):
        target = parse_url(f"{BANNERS[key].origin}/results?q=cheerios&take=10")
        assert mercatus._gateway_url(target).startswith(f"https://storefrontgateway.{host}/api/stores/{store}/search?")
        assert f"(store {store})" in BANNERS[key].default_store


# ------------------------------------------------------------------ listings


SEARCH = "https://www.saveonfoods.com/sm/pickup/rsid/907/results?q=cheerios&take=10"
CATEGORY = "https://www.saveonfoods.com/sm/pickup/rsid/907/categories/breakfast/cereal-id-30482?take=8"


async def test_search_listing_renders_every_row_and_the_next_page():
    session = _Session(_json_resp("search"))
    out = (await _handle(SEARCH, session))["content"]
    assert session.get.await_args.args[0] == (
        "https://storefrontgateway.saveonfoods.com/api/stores/907/search?q=cheerios&take=10&skip=0&sort=relevance")
    assert out.startswith('# Save-On-Foods search: "cheerios"')
    assert "Showing rows 1-10 of 240" in out
    assert "**Next page:** https://www.saveonfoods.com/sm/pickup/rsid/907/results?q=cheerios&take=10&skip=10" in out
    assert "store 907" in out and "named by the URL's rsid" in out
    rows = [line for line in out.splitlines() if line.startswith("| ") and line[2].isdigit()]
    assert len(rows) == 10
    assert "General Mills - Cheerios Cereal, Family Size" in out and "$8.69" in out
    assert "065633134652" in out  # UPC from the 14-digit SKU
    assert (
        "https://www.saveonfoods.com/sm/pickup/rsid/907/product/general-mills-cheerios-cereal-family-size-id-00065633134652"
    ) in out
    assert "Sale price until 2026-12-09 (America/Vancouver)" in out
    assert "says 240 results" in out and "not a match count" in out
    assert "No row on this page has any of the query words" not in out  # the rows are real Cheerios matches


async def test_search_with_no_row_naming_the_query_says_they_are_probably_not_matches():
    # real answer for a nonsense term (2026-12-07): total 254 of Play-Doh, Doritos...; the gateway
    # carries no fallback flag, so the only honest signal is that no row names the term
    url = "https://www.saveonfoods.com/results?q=zzqxvkw&take=10"
    out = (await _handle(url, _Session(_json_resp("search_nomatch"))))["content"]
    assert "says 254 results" in out and "not a match count" in out
    assert "No row on this page has any of the query words in its name or brand." in out
    assert "Play-Doh" in out  # still shown, never hidden


async def test_category_listing_names_the_category_and_total():
    out = (await _handle(CATEGORY, _Session(_json_resp("category"))))["content"]
    assert out.startswith("# Save-On-Foods: Cereal")
    assert "Showing rows 1-8 of 152" in out
    assert "categories/breakfast/cereal-id-30482?take=8&skip=8" in out
    assert "loosely" not in out


async def test_the_sites_next_page_url_is_read_at_the_default_store_from_its_offset():
    # The site's own rel=next for "cheerios" (page=2&skip=30), read with no store in the URL (2026-12-09).
    session = _Session(_json_resp("search_page2"))
    out = (await _handle("https://www.saveonfoods.com/results?q=cheerios&page=2&skip=30", session))["content"]
    assert session.get.await_args.args[0] == (
        "https://storefrontgateway.saveonfoods.com/api/stores/1982/search?q=cheerios&take=100&skip=30&sort=relevance")
    assert "Save-on-Foods, Langley Twp, British Columbia (store 1982)" in out
    assert "the store Save-On-Foods assigns when none is selected" in out
    assert "Showing rows 31-34 of 245" in out and "- **Page:** 1\n" not in out  # rows from offset 30 are no page 1
    assert "**Next page:** https://www.saveonfoods.com/results?q=cheerios&skip=130" in out


async def test_by_weight_and_plu_rows():
    out = (await _handle("https://www.saveonfoods.com/results?q=wine&take=6", _Session(_json_resp("search_wine"))))["content"]
    assert "Huer - Wine Gums" in out and "$1.49/100g" in out
    # The gateway says sellBy "Unit" for an item priced per 100 g and bought in 50 g steps: it is sold by weight
    assert "Sold by: weight (50 g steps, 50-1500 g)" in out
    # 9123 is outside the IFPS produce ranges (3000-4999, 83000-84999, 93000-94999): the store's own item code
    assert "The site's code 9123 is the store's own item code, not a UPC" in out and "produce PLU" not in out
    assert "Loxton - Non Alcoholic Semillon Chardonnay" in out and "750 ml" in out


async def test_a_row_link_folds_an_accented_name_into_the_slug():
    # Save-On, 2026-12-10: "bake shop" listed "Ülker - Rulokat Hazelnut Wafer Rolls"; its row link's slug folds the
    # name to ASCII.
    out = (await _handle("https://www.saveonfoods.com/results?q=bake%20shop", _Session(_json_resp("search_bake_shop"))))
    assert ("https://www.saveonfoods.com/product/ulker-rulokat-hazelnut-wafer-rolls-id-08690766086473"
            in out["content"])


async def test_an_unknown_category_is_an_error_not_an_empty_shelf():
    result = await _handle(
        "https://www.saveonfoods.com/categories/x/y-id-99999999",
        _Session(_json_resp("category_unknown")),
    )
    assert "lists no products for category 99999999" in result["error"]
    assert "Save-on-Foods, Langley Twp" in result["error"]


async def test_a_page_past_the_end_is_an_error():
    url = "https://www.saveonfoods.com/results?q=cheerios&skip=300"
    result = await _handle(url, _Session(_json_resp("search_past_end")))
    assert result["error"] == "Save-On-Foods counts 245 products but skip=300 is past the last one"


async def test_a_filter_that_matches_nothing_is_a_listing_that_says_so():
    # Live 2026-12-09: Brand:Nobody answered a total of 0, and the page went on to say the search "returns about 250
    # products for any query", which holds only for an unfiltered search.
    url = "https://www.saveonfoods.com/results?q=cheerios&f=Brand%3aNobody"
    out = (await _handle(url, _Session(_json_resp("search_filter_none"))))["content"]
    assert "0 rows on this page of 0 total" in out and "finds no products here for these filters" in out
    assert "about 250 products for any query" not in out


async def test_skip_plus_take_over_the_reach_is_an_error_before_any_request():
    session = _Session()
    result = await _handle(SEARCH.replace("take=10", "take=100&skip=9950"), session)
    assert "only up to 10000" in result["error"]
    result = await _handle(SEARCH.replace("take=10", "take=100&skip=10000"), session)
    assert "only up to 10000" in result["error"]
    session.get.assert_not_awaited()


def test_fixture_items_are_untouched_by_rendering():
    data = fixture("search")
    before = copy.deepcopy(data)
    target = parse_url(SEARCH)
    mercatus.render_listing_page(target.banner, target, data)
    assert data == before
    assert not re.search(r"cookie|token", json.dumps(data), re.I)


# ------------------------------------------------------------------ review fixes


def test_the_sites_own_page_number_is_its_30_row_page():
    bare = parse_url("https://www.saveonfoods.com/results?q=cheerios&page=2")
    assert (bare.skip, bare.take) == (30, 100)  # rows 31-60 start the page; 100 are served from there
    nxt = parse_url("https://www.saveonfoods.com/results?q=peanut%20butter&page=2&skip=30")  # the site's rel=next
    assert (nxt.skip, nxt.take, nxt.problem) == (30, 100, None)
    cat = parse_url("https://www.saveonfoods.com/categories/breakfast/cereal-id-30482?page=3&skip=60")
    assert (cat.skip, cat.take) == (60, 100)
    assert parse_url("https://www.saveonfoods.com/results?q=a&take=30&page=3").skip == 60  # page of `take` rows


async def test_a_sale_row_shows_its_regular_price_in_was():
    out = (await _handle(CATEGORY, _Session(_json_resp("category"))))["content"]
    row = next(line for line in out.splitlines() if "Annie's - Organic Cinnamon Crunch" in line)
    assert "| $4.99 | $7.69 |" in row
    assert "the listing gives no regular price" not in out
    plain = next(line for line in out.splitlines() if "Cinnamon Toast Crunch Cereal, Jumbo" in line)
    assert "| $11.99 | - |" in plain


async def test_a_promotion_row_shows_the_single_unit_price_and_the_conditions():
    session = _Session(_json_resp("search_promo"))
    out = (await _handle("https://www.pricesmartfoods.com/sm/pickup/rsid/2274/results?q=crackers", session))["content"]
    headers = session.get.await_args.kwargs["headers"]
    assert headers["X-Shopping-Mode"] == mercatus.PICKUP_MODE
    assert headers["X-Site-Host"] == "https://www.pricesmartfoods.com"
    row = next(line for line in out.splitlines() if "00066721028419" in line or "066721028419" in line)
    assert "| $4.49 | - |" in row  # one unit costs the regular price
    assert "Promotion price $3.50 (2 for $7; loyalty-based: the store's member card; valid 2026-12-03 to 2026-12-09)" in row
    tpr = next(line for line in out.splitlines() if "066721007834" in line)
    assert "| $5.49 | $5.99 |" in tpr


async def test_a_promotion_rows_unit_price_is_the_single_units():
    # Live 2026-12-09: a 2-for-$7 row showed $6.69 for 350 g beside the promotion's $1.00/100g.
    out = (await _handle("https://www.pricesmartfoods.com/results?q=crackers", _Session(_json_resp("search_promo"))))["content"]
    row = next(line for line in out.splitlines() if "066721028419" in line)
    assert "| $4.49 | - | $2.49/100g |" in row and "$1.94/100g" not in row


def test_a_multi_buy_promotion_states_its_condition_once():
    # A real multi-buy (minimumQuantity 2), recorded 2026-12-09 in Save-On's Cheerios page state as a
    # recommendation at store 1982, in the gateway's own product shape: read as one row, as it was recorded.
    item = fixture("recommendation_multibuy")["product"]["recommendations"]["productDictionary"]["00062639359645"]
    row = mercatus.listing_row(SAVEON, parse_url("https://www.saveonfoods.com/results?q=basil"), item)
    assert (row.price, row.was_price, row.unit_price) == ("$2.99", None, "$14.95/100g")  # one unit, its own unit price
    notes = "; ".join(row.notes)
    assert ("Promotion price $2.69 ($2.69 Each When You Buy 2 or More; loyalty-based: the store's member card; "
            "valid 2026-12-03 to 2026-12-09)") in notes
    assert "when you buy 2 or more" not in notes and "Promotion: " not in notes  # said once


def test_on_promotion_facet_is_passed_through():
    target = parse_url("https://www.saveonfoods.com/results?q=peanut+butter&take=30&page=1&sort=relevance&fpromotions=True")
    assert target.promotions and not target.problem
    assert mercatus._gateway_url(target).endswith("&sort=relevance&fpromotions=True")
    assert "fpromotions=True" in mercatus._next_url(target, 30)
    assert parse_url("https://www.saveonfoods.com/results?q=a&fpromotions=maybe").problem
    assert not parse_url("https://www.saveonfoods.com/results?q=a&fpromotions=False").promotions


@pytest.mark.parametrize("name", ["weekly-specials", "hot-offers", "kids-picks", "shopcanadian", "western-family"])
async def test_deals_pages_are_an_explicit_error_not_an_empty_shell(name):
    session = _Session()
    result = await _handle(f"https://www.pricesmartfoods.com/sm/pickup/rsid/2274/{name}", session)
    assert "deals page" in result["error"] and "fpromotions=True" in result["error"]
    session.get.assert_not_awaited()


def test_a_by_weight_row_prints_no_package_size():
    banner = BANNERS["saveon"]
    items = fixture("search_wine")["items"]
    gums = next(i for i in items if i["sku"] == "9123")
    row = mercatus.listing_row(banner, parse_url("https://www.saveonfoods.com/results?q=wine"), gums)
    assert row.size is None and row.price == "$1.49/100g"
    wine = next(i for i in items if i["sku"] == "09311471890603")
    assert mercatus.listing_row(banner, parse_url("https://www.saveonfoods.com/results?q=wine"), wine).size == "750 ml"


def test_first_page_count_with_sponsored_placements_is_disclosed():
    data = json.loads((Path(__file__).parent / "fixtures" / "food" / "shoprite_site_search_p1.json").read_text())
    target = parse_url("https://www.shoprite.com/results?q=cheerios")
    out = mercatus.render_listing_page(target.banner, target, data)
    assert "On this first page the gateway's count (40) includes sponsored placements" in out
    assert "later pages count only the ordinary matches, up to 4 fewer" in out  # page 2 of this search counts 38


def test_shoprite_reader_and_site_client_share_one_limiter():
    from fetchaller import ratelimit
    assert ratelimit.shoprite_limiter is ratelimit.shoprite_site_limiter


async def test_the_gateway_is_asked_as_the_storefront_page_asks_it():
    session = _Session(_json_resp("search"))
    await _handle(SEARCH, session)
    # the gateway is another origin, so the page's call carries only the storefront's origin
    assert session.get.await_args.kwargs["headers"]["Referer"] == "https://www.saveonfoods.com/"


async def test_sale_end_dates_are_the_stores_calendar_days():
    out = (await _handle(SEARCH, _Session(_json_resp("search"))))["content"]
    assert "Sale price until 2026-12-09 (America/Vancouver)" in out and "T04:59" not in out
    product = render("product_cheerios")
    assert "Sale price (temporary price reduction) from 2026-12-03 to 2026-12-09 (America/Vancouver)." in product


# ------------------------------------------------------------------ live captures (2026-12-09)

SAVEON_P2 = "https://www.saveonfoods.com/results?q=cheerios&skip=100"


def _row(out: str, upc: str) -> str:
    return next(line for line in out.splitlines() if f"| {upc} |" in line)


def test_a_promotion_on_top_of_a_sale_gives_one_units_sale_price():
    # PriceSmart, 2026-12-09: Wonder Texas Toast was $3.99, on sale at $3.49 to Dec 9, and $2.49 each when you buy 3
    # or more. The page showed $3.99 as one loaf's price and never named the sale.
    url = "https://www.pricesmartfoods.com/product/wonder-texas-toast-white-bread-id-00063400020405"
    out = render("product_wonder", url)
    assert "- **Price:** $3.49 (CAD)\n- **Was:** $3.99\n- **Unit price:** -\n" in out
    assert "- Sale price (temporary price reduction) from 2026-12-03 to 2026-12-09 (America/Vancouver).\n" in out
    assert ("- Promotion price $2.49, unit price $0.44/100g ($2.49 Each When You Buy 3 or More; loyalty-based: the "
            "store's member card; valid 2026-12-03 to 2026-12-09).\n- Price above is for a single unit.") in out


async def test_every_promotion_on_a_row_is_given_with_its_conditions():
    # Save-On's "cheerios" rows 101-200, 2026-12-09: Wonder Texas Toast carried "Hot Deals" and "$2.49 Each When You
    # Buy 3 or More" over a $3.49 sale (regular $3.99). The row named only "Hot Deals", never the 3 the price needs,
    # and gave $3.99 as one loaf's price.
    out = (await _handle(SAVEON_P2, _Session(_json_resp("search_cheerios_p2"))))["content"]
    row = _row(out, "063400020405")
    assert "| $3.49 | $3.99 | - |" in row
    assert ("Sale price until 2026-12-09 (America/Vancouver); Promotion price $2.49, unit price $0.44/100g (Hot Deals; "
            "$2.49 Each When You Buy 3 or More; loyalty-based: the store's member card; valid 2026-12-03 to "
            "2026-12-09)") in row


async def test_points_offers_other_promotions_and_how_an_item_is_sold_are_noted():
    saveon = (await _handle(SAVEON_P2, _Session(_json_resp("search_cheerios_p2"))))["content"]
    assert "Points promotion: Buy 2 Get 300 Points" in _row(saveon, "062639362447")
    assert "Sold by: weight" in next(line for line in saveon.splitlines() if "Organic Groats, Bulk" in line)
    shoprite = (await _handle("https://www.shoprite.com/categories/breakfast-cereal-id-520742",
                              _Session(_resp(200, (FIXTURES / "shoprite_site_category_take100.json").read_text()))))
    row = _row(shoprite["content"], "044000034207")  # a regular-priced row on a 3-for promotion
    assert "| $4.69 | - | $0.53/oz |" in row and row.endswith("| Promotion: 3 for $11.00 |")


MUESLI = "https://www.urbanfare.com/product/muesli-basic-mix-bulk-id-1032"


def test_a_bulk_items_pricing_unit_is_not_its_package_size():
    # Urban Fare, 2026-12-09: bulk muesli sold by weight at $1.29/100g printed "Size: 100 g", the unit it is priced
    # per, through the label record's size.
    out = render("product_muesli", MUESLI)
    assert "- **Size:** -\n" in out and "Sold by: weight (50 g steps, 50-1500 g)" in out


def test_a_zero_daily_value_its_amount_contradicts_is_no_value():
    # Urban Fare, 2026-12-09: 6 g of fat, 0.5 g saturated and 6 g of fibre each at "0%", the page's unfilled
    # default (they are 8%, 2-5% and 21%); 4 mg of sodium at 0% is right and stays.
    out = render("product_muesli", MUESLI)
    assert "| Fat | 6 g | - |" in out and "| Saturated fat | 0.5 g | - |" in out and "| Fibre | 6 g | - |" in out
    assert "| Sodium | 4 mg | 0% |" in out
    assert "0% Daily Value for Fat, Saturated fat and Fibre" in out


async def test_a_bulk_or_produce_item_names_no_brand():
    # Urban Fare and Save-On, 2026-12-09: a PLU or store-coded item's brand field is the first part of its name
    # ("Muesli - Basic Mix, Bulk", "Buckwheat - Organic Groats, Bulk"), which names no maker.
    out = render("product_muesli", MUESLI)
    assert "- **Brand:** -\n" in out and "Brand on the label" not in out
    assert '- **Brand field:** "Muesli"' in out
    listing = (await _handle(SAVEON_P2, _Session(_json_resp("search_cheerios_p2"))))["content"]
    row = next(line for line in listing.splitlines() if "Organic Groats, Bulk" in line)
    assert row.split(" | ")[2] == "-"  # the Brand cell
