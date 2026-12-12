"""Kraft Heinz Canada (kraftheinz.com/en-CA): URL matching, product pages, Algolia-backed brand lists and search.

Fixtures tests/fixtures/food/kraftheinz_*: real answers captured with plain wafer. 2026-12-07: the Deluxe product
page's ``__NEXT_DATA__`` template (images and Contentful bookkeeping dropped). 2026-12-09, cut the same way (hits
keep the fields the reader uses): Nabob's two-size coffee pods page; the
Jet-Puffed read (Algolia's empty answer for its URL slug, the brand page's section data holding its real filter
``brand.key:kraft-jet-puffed``, and the 5 hits for it); an unknown brand (empty answer, then the page's 404);
Classico page 5 (past the end); the search for "cheese", page 2 (40 of 200); and a product URL whose GTIN is not
the page's (404). A 404's body is kept to its title. 2026-12-10, hits cut the same way: Classico's answer (all 35
hits) and the empty answer for the search "zzqxjv".
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import kraftheinz as kh
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.kraftheinz.com/en-CA"
PRODUCT = f"{SITE}/kraft-dinner/products/00068100058338-deluxe-macaroni-cheese-four-cheese"
BRAND = f"{SITE}/classico/products"


@pytest.fixture(autouse=True)
def _fresh():
    kh.transport.reset(_fast())
    kh.algolia.reset(_fast())
    yield
    kh.transport.reset()
    kh.algolia.reset()


class _Session(FakeSession):
    def params(self):
        """The Algolia query parameters of each request."""
        out = []
        for c in self.request.call_args_list:
            body = json.loads(c.kwargs["body"])
            out.append(dict(p.split("=", 1) for p in body["requests"][0]["params"].split("&")))
        return out


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> _resp:
    return _resp(text=fixture(name))


def recorded(name: str) -> _resp:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


async def run(url, site=None, search=None, timeout=60, solver=None):
    kh.transport.sessions[solver] = site or _Session()
    kh.algolia.sessions[solver] = search or _Session()
    return await kh.handle(url, timeout=timeout, browser_solver=solver)


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    PRODUCT, BRAND, f"{BRAND}?page=2", f"{SITE}/search?q=ketchup", f"{SITE}/kraft-jetpuffed/products",
    "https://kraftheinz.com/en-CA/mio/products", "https://www.kraftheinz.com/en-ca/mio/products",
    "https://www.kraftheinz.com/fr-CA/kraft-dinner/produits",
])
def test_served_urls_match(url):
    assert kh.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    "https://www.kraftheinz.com/", "https://www.kraftheinz.com/kraft-dinner/products", f"{SITE}", f"{SITE}/brands",
    f"{SITE}/recipes", f"{SITE}/kraft-dinner", f"{SITE}/kraft-dinner/recipes", f"{SITE}/privacy-policy",
    f"{SITE}/kraft-dinner/products/not-a-gtin", f"{SITE}/a/b/c/d", "https://www.kraftheinz.com/en-US/mio/products",
    "https://www.kraftheinz.com/en-CA/_next/static/x.js", "https://www.kraftheinz.ca/en-CA/mio/products",
])
def test_other_pages_fall_through(url):
    assert not kh.matches(url)


def test_parse_url_kinds():
    t = kh.parse_url(f"{SITE}/search?q=peanut+butter&page=2&x=1")
    assert (t.kind, t.query, t.page, t.notes) == ("search", "peanut butter", 2, ("Parameters other than query, brand and page are not applied.",))
    p = kh.parse_url(PRODUCT)
    assert (p.kind, p.brand, p.gtin, p.slug) == ("product", "kraft-dinner", "00068100058338", "deluxe-macaroni-cheese-four-cheese")
    assert kh.parse_url(f"{BRAND}?brands-prd-products-en-CA%5Bpage%5D=2").notes[0].startswith("The URL's own filter")


@pytest.mark.parametrize("url, word", [
    (f"{SITE}/search", "needs a query"), (f"{SITE}/search?q=a&page=0", "pages count from 1"),
    (f"{BRAND}?page=x", "not a page number"), ("https://www.kraftheinz.com/fr-CA/kraft-dinner/produits", "French"),
    ("https://www.kraftheinz.com/fr-CA/recherche?q=a", "French"),
])
async def test_unserved_urls_say_so_without_a_request(url, word):
    site, search = _Session(), _Session()
    assert word in (await run(url, site, search))["error"]
    assert site.request.call_count == 0 and search.request.call_count == 0


# ------------------------------------------------------------------ product


async def test_product_with_a_label():
    site = _Session(page("kraftheinz_product_deluxe.html"))
    out = (await run(PRODUCT, site))["content"]
    assert site.urls() == [PRODUCT]
    assert out.startswith("# Deluxe Macaroni & Cheese, Four Cheese")
    assert "- **Brand:** KRAFT DINNER" in out and "- **Size:** 400 g" in out
    assert "- **UPC:** 068100058338" in out and "- **GTIN-14:** 00068100058338" in out
    assert "none: this is the manufacturer's site and sells nothing" in out
    assert "## Price" not in out and "no price" not in out  # said once, in the Sold here line
    assert "- **Serving size:** 1/3 box (132 g)" in out and "- **Serving weight:** 132 g" in out
    assert "- **Calories:** 430" in out and "- **Label complete:** yes" in out
    for row in ("| Fat | 13 g | - |", "| ↳ Saturated fat | 4 g | - |", "| ↳ Trans fat | 0.3 g | - |",
                "| Carbohydrate | 63 g | - |", "| ↳ Sugars | 3 g | - |", "| Sodium | 930 mg | 36% |",
                "| ↳ Fibre | 2 g | - |", "| Saturated + Trans fat | 4.3 g | - |", "| Iron | 3.5 mg | - |"):
        assert row in out
    assert "PASTA (WHEAT), CHEESE SAUCE" in out and "**Allergens:** Contains: Wheat, Milk." in out
    assert "Works as a meal, side dish, or in a recipe" in out and "Ready in 8-10 minutes" in out
    assert "- **Category:** Mac & Cheese" in out


async def test_other_sizes_are_listed_and_the_url_gtin_picks_the_sku():
    url = f"{SITE}/nabob/products/00060200001382-100-colombian-coffee-100-compostable-pods"
    out = (await run(url, _Session(page("kraftheinz_product_nabob.html"))))["content"]
    assert out.startswith("# 100% Colombian Coffee 100% Compostable Pods")
    assert "- **Size:** 117 g" in out and "- **UPC:** 060200001382" in out
    assert "- **Other sizes:** 292 g (UPC 060200010018)" in out


async def test_a_url_whose_gtin_is_not_the_pages_is_a_404_error():
    # the Deluxe page's slug under another GTIN: the site answers 404, not the Deluxe page
    other = f"{SITE}/kraft-dinner/products/00068100058345-deluxe-macaroni-cheese-four-cheese"
    result = await run(other, _Session(recorded("kraftheinz_404_product.json")))
    assert "HTTP 404" in result["error"] and "content" not in result


@pytest.mark.parametrize("brand", ['x" OR brand.key:"y', "x OR brand.key:y", "a b"])
async def test_a_brand_parameter_that_is_not_a_brand_key_is_an_error_without_a_request(brand):
    from urllib.parse import quote
    search = _Session()
    result = await run(f"{SITE}/search?query=sauce&brand={quote(brand)}", search=search)
    assert "brand" in result["error"] and search.request.call_count == 0


async def test_a_nutrient_the_grouping_rules_omit_is_still_shown():
    out = (await run(PRODUCT, _Session(page("kraftheinz_product_deluxe.html"))))["content"]
    assert "Saturated + Trans fat" in out  # SATFAT is in the data, not in the label's grouping rules


async def test_fibre_sits_where_the_grouping_rules_put_it():
    # the page's data names fibre F_NUTRSRV1_DIFCA and its grouping rules F_NUTRSRV1_FIBTSW: one row, under carbohydrate
    out = (await run(PRODUCT, _Session(page("kraftheinz_product_deluxe.html"))))["content"]
    assert out.count("Fibre |") == 1
    assert out.index("| Carbohydrate |") < out.index("| ↳ Fibre |") < out.index("| ↳ Sugars |") < out.index("| Sodium |")


# ------------------------------------------------------------------ brand list


async def test_brand_list_reads_algolia_with_the_brand_filter():
    search = _Session(page("kraftheinz_algolia_brand.json"))
    out = (await run(BRAND, search=search))["content"]
    assert search.urls()[0].startswith("https://vfj5klrezp-dsn.algolia.net/1/indexes/*/queries?")
    assert search.params()[0]["filters"] == "brand.key%3Aclassico" and search.params()[0]["hitsPerPage"] == "40"
    assert search.params()[0]["page"] == "0"
    assert out.startswith("# Kraft Heinz Canada brand:") and "Showing rows 1-35 of 35." in out
    assert "| 1 | " in out and "https://www.kraftheinz.com/en-CA/classico/products/" in out
    assert "the manufacturer's site sells nothing" in out and "no pack size" in out
    assert out.count("sells nothing") == 1  # said once, in the Store line


async def test_brand_list_upc_is_the_gtin_without_its_leading_zeros():
    hits = json.loads(fixture("kraftheinz_algolia_brand.json"))["results"][0]["hits"]
    out = (await run(BRAND, search=_Session(page("kraftheinz_algolia_brand.json"))))["content"]
    assert f"| {hits[0]['gtins'][0][2:]} |" in out


async def test_a_page_past_the_end_is_an_error_naming_the_page_count():
    search = _Session(page("kraftheinz_algolia_classico_p5.json"))
    result = await run(f"{BRAND}?page=5", search=search)
    assert search.params()[0]["page"] == "4"
    assert "35 products" in result["error"] and "1 pages" in result["error"] and "no page 5" in result["error"]


async def test_brand_slug_that_is_not_the_filter_key_is_read_from_its_page():
    search = _Session(page("kraftheinz_algolia_zero_jetpuffed.json"), page("kraftheinz_algolia_jetpuffed.json"))
    site = _Session(page("kraftheinz_brand_page_jetpuffed.html"))
    out = (await run(f"{SITE}/kraft-jetpuffed/products", site, search))["content"]
    assert [p["filters"] for p in search.params()] == ["brand.key%3Akraft-jetpuffed", "brand.key%3Akraft-jet-puffed"]
    assert site.urls() == [f"{SITE}/kraft-jetpuffed/products"]
    assert out.startswith("# Kraft Heinz Canada brand: Jet-Puffed") and "Showing rows 1-5 of 5." in out
    assert "| 2 | Marshmallow Creme | Kraft Jet Puffed | - | 600699361422 |" in out


async def test_unknown_brand_is_an_error_not_an_empty_list():
    site, search = _Session(recorded("kraftheinz_404_brand.json")), _Session(page("kraftheinz_algolia_zero_unknown.json"))
    result = await run(f"{SITE}/zzqxjv/products", site, search)
    assert "no brand page" in result["error"] and "not an empty one" in result["error"]
    assert site.urls() == [f"{SITE}/zzqxjv/products"]


async def test_search_http_error_is_reported():  # a status-only answer
    assert "HTTP 403" in (await run(BRAND, search=_Session(_resp(403, ""))))["error"]


# ------------------------------------------------------------------ search


async def test_search_page_two_sends_the_query_numbers_on_and_marks_rows_without_a_query_word():
    search = _Session(page("kraftheinz_algolia_cheese_p2.json"))
    out = (await run(f"{SITE}/search?q=cheese&page=2", search=search))["content"]
    assert search.params()[0]["query"] == "cheese" and search.params()[0]["page"] == "1"
    assert "filters" not in search.params()[0]
    assert out.startswith("# Kraft Heinz Canada search: cheese") and "Showing rows 41-80 of 200." in out
    assert "**Next page:** https://www.kraftheinz.com/en-CA/search?query=cheese&page=3" in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns
    # the one hit whose name and brand lack the word ("Cheesecake" is not "cheese")
    marked = [line for line in out.splitlines() if "none of the query words in the name or brand" in line]
    assert len(marked) == 1 and "No Bake Real Cheesecake Dessert Kit" in marked[0] and "Search ranks" in out


async def test_a_search_with_no_hits_is_empty_not_an_error():
    """Algolia's answer for the site's search "zzqxjv", recorded 2026-12-10 (hits cut to the fields the reader
    uses, as everywhere here): no hits, nbHits 0."""
    search = _Session(page("kraftheinz_algolia_search_none.json"))
    out = (await run(f"{SITE}/search?query=zzqxjv", search=search))["content"]
    assert search.params()[0]["query"] == "zzqxjv"
    assert "0 rows on this page of 0 total" in out and "found nothing for this query" in out


# ------------------------------------------------------------------ transport


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    kh.transport.limiter = shipped_limiter(kh.limiter)
    kh.algolia.limiter = shipped_limiter(kh.algolia_limiter)
    start = time.monotonic()
    first = await run(PRODUCT, _Session(page("kraftheinz_product_deluxe.html")), timeout=HANDLER_TIMEOUT)
    second = await run(BRAND, search=_Session(page("kraftheinz_algolia_brand.json")), timeout=HANDLER_TIMEOUT)
    third = await run(f"{SITE}/search?q=cheese&page=2", search=_Session(page("kraftheinz_algolia_cheese_p2.json")),
                      timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    kh.transport.limiter = slow
    site = _Session()
    result = await run(PRODUCT, site, timeout=5)
    assert "allows one request every 30s" in result["error"] and site.request.call_count == 0


def test_the_sites_own_query_parameter_is_read_and_a_brand_scopes_it():
    t = kh.parse_url(f"{SITE}/search?query=sauce&brand=gattuso&page=2")
    assert (t.kind, t.query, t.brand, t.page, t.notes) == ("search", "sauce", "gattuso", 2, ())
