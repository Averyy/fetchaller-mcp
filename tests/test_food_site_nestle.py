"""Nestle Canada (madewithnestle.ca): URL matching, product pages, brand ranges, search, error paths.

Fixtures tests/fixtures/food/nestle_*: real pages captured with plain wafer on 2026-12-07, cut to the blocks the
reader uses (images dropped; searches keep the site's real counts: 1 for the product's UPC, 0 for an unknown UPC).
Recorded on 2026-12-10 and cut the same way, every card and result kept: the KitKat range (81 cards in 7 sections)
and page 1 of the "aero" search (10 of 131); both keep the page's brand menu (div#submenu-Brand), which names
each card's brand. Also 2026-12-10: Nescafé's "80 Degrees" page, cut to its content section, images dropped. Recorded on 2026-12-09 and cut the same way: "aero" pages 14 (the last, 1 row) and 99 (past
the end), the search for "pistachio" (2 help pages), the French site's KitKat range (81 cards) and one of its
products (Daily Values written "% 15", a two-step breadcrumb; its brand menu is div#submenu-Marques), and an
unknown page's 404 (status and title).
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import nestle
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.madewithnestle.ca"
PRODUCT = f"{SITE}/aero/products/scoops-maple-105g.html"
RANGE = f"{SITE}/kit-kat/products.html"
SEARCH = f"{SITE}/search.html?q=aero"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    nestle.transport.reset(_fast())
    yield
    nestle.transport.reset()


run = runner(nestle)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> _resp:
    return _resp(text=fixture(name))


def recorded(name: str) -> _resp:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    PRODUCT, RANGE, SEARCH, f"{SITE}/maggi/maggi-2-minute-noodles-masala.html", f"{SITE}/search.html?q=kit+kat&page=2",
    "https://madewithnestle.ca/aero/products.html", "https://www.faitavecnestle.ca/aero/products.html",
    f"{SITE}/search.html",
])
def test_served_urls_match(url):
    assert nestle.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/home.html", f"{SITE}/aero.html", f"{SITE}/sitemap.xml", f"{SITE}/help/connect-with-nestle-canada.html",
    f"{SITE}/errors/404.html", f"{SITE}/content/dam/nestlecanadaincprogram/aero/x.png", f"{SITE}/aero/products/x",
    "https://www.nestle.ca/aero/products/x.html", "https://www.purina.ca/x/y.html", "ftp://www.madewithnestle.ca/a/b.html",
])
def test_other_pages_fall_through(url):
    assert not nestle.matches(url)


def test_parse_url_kinds():
    t = nestle.parse_url(f"{SITE}/search.html?q=kit+kat&page=3&sort=title&utm=1")
    assert (t.kind, t.query, t.page, t.sort) == ("search", "kit kat", 3, "title")
    assert t.notes == ("The URL's utm parameter(s) are not applied.",)
    assert nestle.parse_url("https://faitavecnestle.ca/a/b.html").host == "www.faitavecnestle.ca"


@pytest.mark.parametrize("url, word", [
    (f"{SITE}/search.html", "needs a query"), (f"{SITE}/search.html?q=a&page=0", "pages count from 1"),
    (f"{SITE}/search.html?q=a&page=x", "not a page number"), (f"{SITE}/search.html?q=a&sort=price", "sort='price'"),
])
async def test_unserved_urls_say_so_without_a_request(url, word):
    session = _Session()
    assert word in (await run(url, session))["error"] and session.request.call_count == 0


# ------------------------------------------------------------------ product


async def test_product_with_a_label():
    session = _Session(page("nestle_product_aero.html"))
    out = (await run(PRODUCT, session))["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("# AERO SCOOPS Maple 105g")
    assert "- **Brand:** AERO" in out and "- **Size:** 105 g" in out
    assert "- **UPC:** 059800754194" in out and "PriceSpider" in out
    assert "none: this is the manufacturer's site and sells nothing" in out
    assert "## Price" not in out and "no price" not in out  # said once, in the Sold here line
    assert "- **Serving size:** Per 8 pieces (40 g)" in out and "- **Serving weight:** 40 g" in out
    assert "- **Calories:** 220" in out and "- **Label complete:** yes" in out
    for row in ("| Fat | 13 g | 17% |", "| ↳ Saturated fat | 8 g | 41% |", "| ↳ Trans fat | 0.1 g | - |",
                "| Carbohydrate | 24 g | - |", "| ↳ Sugars | 22 g | 22% |", "| Iron | 1 mg | 6% |"):
        assert row in out
    assert "↳ marks a row the site indents" in out
    assert "Sugars (sugar, lactose), Modified milk ingredients" in out and "Rainforest Alliance Certified" in out
    assert "Features and benefits" in out and "Perfect For Sharing" in out
    assert "Enjoy the delicious combination" in out
    assert "059800752756" not in out  # the "you might also like" slider's SKU is another product's


async def test_percent_only_rows_and_the_allergen_statement():
    out = (await run(f"{SITE}/boost/boost-original-vanilla.html", _Session(page("nestle_product_boost.html"))))["content"]
    assert "- **Brand:** BOOST Nutritional Drinks" in out and "- **Size:** 237 ml" in out
    assert "- **UPC:** 041679158227" in out
    assert "| Calcium | - | 24% |" in out and "| Biotin | 30 µg | - |" in out and "| Linolenic Acid | 0.24 g | - |" in out
    assert "**Allergens:** Contains milk and soy." in out
    assert "Dimethylpolysiloxane." in out and "Dimethylpolysiloxane. Contains" not in out


# ------------------------------------------------------------------ brand range


async def test_range_lists_every_card_once_with_its_upc():
    session = _Session(page("nestle_range_kitkat.html"))
    out = (await run(RANGE, session))["content"]
    assert session.urls() == [RANGE]
    assert out.startswith("# Nestle Canada: KitKat Products")
    assert "43 rows on this page (the site gives no total)." in out  # 81 cards in 7 sections, 38 of them repeats
    assert "**Last page:** there is no next page." in out
    assert out.count("formula-1-race-car-shaped-bars.html") == 1
    # the brand is the page's own brand menu entry for the card's first path segment (/kit-kat/)
    assert "| 42 | KIT KAT Formula 1 Race Car Shaped Bars | Kit Kat | - | 059800754682 | " \
           "https://www.madewithnestle.ca/kit-kat/formula-1-race-car-shaped-bars.html |" in out
    assert "the manufacturer's site sells nothing" in out


async def test_a_brand_page_with_no_product_listing_is_rendered_as_a_page_from_its_one_request():
    """Nescafé's "Best enjoyed at 80 Degrees", captured 2026-12-10 from
    https://www.madewithnestle.ca/nescafe/80degrees.html (cut to its content section, images dropped): the site
    gives it the brand-range template, and it has no product listing at all."""
    url = f"{SITE}/nescafe/80degrees.html"
    session = _Session(page("nestle_page_80degrees.html"))
    result = await run(url, session)
    assert session.urls() == [url]
    assert result["content"].startswith("# Best enjoyed at 80 Degrees") and "Power your laptop for 398 hours" in result["content"]


# ------------------------------------------------------------------ search


async def test_search_page_one_has_the_count_and_the_next_url():
    session = _Session(page("nestle_search_aero.html"))
    out = (await run(SEARCH, session))["content"]
    assert session.urls() == [SEARCH]
    assert "Showing rows 1-10 of 131." in out
    assert "**Next page:** https://www.madewithnestle.ca/search.html?q=aero&page=2" in out
    assert "| 1 | AERO Milk Chocolate 3-Piece Share Pack | Aero | - | - |" in out
    assert "milk-chocolate-3-piece-share-pack-63g.html" in out
    assert "Search ranks" in out and out.count("sells nothing") == 1  # said once, in the Store line
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns


async def test_a_page_past_the_end_is_an_error_naming_the_page_count():
    result = await run(f"{SEARCH}&page=99", _Session(page("nestle_search_aero_p99.html")))
    assert "131 results" in result["error"] and "14 pages" in result["error"] and "no page 99" in result["error"]


async def test_last_search_page_has_no_next_url():
    out = (await run(f"{SEARCH}&page=14", _Session(page("nestle_search_aero_p14.html"))))["content"]
    assert "**Next page:**" not in out and "Showing rows 131-131 of 131." in out
    assert "| 131 | TURTLES Chocolates & Gifts | - | - | - | https://www.madewithnestle.ca/turtles.html |" in out


async def test_a_upc_search_finds_its_product_and_says_why():
    out = (await run(f"{SITE}/search.html?q=059800754194", _Session(page("nestle_search_upc.html"))))["content"]
    assert "Showing rows 1-1 of 1." in out and "**Last page:**" in out
    assert "scoops-maple-105g.html" in out and "its UPC-A" in out
    assert "query words" not in out  # a UPC is not in the title; that is not a stray match


async def test_a_search_with_no_results_is_empty_not_an_error():
    out = (await run(f"{SITE}/search.html?q=063100000000", _Session(page("nestle_search_none.html"))))["content"]
    assert "0 rows on this page of 0 total" in out and "found nothing" in out


async def test_rows_without_a_query_word_are_marked():
    # "pistachio" finds two help pages, neither of which names it in its title or description
    out = (await run(f"{SITE}/search.html?q=pistachio", _Session(page("nestle_search_pistachio.html"))))["content"]
    assert "Showing rows 1-2 of 2." in out
    assert out.count("none of the query words in the name, brand or description |") == 2
    assert "No row on this page has any of the query words" in out


# ------------------------------------------------------------------ errors and transport


async def test_unknown_page_is_a_404_error():
    result = await run(f"{SITE}/aero/products/zzqxjv-nope.html", _Session(recorded("nestle_404.json")))
    assert "HTTP 404" in result["error"] and "zzqxjv-nope.html" in result["error"]


@pytest.mark.parametrize("url", [PRODUCT, SEARCH])
async def test_server_error_is_reported(url):  # a status-only answer
    assert "HTTP 503" in (await run(url, _Session(_resp(503, ""))))["error"]


async def test_french_site_reads_with_the_same_reader():
    session = _Session(page("nestle_range_kitkat_fr.html"))
    out = (await run("https://www.faitavecnestle.ca/kit-kat/products.html", session))["content"]
    assert session.urls() == ["https://www.faitavecnestle.ca/kit-kat/products.html"]
    assert out.startswith("# Nestle Canada (French site): Produits de KitKat") and "44 rows on this page" in out
    assert ("| 1 | KITKAT Barres Chunky grand format | Kit Kat | - | 059800749152 | "
            "https://www.faitavecnestle.ca/kit-kat/barres-chunky-grand-format.html |") in out


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    nestle.transport.limiter = shipped_limiter(nestle.limiter)
    start = time.monotonic()
    first = await run(PRODUCT, _Session(page("nestle_product_aero.html")), timeout=HANDLER_TIMEOUT)
    second = await run(RANGE, _Session(page("nestle_range_kitkat.html")), timeout=HANDLER_TIMEOUT)
    third = await run(SEARCH, _Session(page("nestle_search_aero.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    nestle.transport.limiter = slow
    session = _Session()
    result = await run(PRODUCT, session, timeout=5)
    assert "allows one request every 30s" in result["error"] and session.request.call_count == 0


@pytest.mark.parametrize("url", [
    f"{SITE}/nescafe/recipes/iced-coffee.html", "https://www.faitavecnestle.ca/nescafe/recettes/cafe-glace.html",
    f"{SITE}/carnation-hot-chocolate/promotions.html", "https://www.faitavecnestle.ca/aide/connect-with-Nestle-Canada.html",
    f"{SITE}/help/contact.html",
])
async def test_recipe_promotion_and_help_pages_are_not_fetched_twice(url):
    session = _Session()
    assert not nestle.matches(url)
    assert await run(url, session) is None and session.request.call_count == 0


FR_CHUNKY = "https://www.faitavecnestle.ca/kit-kat/barres-chunky-grand-format.html"


async def test_a_french_label_reads_its_daily_values_written_percent_first():
    # faitavecnestle.ca writes a Daily Value "% 15": it was kept in the row's name and the column left empty
    out = (await run(FR_CHUNKY, _Session(page("nestle_product_kitkat_chunky_fr.html"))))["content"]
    assert "| Lipides | 11 g | 15% |" in out and "| ↳ Saturés | 7 g | 36% |" in out and "| Fer | 1.25 mg | 7% |" in out
    assert "(% Daily Value" not in out
    assert "- **Serving size:** Pour 1 barre 43 g" in out and "Per Pour" not in out and "- **Label complete:** yes" in out


async def test_a_product_whose_address_has_no_brand_crumb_takes_its_brand_from_the_brand_menu():
    # /kit-kat/<product>.html has a two-step breadcrumb (home, product): the brand was left blank
    out = (await run(FR_CHUNKY, _Session(page("nestle_product_kitkat_chunky_fr.html"))))["content"]
    assert out.startswith("# KITKAT Barres Chunky grand format") and "- **Brand:** Kit Kat" in out
    assert "- **UPC:** 059800749152" in out and "- **Size:** 24 x 85 g" in out
