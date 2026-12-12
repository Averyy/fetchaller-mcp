"""Well.ca (well.ca): URL matching, product pages, category / brand / search listings, error paths.

Fixtures tests/fixtures/food/well_*: real pages and grid-feed answers captured with plain wafer. A page is the page
itself with whole elements removed: the grid rows not kept, then every element the reader's answer does not need
(what is left is the site's own text in its order). A grid-feed answer (``well_ajax_*``, the JSON the site's
infinite scroll loads later pages from) is whole, or its body cut to its first rows the same way. Captured
2026-12-07: the product pages candy, bar, supplement, soldout, toy, allergens and fr; the listings category_cookies,
category_snackbars, category_unknown (the home page an unknown category answers), brand_smartsweets,
search_cheerios, search_cheerios_fr, search_none, and the search feed's pages 8 and 9 (``ajax_search_p8``,
``ajax_empty``). 2026-12-09: product_two_slots, the search feed's page 2 (``ajax_search_cheerios_p2``, whole),
brand_smartsweets_live with its page 2 feed (whole) and ``well_404.html`` (the title of the page an unknown product
redirects to). 2026-12-10: category_landing (/categories/food-snacks_1415.html cut to its <title>, canonical link
and h1), and /categories/bars-cookies_3556.html?page=2&sort=price_asc read as the reader reads it: its sorted first
page (``category_cookies_sorted``) and the grid feed's page 2 (``ajax_category_cookies_p2``). No fixture was edited.
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import well
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession
from tests.food_fakes import fast_limiter as _fast

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://well.ca"
CANDY = f"{SITE}/products/smartsweets-sour-snowflakes_334453.html"
BAR = f"{SITE}/products/madegood-mornings-organic-soft-baked_211991.html"
CATEGORY = f"{SITE}/categories/bars-cookies_3556.html"
BRAND = f"{SITE}/brand/smartsweets.html"
SEARCH = f"{SITE}/searchresult.html?keyword=cheerios&search_flag=1"


@pytest.fixture(autouse=True)
def _fresh():
    well.transport.reset(_fast())
    yield
    well.transport.reset()


def fx(name):
    return (FIXTURES / f"well_{name}").read_text()


def _resp(text="", status=200, headers=None, challenge_type=None):
    return SimpleNamespace(status_code=status, text=text, headers=headers or {}, challenge_type=challenge_type)


class _Session(FakeSession):
    def headers(self):
        return [c.kwargs.get("headers") or {} for c in self.request.call_args_list]


async def run(url, *answers, timeout=60):
    session = _Session(*answers)
    well.transport.sessions[None] = session
    return await well.handle(url, timeout=timeout, browser_solver=None), session


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        CANDY,
        f"{SITE}/fr/produits/smartsweets-sour-snowflakes_334453.html",
        f"{SITE}/fr/products/smartsweets-sour-snowflakes_334453.html",
        "https://www.well.ca/products/x_1.html",
        CATEGORY,
        CATEGORY + "?page=3&sort=price_asc",
        f"{SITE}/categories/1838.html",
        f"{SITE}/fr/categories/x_1182.html",
        BRAND,
        BRAND + "?page=2",
        SEARCH,
        f"{SITE}/searchresult.html?keyword=tea",
        f"{SITE}/index.php?main_page=advanced_search_result&keyword=tea&search_flag=1&page=2",
        f"{SITE}/fr/searchresult.html?keyword=tea",
        f"{SITE}/searchresult.html",
    ],
)
def test_served_shapes_match(url):
    assert well.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/",
        f"{SITE}/new",
        f"{SITE}/holiday",
        f"{SITE}/categories/Sales-and-Specials.html",
        f"{SITE}/product_list/shop-the-best-of-food-snacks_4624.html",
        f"{SITE}/index.php?main_page=index",
        f"{SITE}/index.php?main_page=error404",
        f"{SITE}/shopping_cart.html",
        f"{SITE}/blog/feed/",
        f"{SITE}/sitemap.xml",
        f"{SITE}/products/",
        "https://well.com/products/x_1.html",
        "ftp://well.ca/products/x_1.html",
    ],
)
def test_other_urls_fall_through(url):
    assert not well.matches(url)


def test_registered_with_the_grocery_dispatcher():
    assert food_page.is_grocery(CANDY)
    assert not food_page.is_grocery(f"{SITE}/new")


def test_parse_url_reads_page_sort_and_language():
    t = well.parse_url(CATEGORY + "?page=3&sort=price_asc&brand=x")
    assert (t.kind, t.ident, t.slug, t.page, t.sort) == ("category", "3556", "bars-cookies", 3, "price_asc")
    assert any("brand" in n and "not applied" in n for n in t.notes)
    assert well.parse_url(CATEGORY + "?sort=bogus").sort == "" and "not one of the site's sorts" in \
        well.parse_url(CATEGORY + "?sort=bogus").notes[0]
    assert well.parse_url(CATEGORY + "?page=0").page == 1  # the site's own "First" link is page=0
    assert well.parse_url(f"{SITE}/fr/categories/x_9.html").french
    assert well.parse_url(f"{SITE}/index.php?main_page=advanced_search_result&keyword=a+b&page=4").query == "a b"
    assert well.parse_url(CATEGORY + "?page=x").kind == "unserved"
    assert well.parse_url(f"{SITE}/searchresult.html").kind == "unserved"


# ------------------------------------------------------------------ products


async def test_product_with_label_reads_nutrition_as_the_site_computes_it():
    result, session = await run(CANDY, _resp(fx("product_candy.html")))
    out = result["content"]
    assert out.startswith("# SmartSweets Sour Snowflakes")
    assert "- **Brand:** SmartSweets" in out and "- **Size:** 50 g" in out
    assert "- **UPC:** -" in out
    assert "**Price:** $3.63 (CAD)" in out and "**Was:** $4.28" in out
    assert "no store is selected" in out and "**Availability:** In stock" in out
    assert "Serving size:** 1 bag (50g)" in out and "Calories:** 130" in out
    assert "| Sodium | 100 mg | 4% |" in out  # value / (base 2500 * 2000/2000)
    assert "| Fibre | 19 g | 68% |" in out
    assert "| Sugars | 4 g | 4% |" in out
    assert "| Carbohydrate | 40 g | - |" in out  # base 0 draws "0%" on the site; not repeated for 40 g
    assert "| Vitamin D |" not in out  # hidden by the page's own flag
    assert "Isomalto-oligosaccharides (vegetable source)" in out
    assert "## Features" in out and "- 4g of sugar per bag" in out
    assert "Natural, Vegan, Gluten Free, Plant-Based" in out
    assert "Rating:** 4.7 from 93 review(s)" in out
    assert "Category:** Food & Snacks > Chocolate, Candy & Gum > Candy" in out
    assert session.urls() == [CANDY]


async def test_product_label_values_units_and_daily_values():
    result, _ = await run(BAR, _resp(fx("product_bar.html")))
    out = result["content"]
    assert "| Fat | 4 g | 5% |" in out
    assert "| Vitamin D | 4 mcg | 20% |" in out
    assert "| Vitamin A | 200 mcg | 22% |" in out
    assert "| Iron | 0.5 mg | 3% |" in out
    assert "| Potassium | 75 mg | 2% |" in out
    assert "| Thiamine | 0.25 mg | 21% |" in out
    assert "| Protein | 1 g | - |" in out  # no base given: no percentage
    assert "| Zinc |" not in out  # hidden by the page's own flag


async def test_supplement_has_ingredients_text_and_no_nutrition_facts():
    result, _ = await run(f"{SITE}/products/aor-magnesium-glycinate_185509.html", _resp(fx("product_supplement.html")))
    out = result["content"]
    assert "## Ingredients\n\nMagnesium (glycinate) 90 mg" in out
    assert "gives no Nutrition Facts for this item" in out
    assert "**Was:** $49.99" in out and "**Price:** $42.49" in out
    assert "Directions:" in out


async def test_sold_out_product_says_so():
    result, _ = await run(f"{SITE}/products/smartsweets-wild-berries-bundle_346965.html",
                          _resp(fx("product_soldout.html")))
    assert "**Availability:** Sold out" in result["content"]
    assert "**Price:** $8.58" in result["content"]


async def test_non_food_product_has_no_label_and_says_so():
    result, _ = await run(f"{SITE}/products/ty-inc-beanie-babies-from-marvel-hulk_301264.html",
                          _resp(fx("product_toy.html")))
    out = result["content"]
    assert "gives no ingredients or Nutrition Facts for this item" in out
    assert "**Size:** -" in out and "**Subtitle:** 8 Inches" in out  # a toy's height is not a package size


async def test_allergen_statements_are_split_from_the_ingredient_list():
    result, _ = await run(f"{SITE}/products/kind-bars-almond-caramel-sea-salt_101453.html",
                          _resp(fx("product_allergens.html")))
    out = result["content"]
    assert "**Allergens:** Contains: Almonds, Milk and Soy. May contain tree nuts" in out
    ingredients = out.split("## Ingredients\n\n", 1)[1].split("\n\n", 1)[0]
    assert ingredients.endswith("Annatto") and "Contains" not in ingredients


async def test_french_product_label_survives_the_sites_translation_comments():
    url = f"{SITE}/fr/produits/smartsweets-sour-snowflakes_334453.html"
    result, session = await run(url, _resp(fx("product_fr.html")))
    out = result["content"]
    assert "bonbons acidulés" in out and "| Sodium | 100 mg | 4% |" in out
    assert "Livraisons et retours" in out and "French page" in out
    assert session.urls() == [url]


async def test_unknown_product_redirects_to_error404_and_is_an_error():
    result, session = await run(
        f"{SITE}/products/nonexistent-thing_999999999.html",
        _resp(status=301, headers={"location": f"{SITE}/index.php?main_page=error404"}),
        _resp(fx("404.html"), status=404),
    )
    assert "no product 999999999" in result["error"]
    assert session.urls()[1].endswith("main_page=error404")


# ------------------------------------------------------------------ listings


async def test_category_page_one_reads_the_html_grid():
    result, session = await run(CATEGORY, _resp(fx("category_cookies.html")))
    out = result["content"]
    assert "# Well.ca category: Bars & Cookies" in out
    assert "Showing rows 1-3 of 554" in out
    assert f"**Next page:** {CATEGORY}?page=2" in out
    assert "| 1 | Coppenrath Spekulatius Spiced Ginger Biscuits | Coppenrath & Weise | 400 g | $5.18 | $6.48 |" in out
    assert "https://well.ca/products/coppenrath-spekulatius-spiced-ginger_334648.html" in out
    assert "Available (add to cart)" in out
    assert "no UPC" in out
    assert session.urls() == [CATEGORY]


SORTED_PAGE_TWO = CATEGORY + "?page=2&sort=price_asc"


def sorted_page_two():
    """2026-12-10, SORTED_PAGE_TWO read live: the sorted first page, then the grid feed's page 2."""
    return _resp(fx("category_cookies_sorted.html")), _resp(fx("ajax_category_cookies_p2.json"))


async def test_category_page_two_comes_from_the_grid_feed_not_the_ignored_page_parameter():
    result, session = await run(SORTED_PAGE_TWO, *sorted_page_two())
    out = result["content"]
    assert "Showing rows 33-35 of 558" in out
    first, feed = session.urls()
    assert first == CATEGORY + "?sort=price_asc"  # the first page's own facts (title, total, category flag)
    assert "ajax_index.php?main_page=category_leaf&action=update_product_grid" in feed
    assert "current_category_id=3556" in feed and "page=2" in feed
    assert "last_level_category=0" in feed  # this category has sub-categories
    assert session.headers()[1]["X-Requested-With"] == "XMLHttpRequest"


async def test_leaf_category_still_sends_flag_zero():
    url = f"{SITE}/categories/snack-bars_1298.html?page=2"
    result, session = await run(url, _resp(fx("category_snackbars.html")), _resp(status=503))  # the feed: status only
    assert "last_level_category=0" in session.urls()[1]  # a leaf's panel holds a hidden button: still content


async def test_category_sort_is_sent_to_the_feed_and_kept_in_next_links():
    result, session = await run(SORTED_PAGE_TWO, *sorted_page_two())
    assert "sort=price_asc" in session.urls()[1]
    assert f"**Next page:** {CATEGORY}?sort=price_asc&page=3" in result["content"]
    assert "Sorted by price_asc" in result["content"]


async def test_category_page_past_the_end_is_an_error_without_asking_the_feed():
    result, session = await run(CATEGORY + "?page=19", _resp(fx("category_cookies.html")))
    assert "no page 19" in result["error"] and "554 products on 18 pages" in result["error"]
    assert len(session.urls()) == 1


async def test_a_category_landing_page_with_no_grid_is_an_error_not_an_empty_listing():
    """2026-12-10, /categories/food-snacks_1415.html: a top-level category is a landing page with no product grid
    (cut to its <title>, canonical link and h1)."""
    url = f"{SITE}/categories/food-snacks_1415.html"
    result, session = await run(url, _resp(fx("category_landing.html")))
    assert result["error"] == f"Well.ca {url} carries no product grid (not a listing page, or the layout changed)"
    assert len(session.urls()) == 1


async def test_unknown_category_is_not_an_empty_listing():
    result, _ = await run(f"{SITE}/categories/nothing-here_9999999.html", _resp(fx("category_unknown.html")))
    assert "no category" in result["error"] and "home page" in result["error"]


async def test_brand_page_two_uses_the_brand_id_from_page_one_and_is_the_last():
    # live 2026-12-09: SmartSweets counted 42, so page 2 (from the brands feed) is the last
    result, session = await run(BRAND + "?page=2", _resp(fx("brand_smartsweets_live.html")),
                                _resp(fx("ajax_brand_smartsweets_p2.json")))
    feed = session.urls()[1]
    assert "main_page=brands" in feed and "brand=smartsweets" in feed and "brand_id=6416" in feed
    assert "Showing rows 33-42 of 42" in result["content"]
    assert "# Well.ca brand: SmartSweets" in result["content"]
    assert "**Last page:**" in result["content"] and "Next page" not in result["content"]


async def test_brand_page_one_marks_sold_out_rows():
    result, _ = await run(BRAND, _resp(fx("brand_smartsweets.html")))
    sold = next(line for line in result["content"].splitlines() if "Wild Berries Bundle" in line)
    assert "Sold out" in sold


async def test_search_page_one_flags_near_matches_and_pages_with_the_site_form():
    result, session = await run(SEARCH, _resp(fx("search_cheerios.html")))
    out = result["content"]
    assert "# Well.ca search: cheerios" in out
    assert "Showing rows 1-4 of 247" in out
    assert f"**Next page:** {SITE}/searchresult.html?keyword=cheerios&search_flag=1&page=2" in out
    assert "Search ranks rather than filters" in out and "fuzzy matching" in out and "each page is ranked afresh" in out
    doll = next(line for line in out.splitlines() if "Luvibubs Doll Cheerful Charlie" in line)
    assert "none of the query words in the name or brand" in doll
    assert session.urls() == [SEARCH]


async def test_a_subtitle_that_is_not_a_size_is_not_shown_in_the_size_column():
    # live 2026-12-09: the Size column read "Ages 3+", "Ages 0-5Y", "Healthy Grains Bars"
    result, _ = await run(SEARCH, _resp(fx("search_cheerios.html")))
    rows = {line.split(" | ")[1]: line.split(" | ") for line in result["content"].splitlines()
            if line.startswith("| ") and line[2:3].isdigit()}
    assert rows["Luvibubs Doll Cheerful Charlie"][3] == "-" and "subtitle: Ages 3+" in rows["Luvibubs Doll Cheerful Charlie"][10]
    assert rows["Babiators Keyhole Non-Polarized Sunglasses Cheerful Lavender"][3] == "-"
    assert rows["Twinings Herbal Tea Peppermint Cheer"][3] == "20 Count"


def _rows(out: str) -> dict[str, list[str]]:
    return {line.split(" | ")[1]: line.split(" | ") for line in out.splitlines()
            if line.startswith("| ") and line[2:3].isdigit()}


async def test_the_size_in_the_second_subtitle_slot_is_kept():
    # live 2026-12-09: "Healthy Grains Bars" + "5 Count" printed Size "-"; a grid row's first slot ends in " |"
    result, _ = await run(f"{SITE}/searchresult.html?keyword=cheerios&page=2", _resp(fx("ajax_search_cheerios_p2.json")))
    rows = _rows(result["content"])
    socks = rows["Lassig Terry Socks Pack Tiny Team Dog"]
    notes = socks[10].removesuffix(" |")
    assert socks[3] == "3 count" and "subtitle: Sizes 0-12M" in notes and "\\|" not in notes
    oil = rows["Aura Cacia Sweet Orange Oil"]
    assert oil[3] == "15 mL" and "subtitle: 100% Pure Essential Oil" in oil[10]
    result, _ = await run(f"{SITE}/products/kind-bars-oats-honey-with-toasted_101455.html",
                          _resp(fx("product_two_slots.html")))
    out = result["content"]
    assert "- **Size:** 5 Count" in out and "- **Subtitle:** Healthy Grains Bars" in out


async def test_a_price_range_across_options_is_not_called_the_lead_options_price():
    # live 2026-12-09: "$29.97 - $29.99" with the note "the price is the lead option's"
    result, _ = await run(f"{SITE}/searchresult.html?keyword=cheerios&page=2", _resp(fx("ajax_search_cheerios_p2.json")))
    socks = _rows(result["content"])["Lassig Terry Socks Pack Tiny Team Dog"]
    assert socks[4] == "$29.97 - $29.99"
    assert "the price is the range across them" in socks[10] and "lead option" not in socks[10]


async def test_search_later_page_is_a_single_grid_feed_request():
    result, session = await run(f"{SITE}/searchresult.html?keyword=cheerios&page=8", _resp(fx("ajax_search_p8.json")))
    out = result["content"]
    assert "Showing rows 225-227 of 247" in out
    assert len(session.urls()) == 1
    feed = session.urls()[0]
    assert "main_page=search&action=update_product_grid" in feed and "keyword=cheerios" in feed
    assert "page=8" in feed and "next_page=8" in feed
    assert session.headers()[0]["Referer"].startswith(f"{SITE}/searchresult.html?keyword=cheerios")


async def test_search_page_past_the_last_is_an_error():
    body = json.loads(fx("ajax_empty.json"))
    result, _ = await run(f"{SITE}/searchresult.html?keyword=cheerios&page=9", _resp(json.dumps(body)))
    assert "no rows on page 9" in result["error"]


async def test_empty_search_is_reported_not_rendered_as_a_shelf():
    result, _ = await run(f"{SITE}/searchresult.html?keyword=zzqqxxnotaword", _resp(fx("search_none.html")))
    out = result["content"]
    assert "0 rows on this page of 0 total" in out
    assert "holds nothing matching" in out


async def test_french_search_keeps_its_language_in_next_links():
    result, session = await run(f"{SITE}/fr/searchresult.html?keyword=cheerios", _resp(fx("search_cheerios_fr.html")))
    assert session.urls() == [f"{SITE}/fr/searchresult.html?keyword=cheerios&search_flag=1"]
    assert f"{SITE}/fr/searchresult.html?keyword=cheerios&search_flag=1&page=2" in result["content"]


# ------------------------------------------------------------------ errors and transport


async def test_http_errors_are_reported():
    result, _ = await run(CANDY, _resp(status=503))
    assert "HTTP 503" in result["error"]


async def test_unsolved_challenge_is_an_error():
    result, _ = await run(CANDY, _resp(challenge_type="aws_waf"))
    assert "challenge" in result["error"]


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout():
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    well.transport.limiter = slow
    result, _ = await run(CANDY, _resp(fx("product_candy.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    """The site limiter is 2s: a product, then a category's second page (two requests) at the default timeout."""
    well.transport.limiter = shipped_limiter(well.limiter)
    start = time.monotonic()
    first, session = await run(CANDY, _resp(fx("product_candy.html")), timeout=HANDLER_TIMEOUT)
    session.request.side_effect = list(sorted_page_two())
    second = await well.handle(SORTED_PAGE_TWO, timeout=HANDLER_TIMEOUT)
    assert "content" in first and "content" in second
    assert time.monotonic() - start < 10
