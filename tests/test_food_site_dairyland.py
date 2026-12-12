"""Dairyland (www.dairyland.ca): URL matching, product pages, category and index pages, search, error paths.

Fixtures tests/fixtures/food/dairyland_*: real pages and answers captured with plain wafer on 2026-12-07.
Products are cut to ``#productContainer`` (cottage: 4% Cottage Cheese, whose Nutrition Facts are an image URL;
6: Dairyland 6%), the category is Cottage Cheese in full, the index is /en/products in full (13 categories), and
``search_milk`` is the first 4 of 12 rows of ``q=milk`` page 1 (192 hits over 16 pages). ``search_p99``
(2026-12-09) is the real answer for ``q=milk`` page 99. Recorded on 2026-12-10: ``search_milk_p2``, the answer for
``q=milk`` page 2 (descriptions cut to 60 characters, as in ``search_milk``); ``search_page``, the search page
cut to its title, its ``siteId`` and its ``args`` block, verbatim, which cut to the same bytes for ``q=milk`` and
``q=zzqxjv`` (the pages differ only in a script outside the cut); and the answer for ``q=zzqxjv``, byte-identical
to ``search_none``.
"""

import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import dairyland
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession, runner
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.dairyland.ca"
COTTAGE = f"{SITE}/en/products/cottage-cheese/4-cottage-cheese"
CATEGORY = f"{SITE}/en/products/cottage-cheese"


_SHIPPED_LIMITER = dairyland.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(dairyland, "limiter", _fast())
    dairyland.transport.reset(_fast())
    dairyland._config.clear()
    yield
    dairyland.transport.reset()
    dairyland._config.clear()


class _Session(FakeSession):
    def calls(self):
        return [(c.args[0], c.args[1], c.kwargs) for c in self.request.call_args_list]


run = runner(dairyland)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> SimpleNamespace:
    return _resp(text=fixture(name))


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    COTTAGE, CATEGORY, CATEGORY + "/", f"{SITE}/en/products", f"{SITE}/en/products/regular-milk/6percent-milk",
    f"{SITE}/fr-ca/produits", f"{SITE}/fr-ca/produits/fromage-cottage/fromage-cottage-4", f"{SITE}/en/search?q=milk",
    f"{SITE}/fr-ca/recherche?q=lait", f"{SITE}/en/search?q=milk&page=2&perpage=50&sort=az", "https://dairyland.ca/en/products",
])
def test_served_urls_match(url):
    assert dairyland.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/en/", f"{SITE}/en/recipes", f"{SITE}/en/recipes/milk-bread", f"{SITE}/en/offers", f"{SITE}/en/faq",
    f"{SITE}/en/products/a/b/c", f"{SITE}/api/LuceneSearch/DoSearch", f"{SITE}/fr-ca/", "https://www.saputo.com/en",
    "ftp://www.dairyland.ca/en/products",
])
def test_other_pages_fall_through(url):
    assert not dairyland.matches(url)


def test_parse_url_search_options():
    t = dairyland.parse_url(f"{SITE}/en/search?q=oat+milk&page=3&perpage=50&sort=AZ&category=x")
    assert (t.kind, t.query, t.page, t.per_page, t.sort) == ("search", "oat milk", 3, 50, "az")
    assert t.notes == ("The URL's category filter is not applied.",)
    t = dairyland.parse_url(f"{SITE}/en/search?q=milk&perpage=7&sort=best")
    assert t.per_page == 12 and t.sort == "score" and len(t.notes) == 2
    assert dairyland.parse_url(f"{SITE}/fr-ca/recherche?q=lait").lang == "fr-ca"


# ------------------------------------------------------------------ product


async def test_product_gives_ingredients_and_says_the_label_is_an_image_not_text():
    session = _Session(page("dairyland_product_cottage.html"))
    out = (await run(COTTAGE, session))["content"]
    assert session.urls() == [COTTAGE]
    assert out.startswith("# 4% Cottage Cheese") and "- **Brand:** Dairyland" in out
    assert "- **Size:** Tub: 500 G" in out and "- **UPC:** not given by dairyland.ca" in out
    assert "- **Sold here:** none: this is the manufacturer's site and sells nothing" in out and "- **Price:**" not in out
    assert "Milk ingredients, Salt, Locust bean gum, Guar gum" in out
    assert "publishes its Nutrition Facts table only as an image" in out
    assert "https://saputo.canto.com/direct/image/2g2r3hqnrl6r53pgso3ltv965n/" in out and "&amp;" not in out
    assert "| Calories |" not in out  # nothing is read from the image
    assert "Dairyland 4% Cottage Cheese is a nutritious and versatile staple" in out
    assert "Available in" not in out.split("## Description")[1]  # the sizes are the size field, not prose


async def test_a_product_in_a_nested_category_is_a_product_by_its_page_not_its_url():
    out = (await run(f"{SITE}/en/products/regular-milk/6percent-milk", _Session(page("dairyland_product_6.html"))))["content"]
    assert out.startswith("# Dairyland 6%") and "- **Size:** Jug: 4L" in out and "Milk, Cream, Vitamin D3." in out


async def test_unknown_page_is_a_404_error():
    result = await run(f"{SITE}/en/products/zzz-nope", _Session(_resp(404, fixture("dairyland_404.html"))))
    assert "no page at" in result["error"] and "HTTP 404" in result["error"]


async def test_server_error_and_challenge_are_reported():  # status-only answers
    assert "HTTP 500" in (await run(COTTAGE, _Session(_resp(500, ""))))["error"]
    assert "challenge" in (await run(COTTAGE, _Session(_resp(403, "", challenge_type="imperva"))))["error"]


# ------------------------------------------------------------------ category and index


async def test_category_lists_every_product_with_its_pack_sizes_and_no_next_page():
    session = _Session(page("dairyland_category_cottage.html"))
    out = (await run(CATEGORY, session))["content"]
    assert session.urls() == [CATEGORY]
    assert out.startswith("# Dairyland: Cottage Cheese") and "Showing rows 1-5 of 5." in out
    assert "**Last page:** there is no next page." in out and "**Store:** none: the manufacturer's site sells nothing" in out
    assert out.count("sells nothing") == 1  # said once, in the Store line
    assert f"| 2 | Light Cottage Cheese | Dairyland | Tub: 500 G, 750 G | - | {CATEGORY}/light-cottage-cheese | - |" in out
    assert "| Dry Curd Fat Free Cottage Cheese | Dairyland | Tub: 600 G |" in out


async def test_a_later_page_of_a_one_page_listing_is_an_error():
    # The live sweep (2026-12-09) rendered ?page=2 as page 1, unmarked: the site draws every row at once
    out = await run(CATEGORY + "?page=2", _Session(page("dairyland_category_cottage.html")))
    assert "no page 2" in out["error"] and f"Page 1: {CATEGORY}" in out["error"]


async def test_index_lists_categories_and_says_they_are_not_products():
    out = (await run(f"{SITE}/en/products", _Session(page("dairyland_index.html"))))["content"]
    assert out.startswith("# Dairyland: Products") and "Showing rows 1-13 of 13." in out
    assert "These rows are product categories, not products." in out
    assert f"{SITE}/en/products/cottage-cheese | product category: open it for its products |" in out
    assert "| 1 | Protein / Ultrafiltered | - | - |" in out


# ------------------------------------------------------------------ search


def _search_answer(name="dairyland_search_milk.json"):
    return _resp(text=fixture(name))


async def test_search_reads_the_pages_own_ids_then_posts_the_sites_own_form():
    session = _Session(page("dairyland_search_page.html"), _search_answer("dairyland_search_milk_p2.json"))
    out = (await run(f"{SITE}/en/search?q=milk&page=2", session))["content"]
    (m1, u1, _), (m2, u2, kw) = session.calls()
    assert (m1, u1) == ("GET", f"{SITE}/en/search?q=milk")
    assert m2 == "POST" and u2.startswith(f"{SITE}/api/LuceneSearch/DoSearch?sc_itemid=%7B112F19C1-")
    assert "sc_site=Dairyland_2019" in u2 and "sc_lang=en" in u2
    body = parse_qs(kw["body"])
    assert body["searchTerm"] == ["milk"] and body["siteId"] == ["{1CD32240-B464-42E0-B8AE-8704AC45D7CA}"]
    assert (body["perPage"], body["page"], body["sortType"]) == (["12"], ["2"], ["score"])
    assert kw["headers"]["Content-Type"].startswith("application/x-www-form-urlencoded")
    assert out.startswith("# Dairyland search: milk") and "**Kind:** search" in out
    assert "Showing rows 13-24 of 192." in out
    assert f"**Next page:** {SITE}/en/search?q=milk&page=3&perpage=12&sort=score" in out
    assert "type: product category" in out and "type: recipe" in out
    assert f"| 14 | Double Luck Milk Pudding | - | - | - | {SITE}/en/recipes/double-luck-milk-pudding | type: recipe |" in out
    assert "products, product categories and recipes or articles" in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns


async def test_the_search_service_is_asked_by_the_search_page():
    session = _Session(page("dairyland_search_page.html"), _search_answer("dairyland_search_milk_p2.json"))
    await run("https://dairyland.ca/en/search?q=milk&page=2", session)
    (_, _, get), (_, _, post) = session.calls()
    assert get["headers"]["Referer"] == "" and post["headers"]["Referer"] == f"{SITE}/en/search?q=milk&page=2"


async def test_second_search_reuses_the_ids_and_fits_a_ten_second_timeout(virtual_clock):
    dairyland.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(f"{SITE}/en/search?q=milk", _Session(page("dairyland_search_page.html"), _search_answer()), timeout=HANDLER_TIMEOUT)
    second_session = _Session(_search_answer("dairyland_search_milk_p2.json"))
    second = await run(f"{SITE}/en/search?q=milk&page=2", second_session, timeout=HANDLER_TIMEOUT)
    third = await run(CATEGORY, _Session(page("dairyland_category_cottage.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert [m for m, *_ in second_session.calls()] == ["POST"]
    assert time.monotonic() - start < 10
    # page 1's "Milk Bread Recipe" starts its name with a zero-width space (U+200B), which is dropped
    assert "| Milk Bread Recipe |" in first["content"] and "​" not in first["content"]
    assert f"{SITE}/en/recipes/milk-bread" in first["content"]


async def test_search_with_no_match_is_an_answer():
    out = (await run(f"{SITE}/en/search?q=zzqxjv", _Session(page("dairyland_search_page.html"),
                                                           _search_answer("dairyland_search_none.json"))))["content"]
    assert "No result matches this query." in out and "No rows on this page." in out and "0 rows on this page of 0 total." in out


async def test_search_page_past_the_end_is_an_error():
    session = _Session(page("dairyland_search_page.html"), _search_answer("dairyland_search_p99.json"))
    result = await run(f"{SITE}/en/search?q=milk&page=99", session)
    assert "no page 99" in result["error"] and "192 results" in result["error"]


async def test_search_service_failure_is_an_error_and_forgets_the_ids():
    session = _Session(page("dairyland_search_page.html"), _resp(500, ""))  # the service's answer is status-only
    assert "HTTP 500" in (await run(f"{SITE}/en/search?q=milk", session))["error"]
    assert dairyland._config == {}


async def test_search_needs_a_query_and_sends_nothing_without_one():
    session = _Session()
    result = await run(f"{SITE}/en/search", session)
    assert "needs a query" in result["error"] and session.urls() == []


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    dairyland.transport.limiter = slow
    result = await run(COTTAGE, _Session(page("dairyland_product_cottage.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]
