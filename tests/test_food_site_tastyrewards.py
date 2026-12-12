"""Tasty Rewards Canada (www.tastyrewards.com/en-ca): URL matching, product pages, brand/category listings, search.

Fixtures tests/fixtures/food/tastyrewards_*: real pages captured with plain wafer on 2026-12-07, cut to the JSON-LD,
the Nutrition table and the Ingredients block (Doritos, Quaker, Lay's Stax) or to the listing's main content
(18 brands, Doritos' 4 categories and its 12-product category, Quaker's 15 categories, one Quaker group page and
its 23-product category). Recorded on 2026-12-09: a SunChips product (badge captions inside its ingredients
block), the brand page the site answers 200 for an unknown product slug (cut to its title, JSON-LD and h1), the
302 to the not-found page for an unknown brand, and the search's HTTP 500. Recorded on 2026-12-10: Tostitos Hot
Salsa (its Nutrition Facts and Ingredients collapses) and the HTTP 500 an unknown category answers.
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import tastyrewards
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.tastyrewards.com"
BRANDS = f"{SITE}/en-ca/brands"
DORITOS = f"{BRANDS}/doritos/products/doritosr-nacho-cheese-flavoured-tortilla-chips"
QUAKER = f"{BRANDS}/quaker/products/quakerr-smores-instant-oatmeal"
LAYS = f"{BRANDS}/lays/products/lays-staxr-original-potato-crisps"
RUFFLES = f"{BRANDS}/ruffles/products/rufflesr-regular-potato-chips"
VICKIES = f"{BRANDS}/miss-vickies/products/miss-vickiesr-sweet-spicy-ketchup-flavour-kettle-cooked-potato-chips"
CHEETOS = f"{BRANDS}/cheetos/products/cheetos-crunchyr-cheese-flavoured-snacks"


_SHIPPED_LIMITER = tastyrewards.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(tastyrewards, "limiter", _fast())
    tastyrewards.transport.reset(_fast())
    yield
    tastyrewards.transport.reset()


run = runner(tastyrewards)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> _resp:
    return _resp(text=fixture(name))


def recorded(name: str) -> _resp:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


@pytest.mark.parametrize("url", [
    DORITOS, QUAKER, LAYS, BRANDS, f"{BRANDS}/", f"{BRANDS}/doritos/products",
    f"{BRANDS}/doritos/products-categories/doritos", f"{BRANDS}/quaker/products-list/quaker-instant-oatmeal",
    f"{SITE}/en-ca/search?search_api_fulltext=doritos", "https://tastyrewards.com/en-ca/brands",
])
def test_served_urls_match(url):
    assert tastyrewards.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/en-ca", f"{BRANDS}/doritos", f"{BRANDS}/doritos/about-us", f"{BRANDS}/quaker/recipes/crispy-oat-dosas",
    f"{SITE}/en-ca/coupons", f"{SITE}/en-us/brands/doritos/products", f"{SITE}/en-ca/user/login",
    "https://www.example.com/en-ca/brands",
])
def test_other_pages_fall_through(url):
    assert not tastyrewards.matches(url)


def test_parse_url_kinds():
    assert tastyrewards.parse_url(DORITOS).kind == "product"
    assert tastyrewards.parse_url(f"{BRANDS}/doritos/products").kind == "brand_products"
    assert tastyrewards.parse_url(f"{BRANDS}/doritos/products-categories/doritos").kind == "category"
    assert tastyrewards.parse_url(f"{BRANDS}/quaker/products-list/x").kind == "group"
    assert tastyrewards.parse_url(f"{SITE}/fr-ca/marques/doritos/produits").kind == "french"
    assert tastyrewards.parse_url(f"{SITE}/en-ca/search?keys=chips").term == "chips"


# ---------------------------------------------------------------- products


async def test_product_with_full_label_upc_from_the_sku():
    session = _Session(page("tastyrewards_product_doritos.html"))
    out = (await run(DORITOS, session))["content"]
    assert session.urls() == [DORITOS]
    assert out.startswith("# DORITOS® Nacho Cheese Flavoured Tortilla Chips")
    assert "- **Brand:** Doritos" in out and "- **Size:** -" in out
    assert "- **UPC:** 060410054406" in out and "00060410054406" in out
    assert "the page gives none (only a serving size)" in out
    assert "- **Sold here:** none: this is the manufacturer's site and sells nothing" in out
    assert "- **Serving size:** 50 g serving (21 chips)" in out and "- **Calories:** 260" in out
    assert "| Fat | 13 g | 21% |" in out and "| Saturated fat | 2 g | 10% |" in out and "| Trans fat | 0 g | - |" in out
    assert "| Protein | 3 g | - |" in out and "| Iron | - | 4% |" in out
    assert "the site gives a % Daily Value only" in out
    assert "one figure for saturated and trans fat together" in out
    assert "Selected Corn, Vegetable Oil, Seasoning" in out
    # the page's alert line is "Contains Milk Ingredients. Gluten-Free.": only the first sentence is an allergen
    # statement; the second is a claim and was once carried into the allergens
    assert "**Allergens:** Contains Milk Ingredients.\n" in out and "- **Claims:** Gluten-Free." in out


async def test_quaker_label_has_a_weight_only_serving_and_a_bare_zero():
    out = (await run(QUAKER, _Session(page("tastyrewards_product_quaker.html"))))["content"]
    assert "- **Serving size:** 35 g" in out and "- **Serving weight:** 35 g" in out
    assert "| Trans fat | 0 | - |" in out and "| Fat | 2 g | 3% |" in out and "| Fibre | 3 g | 11% |" in out
    assert "**Allergens:** Contains: Oats, Wheat, Soy" in out and "- **UPC:** 055577113264" in out


async def test_lays_template_with_the_alert_outside_the_ingredient_wrapper():
    out = (await run(LAYS, _Session(page("tastyrewards_product_lays_stax.html"))))["content"]
    assert out.startswith("# LAY'S STAX® Original Potato Crisps") and "- **UPC:** 060410066300" in out
    assert "**Allergens:** Contains soy ingredients." in out and "Dehydrated potatoes" in out


async def test_ruffles_collapse_layout_is_read_not_called_absent():
    out = (await run(RUFFLES, _Session(page("tastyrewards_product_ruffles.html"))))["content"]
    assert "- **Serving size:** Per 22 chips (50g)" in out and "| Potassium | 600 mg | 18% |" in out
    assert "Specially selected potatoes, vegetable oil, salt." in out and "gives no ingredients" not in out
    assert "- **UPC:** 060410047217" in out


async def test_miss_vickies_layout_with_headings_instead_of_a_wrapper():
    out = (await run(VICKIES, _Session(page("tastyrewards_product_missvickies.html"))))["content"]
    assert "- **Serving size:** 27 chips ( 50 g)" in out and "| Fat | 15 g | 20% |" in out
    assert "Seasoning (sugar, tomato powder" in out


async def test_tostitos_layout_reads_its_serving_cell_and_its_ingredients():
    """Tostitos Hot Salsa, captured 2026-12-10 from
    https://www.tastyrewards.com/en-ca/brands/tostitos/products/tostitosr-hot-salsa: the label's header row is two
    cells ("Serving Size", "Per 1/4 cup (60 mL)") and the ingredients sit in a ``#productIngredients`` collapse."""
    url = f"{BRANDS}/tostitos/products/tostitosr-hot-salsa"
    out = (await run(url, _Session(page("tastyrewards_product_hot_salsa.html"))))["content"]
    assert "- **Serving size:** Per 1/4 cup (60 mL)" in out and "- **UPC:** 060410010990" in out
    assert "Tomato puree (water, tomato paste), Diced tomatoes (tomatoes, tomato juice, citric acid" in out
    assert "gives no ingredients" not in out and "| Sodium | 330 mg | 14% |" in out


async def test_folate_in_dfe_keeps_its_unit_and_percent():
    out = (await run(CHEETOS, _Session(page("tastyrewards_product_cheetos.html"))))["content"]
    assert "| Folate | 50 µg DFE | 13% |" in out and "which is not a plain amount" not in out


async def test_an_unknown_product_slug_answered_with_the_brand_page_is_an_error():
    # the site answers 200 with Doritos' brand page (no Product JSON-LD) for a product it does not have
    url = f"{BRANDS}/doritos/products/zzqxjv-nope"
    result = await run(url, _Session(page("tastyrewards_unknown_product.html")))
    assert f"no product at {url}" in result["error"] and "no schema.org Product" in result["error"]


async def test_unknown_brand_redirect_to_the_404_page_is_not_followed_into_an_empty_listing():
    session = _Session(recorded("tastyrewards_redirect_unknown_brand.json"))
    result = await run(f"{BRANDS}/zzqxjv/products", session)
    assert "no page at" in result["error"] and "not-found page" in result["error"] and len(session.urls()) == 1


async def test_a_trailing_slash_is_dropped_before_the_one_request():
    session = _Session(page("tastyrewards_doritos_category.html"))
    out = (await run(f"{BRANDS}/doritos/products-categories/doritos/", session))["content"]
    assert "Showing rows 1-12 of 12" in out and session.urls() == [f"{BRANDS}/doritos/products-categories/doritos"]


async def test_french_page_is_an_explicit_error_without_a_request():
    session = _Session()
    result = await run(f"{SITE}/fr-ca/marques/doritos/produits/x", session)
    assert "French pages" in result["error"] and session.urls() == []


# ---------------------------------------------------------------- listings


def _rows(out: str) -> list[list[str]]:
    return [[c.strip() for c in line.split("|")[1:-1]] for line in out.splitlines() if line[:3].strip("| ").isdigit()]


async def test_brands_index_lists_every_brand_linking_to_its_products():
    session = _Session(page("tastyrewards_brands.html"))
    out = (await run(BRANDS, session))["content"]
    rows = _rows(out)
    assert session.urls() == [BRANDS] and len(rows) == 18 and "Showing rows 1-18 of 18" in out
    assert [r[1] for r in rows][:3] == ["bare", "CAP’N CRUNCH", "CHEETOS"]
    assert rows[4][1] == "Doritos" and rows[4][5] == f"{BRANDS}/doritos/products"
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns
    assert "Lay's" in out and "logo" not in out.split("| # |")[1]


async def test_brand_products_page_lists_its_categories_not_products():
    out = (await run(f"{BRANDS}/doritos/products", _Session(page("tastyrewards_doritos_products.html"))))["content"]
    rows = _rows(out)
    assert [r[1] for r in rows] == ["DORITOS ROLL'D®", "DORITOS® Tortilla Chips", "Variety Packs",
                                    "DORITOS® Minis Tortilla Chips"]
    assert "These rows are product categories, not products" in out
    assert rows[1][5] == f"{BRANDS}/doritos/products-categories/doritos"
    assert "none: the manufacturer's site sells nothing" in out


async def test_category_lists_every_product_with_its_page_link():
    url = f"{BRANDS}/doritos/products-categories/doritos"
    out = (await run(url, _Session(page("tastyrewards_doritos_category.html"))))["content"]
    rows = _rows(out)
    assert out.startswith("# Tasty Rewards product category: DORITOS® Tortilla Chips")
    assert len(rows) == 12 and "Showing rows 1-12 of 12" in out and "**Last page:**" in out
    assert rows[3][1] == "DORITOS® Spicy Garlic Flavoured Tortilla Chips"  # the alt reads "Doritos - Doritos ..."
    assert rows[8][5] == DORITOS
    assert all(r[5].startswith(f"{BRANDS}/doritos/products/") for r in rows)
    # each card names its brand only in its name ("DORITOS® ..."), under the brand its address is under
    assert all(r[2] == "DORITOS" for r in rows)


async def test_category_of_23_products_has_each_once():
    url = f"{BRANDS}/quaker/products-categories/instant-oatmeal"
    out = (await run(url, _Session(page("tastyrewards_quaker_category.html"))))["content"]
    rows = _rows(out)
    assert len(rows) == 23 == len({r[5] for r in rows}) and "Showing rows 1-23 of 23" in out
    assert any(r[5] == QUAKER for r in rows)


async def test_quaker_categories_without_a_name_on_the_page_say_dash_and_name_their_group():
    out = (await run(f"{BRANDS}/quaker/products", _Session(page("tastyrewards_quaker_products.html"))))["content"]
    rows = _rows(out)
    assert len(rows) == 15
    unnamed = [r for r in rows if r[1] == "-"]
    assert len(unnamed) == 11 and all("group: Quaker® " in r[6] for r in unnamed)
    assert rows[0][1] == "Quaker® Instant Oatmeal" and rows[2][5].endswith("/products-categories/harvest-crunch-cereal")


async def test_group_page_leads_to_its_category():
    url = f"{BRANDS}/quaker/products-list/quaker-instant-oatmeal"
    out = (await run(url, _Session(page("tastyrewards_quaker_group.html"))))["content"]
    rows = _rows(out)
    assert len(rows) == 1 and rows[0][5].endswith("/products-categories/instant-oatmeal")


async def test_brand_page_that_lists_products_directly_names_its_type_pages():
    out = (await run(f"{BRANDS}/tostitos/products", _Session(page("tastyrewards_tostitos_products.html"))))["content"]
    rows = _rows(out)
    assert len(rows) == 11 and "Showing rows 1-11 of 11" in out
    assert all("/products/tostitos" in r[5] for r in rows)
    # "TOSTITOS HEARTY DIPPERS™" is a product line under the brand, which is "TOSTITOS" as on every other card
    assert rows[5][1] == "TOSTITOS HEARTY DIPPERS™ Tortilla Chips" and {r[2] for r in rows} == {"TOSTITOS"}
    assert not any(r[5].endswith(("/tostitos-chips", "/tostitos-dips")) for r in rows)  # filter buttons, not rows
    assert "DIPS https://www.tastyrewards.com/en-ca/brands/tostitos/products/tostitos-dips" in out
    assert "A row of another type is not here" in out


async def test_a_type_filter_page_under_products_is_a_listing_not_a_product():
    url = f"{BRANDS}/tostitos/products/tostitos-dips"
    out = (await run(url, _Session(page("tastyrewards_tostitos_dips.html"))))["content"]
    rows = _rows(out)
    assert out.startswith("# Tasty Rewards Tostitos Dips | Products") and len(rows) == 5
    assert [r[1] for r in rows][:2] == ["Tostitos® Salsa Con Queso", "Tostitos® Mild Salsa"]


async def test_single_page_brand_products_read_is_rendered_as_the_page_from_its_one_request():
    # This test used to assert None, which made fetch request the same page a second time.
    session = _Session(page("tastyrewards_capncrunch_products.html"))
    out = (await run(f"{BRANDS}/capncrunch/products", session))["content"]
    assert "Nutrition Facts" in out and session.urls() == [f"{BRANDS}/capncrunch/products"]


# ---------------------------------------------------------------- search


async def test_an_unknown_category_is_the_sites_http_500_reported_not_an_empty_listing():
    """The site's answer for https://www.tastyrewards.com/en-ca/brands/doritos/products-categories/zzqxjv,
    recorded 2026-12-10: HTTP 500, not a 404."""
    url = f"{BRANDS}/doritos/products-categories/zzqxjv"
    session = _Session(recorded("tastyrewards_category_unknown_500.json"))
    result = await run(url, session)
    assert result == {"error": f"Tasty Rewards answered HTTP 500 for {url}"} and session.urls() == [url]


async def test_search_that_the_site_answers_with_500_is_reported_with_the_sites_words():
    session = _Session(recorded("tastyrewards_search_500.json"))
    result = await run(f"{SITE}/en-ca/search?search_api_fulltext=doritos", session)
    assert session.urls() == [f"{SITE}/en-ca/search?search_api_fulltext=doritos"]
    assert "HTTP 500" in result["error"] and "own search is failing" in result["error"]
    assert "unexpected error" in result["error"]


async def test_search_without_a_term_is_an_error_without_a_request():
    session = _Session()
    assert "needs a term" in (await run(f"{SITE}/en-ca/search", session))["error"]
    assert session.urls() == []


# ---------------------------------------------------------------- pacing


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    tastyrewards.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(DORITOS, _Session(page("tastyrewards_product_doritos.html")), timeout=HANDLER_TIMEOUT)
    second = await run(f"{BRANDS}/doritos/products-categories/doritos",
                       _Session(page("tastyrewards_doritos_category.html")), timeout=HANDLER_TIMEOUT)
    third = await run(BRANDS, _Session(page("tastyrewards_brands.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    tastyrewards.transport.limiter = slow
    result = await run(DORITOS, _Session(page("tastyrewards_product_doritos.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]


async def test_badge_captions_are_not_ingredients():
    # SunChips' ingredients block also holds its badges ("Source of Fibre", ...), each with a caption paragraph
    url = f"{BRANDS}/sunchips/products/sunchipsr-harvest-cheddar-flavour-multigrain-snacks"
    out = (await run(url, _Session(page("tastyrewards_product_sunchips.html"))))["content"]
    ingredients = out.split("## Ingredients\n\n")[1].split("\n\n")[0]
    assert ingredients.startswith("Whole Corn, Vegetable Oil") and ingredients.endswith("Corn Maltodextrin.")
    assert "Source of Fibre" not in ingredients and "Made With Whole Grains" not in ingredients
    assert "- **UPC:** 060410053942" in out and "- **Calories:** 240" in out
