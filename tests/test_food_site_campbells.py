"""Campbell Company of Canada (www.campbellsoup.ca): URL matching, product pages, brand pages, the product
service behind all-products and search, error paths.

Fixtures tests/fixtures/food/campbells_*: real pages captured with plain wafer on 2026-12-07 and cut to the
product block plus the head's ``cscDynamicProductData`` (chicken: no UPC/size; goldfish: formats and a size in the
name; fr: a French page whose Potassium Daily Value is a bare ``100``) and to a brand index (menu links that work,
tile links that answer 404). Recorded on 2026-12-09 (status, headers, body): the product service's answers for
``?s=chicken`` (43 products), ``filter-product-brand=273`` (41) and the last page of all products (page 15 of 221),
and two product URLs the site redirects; the Goldfish brand page is cut to its ``<main>``. Recorded on 2026-12-10:
the product service's French answer for ``?s=poulet`` (50), its HTTP 400 for page 99 of all products, its page 3
of ``?s=chicken`` and its empty answer for ``filter-product-brand=999999``; an unknown brand page's 404 (status and
title); and the Condensed Soups brand page, cut to its ``<main>`` and its ``productTileData`` (all 41 tiles).
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import campbells
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.campbellsoup.ca"
CHICKEN = f"{SITE}/product/campbells-condensed-cream-of-chicken/"
BRAND = f"{SITE}/our-brands/soups-and-chilis/condensed-soups/"


_SHIPPED_LIMITER = campbells.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(campbells, "limiter", _fast())
    campbells.transport.reset(_fast())
    yield
    campbells.transport.reset()


run = runner(campbells)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str, **kw) -> SimpleNamespace:
    return _resp(text=fixture(name), **kw)


def recorded(name: str) -> SimpleNamespace:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    CHICKEN, CHICKEN.rstrip("/"), f"{SITE}/product/goldfish-cheddar/goldfish-cheddar-family-size-750g/",
    f"{SITE}/fr/product/campbells-condense-crme-de-poulet/", BRAND, f"{SITE}/our-brands/", f"{SITE}/our-brands/soups-and-chilis/",
    f"{SITE}/fr/nos-marques/soupes-et-chilis/soupes-condensees/", f"{SITE}/our-brands/dietary-alternatives/gluten-free/",
    f"{SITE}/all-products/", f"{SITE}/all-products", f"{SITE}/fr/tous-les-produits/",
    f"{SITE}/all-products/?filter-product-brand=273&filter-page=2", f"{SITE}/?s=chicken", f"{SITE}/fr/?s=poulet",
    f"{SITE}/?s=chicken&paged=2", "https://campbellsoup.ca/product/goldfish-cheddar/", "http://www.campbellsoup.ca/all-products/",
])
def test_served_urls_match(url):
    assert campbells.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/fr/", f"{SITE}/about-us/", f"{SITE}/promotions/", f"{SITE}/faqs/", f"{SITE}/news/",
    f"{SITE}/product/", f"{SITE}/product/a/b/c/", f"{SITE}/wp-json/wp/v2/product", f"{SITE}/recipes/",
    "https://campbells.ca/", "https://www.campbells.com/products/", "ftp://www.campbellsoup.ca/all-products/",
])
def test_other_pages_fall_through(url):
    assert not campbells.matches(url)


def test_parse_url_reads_the_sites_own_filter_parameters():
    t = campbells.parse_url(f"{SITE}/all-products/?filter-product-brand=273,271&filter-order=desc&filter-page=3")
    assert (t.kind, t.page, t.order, t.filters) == ("all", 3, "desc", (("product-brand", "273,271"),))
    t = campbells.parse_url(f"{SITE}/all-products/?filter-product-brand=abc&filter-order=sideways")
    assert t.filters == () and t.order == "asc" and len(t.notes) == 2
    t = campbells.parse_url(f"{SITE}/fr/?s=soupe+au+poulet&paged=2")
    assert (t.kind, t.french, t.query, t.page) == ("search", True, "soupe au poulet", 2)


# ------------------------------------------------------------------ product


async def test_product_with_label_ingredients_and_no_price_or_upc():
    session = _Session(page("campbells_product_chicken.html"))
    out = (await run(CHICKEN.rstrip("/"), session))["content"]
    assert session.urls() == [CHICKEN]
    assert out.startswith("# Campbell’s® Condensed Cream of Chicken")
    assert "- **Brand:** Campbell’s® Condensed Soups" in out and "- **Size:** -" in out
    assert "- **UPC:** not given by campbellsoup.ca" in out
    assert "- **Sold here:** none: this is the manufacturer's site and sells nothing" in out and "- **Price:**" not in out
    assert "CHICKEN BROTH (WATER, CHICKEN STOCK), MODIFIED CORN STARCH" in out
    assert "Per 1/2 cup condensed (125 mL) Serving" in out
    assert "| Calories | 110 | - |" in out and "| Fat | 7 g | 9% |" in out and "| Iron | 0.2 mg | 1% |" in out
    assert "| Sodium | 840 mg | 37% |" in out
    assert "| Trans fat | - | 0%" not in out  # see below: the bare 0 is not a percent
    assert "No Sugar Added" in out
    assert "Campbell’s® Cream of Chicken is an incredibly versatile soup" in out


async def test_a_dash_amount_is_missing_and_a_bare_daily_value_is_not_a_percent():
    out = (await run(CHICKEN, _Session(page("campbells_product_chicken.html"))))["content"]
    assert "| Trans fat | - | - |" in out
    assert "without a % sign for Trans Fat 0" in out
    fr = (await run(f"{SITE}/fr/product/campbells-condense-crme-de-poulet/", _Session(page("campbells_product_fr.html"))))["content"]
    assert "| Potassium | 100 mg | - |" in fr and "without a % sign for Potassium 100" in fr
    assert "| Calcium | - | 2% |" in fr and "| Fat | 7 g | 9% |" in fr
    assert "BOUILLON DE POULET (EAU, FOND DE POULET)" in fr  # ingredients from the head data, not the English label


async def test_size_from_the_name_and_the_formats_list():
    out = (await run(f"{SITE}/product/goldfish-cheddar/", _Session(page("campbells_product_goldfish.html"))))["content"]
    assert "- **Size:** 200 g" in out
    assert "200g (this page); 750g: https://www.campbellsoup.ca/product/goldfish-cheddar/goldfish-cheddar-family-size-750g/" in out
    assert "| Vitamin A | - | 0% |" in out  # a nutrient with only a percent keeps it


# ------------------------------------------------------------------ brand pages


async def test_brand_page_lists_every_inline_product_once():
    session = _Session(page("campbells_brand_condensed.html"))
    out = (await run(BRAND, session))["content"]
    assert session.urls() == [BRAND]
    assert out.startswith("# Campbell's: Campbell’s® Condensed Soups")
    assert "Showing rows 1-41 of 41." in out and "**Last page:** there is no next page." in out
    assert "**Store:** none: the manufacturer's site sells nothing" in out
    assert out.count("sells nothing") == 1  # said once, in the Store line
    assert "| 1 | Campbell’s® Condensed Chicken Soup with Fun Shapes Pasta (284 mL) | Campbell’s® Condensed Soups | 284 mL | - | https://" in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns
    assert f"{SITE}/product/campbells-condensed-kids-soup-pokemon/" in out
    assert "| Campbell’s® Condensed 40% Less Salt Cream Of Mushroom | " in out  # <i>, <sup> and &#8217; are not in the name
    assert "Load More" in out


async def test_an_unknown_brand_page_is_a_404_error():
    """The site's answer for https://www.campbellsoup.ca/our-brands/soups-and-chilis/zzqxjv-nope/, recorded
    2026-12-10 (status and the page's title)."""
    url = f"{SITE}/our-brands/soups-and-chilis/zzqxjv-nope/"
    result = await run(url, _Session(recorded("campbells_brand_404.json")))
    assert result == {"error": f"Campbell's has no brand page at {url} (HTTP 404)"}


async def test_brand_index_names_the_brand_pages_that_work_not_the_ones_that_404():
    result = await run(f"{SITE}/our-brands/soups-and-chilis/", _Session(page("campbells_brand_index.html")))
    err = result["error"]
    assert "index of Campbell's brands" in err
    assert f"{SITE}/our-brands/soups-and-chilis/condensed-soups/" in err and f"{SITE}/our-brands/soups-and-chilis/habitant/" in err
    assert "campbells-condensed-soups" not in err  # a tile link inside <main> that answers 404


async def test_a_brands_own_marketing_page_is_rendered_as_a_page_from_its_one_request():
    # /our-brands/snacks/goldfish/ is server-rendered prose with links to recipes: nothing here to list. It is
    # rendered from the page already fetched: handing back None made fetch request it a second time.
    session = _Session(page("campbells_brand_goldfish.html"))
    out = (await run(f"{SITE}/our-brands/snacks/goldfish/", session))["content"]
    assert "Baked Snack Crackers" in out and "Crackers Line-up" in out and len(session.urls()) == 1


# ------------------------------------------------------------------ all products and search


async def test_all_products_reads_the_product_service_and_gives_the_sites_own_next_url():
    session = _Session(recorded("campbells_rest_brand.json"))
    out = (await run(f"{SITE}/all-products/?filter-product-brand=273", session))["content"]
    assert session.urls() == [
        f"{SITE}/wp-json/wp/v2/product?per_page=15&page=1&lang=en&_fields=id,slug,link,title,product-brand,"
        "product-dietary-alternative&order=asc&orderby=title&post_parent=0&product-brand=273"
    ]
    assert "Showing rows 1-15 of 41." in out
    next_url = f"{SITE}/all-products/?filter-product-brand=273&filter-order=asc&filter-page=2"
    assert f"**Next page:** {next_url}" in out
    assert campbells.parse_url(next_url).page == 2 and campbells.parse_url(next_url).filters == (("product-brand", "273"),)
    assert "| 1 | Campbell’s Condensed 40% Less Salt Cream Of Mushroom | Campbell’s® Condensed Soups | - |" in out


async def test_last_page_numbers_continue_and_has_no_next():
    out = (await run(f"{SITE}/all-products/?filter-page=15", _Session(recorded("campbells_rest_last.json"))))["content"]
    assert "Showing rows 211-221 of 221." in out and "**Next page:**" not in out and "**Last page:**" in out
    assert "| 211 | Snyder’s of Hanover® Pretzel Rods (240 g) | Snyder’s of Hanover® | 240 g |" in out


async def test_page_past_the_end_is_an_error():
    session = _Session(recorded("campbells_rest_400.json"))
    result = await run(f"{SITE}/all-products/?filter-page=99", session)
    assert "&page=99&" in session.urls()[0]
    assert "no page 99" in result["error"] and f"{SITE}/all-products/?filter-order=asc&filter-page=1" in result["error"]


async def test_search_is_product_only_and_relevance_ordered():
    session = _Session(recorded("campbells_rest_search.json"))
    out = (await run(f"{SITE}/?s=chicken", session))["content"]
    assert session.urls() == [
        f"{SITE}/wp-json/wp/v2/product?per_page=15&page=1&lang=en&_fields=id,slug,link,title,product-brand,"
        "product-dietary-alternative&search=chicken"
    ]
    assert out.startswith("# Campbell's product search: chicken") and "**Kind:** search" in out
    assert "lists products only" in out and "recipes and articles" in out
    assert "Showing rows 1-15 of 43." in out and f"**Next page:** {SITE}/?s=chicken&paged=2" in out
    assert "| 3 | Campbell’s® Ready to Use Spicy Chicken Broth (900 mL) | Campbell’s® Broths | 900 mL |" in out
    assert campbells.parse_url(f"{SITE}/?s=chicken&paged=2").page == 2


async def test_search_marks_the_rows_it_matched_on_other_text():
    """Page 3 of the search for "chicken", recorded 2026-12-10 from
    https://www.campbellsoup.ca/wp-json/wp/v2/product?per_page=15&page=3&lang=en&_fields=...&search=chicken (the
    request the site's ?s=chicken&paged=3 makes): the service also matches descriptions, and its two Bisto
    gravies name no chicken."""
    session = _Session(recorded("campbells_rest_search_p3.json"))
    out = (await run(f"{SITE}/?s=chicken&paged=3", session))["content"]
    assert "&page=3&" in session.urls()[0] and session.urls()[0].endswith("&search=chicken")
    assert "Showing rows 31-43 of 43." in out and "**Last page:**" in out
    assert out.count("ranks rather than filters") == 1
    marked = [line.split(" | ")[1] for line in out.splitlines() if "none of the query words in the name or brand" in line]
    assert marked == ["Bisto Instant Gravy for Poultry Dishes", "Bisto Savoury Gravy for Poultry 227 g"]


async def test_a_filter_that_matches_nothing_is_an_answer_with_a_note():
    """The product service's answer for filter-product-brand=999999 (no such term), recorded 2026-12-10: 200, an
    empty list and X-WP-Total 0."""
    session = _Session(recorded("campbells_rest_filter_none.json"))
    out = (await run(f"{SITE}/all-products/?filter-product-brand=999999", session))["content"]
    assert "product-brand=999999" in session.urls()[0]
    assert "No rows on this page." in out and "an id that is not a term matches nothing" in out
    assert "No product matches these filters." in out


async def test_server_error_and_challenge_are_reported():  # status-only answers
    assert "HTTP 502" in (await run(CHICKEN, _Session(_resp(502, ""))))["error"]
    assert "challenge" in (await run(CHICKEN, _Session(_resp(403, "", challenge_type="turnstile"))))["error"]


async def test_the_product_service_is_asked_by_the_page_that_calls_it():
    session = _Session(recorded("campbells_rest_search.json"), recorded("campbells_rest_brand.json"))
    await run("https://campbellsoup.ca/?s=chicken#top", session)  # the site serves it on www
    await run(f"{SITE}/all-products/?filter-product-brand=273", session)
    referers = [c.kwargs["headers"]["Referer"] for c in session.request.call_args_list]
    assert referers == [f"{SITE}/?s=chicken", f"{SITE}/all-products/?filter-product-brand=273"]


async def test_french_search_asks_for_french_products():
    session = _Session(recorded("campbells_rest_search_fr.json"))
    out = (await run(f"{SITE}/fr/?s=poulet", session))["content"]
    assert "lang=fr" in session.urls()[0] and "search=poulet" in session.urls()[0]
    assert "Showing rows 1-15 of 50." in out and f"**Next page:** {SITE}/fr/?s=poulet&paged=2" in out
    assert ("| 1 | Bouillon de poulet épicé prêt à utiliser Campbell’s MD (900 mL) | Bouillons CampbellMD | 900 mL | - | "
            f"{SITE}/fr/product/bouillon-de-poulet-epice-pret-a-utiliser-campbells-md-900-ml/ |") in out


async def test_search_with_no_query_is_an_error_not_the_whole_catalogue():
    session = _Session()
    result = await run(f"{SITE}/?s=", session)
    assert "needs a query" in result["error"] and session.urls() == []


# ------------------------------------------------------------------ pacing


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    campbells.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(CHICKEN, _Session(page("campbells_product_chicken.html")), timeout=HANDLER_TIMEOUT)
    second = await run(BRAND, _Session(page("campbells_brand_condensed.html")), timeout=HANDLER_TIMEOUT)
    third = await run(f"{SITE}/?s=chicken", _Session(recorded("campbells_rest_search.json")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    campbells.transport.limiter = slow
    result = await run(CHICKEN, _Session(page("campbells_product_chicken.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]


# ------------------------------------------------------------------ retired product pages, multi-size names


async def test_a_product_the_site_redirects_to_a_brand_page_is_reported_as_having_no_page():
    url = f"{SITE}/product/campbells-chunky-split-pea-with-ham/"
    brand = f"{SITE}/our-brands/soups-and-chilis/campbells-chunky/"
    session = _Session(recorded("campbells_redirect_retired.json"))
    result = await run(url, session)
    assert "has no page at" in result["error"] and brand in result["error"]
    assert "layout may have changed" not in result["error"]
    assert session.urls() == [url]  # the brand page is not fetched and parsed as the product


async def test_a_redirect_to_another_product_url_is_an_error_naming_it():
    # This test used to assert the redirect was followed and the other product rendered under the asked URL:
    # WordPress answers an unknown slug with a 301 to its guess, which must never be read in its place.
    new = f"{SITE}/product/campbells-condensed-cream-of-chicken/"
    session = _Session(recorded("campbells_redirect_misspelled.json"), page("campbells_product_chicken.html"))
    result = await run(f"{SITE}/product/campbells-condensed-cream-of-chick/", session)
    assert new in result["error"] and "content" not in result and len(session.urls()) == 1


@pytest.mark.parametrize(("name", "size"), [  # names as the product service gave them (campbells_rest_*.json)
    ("V8 Original Vegetable Cocktail (1.89 L / 950 mL)", "1.89 L / 950 mL"),
    ("Campbell’s® Chunky® Spicy Chicken Noodle (515 mL)", "515 mL"),
    ("Snyder’s of Hanover® Pretzel Rods (240 g)", "240 g"),
    ("Campbell’s Condensed 40% Less Salt Cream Of Mushroom", None),
    ("Campbell’s® Concentrated 25% Less Sodium Chicken Broth", None),
])
def test_size_keeps_every_size_a_parenthetical_gives(name, size):
    assert campbells.size_from_name(name) == size
