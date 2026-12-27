"""Shoppers Drug Mart (www.shoppersdrugmart.ca): URL matching, product pages (with and without ingredients, sale,
variant choice, API first and the page fallback,
API miss), category / collection / brand / search listings with totals and paging, and error paths.

Fixtures tests/fixtures/food/shoppers_*: real pages and API answers captured through the browser solver. A page
is its own ``__NEXT_DATA__`` script element, whose JSON keeps pageProps' view definition(s) only, images and
tracking dropped; a listing's view keeps its heading, sort, filter and grid components with the grid's first few
tiles (the counts are the site's own), and a modernized product page's ``hybridViewDefinition`` keeps its layout
without its carousels. API answers are whole.
2026-12-24, the API with no browser: Ricola's variantProduct answer, and the ``productNotFound`` 404s of
variantProduct/099999999999 and baseProduct/BB_099999999999. A refusal is a status-only fake. Captured 2026-12-07: the Candy & Chocolates pages 1, 2 and 99 (206 on
6 pages), Dyson (79), Thoughtful Choices (1184), the searches "reese's" (26), "chocolate" (499) and "zzqxjv" (500),
an unknown category and an unknown product (both HTTP 200), and the older Reese product page with its baseProduct
answer. 2026-12-09: Candy page 6, Ricola's pages and answers, the modernized Reese page with its variantProduct
answer, Byoma's page and answer. 2026-12-10: Peek Freans, PC cookie and Kinder (modernized page, variantProduct and
baseProduct answers each), the service-fee page and answer, and the "flyer" search. No fixture was edited.
"""

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import shoppers
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession
from tests.food_fakes import fast_limiter as _fast

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.shoppersdrugmart.ca"
CANDY = f"{SITE}/shop/categories/grocery-household/grocery-beverages/candy-chocolates/c/60280"
PEEK = f"{SITE}/peek-freans-family-digestive-biscuits/p/BB_065987000092?variantCode=065987000092"
SOLVER = object()


def fx(name: str) -> str:
    return (FIXTURES / f"shoppers_{name}").read_text()


@pytest.fixture(autouse=True)
def _fresh():
    shoppers.transport.reset(_fast())
    shoppers.direct.reset(shoppers.transport.limiter)
    yield
    shoppers.transport.reset()
    shoppers.direct.reset()


def _resp(status=200, text="", challenge_type=None):
    return SimpleNamespace(status_code=status, text=text, headers={}, challenge_type=challenge_type)


class _Session(FakeSession):
    def headers(self, index):
        return self.request.call_args_list[index].kwargs.get("headers") or {}


async def run(url, *responses, timeout=60, solver=SOLVER):
    """The API's browser-free session and the solver's are both this fake, never a real session."""
    session = _Session(*responses)
    shoppers.direct.sessions[None] = shoppers.transport.sessions[solver] = session
    result = await shoppers.handle(url, timeout=timeout, browser_solver=solver)
    return result, session


def page(name):
    return _resp(200, fx(name))


def refused():
    return _resp(403)


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        PEEK,
        f"{SITE}/ricola/p/R179",
        CANDY,
        f"{CANDY}?page=3&sort=price-asc",
        f"{SITE}/shop/dyson/c/DYSON",
        f"{SITE}/shop/collections/thoughtful-choices/c/SDM-TC",
        f"{SITE}/search?text=reese&lang=en",
        f"{SITE}/search?q=reese",
        "https://shoppersdrugmart.ca/search?text=a",
        f"{SITE}/shop/categories/foo",
    ],
)
def test_served_shapes_match(url):
    assert shoppers.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/",
        f"{SITE}/health/wellness/think-pharmacist",
        f"{SITE}/page/depend",
        f"{SITE}/robots.txt",
        "https://www.pharmaprix.ca/search?text=a",
        "https://api.shoppersdrugmart.ca/beauty/v2/shoppersdrugmart/product/baseProduct/X/details",
        "ftp://www.shoppersdrugmart.ca/search?text=a",
    ],
)
def test_other_urls_fall_through(url):
    assert not shoppers.matches(url)


def test_parse_url_fields():
    t = shoppers.parse_url(f"{CANDY}?sort=price-asc&brandName=SDM_LINDT&page=2&nav=%2Fx&utm_source=a")
    assert (t.kind, t.code, t.page) == ("category", "60280", 2)
    assert t.params == (("sort", "price-asc"), ("brandName", "SDM_LINDT"))
    assert shoppers.parse_url(f"{SITE}/shop/dyson/c/DYSON").kind == "brand"
    assert shoppers.parse_url(f"{SITE}/shop/collections/x/c/SDM-TC").kind == "collection"
    s = shoppers.parse_url(f"{SITE}/search?q=%20kit%20%20kat")
    assert (s.kind, s.query, s.q_alias) == ("search", "kit kat", True)
    p = shoppers.parse_url(f"{SITE}/x/p/R179")
    assert (p.kind, p.code, p.variant) == ("product", "R179", "")


@pytest.mark.parametrize("raw", ["0", "-1", "abc", ""])
async def test_bad_page_sends_nothing(raw):
    result, session = await run(f"{CANDY}?page={raw}", page("category_candy.html"))
    if raw == "":
        assert "content" in result
    else:
        assert "not a page number" in result["error"]
        assert session.urls() == []


async def test_search_without_a_query_and_unserved_shop_paths_are_errors():
    result, session = await run(f"{SITE}/search", _resp())
    assert "needs a query" in result["error"]
    result, session = await run(f"{SITE}/shop/categories", _resp())
    assert "not a product listing" in result["error"]
    assert session.urls() == []


async def test_no_solver_is_an_explicit_error_for_what_needs_one():
    listing, session = await run(CANDY, solver=None)
    assert "browser solver" in listing["error"] and session.urls() == []
    product, session = await run(PEEK, refused(), solver=None)
    assert "HTTP 403" in product["error"] and "No browser solver" in product["error"]
    assert session.urls() == [f"{shoppers.API}/product/variantProduct/065987000092/details?province=ON"]


class _Solving:
    """The solver's wafer session (``max_rotations=0``): the challenge its solve did not clear is returned, not
    raised, with how the solve ended (wafer >= 0.8.0). Live 2026-12-09, timeout=5: the Akamai page, HTTP 200, after
    the solve spent the 2.2 s it had."""

    def __init__(self, outcome):
        self.outcome = outcome

    async def request(self, method, url, **kwargs):
        return SimpleNamespace(status_code=200, text="", headers={}, challenge_type="akamai",
                               browser_outcome=self.outcome)


async def test_a_solve_the_timeout_cut_short_says_to_raise_it():
    async def read(timeout, outcome):
        shoppers.transport.reset(shipped_limiter(shoppers.limiter))
        plain = shoppers.transport.sessions[None] = _Session(_resp(200, "", challenge_type="akamai"))
        shoppers.transport.sessions[SOLVER] = _Solving(outcome)
        return (await shoppers.handle(CANDY, timeout=timeout, browser_solver=SOLVER))["error"], plain

    short, plain = await read(5, "failed")
    assert "retry with a timeout of 60" in short and "up to about 25 s" in short
    assert plain.urls() == []  # no plain request (Akamai refuses every one) and its pacing wait eat into the solve
    refused, _ = await read(5, "refused")  # Akamai refused the browser: the site's answer, not the timeout's
    assert "did not clear" in refused and "timeout of 60" not in refused
    full, _ = await read(120, "failed")
    assert "did not clear" in full and "timeout of 60" not in full


def test_registered_and_dispatched():
    food_page.load_sites()
    assert food_page.is_grocery(PEEK) and food_page.is_grocery(f"{SITE}/search?text=a")
    assert not food_page.is_grocery(f"{SITE}/health/resources/articles/how-to-check-your-blood-pressure")


# ------------------------------------------------------------------ product pages


def peek_answers():
    """2026-12-10, PEEK through the solver: its variantProduct and baseProduct answers."""
    return page("variant_peekfreans.json"), page("base_peekfreans.json")


async def test_product_with_ingredients_sale_and_no_nutrition_text():
    result, session = await run(PEEK, *peek_answers())
    text = result["content"]
    assert "# Family Digestive Biscuits" in text
    assert "- **UPC:** 065987000092" in text
    assert "- **Size:** 300 g" in text
    assert "- **Brand:** Peek Freans" in text
    assert "- **Price:** $2.79 (CAD)" in text and "- **Was:** $6.99" in text
    assert "Shoppers Drug Mart online (Ontario" in text and "no store selected" in text
    assert "Sale price ends 2026-12-10 (America/Toronto)." in text
    assert "Grocery & Household > Grocery & Beverages > Bars & Cookies" in text
    assert "Rating:** 4.8 (52 reviews)" in text
    assert "## Ingredients\n\nWheat flour, Chocolatey coating" in text
    assert "Contains: Wheat, Milk, Soy, Barley." in text
    assert ("## Nutrition Facts\n\nShoppers Drug Mart gives no Nutrition Facts as text for this item (the site gives "
            "Nutrition Facts as text for no item; any label is one of its 4 product photos") in text
    assert "Photo 4: https://digital.loblaws.ca/" in text
    assert "Out of stock online (stock level 0, no store selected)" in text
    assert session.urls() == [f"{shoppers.API}/product/variantProduct/065987000092/details?province=ON",
                              f"{shoppers.API}/product/baseProduct/BB_065987000092/details"]
    assert session.headers(0)["x-apikey"] == session.headers(1)["x-apikey"] == shoppers.API_KEY


async def test_product_without_ingredients_says_so():
    url = f"{SITE}/reese-peanut-butter-cups-candy/p/BB_056600793217?variantCode=056600793217"
    result, _ = await run(url, page("variant_reese.json"), page("base_reese.json"))
    text = result["content"]
    # said once, as text only: the label may be the one product photo (live 2026-12-09 said it twice, once as absent)
    assert ("## Ingredients and Nutrition Facts\n\nShoppers Drug Mart gives no ingredients or Nutrition Facts as text "
            "for this item (the site gives Nutrition Facts as text for no item; any label is its one product photo, "
            "listed under Product photos and not read).") in text
    assert "## Label" not in text and "## Product photos\n\n- Photo 1: https://digital.loblaws.ca/" in text
    assert "- **Size:** 46 g" in text
    assert "- **Price:** $2.59 (CAD)" in text and "Was:" not in text


async def test_a_refused_api_falls_back_to_the_page_and_its_solved_session():
    """The page is the 2026-12-09 modernized one, whose record the API gives in the solved session."""
    url = f"{SITE}/reese-peanut-butter-cups-candy/p/BB_056600793217?variantCode=056600793217"
    result, session = await run(url, refused(), page("product_reese_modern.html"), page("variant_reese.json"),
                                page("base_reese.json"))
    text = result["content"]
    assert "# Peanut Butter Cups Candy" in text and "- **UPC:** 056600793217" in text
    assert "- **Price:** $2.59 (CAD)" in text and "- **Size:** 46 g" in text
    api = f"{shoppers.API}/product/variantProduct/056600793217/details?province=ON"
    assert session.urls()[:3] == [api, url, api]


async def test_when_the_page_fails_too_the_error_says_what_each_step_did():
    url = f"{SITE}/nothing-here/p/BB_099999999999?variantCode=099999999999"  # 2026-12-07: HTTP 200, no record
    result, _ = await run(url, refused(), page("product_unknown.html"))
    assert "product API answered HTTP 403" in result["error"]
    assert "Then the product page" in result["error"] and "HTTP 200 with no product record" in result["error"]


async def test_double_encoded_ingredient_text_is_repaired():
    """2026-12-10, /president-s-choice-the-decadent-chocolate-chunk-cookie/p/BB_060383049690?variantCode=060383049690
    through the solver: the variantProduct answer's ingredients carry the mojibake "â€" for "†"."""
    url = f"{SITE}/president-s-choice-the-decadent-chocolate-chunk-cookie/p/BB_060383049690?variantCode=060383049690"
    result, _ = await run(url, page("variant_pccookie.json"), page("base_pccookie.json"))
    text = result["content"]
    assert "â€" not in text
    assert "unsweetened chocolate††" in text


async def test_directions_warnings_and_special_price():
    """2026-12-10, /kinder-bueno-mini-pack-of-27-individually-wrapped-chocola/p/BB_062020023766?variantCode=062020023766
    through the solver (page, variantProduct and baseProduct answers)."""
    url = f"{SITE}/kinder-bueno-mini-pack-of-27-individually-wrapped-chocola/p/BB_062020023766?variantCode=062020023766"
    result, _ = await run(url, page("variant_kinder.json"), page("base_kinder.json"))
    text = result["content"]
    assert "## Features and benefits" in text and "crispy wafer" in text
    assert "## Directions and warnings" in text and "Contains: milk, hazelnuts, soy." in text
    assert "- **Price:** $5.29 (CAD)" in text and "- **Was:** $6.79" in text
    assert "Promotion: Sale" in text


async def test_url_without_variant_reads_the_first_listed_variant():
    result, session = await run(f"{SITE}/ricola/p/R179", page("base_ricola.json"), page("variant_ricola.json"))
    text = result["content"]
    assert "The URL names no variantCode; this is the first of 1 variant(s)" in text
    assert "- **Size:** 19 Count" in text and "- **UPC:** 036602833685" in text
    assert session.urls() == [f"{shoppers.API}/product/baseProduct/R179/details",
                              f"{shoppers.API}/product/variantProduct/036602833685/details?province=ON"]


async def test_url_without_variant_and_a_refused_api_reads_the_variant_from_the_page():
    # live 2026-12-09: /ricola/p/R179 answered an empty view definition; the base record lists one variant
    result, session = await run(
        f"{SITE}/ricola/p/R179", refused(), page("product_ricola_novariant.html"), page("base_ricola.json"),
        page("product_ricola.html"),
    )
    text = result["content"]
    assert "this is the first of 1 variant(s)" in text and "- **UPC:** 036602833685" in text
    assert "In stock online (stock level 237, no store selected)" in text
    assert session.urls()[3].endswith("/p/R179?variantCode=036602833685")


async def test_api_miss_is_disclosed_not_hidden():
    variant_answer, _ = peek_answers()
    result, _ = await run(PEEK, variant_answer, _resp(404, ""))  # the base API's status only
    text = result["content"]
    assert "promotions and other variants (the product API answered HTTP 404" in text
    assert "- **Size:** 300 (unit not given)" in text
    assert "- **Category:** - (not read)" in text
    assert result["partial"] is True


@pytest.mark.parametrize(
    ("url", "answer", "named"),
    [
        (f"{SITE}/nothing-here/p/BB_099999999999?variantCode=099999999999", "variant_unknown.json",
         "BB_099999999999 variant 099999999999"),
        (f"{SITE}/nothing-here/p/BB_099999999999", "base_unknown.json", "BB_099999999999"),
    ],
)
async def test_unknown_product_is_an_error(url, answer, named):
    """The API's own "not found" is an answer, not a refusal: no page is read."""
    result, session = await run(url, _resp(404, fx(answer)))
    assert f"has no product {named}" in result["error"]
    assert len(session.urls()) == 1


@pytest.mark.parametrize("status", [400, 404])
async def test_another_400_or_404_goes_to_the_page_instead_of_denying_the_product(status):
    url = f"{SITE}/reese-peanut-butter-cups-candy/p/BB_056600793217?variantCode=056600793217"
    result, _ = await run(url, _resp(status), page("product_reese_modern.html"), page("variant_reese.json"),
                          page("base_reese.json"))
    assert "# Peanut Butter Cups Candy" in result.get("content", ""), result


async def test_ean13_item_code_is_kept_as_the_barcode():
    url = f"{SITE}/byoma-barrier-repair-eye-cream/p/BB_5060489799494?variantCode=5060489799494"
    result, _ = await run(url, refused(), page("product_byoma.html"), page("base_byoma.json"))
    assert "- **UPC:** 5060489799494" in result["content"]
    assert "not a valid barcode" not in result["content"]


# ------------------------------------------------------------------ listings


async def test_category_rows_total_and_next_page():
    result, session = await run(CANDY, page("category_candy.html"))
    text = result["content"]
    assert "# Shoppers Drug Mart category: Candy & Chocolates" in text
    assert "Showing rows 1-4 of 206." in text
    assert f"**Next page:** {CANDY}?page=2" in text
    assert "| 1 | CREATION DESSERT Assorted Chocolates Gift Box, 70g | Lindt | - | $9.99 | $10.99 | - | 743434016338 |" in text
    assert "/lindt-creation-dessert-assorted-chocolates-gift-box-70g/p/BB_743434016338?variantCode=743434016338" in text
    assert "Out of stock" in text and "In-store only" in text
    assert "Shoppers Drug Mart online (Ontario" in text
    assert session.urls() == [CANDY]


async def test_the_sort_the_page_echoes_is_reported_and_kept_in_next_links():
    """2026-12-07, Candy & Chocolates ?sort=price-asc&page=2 through the solver: the page echoes the sort as applied."""
    result, session = await run(f"{CANDY}?sort=price-asc&page=2", page("category_candy_sorted_p2.html"))
    text = result["content"]
    assert "Sort applied by the site: Price: Low to High." in text and "different order" not in text
    assert f"**Next page:** {CANDY}?sort=price-asc&page=3" in text
    assert session.urls() == [f"{CANDY}?sort=price-asc&page=2"]


async def test_counts_take_their_plural_and_tile_prices_their_cents():
    # live 2026-12-09: "one of its 1 product photo", tile prices "$6", "rated 5 (1 reviews)"
    url = f"{SITE}/reese-peanut-butter-cups-candy/p/BB_056600793217?variantCode=056600793217"
    product, _ = await run(url, page("variant_reese.json"), page("base_reese.json"))
    assert "any label is its one product photo, listed" in product["content"]
    listing, _ = await run(CANDY, page("category_candy.html"))
    almonds = next(line for line in listing["content"].splitlines() if "Milk Chocolate Covered Almonds" in line)
    assert "| $6.00 | $9.99 |" in almonds
    assert "rated 5 (1 review)" in listing["content"] and "rated 4 (2 reviews)" in listing["content"]


async def test_page_two_numbers_rows_from_thirty_seven():
    result, session = await run(f"{CANDY}?page=2", page("category_candy_p2.html"))
    text = result["content"]
    assert "Showing rows 37-39 of 206." in text
    assert "| 37 |" in text
    assert f"{CANDY}?page=3" in text
    assert session.urls() == [f"{CANDY}?page=2"]


async def test_last_page_has_no_next_link():
    # live 2026-12-09: page 6 of Candy & Chocolates, 27 tiles of 207
    result, _ = await run(f"{CANDY}?page=6", page("category_candy_p6.html"))
    assert "**Last page:** there is no next page." in result["content"]
    assert "Showing rows 181-207 of 207." in result["content"]


async def test_brand_and_collection_pages_are_listings():
    brand, _ = await run(f"{SITE}/shop/dyson/c/DYSON", page("brand_dyson.html"))
    assert "# Shoppers Drug Mart brand: Dyson" in brand["content"]
    assert "of 79." in brand["content"] and "Brand listing" in brand["content"]
    coll, _ = await run(f"{SITE}/shop/collections/thoughtful-choices/c/SDM-TC", page("collection_tc.html"))
    assert "collection: Thoughtful Choices" in coll["content"] and "of 1184." in coll["content"]


async def test_search_ranks_and_marks_rows_without_the_query_words():
    result, session = await run(f"{SITE}/search?text=reese%27s&lang=en", page("search_reese.html"))
    text = result["content"]
    assert "Showing rows 1-26 of 26." in text and "**Last page:**" in text
    assert "Search ranks rather than filters" in text
    first = next(line for line in text.splitlines() if line.startswith("| 1 |"))
    assert "none of the query words" not in first
    hershey = next(line for line in text.splitlines() if "Hershey's | - | $5.99" in line and "Peanut Butter Cup Candy" in line)
    assert "none of the query words in the name or brand" in hershey
    assert session.urls() == [f"{SITE}/search?text=reese%27s&lang=en"]


async def test_search_cap_is_at_least_and_nonsense_is_flagged():
    cap, _ = await run(f"{SITE}/search?text=chocolate", page("search_chocolate.html"))
    assert "Showing rows 1-5 of at least 499 (the site caps its count)." in cap["content"]
    assert f"{SITE}/search?text=chocolate&lang=en&page=2" in cap["content"]
    junk, _ = await run(f"{SITE}/search?text=zzqxjv", page("search_nonsense.html"))
    assert "at least 500" in junk["content"]
    assert junk["content"].count("none of the query words in the name or brand") == 5


async def test_q_parameter_is_read_as_text_and_said_so():
    result, session = await run(f"{SITE}/search?q=reese%27s", page("search_reese.html"))
    assert "The URL used q=" in result["content"]
    assert session.urls() == [f"{SITE}/search?text=reese%27s&lang=en"]


async def test_a_search_the_site_redirects_is_an_error_naming_where_it_goes(capsys):
    """2026-12-10, /search?text=flyer&lang=en through the solver: the page's view definition is only the site's
    searchRedirectData (to /flyer), which was reported as a page with no layout sections."""
    result, _ = await run(f"{SITE}/search?text=flyer", page("search_flyer_redirect.html"))
    assert "redirects the search 'flyer' to https://www.shoppersdrugmart.ca/flyer" in result["error"]
    assert "layout" not in result["error"]
    # the caller sees their own words; the log never does (a pharmacy search can name a medication)
    err = capsys.readouterr().err
    assert "redirects the search" in err and "flyer" not in err


async def test_an_item_code_that_is_not_a_barcode_is_not_shown_as_a_upc():
    """2026-12-10, /shoppers-drug-mart-sdm-service-fee/p/BB_28156?variantCode=28156 through the solver, and its
    baseProduct/BB_28156 API answer: the item code 28156 is the store's own, five digits."""
    url = f"{SITE}/shoppers-drug-mart-sdm-service-fee/p/BB_28156?variantCode=28156"
    result, _ = await run(url, refused(), page("product_service_fee.html"), page("base_service_fee.json"))
    content = result["content"]
    assert ("- **UPC:** - (the site's item code is 28156: The site's code 28156 is the store's own item code, "
            "not a UPC.)") in content
    assert "- **Item code:** 28156" in content and "- **Price:** $4.99 (CAD)" in content


async def test_unknown_category_is_an_error_not_an_empty_listing():
    result, _ = await run(f"{SITE}/shop/categories/zz/c/99999999", page("category_unknown.html"))
    assert "has no category '99999999'" in result["error"]


async def test_page_past_the_end_is_an_error():
    result, _ = await run(f"{CANDY}?page=99", page("category_empty_page.html"))
    assert "has no page 99" in result["error"] and "Candy & Chocolates" in result["error"]


# ------------------------------------------------------------------ error paths


async def test_status_errors_name_their_status():
    assert "the product page, through the browser solver: Shoppers Drug Mart has no page" in (
        await run(PEEK, refused(), _resp(404, "")))[0]["error"]
    assert "HTTP 503" in (await run(CANDY, _resp(503, "")))[0]["error"]


async def test_unresolved_challenge_is_reported():
    result, _ = await run(CANDY, _resp(403, "", challenge_type="akamai"), _resp(403, "", challenge_type="akamai"))
    assert "akamai challenge" in result["error"]


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    shoppers.transport.limiter = shipped_limiter(shoppers.limiter)
    start = time.monotonic()
    first, _ = await run(PEEK, *peek_answers(), timeout=HANDLER_TIMEOUT)
    second, _ = await run(CANDY, page("category_candy.html"), timeout=HANDLER_TIMEOUT)
    assert "content" in first and "content" in second
    assert time.monotonic() - start < 10


async def test_a_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout():
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    shoppers.transport.limiter = slow
    result, _ = await run(CANDY, page("category_candy.html"), timeout=5)
    assert "allows one request every 30s" in result["error"]


async def test_sale_and_promotion_dates_are_ontario_calendar_days():
    result, _ = await run(PEEK, *peek_answers())
    text = result["content"]
    assert "Sale price ends 2026-12-10 (America/Toronto)." in text
    assert "(2026-12-05 to 2026-12-10, America/Toronto)." in text and "T04:59:59Z" not in text
