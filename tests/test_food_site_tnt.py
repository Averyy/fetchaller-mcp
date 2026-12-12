"""T&T Supermarket (www.tntsupermarket.com): URL matching, product pages, category and search listings, error paths.

Fixtures tests/fixtures/food/tnt_*: real GraphQL answers captured with plain wafer on 2026-12-07 for this
module's own queries, store source UV / postcode L3T: the store config, a private-label product whose
description is images, a product on sale, a product sold by weight, a French store view product, a category
page (255 products, 8 pages, cut to three rows), a search page (174 results, cut to three rows), an empty
search and an unknown path. tnt_category_parent.json is the page query's whole answer for the parent category
Snacks & Drinks, recorded 2026-12-09 with the same store source and postcode: its nine subcategories and, as a
Magento anchor category, their 2272 products on 65 pages. Recorded through fetch on 2026-12-09, same store source and
postcode: ``category_chips_last`` (Chips page 8, the last), ``category_past_end`` (page 99), ``search_past_end``
("soy sauce" page 99) and ``search_soy_fr`` (the French store view's "soy sauce", cut to three rows).
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food._base import MIN_REQUEST_BUDGET
from fetchaller.food.sites import tnt
from tests.conftest import HANDLER_TIMEOUT
from tests.food_fakes import FakeSession
from tests.food_fakes import fast_limiter as _fast

FIXTURES = Path(__file__).parent / "fixtures" / "food"
# The shipped limiter's longest slot, read at import before the fixture swaps in an instant one.
_SHIPPED_SLOT = tnt.limiter.min_interval + tnt.limiter._jitter_max
SITE = "https://www.tntsupermarket.com"
PRODUCT = f"{SITE}/74646101-tnt-soy-sauce-light.html"
CATEGORY = f"{SITE}/product-categories/tt-snacks-drinks/tt-chips.html"
SEARCH = f"{SITE}/search.html?query=soy%20sauce&page=2"


@pytest.fixture(autouse=True)
def _fresh():
    tnt.transport.reset(_fast())
    tnt._CONFIG.clear()
    yield
    tnt.transport.reset()
    tnt._CONFIG.clear()


def fixture(name):
    return json.loads((FIXTURES / f"tnt_{name}.json").read_text())


def _resp(body=None, status=200, text=None, challenge_type=None):
    return SimpleNamespace(
        status_code=status, text=text if text is not None else json.dumps(body), headers={},
        challenge_type=challenge_type,
    )


class _Session(FakeSession):
    def bodies(self):
        return [json.loads(c.kwargs["body"]) for c in self.request.call_args_list]

    def headers(self):
        return [c.kwargs["headers"] for c in self.request.call_args_list]


def config():
    return _resp(fixture("config"))


async def run(url, *answers, timeout=60, with_config=True):
    session = _Session(*([config()] if with_config else []), *answers)
    tnt.transport.sessions[None] = session
    return await tnt.handle(url, timeout=timeout, browser_solver=None), session


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        PRODUCT,
        CATEGORY,
        CATEGORY + "?page=3",
        f"{SITE}/product-categories.html",
        f"{SITE}/weekly-special-er.html",
        f"{SITE}/search.html?query=tea",
        f"{SITE}/fr/74646101-tnt-soy-sauce-light.html",
        f"{SITE}/chs/search.html?query=tea",
        f"{SITE}/search.html",
        "https://tntsupermarket.com/74646101-tnt-soy-sauce-light.html",
    ],
)
def test_served_shapes_match(url):
    assert tnt.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/",
        f"{SITE}/cart",
        f"{SITE}/checkout",
        f"{SITE}/customer/account/login.html",
        f"{SITE}/aboutus/story",
        f"{SITE}/sw_iframe.html",
        f"{SITE}/graphql",
        f"{SITE}/sitemap.xml",
        f"{SITE}/media/catalog/product/5/3/x.jpg",
        "https://www.tntsupermarket.ca/x.html",
        "https://example.com/x.html",
        "ftp://www.tntsupermarket.com/x.html",
    ],
)
def test_other_urls_fall_through(url):
    assert not tnt.matches(url)


def test_language_prefix_picks_the_store_view():
    assert tnt.parse_url(f"{SITE}/fr/x.html").store_view == "fr"
    assert tnt.parse_url(f"{SITE}/chs/x.html").store_view == "cn"
    assert tnt.parse_url(f"{SITE}/cht/x.html").store_view == "cnt"
    assert tnt.parse_url(f"{SITE}/eng/x.html").store_view == "default"
    assert tnt.parse_url(f"{SITE}/x.html").store_view == "default"
    assert tnt.parse_url(f"{SITE}/fr/x.html").path == "x"


def test_registered_with_the_grocery_dispatcher():
    assert food_page.is_grocery(PRODUCT)
    assert not food_page.is_grocery(f"{SITE}/sitemap.xml")


# ------------------------------------------------------------------ products


async def test_product_with_image_only_label():
    result, session = await run(PRODUCT, _resp(fixture("product_images")))
    out = result["content"]
    assert out.startswith("# T&T Light Soy Sauce (500mL)")
    assert "- **Size:** 500mL" in out
    assert "- **UPC:** -" in out
    assert "- **Item number (SKU):** 74646101" in out
    assert "**Price:** $3.79 (CAD)" in out
    assert "store source UV" in out and "postcode L3T" in out
    assert "gives no ingredients or Nutrition Facts" in out
    assert "images" in out and "not read" in out
    assert "746461-Spec-ENG.jpg" in out  # the image URLs are listed, never read
    assert "Category:** Product Categories > T&T Private Label > Pantry & Sauces" in out
    assert "<img" not in out
    # one config read, then the page query, both as the site's own store source and postcode
    assert [b["query"] for b in session.bodies()][0] == tnt.CONFIG_QUERY
    page_vars = session.bodies()[1]["variables"]
    assert page_vars["key"] == "74646101-tnt-soy-sauce-light" and page_vars["page"] == 1
    page_headers = session.headers()[1]
    assert page_headers["X-Prefered-Store-Code"] == "UV" and page_headers["X-Postcode"] == "L3T"
    assert page_headers["store"] == "default"
    # both calls are the product page's own: they name it as Referer
    assert [h["Referer"] for h in session.headers()] == [PRODUCT, PRODUCT]


async def test_product_on_sale_names_the_was_price():
    result, _ = await run(f"{SITE}/53872001-bestore-sweet-spicy-duck-snack-bag.html", _resp(fixture("product_sale")))
    out = result["content"]
    assert "**Price:** $15.87 (CAD)" in out
    assert "**Was:** $17.99" in out
    assert "Tags: -12%" in out


async def test_product_sold_by_weight_is_priced_per_pound():
    result, _ = await run(f"{SITE}/05026801-seedless-green-grape.html", _resp(fixture("product_weight")))
    out = result["content"]
    assert "**Price:** $5.99/lb (CAD)" in out
    assert "**Unit price:** $13.21/kg" in out
    assert "Sold by weight" in out
    assert "0.01" not in out  # Magento's regularPrice placeholder is never read
    assert "**Size:** ~2.5lb" in out


async def test_french_product_uses_the_french_store_view():
    result, session = await run(f"{SITE}/fr/52233001-gulile-corn-juice-300ml.html", _resp(fixture("product_fr")))
    out = result["content"]
    assert "Jus de maïs Gulile" in out
    assert "French store view" in out
    assert "Collations & boissons" in out  # a breadcrumb label's stray newline is collapsed
    assert all(h["store"] == "fr" for h in session.headers())
    assert result["content"].count("\n\n\n") == 0


async def test_an_unreadable_store_config_falls_back_to_the_recorded_defaults_and_says_so():
    # The config call fails (an empty HTTP 500); the page query then goes out with the 2026-12-07 defaults, UV and L3T,
    # the request product_sale was recorded with, and the price stays named for them.
    session = _Session(_resp(status=500, text=""), _resp(fixture("product_sale")))
    tnt.transport.sessions[None] = session
    result = await tnt.handle(f"{SITE}/53872001-bestore-sweet-spicy-duck-snack-bag.html", timeout=60)
    out = result["content"]
    assert "**Price:** $15.87 (CAD)" in out and "store source UV" in out and "postcode L3T" in out
    assert "The site's store config could not be read (T&T Supermarket's GraphQL answered HTTP 500)" in out
    assert (session.headers()[1]["X-Prefered-Store-Code"], session.headers()[1]["X-Postcode"]) == ("UV", "L3T")


async def test_store_config_is_read_once_and_cached():
    sale = _resp(fixture("product_sale"))
    first, session = await run(f"{SITE}/53872001-bestore-sweet-spicy-duck-snack-bag.html", sale)
    assert len(session.bodies()) == 2
    session.request.side_effect = [_resp(fixture("product_sale"))]
    second = await tnt.handle(f"{SITE}/53872001-bestore-sweet-spicy-duck-snack-bag.html", timeout=60)
    assert "content" in first and "content" in second
    assert len(session.bodies()) == 3  # no second config read


# ------------------------------------------------------------------ listings


async def test_category_listing_rows_total_and_next_page():
    result, session = await run(CATEGORY, _resp(fixture("category_chips")))
    out = result["content"]
    assert "# T&T Supermarket category: Chips" in out
    assert "Showing rows 1-3 of 255" in out
    assert "**Next page:** https://www.tntsupermarket.com/product-categories/tt-snacks-drinks/tt-chips.html?page=2" in out
    assert "| 1 | Hai Tai Honey Butter Chip (60g) | - | 60g | $1.75 |" in out
    assert "https://www.tntsupermarket.com/78933001-haitai-honey-butter-chip.html" in out
    assert "| $5.97 | $7.99 |" in out  # a row on sale prints its was price
    assert "store source UV" in out
    assert session.bodies()[1]["variables"]["path"] == "product-categories/tt-snacks-drinks/tt-chips"
    assert session.bodies()[1]["variables"]["size"] == 35


async def test_the_last_category_page_says_magento_counts_rows_it_does_not_list():
    # Live 2026-12-09: page 8 of 8 of Chips listed rows 246-259 of the 260 Magento counts, and the page said a further
    # page was out of reach, which there is not: Magento counts a row that none of its pages lists.
    result, session = await run(CATEGORY + "?page=8", _resp(fixture("category_chips_last")))
    out = result["content"]
    assert "Showing rows 246-259 of 260" in out and "Next page" not in out
    assert ("**No further page is reachable:** the site counts 1 more rows that this listing cannot page to (page 8 "
            "is the last of the 8 T&T serves: Magento counts 260 products and its pages list 259).") in out
    assert session.bodies()[1]["variables"]["page"] == 8


async def test_category_page_past_the_end_is_an_error():
    result, _ = await run(CATEGORY + "?page=99", _resp(fixture("category_past_end")))
    assert result["error"] == ("T&T Supermarket's category 'T&T Supermarket category: Chips' has no page 99: 260 products "
                               "on 8 pages of 35")


async def test_parent_category_lists_its_subcategories_and_their_products():
    result, session = await run(f"{SITE}/product-categories/tt-snacks-drinks.html", _resp(fixture("category_parent")))
    out = result["content"]
    assert "# T&T Supermarket category: Snacks & Drinks" in out
    assert ("Subcategories: Cookies & Pastries (https://www.tntsupermarket.com/product-categories/tt-snacks-drinks/"
            "tt-cookies-pastries.html); Candies & Chocolates") in out
    assert "J&K (https://www.tntsupermarket.com/product-categories/tt-snacks-drinks/tt-j-k.html)" in out
    assert "Showing rows 1-35 of 2272" in out and "lists no products" not in out
    assert "**Next page:** https://www.tntsupermarket.com/product-categories/tt-snacks-drinks.html?page=2" in out
    assert "| 1 | Luckin Coffee Coconut Flavoured Liquid Coffee Concentrate (32x18mL) | - | 32x18mL | $19.99 |" in out
    assert session.bodies()[1]["variables"]["path"] == "product-categories/tt-snacks-drinks"


async def test_sort_and_filter_parameters_are_named_as_not_applied():
    result, _ = await run(CATEGORY + "?sort=price,ASC&brand=1", _resp(fixture("category_chips")))
    assert "brand, sort parameters (sort or filter) are not applied" in result["content"]


async def test_search_listing_flags_near_matches_and_pages():
    result, session = await run(SEARCH, _resp(fixture("search_soy")))
    out = result["content"]
    assert "# T&T Supermarket search: soy sauce" in out
    assert "Showing rows 36-38 of 174" in out
    assert "**Next page:** https://www.tntsupermarket.com/search.html?query=soy%20sauce&page=3" in out
    assert "Search ranks rather than filters" in out and "fuzzy matching" in out
    sashimi = next(line for line in out.splitlines() if "Yamasa Sashimi" in line)
    assert "none of the query words in the name or brand" in sashimi
    kimlan = next(line for line in out.splitlines() if "KIMLAN SOY SAUCE" in line)
    assert "none of the query words" not in kimlan and "-42%" in kimlan
    assert session.bodies()[1]["variables"] == {"q": "soy sauce", "page": 2, "size": 35}


async def test_empty_search_is_reported_not_rendered_as_a_shelf():
    result, _ = await run(f"{SITE}/search.html?query=zzqqxxnotaword", _resp(fixture("search_none")))
    out = result["content"]
    assert "0 rows on this page of 0 total" in out
    assert "holds nothing matching" in out
    assert "No rows on this page." in out


async def test_weight_priced_row_carries_the_per_pound_price():
    item = fixture("product_weight")["data"]["products"]["items"][0]
    row = tnt.listing_row(item, "")
    assert row.price == "$5.99/lb" and row.unit_price == "$13.21/kg"
    assert "sold by weight" in row.notes and "item 05026801" in row.notes


async def test_search_page_past_the_end_reports_magento_message():
    result, _ = await run(f"{SITE}/search.html?query=soy%20sauce&page=99", _resp(fixture("search_past_end")))
    assert result["error"] == ("T&T Supermarket has no page 99 of the search for 'soy sauce' at 35 rows per page "
                               "(Magento: currentPage value 99 specified is greater than the 5 page(s) available.)")


async def test_french_search_keeps_the_language_in_its_links():
    result, session = await run(f"{SITE}/fr/search.html?query=soy%20sauce", _resp(fixture("search_soy_fr")))
    assert "| 1 | Sauce soja légère premium Xin He Liu Yue Xian (500mL) |" in result["content"]
    assert "https://www.tntsupermarket.com/fr/53535801-shiho-soy-sauce.html" in result["content"]
    assert "https://www.tntsupermarket.com/fr/search.html?query=soy%20sauce&page=2" in result["content"]
    assert all(h["store"] == "fr" for h in session.headers())


# ------------------------------------------------------------------ errors


async def test_unknown_path_is_an_error_not_an_empty_page():
    result, _ = await run(f"{SITE}/nope-not-here.html", _resp(fixture("unknown")))
    assert "no product or category" in result["error"]


async def test_search_without_a_query_is_an_error():
    result = await tnt.handle(f"{SITE}/search.html", timeout=60)
    assert "needs a query" in result["error"]


async def test_bad_page_number_is_an_error():
    result = await tnt.handle(CATEGORY + "?page=0", timeout=60)
    assert "not a page number" in result["error"]


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    tnt.transport.limiter = slow
    result, _ = await run(PRODUCT, _resp(fixture("product_images")), timeout=5)
    assert "allows one request every 30s" in result["error"]


async def test_each_read_fits_the_default_timeout_at_the_shipped_spacing():
    """Read back to back, every paced request of a read can wait a full slot: a cold product read (the store
    config, then the page) and later category and search reads must each fit fetch's default 10 s with the
    request budget left."""
    reads = [(PRODUCT, fixture("product_images"), True), (CATEGORY, fixture("category_chips"), False),
             (SEARCH, fixture("search_soy"), False)]
    for url, answer, cold in reads:
        result, session = await run(url, _resp(answer), timeout=HANDLER_TIMEOUT, with_config=cold)
        assert "content" in result
        assert session.request.call_count * _SHIPPED_SLOT + MIN_REQUEST_BUDGET <= HANDLER_TIMEOUT


async def test_product_photos_are_listed_when_there_are_no_description_images():
    result, _ = await run(f"{SITE}/53872001-bestore-sweet-spicy-duck-snack-bag.html", _resp(fixture("product_sale")))
    out = result["content"]
    assert "product photo(s) may show the package panels" in out
    assert "Product photos (not read)" in out
    assert f"- {tnt.MEDIA_BASE}/5/3/5387200101775835008.jpg" in out


def _marked(query: str, name: str) -> bool:
    """Whether a search for ``query`` marks the recorded row named ``name`` (a row of the recorded Snacks & Drinks
    answer; the marking is the listing's, for every site)."""
    from fetchaller.food.listing import Listing, render_listing

    items = fixture("category_parent")["data"]["categoryList"][0]["products"]["items"]
    row = tnt.listing_row(next(i for i in items if i["name"] == name), "")
    out = render_listing(Listing("t", "search", "T&T", None, [row], query=query))
    return "none of the query words" in out.split("| 1 |", 1)[1]


def test_a_query_word_inside_another_word_is_not_a_match():
    assert _marked("ice", "Ying Long Spicy Glutinous Rice Shreds (20x22g)")
    assert not _marked("ice", "Genki Forest Less Sugar Grapefruit Ice Green Tea (900mL)")


def test_plural_query_matches_singular_names():
    assert not _marked("crackers", "Want Want Black Truffle Egg Yolk Rice Cracker (56g)")
    assert _marked("crackers", "Gulile Corn Juice (300mL)")
