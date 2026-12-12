"""ShopRite (www.shoprite.com) through the Mercatus site client.

Pages (tests/fixtures/food/shoprite_site_*.html) are real pages, trimmed: each keeps the page's own doctype, head
opening, first title, body and state script, and its ``window.__PRELOADED_STATE__`` cut to the product, the active
store and the product-error flag (members dropped, never rewritten), followed in its script by the page's own next
statements (``window.__GROWTHBOOK_FEATURE_FLAGS__`` cut to its ``status``, ``__NONCE__``, ``REQUEST_ID``). Captured
with plain wafer on 2026-12-07:
``product_cheerios`` (/product/x-id-00016000233928), ``product_store116`` (/sm/pickup/rsid/116/product/
x-id-00016000233928), ``product_banana`` (/product/x-id-00000000040112) and ``product_miss``
(/product/x-id-00000000000017). Captured through fetch: ``store116_page`` (/sm/pickup/rsid/116, its product state cut
to sku and name, 2026-12-09) and ``product_ground_beef`` (/product/x-id-00200502000007, 2026-12-10).

Listing files (shoprite_site_*.json) are storefront-gateway answers captured with plain wafer on 2026-12-07 with the
facets, metadata and images cut. The search pages are the real first, second and last pages of "cheerios" at
take=10, sponsored rows included. Captured 2026-12-09 through fetch, with the fields the listing does not read
dropped: ``search_oats`` ("oats" at take=30, cut to three rows; total 236), ``category_take100`` (a category's whole
first page at take=100: 100 rows and 6 sponsored), ``search_peanut_butter`` and ``search_cheerios_take100`` (rows of
"peanut butter" and "cheerios" at take=100), ``category_store116`` (a category read at store 116) and
``unknown_store`` (the gateway's 404 body for store 99999).
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fetchaller.food import page as food_page
from fetchaller.food._base import MIN_REQUEST_BUDGET
from fetchaller.food.sites import mercatus
from fetchaller.food.sites.mercatus import BANNERS, parse_url
from tests.conftest import HANDLER_TIMEOUT

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SHOPRITE = BANNERS["shoprite"]
# The shipped limiters' longest slot, read at import before the fixtures swap in instant ones.
_SHIPPED_SLOT = max(lim.min_interval + lim._jitter_max for lim in (SHOPRITE.page_limiter, SHOPRITE.gateway_limiter))
CHEERIOS = "https://www.shoprite.com/product/general-mills-cheerios-chocolate-granola-10-oz-id-00016000233928"
BANANA = "https://www.shoprite.com/product/x-id-00000000040112"
DEFAULT_STORE = "ShopRite Corporate (store 3000"


def page_html(name: str) -> str:
    """A recorded page (trimmed real page), as the site sent it."""
    return (FIXTURES / f"shoprite_site_{name}.html").read_text(encoding="utf-8")


def _resp(status=200, text="", challenge_type=None):
    return SimpleNamespace(status_code=status, text=text, challenge_type=challenge_type)


def _json_resp(name: str):
    return _resp(200, (FIXTURES / f"shoprite_site_{name}.json").read_text(encoding="utf-8"))


class _Session:
    def __init__(self, *responses):
        self.get = AsyncMock(side_effect=list(responses))

    async def request(self, method, url, **kw):
        return await self.get(url, **kw)


async def _handle(url, session, solver=None, timeout=60):
    for role in ("page", "gateway"):
        mercatus.TRANSPORTS[("shoprite", role)].sessions[None] = session
    return await mercatus.handle(url, timeout=timeout, browser_solver=solver)


@pytest.fixture(autouse=True)
def _reset():
    mercatus._store_names.clear()
    for role in ("page", "gateway"):
        mercatus.TRANSPORTS[("shoprite", role)].reset()
    for limiter in (SHOPRITE.page_limiter, SHOPRITE.gateway_limiter):
        limiter._backoff_until = 0.0
        limiter._last_time = 0.0
    yield


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize(
    "url,kind,rsid",
    [
        (CHEERIOS, "product", None),
        ("https://shoprite.com/product/x-id-00016000233928", "product", None),
        ("https://www.shoprite.com/sm/pickup/rsid/116/product/x-id-00016000233928", "product", "116"),
        ("https://www.shoprite.com/categories/breakfast-cereal/granola-id-520746", "category", None),
        ("https://www.shoprite.com/categories/baby-id-520704", "category", None),
        ("https://www.shoprite.com/sm/pickup/rsid/116/results?q=cheerios", "search", "116"),
        ("https://www.shoprite.com/promotions", "unserved", None),
        ("https://www.shoprite.com/sm/pickup/rsid/3000/circulars", "unserved", "3000"),
        ("https://www.shoprite.com/results", "unserved", None),
    ],
)
def test_served_urls(url, kind, rsid):
    target = parse_url(url)
    assert target is not None and target.banner is SHOPRITE and target.kind == kind and target.rsid == rsid


@pytest.mark.parametrize(
    "url",
    [
        "https://www.shoprite.com/",
        "https://www.shoprite.com/recipes",
        "https://www.shoprite.com/sm/pickup/rsid/3000/store",
        "https://www.shoprite.com/product/no-id-here",
        "https://www.shoprite.com/sitemap.xml",
        "https://www.shoprite.com/robots.txt",
        "https://www.shoprite.com/categories/pantry",  # no id
    ],
)
def test_other_pages_fall_through(url):
    assert parse_url(url) is None and not food_page.is_grocery(url)


def test_registered_with_the_grocery_registry():
    assert food_page.is_grocery(CHEERIOS)


# ------------------------------------------------------------------ product pages


def render(name, url=CHEERIOS):
    target = parse_url(url)
    return mercatus.render_product_page(target.banner, target, url, page_html(name))


def test_product_with_a_full_label():
    out = render("product_cheerios")
    assert out.startswith("# General Mills Cheerios Chocolate Granola, 10 oz")
    for fragment in (
        "- **Brand:** Cheerios", "- **Size:** 10 oz", "- **UPC:** 016000233928", "- **SKU:** 00016000233928",
        "Category:** Grocery > Breakfast & Cereal > Granola",
        "- **Price:** $5.69 (USD)", "- **Unit price:** $0.57/oz", "ShopRite Corporate (store 3000;",
        "Whole Grain Oats, Sugar", "**Allergens:** Contains: Gluten, Oats.",
        "| Calories | 230 | - |", "| Sodium | 200 mg | 9% |", "| Added sugars | 14 g | 29% |",
        "| Potassium | 190 mg | 4% |", "| Folic acid | 45 µg | - |",
        "## Marketing", "Oats are oh so terrific!", "## Features", "- Made with multi grain that families love!",
        "- **Other Usage:** About 5 servings per container", "- **Storage Type:** Ambient",
        "- **Company Name:** General Mills Sales, Inc.", "- **Lifestyle:** Kosher; No High Fructose Corn Syrup",
    ):
        assert fragment in out
    assert "City" not in out and "Store address line" not in out  # the placeholder address is never shown
    assert "No store in the URL" in out


def test_a_real_store_is_named_from_its_page():
    out = render("product_store116", "https://www.shoprite.com/sm/pickup/rsid/116/product/x-id-00016000233928")
    assert "ShopRite of Maple & Hemlock at Fairlawn, Fair Lawn, NJ (store 116)" in out
    assert "No store in the URL" not in out


def test_a_produce_item_has_no_label_no_upc_and_says_so():
    out = render("product_banana", BANANA)
    assert out.startswith("# Fresh Yellow Banana")
    assert "ShopRite gives no ingredients or Nutrition Facts for this item." in out
    assert "**UPC:**" not in out
    assert "SKU 00000000040112 is a produce PLU (4011) padded to 14 digits" in out
    assert "- **Price:** $0.19 avg/ea (USD)" in out and "$0.54/lb" in out
    assert "Sold by: each piece, priced by average weight" in out
    assert "Average weight 5.5 oz" in out


def test_a_store_assigned_code_is_no_upc_even_when_it_passes_the_check_digit():
    # ShopRite, 2026-12-10: fresh ground beef's SKU 00200502000007 is UPC-A 200502000007, which passes the GS1 check
    # digit and starts with 2: the store's own variable-measure code.
    out = render("product_ground_beef", "https://www.shoprite.com/product/x-id-00200502000007")
    assert "**UPC:**" not in out and "- **SKU:** 00200502000007" in out
    assert ("The site's code 00200502000007 is assigned by the store (variable-measure or in-store), not a "
            "manufacturer's UPC.") in out


def test_a_miss_is_an_error_naming_the_store():
    target = parse_url("https://www.shoprite.com/product/x-id-00000000000017")
    with pytest.raises(mercatus.PageError, match="no product 00000000000017 at ShopRite Corporate"):
        mercatus.render_product_page(target.banner, target, "u", page_html("product_miss"))


async def test_handle_reads_the_page_of_the_asked_sku_and_a_miss_is_an_error():
    session = _Session(_resp(200, page_html("product_cheerios")))
    out = (await _handle(CHEERIOS, session))["content"]
    assert session.get.await_args.args[0] == "https://www.shoprite.com/product/x-id-00016000233928"
    assert "$5.69" in out
    miss = await _handle("https://www.shoprite.com/product/x-id-00000000000017", _Session(_resp(200, page_html("product_miss"))))
    assert "no product 00000000000017" in miss["error"]


# ------------------------------------------------------------------ gateway request


def test_gateway_requests_name_the_tenant_by_site_host():
    cat = parse_url("https://www.shoprite.com/categories/breakfast-cereal/granola-id-520746?skip=40&take=40")
    assert mercatus._gateway_url(cat) == (
        "https://storefrontgateway.shoprite.com/api/stores/3000/categories/520746/search?take=40&skip=40&sort=relevance")


async def test_listing_calls_send_the_headers_the_sites_own_bundle_sends():
    session = _Session(_json_resp("search_p1"))
    await _handle("https://www.shoprite.com/results?q=cheerios&take=10", session)
    headers = session.get.await_args.kwargs["headers"]
    assert headers["X-Site-Host"] == "https://www.shoprite.com"
    assert headers["X-Shopping-Mode"] == mercatus.PICKUP_MODE


# ------------------------------------------------------------------ listings


SEARCH = "https://www.shoprite.com/results?q=cheerios&take=10"


async def test_search_page_one_marks_sponsored_rows_and_links_the_next_page():
    out = (await _handle(SEARCH, _Session(_json_resp("search_p1"))))["content"]
    assert out.startswith('# ShopRite search: "cheerios"')
    assert "- **Store:** ShopRite Corporate (store 3000;" in out
    assert "Showing rows 1-8 of 40, plus 4 sponsored placements (not numbered)." in out
    assert "**Next page:** https://www.shoprite.com/results?q=cheerios&take=10&skip=10" in out
    assert out.count("(Sponsored)") == 4
    assert "Sponsored placements fill page slots" in out
    assert "not a match count" not in out and "its total counts matches" in out
    assert "016000233928" in out and "$5.69" in out
    rows = [line for line in out.splitlines() if line.startswith("| ") and line[2].isdigit()]
    assert len(rows) == 8


async def test_the_sponsored_note_says_what_this_page_shows():
    # At take=10 the gateway gave 8 ordinary rows beside 4 sponsored ones (2026-12-07); live at take=100 it gave all
    # 100 beside 6 (2026-12-09). The note states this page's numbers rather than one fixed claim.
    out = (await _handle(SEARCH, _Session(_json_resp("search_p1"))))["content"]
    assert "this page has 8 numbered rows for its 10 slots, so numbers 9-10 are skipped" in out


async def test_search_second_and_last_pages_continue_numbering_and_end():
    second = (await _handle(SEARCH + "&skip=10", _Session(_json_resp("search_p2"))))["content"]
    assert "Showing rows 11-20 of 38." in second
    assert "**Next page:** https://www.shoprite.com/results?q=cheerios&take=10&skip=20" in second
    assert "plus" not in second.split("## Notes")[0]
    last = (await _handle(SEARCH + "&skip=30", _Session(_json_resp("search_last"))))["content"]
    assert "Showing rows 31-38 of 38." in last and "**Last page:** there is no next page." in last


async def test_a_search_with_no_matches_is_a_listing_that_says_so():
    out = (await _handle("https://www.shoprite.com/results?q=zzqxkwv", _Session(_json_resp("search_none"))))["content"]
    assert "0 rows on this page of 0 total" in out and "finds no products here" in out


async def test_rows_without_the_query_word_are_marked_and_a_word_inside_another_is_not_it():
    # ShopRite's search filters (236 matches for "oats"), yet it matched the oat milks on other text: "Oatmilk"
    # is not the word "oats", "Oat Milk" is.
    url = "https://www.shoprite.com/results?q=oats&take=30"
    out = (await _handle(url, _Session(_json_resp("search_oats"))))["content"]
    rows = {line.split(" | ")[1]: line for line in out.splitlines() if line.startswith("| ") and "---" not in line}
    mark = "none of the query words in the name, brand or description"
    assert mark in rows["Califia Farms Barista Oatmilk, 48 fl oz"]
    assert mark not in rows["Mooala Organic Simple Oat Milk, 32 fl oz"]
    assert mark not in rows["Quaker Whole Grain Oats Quick 1-Minute Oats 18 Oz"]
    assert "The site's search filters, so its total counts matches" in out


async def test_sponsored_rows_on_a_full_page_are_said_to_sit_beside_it():
    # Live 2026-12-09 at take=100: 100 ordinary rows plus 6 sponsored, and page 2 counted 1561, not 1567. The page
    # had said sponsored rows "fill page slots" and that later pages count 6 fewer, neither of which this page shows.
    url = "https://www.shoprite.com/categories/breakfast-cereal-id-520742"
    out = (await _handle(url, _Session(_json_resp("category_take100"))))["content"]
    assert "Showing rows 1-100 of 1567, plus 6 sponsored placements (not numbered)." in out
    assert "The sponsored placements are marked and not numbered, beside this page's 100 numbered rows." in out
    assert "later pages count only the ordinary matches, up to 6 fewer." in out
    assert "fill page slots" not in out
    assert "**Next page:** https://www.shoprite.com/categories/breakfast-cereal-id-520742?skip=100" in out


async def test_category_listing_names_the_category_and_total():
    url = "https://www.shoprite.com/categories/breakfast-cereal/granola-id-520746?take=6"
    out = (await _handle(url, _Session(_json_resp("category"))))["content"]
    assert out.startswith("# ShopRite: Granola")
    assert "Showing rows 1-6 of 88." in out
    assert "**Next page:** https://www.shoprite.com/categories/breakfast-cereal/granola-id-520746?take=6&skip=6" in out
    assert "| 1 | :Ratio" in out or "| 1 |" in out


async def test_a_listing_at_a_real_store_reads_the_store_name_once():
    url = "https://www.shoprite.com/sm/pickup/rsid/116/categories/breakfast-cereal/granola-id-520746?take=6"
    session = _Session(_json_resp("category_store116"), _resp(200, page_html("store116_page")))
    out = (await _handle(url, session))["content"]
    assert "ShopRite of Maple & Hemlock at Fairlawn, Fair Lawn, NJ (store 116)" in out
    assert "Showing rows 1-6 of 91." in out
    assert session.get.await_args_list[1].args[0] == "https://www.shoprite.com/sm/pickup/rsid/116"
    again = _Session(_json_resp("category_store116"))
    out2 = (await _handle(url, again))["content"]
    assert "Fair Lawn, NJ (store 116)" in out2 and again.get.await_count == 1  # cached


async def test_an_unknown_store_is_an_error():
    body = (FIXTURES / "shoprite_site_unknown_store.json").read_text()  # answered with HTTP 404
    result = await _handle("https://www.shoprite.com/sm/pickup/rsid/99999/results?q=milk", _Session(_resp(404, body)))
    assert "does not know store 99999" in result["error"] and "Store 99999 not found." in result["error"]


@pytest.mark.parametrize("path", ["promotions", "onlinepromotions", "circulars", "digital-coupon", "clubsizesavings"])
async def test_deals_pages_are_an_explicit_error(path):
    session = _Session()
    result = await _handle(f"https://www.shoprite.com/{path}", session)
    assert "is not read" in result["error"] and "fpromotions=True" in result["error"]
    session.get.assert_not_called()


def _size(out: str, upc: str) -> str:
    return next(line for line in out.splitlines() if f"| {upc} |" in line).split(" | ")[3]


async def test_the_names_size_is_shown_only_where_the_gateway_rounded_it_to_a_whole_number():
    # Live 2026-12-09: the gateway gives 14.0 oz for "Lotus Biscoff Creamy Cookie Butter, 14.1 oz" and 18.0 oz for
    # "Brad's ... 17.64 oz". For "Cheerios Strawberry Banana ..., 10.9 oz" it gives 11.2 oz, the size its $0.49/oz
    # unit price is worked out from ($5.49 / 11.2), and the row printed 10.9 oz beside that unit price.
    butter = (await _handle("https://www.shoprite.com/results?q=peanut%20butter",
                            _Session(_json_resp("search_peanut_butter"))))["content"]
    assert _size(butter, "021788506959") == "14.1 oz" and _size(butter, "681170300208") == "17.64 oz"
    cheerios = (await _handle("https://www.shoprite.com/results?q=cheerios",
                              _Session(_json_resp("search_cheerios_take100"))))["content"]
    assert _size(cheerios, "016000231177") == "11.2 oz"


# ------------------------------------------------------------------ consecutive calls at fetch's default timeout


async def test_each_read_fits_the_default_timeout_at_the_shipped_spacing():
    """Read back to back, every paced request of a read can wait a full slot of its limiter: search pages and a
    product page must each fit fetch's default 10 s with the request budget left."""
    reads = [(SEARCH, _json_resp("search_p1")), (SEARCH + "&skip=10", _json_resp("search_p2")),
             (CHEERIOS, _resp(200, page_html("product_cheerios")))]
    for url, answer in reads:
        session = _Session(answer)
        result = await _handle(url, session, timeout=HANDLER_TIMEOUT)
        assert "content" in result, result
        assert session.get.await_count * _SHIPPED_SLOT + MIN_REQUEST_BUDGET <= HANDLER_TIMEOUT
