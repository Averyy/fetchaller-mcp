"""Farm Boy (www.farmboy.ca): URL matching, product pages, grid listings, error paths.

Fixtures tests/fixtures/food/farmboy_*: real answers. Pages are trimmed real pages: the page's own doctype, head
opening, title and body tags around its product block (images dropped) or, for /shop/ pages, its JSON-LD scripts;
every kept byte is the page's own. Captured with plain wafer on 2026-12-07: the product pages chipmix
(/products/farm-boy-winter-storm-chip-mix-284-g/), cookies (/products/farm-boy-chocolate-brownie-crispy-cookies/) and
nolabel (/products/farm-boy-organic-sunflower-microgreens-65-g/), the /shop/ pages dinner
(/shop/farm-boy-christmas-dinner-for-2/) and group (/shop/cookie-jar-platter/), and WP Grid Builder ``refresh``
answers cut to three cards (the totals, 46 in a category, 62 for "chocolate", 1600 overall, are the real ones; the
facet HTML is dropped). Recorded through fetch on 2026-12-09: ``farmboy_list_category_p3.json`` (the category's last
page, 6 cards), ``farmboy_list_unknown_category.json`` with ``farmboy_category_404.html`` (the grid's answer for
/fb-products/no-such-category/ and that page's own 404), ``farmboy_list_category_search.json`` ("chocolate" inside
Grocery and Gourmet: 31 results, cut to three cards, facet HTML dropped) and ``farmboy_redirect_guess.json``
(WordPress's 301 for a cut-short product slug, its Location kept). Recorded through fetch on 2026-12-10:
``farmboy_product_rosewater.html`` (/products/farm-boy-rose-water-250-ml/) and ``farmboy_product_404.html``
(/products/feed/, answered HTTP 404).
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food._base import MIN_REQUEST_BUDGET
from fetchaller.food.sites import farmboy
from tests.conftest import HANDLER_TIMEOUT
from tests.food_fakes import FakeSession, runner
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
# The limiter as shipped (interval, longest jitter), read at import before the fixtures swap in an instant one.
_SHIPPED_SPACING = (farmboy.limiter.min_interval, farmboy.limiter._jitter_max)
SITE = "https://www.farmboy.ca"
PRODUCT = f"{SITE}/products/farm-boy-winter-storm-chip-mix-284-g/"
CATEGORY = f"{SITE}/fb-products/chips-pretzels-salty-snacks/"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(farmboy, "limiter", _fast())
    farmboy.transport.reset(_fast())
    yield
    farmboy.transport.reset()


class _Session(FakeSession):
    def bodies(self):
        return [c.kwargs.get("body") for c in self.request.call_args_list]


run = runner(farmboy)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def grid(name: str) -> _resp:
    return _resp(text=fixture(name))


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    PRODUCT, f"{SITE}/products/farm-boy-winter-storm-chip-mix-284-g", f"{SITE}/products/", f"{SITE}/products",
    f"{SITE}/products/?_search=chocolate&_products_pagination=2", CATEGORY, f"{SITE}/fb-products/snack-foods",
    f"{SITE}/fb-products/grocery-and-gourmet/snack-foods/page/2/", f"{SITE}/shop/farm-boy-christmas-dinner-for-2/",
    "https://farmboy.ca/products/x/", f"{SITE}/shop/", f"{SITE}/products/page/2/", f"{SITE}/fb-products/",
])
def test_served_urls_match(url):
    assert farmboy.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/recipes/braised-beef-pot-roast-with-rich-gravy/", f"{SITE}/stores/", f"{SITE}/blog/",
    f"{SITE}/products/a/b/", f"{SITE}/farmboy_products-sitemap.xml", f"{SITE}/wp-json/wp/v2/farmboy_products",
    f"{SITE}/products/x.json", "https://www.farmboy.com/products/x/", "https://www.pusateris.com/products/x/",
    "ftp://www.farmboy.ca/products/x/",
])
def test_other_pages_fall_through(url):
    assert not farmboy.matches(url)


def test_parse_url_kinds():
    assert farmboy.parse_url(f"{SITE}/products/?_search=choc&_products_pagination=3&utm=1") == farmboy.Target(
        "search", query="choc", page=3,
        notes=("The URL's utm parameter is not applied.",))
    assert farmboy.parse_url(f"{SITE}/fb-products/a/b/page/4/").slug == "b"
    assert farmboy.parse_url(f"{SITE}/fb-products/a/b/page/4/").page == 4
    cat = farmboy.parse_url(f"{SITE}/fb-products/a/?_search=milk")
    assert (cat.kind, cat.slug, cat.query) == ("category", "a", "milk")
    assert farmboy.parse_url(f"{SITE}/products/?_products_pagination=0").kind == "unserved"
    assert farmboy.parse_url(f"{SITE}/fb-products/a/page/2/?_products_pagination=3").kind == "unserved"


@pytest.mark.parametrize("url, word", [
    (f"{SITE}/shop/", "seasonal prepared meals"), (f"{SITE}/products/page/2/", "_products_pagination"),
    (f"{SITE}/fb-products/", "category slug"),
])
async def test_unserved_pages_say_so_without_a_request(url, word):
    session = _Session()
    result = await run(url, session)
    assert word in result["error"] and session.request.call_count == 0


# ------------------------------------------------------------------ product


async def test_product_with_a_label():
    session = _Session(_resp(text=fixture("farmboy_product_chipmix.html")))
    out = (await run(PRODUCT, session))["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("# Farm Boy™ Winter Storm Chip Mix (284 g)")
    assert "- **Brand:** Farm Boy" in out and "- **Size:** 284 g" in out
    assert "- **UPC:** not given by farmboy.ca" in out
    assert "Grocery and Gourmet > Snack Foods > Chips, Pretzels & Salty Snacks" in out
    assert "Gluten Free, Made in Canada" in out
    assert "## Price" not in out and "voila.ca" in out  # no price on this page: said once, in the Store line
    assert "Russet Potatoes • Canola Oil" in out and "Paprika Oleoresin" in out
    assert "**Allergens:** Contains: Milk." in out
    assert "Pommes De Terre" not in out  # the French copy is not repeated
    assert "- **Serving size:** Per 28 chips (50 g)" in out and "- **Serving weight:** 50 g" in out
    assert "- **Calories:** 250" in out and "- **Label complete:** yes" in out
    for row in ("| Fat | 13 g | 20% |", "| Saturated fat | 1 g | 5% |", "| Sodium | 280 mg | 12% |",
                "| Fibre | 2 g | 8% |", "| Sugars | 2 g | - |", "| Protein | 3 g | - |", "| Iron | - | 3% |",
                "| Vitamin A | - | 0% |"):
        assert row in out
    assert "Crunchy, bold, and zesty" in out


async def test_product_page_and_listing_say_once_that_there_is_no_price():
    # Live 2026-12-09: "Store: -" and "Availability: -" were printed under "no price", and the price's absence
    # was then said twice, once as "farmboy.ca lists no prices" though its /shop/ pages do list them.
    out = (await run(PRODUCT, _Session(_resp(text=fixture("farmboy_product_chipmix.html")))))["content"]
    assert ("- **Store:** none: this page lists no price; prices are set per store (online grocery orders go "
            "through voila.ca)") in out
    assert "- **Store:** -" not in out and "- **Availability:** -" not in out
    assert out.count("no price") == 1
    listing = (await run(CATEGORY, _Session(grid("farmboy_list_category.json"))))["content"]
    assert "- **Store:** none: farmboy.ca lists no price for these products; prices are set per store" in listing
    assert listing.count("no price") == 1


async def test_product_without_a_size_in_its_name_and_with_may_contain():
    out = (await run(f"{SITE}/products/farm-boy-chocolate-brownie-crispy-cookies/",
                     _Session(_resp(text=fixture("farmboy_product_cookies.html")))))["content"]
    assert "- **Size:** -" in out
    assert "**Allergens:** Contains: Wheat, Milk, Eggs, Soy. May Contain: Peanuts, Tree Nuts, Sesame." in out
    assert "| Saturated fat | 3.5 g | 19% |" in out


async def test_product_without_a_label_says_so_and_does_not_invent_one():
    out = (await run(f"{SITE}/products/farm-boy-organic-sunflower-microgreens-65-g/",
                     _Session(_resp(text=fixture("farmboy_product_nolabel.html")))))["content"]
    assert "Farm Boy gives no ingredients or Nutrition Facts for this item." in out
    assert "| Nutrient |" not in out and "- **Size:** 65 g" in out
    assert "Produce > Fresh Vegetables > Microgreen" in out


async def test_ingredients_without_a_nutrition_block_say_the_label_is_missing():
    # Rose water, 2026-12-10: ingredients and a May Contain line, and no Nutritional Facts block on the page.
    out = (await run(f"{SITE}/products/farm-boy-rose-water-250-ml/",
                     _Session(_resp(text=fixture("farmboy_product_rosewater.html")))))["content"]
    assert "## Ingredients\n\nWater • Distilled Rose Water" in out and "**Allergens:** May Contain: Sesame • Pistachio." in out
    assert "Farm Boy gives no Nutrition Facts for this item." in out and "| Nutrient |" not in out


async def test_a_redirect_to_a_guessed_product_is_an_error_naming_the_guess():
    recorded = json.loads(fixture("farmboy_redirect_guess.json"))  # 301 for /products/farm-boy-winter-storm/
    session = _Session(_resp(recorded["status"], headers={"location": recorded["location"]}))
    result = await run(f"{SITE}/products/farm-boy-winter-storm/", session)
    assert f"{SITE}/products/farm-boy-winter-storm-chip-mix-284-g/" in result["error"] and len(session.urls()) == 1


async def test_missing_product_is_a_404_error():
    # 2026-12-10: /products/feed/ is no product, and the site answered its 404 page.
    result = await run(f"{SITE}/products/feed/", _Session(_resp(404, fixture("farmboy_product_404.html"))))
    assert result == {"error": f"Farm Boy has no page at {SITE}/products/feed/ (HTTP 404)"}


async def test_shop_product_has_a_price_and_no_label():
    url = f"{SITE}/shop/farm-boy-christmas-dinner-for-2/"
    session = _Session(_resp(text=fixture("farmboy_shop_dinner.html")))
    out = (await run(url, session))["content"]
    assert "- **Price:** $99.99 (CAD)" in out and "given without tax" in out
    assert "Farm Boy's own, not a UPC" in out and "Roast Turkey Breast" in out
    assert "Farm Boy gives no ingredients or Nutrition Facts" in out
    assert "Availability:** In stock" in out


async def test_shop_variable_product_group_is_read_from_its_variants():
    # WooCommerce variable product (cookie-jar-platter, 2026-12-07): ProductGroup, prices under hasVariant[].offers
    url = f"{SITE}/shop/cookie-jar-platter/"
    html = fixture("farmboy_shop_group.html")
    out = (await run(url, _Session(_resp(text=html))))["content"]
    assert out.startswith("# Cookie Jar Platter") and "- **Price:** $24.99 (CAD)" in out
    assert "Variants (10)" in out and "Cookie Jar Platter - Chocolate Chip / Chocolate Chip: $24.99, item 92440" in out


# ------------------------------------------------------------------ listings


async def test_category_listing_rows_total_and_next_page():
    session = _Session(grid("farmboy_list_category.json"))
    out = (await run(CATEGORY, session))["content"]
    assert "action=refresh" in session.urls()[0] and "_products_pagination" not in session.urls()[0]
    body = json.loads(session.bodies()[0])
    assert body["main_query"] == {"fb_products": "chips-pretzels-salty-snacks"} and body["is_main_query"] is True
    assert "Showing rows 1-3 of 46." in out
    assert f"**Next page:** {CATEGORY}?_products_pagination=2" in out
    assert "| 1 | Farm Boy™ Winter Storm Chip Mix (284 g) | Farm Boy | 284 g | - | - | - | - | - | " in out
    assert "https://www.farmboy.ca/products/farm-boy-winter-storm-chip-mix-284-g/" in out
    assert "gives no UPC for its products" in out and "20 rows per page" in out
    assert out.count("| Farm Boy™") == 3  # each card once (the grid repeats a link in the card)


async def test_category_second_page_numbers_rows_and_pages_by_the_site_parameter():
    session = _Session(grid("farmboy_list_category_p2.json"))
    out = (await run(f"{CATEGORY}page/2/", session))["content"]
    assert "_products_pagination=2" in session.urls()[0]
    # the grid call is the category page's own: it names that page as Referer
    assert session.request.call_args.kwargs["headers"]["Referer"] == f"{CATEGORY}?_products_pagination=2"
    assert "Showing rows 21-23 of 46." in out
    assert f"{CATEGORY}?_products_pagination=3" in out


async def test_last_page_has_no_next():
    out = (await run(f"{CATEGORY}?_products_pagination=3", _Session(grid("farmboy_list_category_p3.json"))))["content"]
    assert "Showing rows 41-46 of 46." in out and "**Last page:**" in out and "Next page" not in out


async def test_beyond_the_last_page_is_an_error_with_the_page_count():
    result = await run(f"{CATEGORY}?_products_pagination=9", _Session(grid("farmboy_list_beyond.json")))
    assert "46 products on 3 pages" in result["error"] and "no page 9" in result["error"]


async def test_all_products_listing():
    session = _Session(grid("farmboy_list_all_p2.json"))
    out = (await run(f"{SITE}/products/?_products_pagination=2", session))["content"]
    assert json.loads(session.bodies()[0])["main_query"] == {"post_type": "farmboy_products"}
    assert "Showing rows 21-23 of 1600." in out and "?_products_pagination=3" in out


async def test_search_with_matching_names_has_no_marks():
    out = (await run(f"{SITE}/products/?_search=chocolate", _Session(grid("farmboy_list_search.json"))))["content"]
    assert "| none of the query words" not in out


async def test_category_search_keeps_the_category_in_the_request_and_next_link():
    category = f"{SITE}/fb-products/grocery-and-gourmet/"
    session = _Session(grid("farmboy_list_category_search.json"))
    out = (await run(f"{category}?_search=chocolate", session))["content"]
    assert json.loads(session.bodies()[0])["main_query"] == {"fb_products": "grocery-and-gourmet"}
    assert "Showing rows 1-3 of 31." in out
    assert f"{category}?_search=chocolate&_products_pagination=2" in out


async def test_empty_search_is_an_answer_not_an_error():
    out = (await run(f"{SITE}/products/?_search=zzqxjv", _Session(grid("farmboy_list_empty.json"))))["content"]
    assert "holds nothing matching this query" in out and "No rows on this page." in out


async def test_unknown_category_is_an_error_confirmed_by_its_own_page():
    url = f"{SITE}/fb-products/no-such-category/"
    session = _Session(grid("farmboy_list_unknown_category.json"), _resp(404, fixture("farmboy_category_404.html")))
    result = await run(url, session)
    assert "no product category 'no-such-category'" in result["error"]
    assert session.urls()[1] == url


async def test_each_read_fits_the_default_timeout_at_the_shipped_spacing():
    """Read back to back, every paced request of a read can wait a full slot: a product, listing and search read
    must each fit fetch's default 10 s with the request budget left."""
    interval, jitter = _SHIPPED_SPACING
    for url, answer in ((PRODUCT, _resp(text=fixture("farmboy_product_chipmix.html"))),
                        (CATEGORY, grid("farmboy_list_category.json")),
                        (f"{SITE}/products/?_search=chocolate", grid("farmboy_list_search.json"))):
        session = _Session(answer)
        assert "content" in await run(url, session, timeout=HANDLER_TIMEOUT)
        assert session.request.call_count * (interval + jitter) + MIN_REQUEST_BUDGET <= HANDLER_TIMEOUT


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    farmboy.transport.limiter = slow
    result = await run(PRODUCT, _Session(), timeout=5)
    assert "allows one request every 30s" in result["error"]
