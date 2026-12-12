"""Giant Tiger (www.gianttiger.com): URL matching, product pages, collection and search listings, error paths.

Fixtures tests/fixtures/food/gianttiger_*: real answers. Product pages are trimmed real pages: the page's own
doctype, head opening, title, its ``theme.product`` statements (media members dropped, and on the Hershey's page all
but three stores' stock) and body tags; every kept byte is the page's own. Captured with plain wafer on 2026-12-07:
the Hershey's product page (/products/hersheys-candy-snack-size-bars-1-kg) and three products of a collection's
products.json page. Recorded through fetch on 2026-12-09 (fields and rows dropped, no value changed): the product
pages of Kraft Smooth Peanut Butter (ingredients and allergens in its specifications) and Trophy Peanut Butter Banana
Mix (on sale, one region dearer); the chips-and-popcorn collection's first products.json page (all 32 products) with
Algolia's count for it, and its page 99 (empty) with that count; the Algolia answer for "peanut butter" (112 hits,
32 a page, cut to three); and the search "grocery", which Algolia redirects to the grocery collection (its answer cut
to the redirect, the collection's feed cut to three products, and its count).

Recorded through fetch on 2026-12-10: ``gianttiger_product_storage_bin.html`` (/products/homestyles-collapsible-
storage-bin-11-in-x-11-in-x-11-in, three variants), ``gianttiger_product_404.html`` (/products/zzqx-no-such-product,
answered HTTP 404), and Algolia's answers for "zzqxjvw" (``gianttiger_search_none.json``) and "peanut butter" page 5
(``gianttiger_search_peanut_butter_p5.json``).
"""

import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food._base import MIN_REQUEST_BUDGET, SourceError
from fetchaller.food.sites import gianttiger
from tests.conftest import HANDLER_TIMEOUT
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
# The longest slot of the shipped limiters (site and Algolia), read at import before the fixtures swap them.
_SHIPPED_SLOT = max(lim.min_interval + lim._jitter_max for lim in (gianttiger.limiter, gianttiger.algolia_limiter))
SITE = "https://www.gianttiger.com"
PRODUCT = f"{SITE}/products/hersheys-candy-snack-size-bars-1-kg"
CHIPS = f"{SITE}/collections/chips-and-popcorn"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(gianttiger, "limiter", _fast())
    gianttiger.transport.reset(_fast())
    yield
    gianttiger.transport.reset()


run = runner(gianttiger)


def page(name: str = "gianttiger_product.html"):
    return _resp(200, (FIXTURES / name).read_text())


def feed(name: str):
    return _resp(200, (FIXTURES / name).read_text())


def algolia(name: str) -> dict:
    """A recorded Algolia result (``results[0]``), as ``search_page`` returns it."""
    return json.loads((FIXTURES / name).read_text())["results"][0]


def _count(name: str = "gianttiger_collection_count.json"):
    return AsyncMock(return_value=algolia(name))


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        PRODUCT,
        f"{SITE}/collections/grocery/products/hersheys-candy-snack-size-bars-1-kg",
        f"{SITE}/fr/products/hersheys-candy-snack-size-bars-1-kg",
        f"{SITE}/collections/grocery",
        f"{SITE}/collections/grocery?page=3",
        f"{SITE}/fr/collections/grocery",
        f"{SITE}/search?q=kettle+chips",
        f"{SITE}/search?q=chips&page=2&type=product",
        f"{SITE}/search",
        f"{SITE}/collections/grocery/snacks",
        "https://gianttiger.com/products/x",
    ],
)
def test_served_shapes_match(url):
    assert gianttiger.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/",
        f"{SITE}/collections",
        f"{SITE}/collections/grocery.atom",
        f"{SITE}/collections/grocery/products.json",
        f"{SITE}/products/hersheys-candy-snack-size-bars-1-kg.json",
        f"{SITE}/products/hersheys-candy-snack-size-bars-1-kg.js",
        f"{SITE}/search/suggest.json?q=a",
        f"{SITE}/pages/about-us",
        f"{SITE}/sitemap.xml",
        f"{SITE}/cart",
        "https://example.com/products/x",
        "ftp://www.gianttiger.com/products/x",
    ],
)
def test_other_urls_fall_through(url):
    assert not gianttiger.matches(url)


def test_parse_url_fields():
    t = gianttiger.parse_url(f"{SITE}/search?q=%20kettle%20%20chips&page=3")
    assert (t.kind, t.query, t.page) == ("search", "kettle chips", 3)
    t = gianttiger.parse_url(f"{SITE}/collections/chips-and-popcorn?page=2")
    assert (t.kind, t.handle, t.page, t.french) == ("category", "chips-and-popcorn", 2, False)
    t = gianttiger.parse_url(f"{SITE}/fr/products/x")
    assert (t.kind, t.handle, t.french) == ("product", "x", True)


def test_the_sites_own_p_parameter_is_the_page_and_ignored_parameters_are_named():
    t = gianttiger.parse_url(f"{SITE}/search?q=peanut+butter&p=3")
    assert t.page == 3 and "p=3 is the site's own page parameter and was read as page 3." in t.notes
    assert gianttiger.parse_url(f"{SITE}/search?q=x&p=0").kind == "unserved"
    t = gianttiger.parse_url(f"{SITE}/search?q=chips&sort_by=price-ascending&named_tags=x")
    assert "The URL's named_tags, sort_by parameters (sort or filter) are not applied." in t.notes


@pytest.mark.parametrize("raw", ["0", "-1", "abc", "1.5"])
async def test_bad_page_is_an_error_and_sends_nothing(raw):
    session = _Session()
    result = await run(f"{SITE}/collections/grocery?page={raw}", session)
    assert "not a page number" in result["error"]
    session.request.assert_not_called()


async def test_empty_search_and_tag_filter_paths_are_explicit_errors():
    session = _Session()
    assert "needs a query" in (await run(f"{SITE}/search", session))["error"]
    assert "tag-filtered" in (await run(f"{SITE}/collections/grocery/snacks", session))["error"]
    session.request.assert_not_called()


def test_registered_and_dispatched():
    food_page.load_sites()
    assert food_page.is_grocery(PRODUCT)
    assert food_page.is_grocery(f"{SITE}/search?q=chips")
    assert not food_page.is_grocery(f"{SITE}/pages/about-us")


# ------------------------------------------------------------------ product pages


async def test_product_page_without_a_label():
    session = _Session(page())
    result = await run(PRODUCT, session)
    out = result["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("# Hershey's Candy Snack Size Bars, 962 g")
    assert "- **Brand:** Hershey's" in out
    assert "- **Size:** 962 g" in out
    assert "- **UPC:** -" in out  # Giant Tiger publishes none: a dash, never the SKU
    assert "- **Item number (SKU):** 1294537" in out
    assert "- **Category:** Grocery > Snacks Chips & Candy > Chocolate & Candy" in out
    assert "- **Price:** $17.97 (CAD)" in out and "**Was:**" not in out
    assert "no store selected" in out
    assert "Regional prices: all 9 regions charge the same." in out
    assert "gives no ingredients or Nutrition Facts for this item" in out
    assert "no Nutrition Facts as text" in out and "4 product photo(s)" in out
    assert "Contains 100 pieces" in out
    assert "Grocery Product: Candy" in out


async def test_a_sale_and_regional_prices_that_differ_are_given_beside_the_base_price():
    # Trophy Peanut Butter Banana Mix, 2026-12-09: $13.97, compare-at $14.97; region r0007 charges $14.97.
    out = (await run(f"{SITE}/products/trophy-peanut-butter-banana-mix-850-g",
                     _Session(page("gianttiger_product_trophy.html"))))["content"]
    assert "- **Price:** $13.97 (CAD)\n- **Was:** $14.97" in out
    assert ("Regional prices differ (9 regions, price: regions): $13.97: r0001, r0002, r0003, r0004, r0005, r0006, "
            "r0008, r0009; $14.97: r0007.") in out
    assert "base price shown when no store is chosen" in out


async def test_ingredients_and_allergens_in_the_specifications_are_read_and_not_repeated():
    out = (await run(f"{SITE}/products/kraft-smooth-peanut-butter-1kg-1",
                     _Session(page("gianttiger_product_kraft_pb.html"))))["content"]
    assert "## Ingredients\n\nSelect roasted peanuts, soybean oil" in out
    assert "**Allergens:** Contains: Peanut." in out
    assert "gives no ingredients or Nutrition Facts" not in out and "gives no Nutrition Facts for this item" in out
    spec = out.split("## Specifications")[1]
    assert "Grocery Product: Nut Butter" in spec and "Ingredients" not in spec and "Allergens" not in spec


STORAGE_BIN = f"{SITE}/products/homestyles-collapsible-storage-bin-11-in-x-11-in-x-11-in"


async def test_variants_are_listed_and_the_urls_variant_is_the_one_shown():
    # 2026-12-10: three colours at $5.00 each; Floral (the first) has no stock online, Emoji has one. The page is the
    # same document whatever ?variant= says, so the variant is picked from it.
    out = (await run(STORAGE_BIN, _Session(page("gianttiger_product_storage_bin.html"))))["content"]
    assert ("3 variants (Floral: $5.00 (variant 43428948344893); Emoji: $5.00 (variant 43428948377661); Checkered: "
            "$5.00 (variant 43428948410429)). The variants share one price; the details are the first variant's") in out
    assert "- **Item number (SKU):** 1669220" in out and "Not available to order online (site inventory 0)" in out
    session = _Session(page("gianttiger_product_storage_bin.html"))
    emoji = (await run(f"{STORAGE_BIN}?variant=43428948377661", session))["content"]
    assert session.urls() == [STORAGE_BIN]
    assert "Variant 43428948377661 is shown" in emoji and "- **Item number (SKU):** 1669221" in emoji
    assert "- **Price:** $5.00 (CAD)" in emoji and "Available to order online (site inventory 1)" in emoji


async def test_an_unknown_product_is_a_404_error_not_an_empty_page():
    # 2026-12-10: Giant Tiger answers an unknown handle with its 404 page.
    result = await run(f"{SITE}/products/zzqx-no-such-product", _Session(_resp(404, (FIXTURES / "gianttiger_product_404.html").read_text())))
    assert result == {"error": "Giant Tiger has no product 'zzqx-no-such-product' (HTTP 404)"}


async def test_french_product_url_reads_the_english_page_and_says_so():
    session = _Session(page())
    out = (await run(f"{SITE}/fr/products/hersheys-candy-snack-size-bars-1-kg", session))["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("_French URL")
    assert "French title:** Hershey's Friandise" in out


# ------------------------------------------------------------------ collections


async def test_a_full_collection_page_links_the_next_one_and_quotes_the_index_count(monkeypatch):
    monkeypatch.setattr(gianttiger, "search_page", _count())
    session = _Session(feed("gianttiger_collection_full.json"))
    out = (await run(CHIPS, session))["content"]
    assert session.urls() == [f"{CHIPS}/products.json?limit=32&page=1"]
    # the feed stands in for the collection page: it names that page as Referer
    assert session.request.call_args.kwargs["headers"]["Referer"] == CHIPS
    request = gianttiger.search_page.call_args.args[1]
    assert request["facetFilters"] == [["collections:chips-and-popcorn"]] and request["hitsPerPage"] == 0
    assert "32 rows on this page (the site gives no total)." in out and "counts 772 records" in out
    assert "| 1 | Hawkins Big Boy Cheezies, 3-Pack, 420 g | Hawkins | 420 g | $6.77 |" in out and "| 32 |" in out
    assert f"**Next page:** {CHIPS}?page=2" in out
    assert "Giant Tiger gives no UPC anywhere" in out


async def test_page_beyond_the_end_is_an_error_naming_the_size(monkeypatch):
    monkeypatch.setattr(gianttiger, "search_page", _count("gianttiger_collection_past_end_count.json"))
    result = await run(f"{CHIPS}?page=99", _Session(feed("gianttiger_collection_past_end.json")))
    assert result["error"] == ("Giant Tiger's collection 'chips-and-popcorn' has no page 99 (its search index counts "
                               "772 records, about 25 pages)")


async def test_collection_count_failure_is_disclosed_not_fatal(monkeypatch):
    monkeypatch.setattr(gianttiger, "search_page", AsyncMock(side_effect=SourceError("held after 429")))
    out = (await run(f"{SITE}/collections/x", _Session(feed("gianttiger_collection.json"))))["content"]
    assert "No total" in out and "held after 429" in out
    assert "rows on this page" in out


async def test_french_listings_are_explicit_errors():
    session = _Session()
    for url, needle in ((f"{SITE}/fr/collections/grocery", "/collections/grocery"), (f"{SITE}/fr/search?q=a%20b", "/search?q=a%20b")):
        assert needle in (await run(url, session))["error"]
    session.request.assert_not_called()


# ------------------------------------------------------------------ search


async def test_search_rows_total_next_and_ranking(monkeypatch):
    monkeypatch.setattr(gianttiger, "search_page", AsyncMock(return_value=algolia("gianttiger_search_peanut_butter.json")))
    out = (await run(f"{SITE}/search?q=peanut+butter", _Session()))["content"]
    request = gianttiger.search_page.call_args.args[1]
    assert request == {"indexName": "shopify_products", "query": "peanut butter", "hitsPerPage": 32, "page": 0}
    assert "Showing rows 1-3 of 112." in out
    assert "| 1 | Kraft Smooth Peanut Butter, 1 kg | Kraft | 1 kg | $5.97 |" in out
    assert f"{SITE}/products/kraft-smooth-peanut-butter-1kg-1" in out
    assert "Search ranks rather than filters" in out and "typo tolerance" in out
    assert f"**Next page:** {SITE}/search?q=peanut%20butter&page=2" in out


async def test_a_search_with_no_results_is_a_listing_that_says_so(monkeypatch):
    # Algolia's answer for "zzqxjvw", 2026-12-10: 0 hits on 0 pages.
    monkeypatch.setattr(gianttiger, "search_page", AsyncMock(return_value=algolia("gianttiger_search_none.json")))
    out = (await run(f"{SITE}/search?q=zzqxjvw", _Session()))["content"]
    assert "0 rows on this page of 0 total" in out and "Giant Tiger's catalogue holds nothing matching this query." in out
    assert "**Last page:** there is no next page." in out


async def test_an_empty_page_beyond_a_counted_search_is_an_error(monkeypatch):
    # Algolia's answer for "peanut butter" page 5, 2026-12-10: no hits, beside its count of 112 on 4 pages.
    monkeypatch.setattr(gianttiger, "search_page", AsyncMock(return_value=algolia("gianttiger_search_peanut_butter_p5.json")))
    result = await run(f"{SITE}/search?q=peanut%20butter&page=5", _Session())
    assert gianttiger.search_page.call_args.args[1]["page"] == 4
    assert result == {"error": "Giant Tiger counts 112 results for 'peanut butter' but page 5 is empty (its search has 4 pages)"}


async def test_search_source_error_is_returned_as_an_error(monkeypatch):
    monkeypatch.setattr(gianttiger, "search_page", AsyncMock(side_effect=SourceError("Giant Tiger search is rate limited")))
    result = await run(f"{SITE}/search?q=a", _Session())
    assert result == {"error": "Giant Tiger search is rate limited"}


async def test_search_redirect_to_a_collection_reads_that_collection(monkeypatch):
    redirect, count = algolia("gianttiger_search_grocery_redirect.json"), algolia("gianttiger_collection_grocery_count.json")
    monkeypatch.setattr(gianttiger, "search_page", AsyncMock(side_effect=[redirect, count]))
    session = _Session(feed("gianttiger_collection_grocery.json"))
    out = (await run(f"{SITE}/search?q=grocery", session))["content"]
    assert "redirected 'grocery' to /collections/grocery?no_scroll" in out
    assert "# Giant Tiger collection: grocery" in out and "counts 11353 records" in out
    assert session.urls() == [f"{SITE}/collections/grocery/products.json?limit=32&page=1"]


# ------------------------------------------------------------------ pacing


async def test_each_read_fits_the_default_timeout_at_the_shipped_spacing(monkeypatch):
    """Read back to back, every paced request of a read (the site's and Algolia's) can wait a full slot: a product
    and a collection read must each fit fetch's default 10 s with the request budget left."""
    monkeypatch.setattr(gianttiger, "search_page", _count())
    for url, answer in ((PRODUCT, page()), (CHIPS, feed("gianttiger_collection_full.json"))):
        session = _Session(answer)
        before = gianttiger.search_page.await_count
        assert "content" in await run(url, session, timeout=HANDLER_TIMEOUT)
        paced = session.request.call_count + gianttiger.search_page.await_count - before
        assert paced * _SHIPPED_SLOT + MIN_REQUEST_BUDGET <= HANDLER_TIMEOUT


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    gianttiger.transport.limiter = slow
    result = await run(PRODUCT, _Session(page()), timeout=5)
    assert "allows one request every 30s" in result["error"]
