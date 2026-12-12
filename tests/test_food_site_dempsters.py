"""Dempster's (dempsters.ca): URL matching, product pages, the range service, search, error paths.

Fixtures tests/fixtures/food/dempsters_*: real answers captured with plain wafer on 2026-12-07. Products are cut to
the JSON-LD and the product block; ``dempsters_rest_p0/p1/p2`` are the three 24-row pages of /rest/products
(52 products, region Ontario: the site's own default, see the module), ``_beyond`` page 9 (clamped, empty);
search fixtures are the Products view alone (bread pages 1-3 of 29, a bagel search, a no-match). Recorded on 2026-12-09: ``_rest_per5`` (items_per_page=5, answered with 12 a page and no
rows), ``_search_bread_past`` (bread page 10, the view with no count and no rows) and ``dempsters_404.json``
(status and the page's title for an unknown product). Recorded on 2026-12-10, whole: ``_rest_zzzz``
(bread_type=zzzz, answered with all 52 products), ``_rest_sort_price`` (sort_by=price, no rows and no total) and
``_rest_bagels`` (bread_type=bagels, 10 products).
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import dempsters
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://dempsters.ca"
PRODUCT = f"{SITE}/products/wheat-grain-bread/dempsters-100-whole-grains-12-grain-bread/600-g"
BAGEL = f"{SITE}/products/dempsters-protein-everything-bagel/pack-of-5"


_SHIPPED_LIMITER = dempsters.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(dempsters, "limiter", _fast())
    dempsters.transport.reset(_fast())
    yield
    dempsters.transport.reset()


run = runner(dempsters)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> _resp:
    return _resp(text=fixture(name))


def recorded(name: str) -> _resp:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


# ---------------------------------------------------------------- matching


@pytest.mark.parametrize("url", [
    PRODUCT, BAGEL, f"{SITE}/products/dinner-salad-rolls-dinner-salad-rolls/dempsters-signature-brioche-style-pull-aparts-rolls",
    f"{SITE}/products", f"{SITE}/products?bread_type=bagels&tags=", f"{SITE}/search-results?term=bread",
    "https://dempsters.ca/products/white-bread", "https://www.dempsters.ca/products",
])
def test_served_urls_match(url):
    assert dempsters.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/recipes", f"{SITE}/recipes/caesar-salad-tortilla-bowl", f"{SITE}/where-to-buy",
    f"{SITE}/rest/products", f"{SITE}/products/a/b/c/d", "https://www.example.com/products/a/b",
])
def test_other_pages_fall_through(url):
    assert not dempsters.matches(url)


def test_parse_url_kinds():
    assert dempsters.parse_url(PRODUCT).kind == "product"
    assert dempsters.parse_url(f"{SITE}/products?page=2").page == 2
    assert dempsters.parse_url(f"{SITE}/search-results?term=bread&page=,1,0").page == 1
    assert dempsters.parse_url(f"{SITE}/search-results?term=bread&page=%2C2%2C0").page == 2
    assert dempsters.parse_url(f"{SITE}/products?utm=x").notes


# ---------------------------------------------------------------- products


async def test_product_with_full_label():
    session = _Session(page("dempsters_product_12grain.html"))
    out = (await run(PRODUCT, session))["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("# Dempster’s® 100% Whole Grains 12 Grain Bread")
    assert "- **Brand:** Dempster’s" in out and "- **Size:** 600 g" in out
    assert "- **UPC:** 068721722342" in out
    assert "- **Sold here:** none: this is the manufacturer's site and sells nothing" in out
    assert "- **Serving size:** Per 2 slices (80 g)" in out and "- **Calories:** 210" in out
    assert "| Saturated fat | 0.5 g | 3% |" in out and "| Trans fat | 0 g | - |" in out
    assert "| Molybdenum | 17.5 µg | 39% |" in out and "| Omega-3 | 0.6 g | - |" in out
    assert "**Allergens:** May contain: Sesame Seeds." in out
    assert "Whole grain whole wheat flour" in out and "## Description" in out
    assert "Sliced Bread, Wheat & Grain Bread" in out


async def test_second_product_reads_its_own_size_and_upc():
    out = (await run(BAGEL, _Session(page("dempsters_product_protein_bagel.html"))))["content"]
    assert "- **Size:** Pack of 5" in out and "- **UPC:** 068721378822" in out and "| Protein |" in out
    assert "- **Serving size:** Per 1 bagel (90 g)" in out


async def test_unknown_product_is_a_404_error():
    url = f"{SITE}/products/wheat-grain-bread/zzqxjv-nope/600-g"
    result = await run(url, _Session(recorded("dempsters_404.json")))
    assert result["error"] == f"Dempster's has no product at {url} (HTTP 404)"


async def test_server_error_and_challenge_are_reported():  # status-only answers
    result = await run(PRODUCT, _Session(_resp(status=500, text="")))
    assert "HTTP 500" in result["error"]
    result = await run(PRODUCT, _Session(_resp(status=403, text="", challenge_type="cloudflare")))
    assert "challenge" in result["error"]


# ---------------------------------------------------------------- range


def rest(name: str) -> _resp:
    return _resp(text=fixture(name), headers={"content-type": "application/json"})


async def test_range_first_page_rows_total_and_next_url():
    session = _Session(rest("dempsters_rest_p0.json"))
    out = (await run(f"{SITE}/products", session))["content"]
    assert session.urls() == [f"{SITE}/rest/products?items_per_page=24&page=0"]
    assert "Showing rows 1-24 of 52" in out and "- **Page:** 1" in out
    assert f"**Next page:** {SITE}/products?items_per_page=24&page=1" in out
    assert "region the site assigned: Ontario" in out
    assert "| 1 | Dempster's® Signature Pull-Aparts Sweet Hawaiian Rolls | Dempster’s | - | - |" in out
    assert "flag: New" in out
    assert f"{SITE}/products/dempsters-protein-everything-bagel/pack-of-5" in out
    assert out.count("\n| ") == 26  # header, rule and 24 rows
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns


async def test_the_range_service_is_asked_by_the_products_page():
    session = _Session(rest("dempsters_rest_p0.json"))
    await run("https://www.dempsters.ca/products/?items_per_page=24&page=0#list", session)
    assert session.urls() == [f"{SITE}/rest/products?items_per_page=24&page=0"]  # the request p0 answered
    assert session.request.call_args.kwargs["headers"]["Referer"] == f"{SITE}/products?items_per_page=24&page=0"


async def test_range_pages_are_every_product_exactly_once_and_the_next_url_is_fetchable():
    out0 = (await run(f"{SITE}/products", _Session(rest("dempsters_rest_p0.json"))))["content"]
    nxt = next(line.split("**Next page:** ")[1] for line in out0.splitlines() if line.startswith("**Next page:**"))
    session = _Session(rest("dempsters_rest_p1.json"))
    out1 = (await run(nxt, session))["content"]
    assert session.urls() == [f"{SITE}/rest/products?items_per_page=24&page=1"]
    nxt2 = next(line.split("**Next page:** ")[1] for line in out1.splitlines() if line.startswith("**Next page:**"))
    session = _Session(rest("dempsters_rest_p2.json"))
    out2 = (await run(nxt2, session))["content"]
    assert "Showing rows 49-52 of 52" in out2 and "**Last page:**" in out2
    links = [x for out in (out0, out1, out2) for x in out.split() if x.startswith(f"{SITE}/products/")]
    assert len(links) == 52 and len(set(links)) == 52


async def test_a_known_filter_is_sent_as_the_site_sends_it_and_applied():
    """The range service's answer for bread_type=bagels, recorded whole on 2026-12-10 from
    https://dempsters.ca/rest/products?bread_type=bagels&tags=&items_per_page=24&page=0 (10 bagels)."""
    session = _Session(rest("dempsters_rest_bagels.json"))
    out = (await run(f"{SITE}/products?bread_type=bagels&tags=", session))["content"]
    assert session.urls() == [f"{SITE}/rest/products?bread_type=bagels&tags=&items_per_page=24&page=0"]
    assert "Showing rows 1-10 of 10." in out and "Filters applied: bread_type=bagels." in out
    assert "**Last page:**" in out and "| 2 | Dempster’s® 12 Grain Bagels | Dempster’s |" in out


async def test_unknown_filter_value_is_an_error_not_the_whole_range():
    # the site ignores bread_type=zzzz and answers all 52 products
    session = _Session(rest("dempsters_rest_zzzz.json"))
    result = await run(f"{SITE}/products?bread_type=zzzz", session)
    assert session.urls() == [f"{SITE}/rest/products?bread_type=zzzz&items_per_page=24&page=0"]
    assert "no bread_type value 'zzzz'" in result["error"] and "Known bread_type values" in result["error"]


async def test_unknown_sort_is_an_error():
    # the site answers sort_by=price with no rows and no total
    session = _Session(rest("dempsters_rest_sort_price.json"))
    result = await run(f"{SITE}/products?sort_by=price", session)
    assert session.urls() == [f"{SITE}/rest/products?sort_by=price&items_per_page=24&page=0"]
    assert "no sort_by 'price'" in result["error"]


async def test_page_past_the_end_is_an_error_not_an_empty_page():
    result = await run(f"{SITE}/products?items_per_page=24&page=9", _Session(rest("dempsters_rest_beyond.json")))
    assert "no page 9" in result["error"] and "3 page(s)" in result["error"]


async def test_items_per_page_the_site_does_not_honour_is_an_error():
    # the site answers items_per_page=5 with 12 a page, no rows and no total
    result = await run(f"{SITE}/products?items_per_page=5", _Session(rest("dempsters_rest_per5.json")))
    assert "answered 12 rows a page for items_per_page=5" in result["error"] and "accepts 6, 12, 18 or 24" in result["error"]


async def test_range_service_error_status():  # a status-only answer
    result = await run(f"{SITE}/products", _Session(_resp(status=500, text="")))
    assert "HTTP 500" in result["error"]


async def test_negative_page_is_rejected():
    result = await run(f"{SITE}/products?page=x", _Session())
    assert "counted from 0" in result["error"]


# ---------------------------------------------------------------- search


async def test_search_first_page_total_rows_and_next_url():
    session = _Session(page("dempsters_search_bread_p1.html"))
    out = (await run(f"{SITE}/search-results?term=bread", session))["content"]
    assert session.urls() == [f"{SITE}/search-results?term=bread"]
    assert "Showing rows 1-12 of 29" in out
    assert "**Next page:** https://dempsters.ca/search-results?term=bread&page=%2C1%2C0" in out
    assert "| 1 | Dempster's® Half Loaf 100% Whole Wheat Bread | Dempster’s | - | - |" in out
    assert "Holsum" in out and "not limited to the range's region" in out


async def test_search_next_url_is_fetchable_and_walks_to_the_last_page():
    session = _Session(page("dempsters_search_bread_p2.html"))
    out = (await run(f"{SITE}/search-results?term=bread&page=%2C1%2C0", session))["content"]
    assert session.urls() == [f"{SITE}/search-results?term=bread&page=,1,0"]
    assert "Showing rows 13-24 of 29" in out and "&page=%2C2%2C0" in out
    session = _Session(page("dempsters_search_bread_p3.html"))
    out = (await run(f"{SITE}/search-results?term=bread&page=%2C2%2C0", session))["content"]
    assert "Showing rows 25-29 of 29" in out and "**Last page:**" in out


async def test_a_one_page_search_has_every_row_and_no_next_page():
    out = (await run(f"{SITE}/search-results?term=bagel", _Session(page("dempsters_search_bagel.html"))))["content"]
    assert "Showing rows 1-11 of 11" in out and "**Last page:**" in out


async def test_search_with_no_match_is_an_answer():
    out = (await run(f"{SITE}/search-results?term=zzqxv", _Session(page("dempsters_search_none.html"))))["content"]
    assert "0 rows on this page of 0 total" in out and "holds no product matching 'zzqxv'" in out


async def test_search_page_past_the_end_is_an_error_that_claims_no_count():
    # the page past the end draws the form and no count: it never said the search matched nothing
    result = await run(f"{SITE}/search-results?term=bread&page=,9,0", _Session(page("dempsters_search_bread_past.html")))
    assert "no page 10" in result["error"] and "0 product" not in result["error"]


async def test_search_without_a_term_is_an_error():
    result = await run(f"{SITE}/search-results", _Session())
    assert "needs a term" in result["error"]


# ---------------------------------------------------------------- pacing


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    dempsters.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(PRODUCT, _Session(page("dempsters_product_12grain.html")), timeout=HANDLER_TIMEOUT)
    second = await run(f"{SITE}/products", _Session(rest("dempsters_rest_p0.json")), timeout=HANDLER_TIMEOUT)
    third = await run(f"{SITE}/search-results?term=bread", _Session(page("dempsters_search_bread_p1.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    dempsters.transport.limiter = slow
    result = await run(PRODUCT, _Session(page("dempsters_product_12grain.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]


def test_rest_fixture_has_every_product_once():
    names = []
    for n in ("p0", "p1", "p2"):
        names += [e["nid"] for e in json.loads(fixture(f"dempsters_rest_{n}.json"))["data"]]
    assert len(names) == 52 == len(set(names))
