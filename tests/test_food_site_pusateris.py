"""Pusateri's (www.pusateris.com): URL matching, product pages, listings, error paths.

Fixtures tests/fixtures/food/pusateris_*: real pages captured with plain wafer. A page is the page with grid cards
past the first few removed, then every element the reader's answer does not need (the session script and the cart
form's CSRF input are never kept): what is left is the site's own text in its order. Captured 2026-12-07: the
products saxon (no ingredients), cheese (ingredients, sold by weight) and oil (a barcode that fails its check
digit); What's New and the "chocolate" search, three cards each; /shop/page/999, which the shop clamps to its last
page (215), three of its cards. 2026-12-09: apples (a produce PLU as its barcode
field), the "zzqxjv" search (nothing) and /shop/page/5?search=peppermint bark (one page of 3 cards). 2026-12-10,
the elements kept verbatim and the rest (and the cart form's CSRF input) removed: ``pusateris_product_turkey.html``
(#product_detail), ``pusateris_category_sushi.html`` (h1, three cards, the pager), ``pusateris_home.html`` (the home
page's <title> and h1s); Gift Boxes (/shop/category/gift-boxes-2221, its one page, every card), cut like the
2026-12-07 pages; ``pusateris_redirect_home.html`` and ``pusateris_redirect_sushi.html`` are the shop's redirect
answers, whole; ``pusateris_category_404.html`` and ``pusateris_product_404.html`` are the <title> of the shop's 404
pages for /shop/category/2204 and /shop/no-such-product-99999999, the URLs their tests read. No fixture was edited.
"""

import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import pusateris
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.pusateris.com"
SAXON = f"{SITE}/shop/saxon-peppermint-bark-300g-84298"
CATEGORY = f"{SITE}/shop/category/market-what-s-new-2235"


_SHIPPED_LIMITER = pusateris.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(pusateris, "limiter", _fast())
    pusateris.transport.reset(_fast())
    yield
    pusateris.transport.reset()


run = runner(pusateris)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> _resp:
    return _resp(text=fixture(name))


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    SAXON, SAXON + "?category=2235", SAXON + "/", f"{SITE}/shop", f"{SITE}/shop/", f"{SITE}/shop/page/2",
    f"{SITE}/shop?search=chocolate", f"{SITE}/shop/page/2?search=chocolate", CATEGORY,
    f"{SITE}/shop/category/2235", f"{CATEGORY}/page/3", f"{CATEGORY}?search=bark",
    "https://pusateris.com/shop/x-1", "http://www.pusateris.com/shop",
])
def test_served_urls_match(url):
    assert pusateris.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/about-us", f"{SITE}/blog", f"{SITE}/shop/cart", f"{SITE}/shop/checkout",
    f"{SITE}/shop/change_pricelist/1", f"{SITE}/shop/category", f"{SITE}/web/login", f"{SITE}/shop/a/b-1",
    "https://www.farmboy.ca/shop/x-1", "ftp://www.pusateris.com/shop",
])
def test_other_pages_fall_through(url):
    assert not pusateris.matches(url)


def test_parse_url_kinds():
    assert pusateris.parse_url(f"{SITE}/shop/page/4?search=wine&order=name+asc") == pusateris.Target(
        "search", "/shop/page/4", "wine", 4, ("The URL's order parameter (sort, filter or page size) is not applied.",))
    assert pusateris.parse_url(f"{CATEGORY}/page/2").page == 2
    assert pusateris.parse_url(f"{SITE}/shop/category/2235").kind == "category"
    t = pusateris.parse_url(f"{SITE}/shop?category=2235")
    assert (t.kind, t.path) == ("category", "/shop/category/2235") and "read as the category page" in t.notes[0]
    assert pusateris.parse_url(f"{SITE}/shop/page/3?category=2235").path == "/shop/category/2235/page/3"
    assert "not a category id" in pusateris.parse_url(f"{SITE}/shop?category=abc").notes[0]
    assert pusateris.parse_url(SAXON + "?category=2235").notes == ()  # the product's own breadcrumb parameter


# ------------------------------------------------------------------ product


async def test_product_without_ingredients_or_nutrition():
    session = _Session(page("pusateris_product_saxon.html"))
    out = (await run(SAXON + "?category=2235", session))["content"]
    assert session.urls() == [SAXON]  # the breadcrumb parameter is not sent
    assert out.startswith("# Saxon Peppermint Bark 300g")
    assert "- **Price:** $21.99 (CAD)" in out and "- **Unit price:** $21.99 / EACH" in out
    assert "$0.00" not in out  # the markup's zero per-100 g figure is not a price
    assert "Pusateri's Fine Foods, 1539 Avenue Road, Toronto" in out
    assert "- **Category:** CONFECTIONARY" in out and "Store Pickup, Local Delivery" in out
    assert "A seasonal tradition that is cool" in out
    assert "Pusateri's gives no ingredients or Nutrition Facts for this item." in out
    # an 11-digit field is a UPC-A stem: the check digit is restored, not guessed
    assert "- **UPC:** 626143262695" in out
    assert "62614326269" in out and "completed as UPC-A" in out


async def test_product_with_ingredients_and_a_weight_price():
    out = (await run(f"{SITE}/shop/cypress-grove-midnight-moon-cheese-0-45lb-32936",
                     _Session(page("pusateris_product_cheese.html"))))["content"]
    assert "## Ingredients\n\nPasteurized Goat's milk, salt, cheese cultures, vegetarian rennet." in out
    assert "Pusateri's gives no Nutrition Facts for this item." in out
    assert "- **Unit price:** $40.99 / LB; $9.04 / 100 g" in out
    assert "23172600000" in out and "- **UPC:**" not in out


async def test_a_price_per_lb_is_never_printed_as_the_price_of_the_piece():
    # live 2026-12-09: "$40.99 ($40.99 / LB · $9.04 / 100 g)" for a 0.45 lb cheese read "Price: $40.99 (CAD)"
    out = (await run(f"{SITE}/shop/cypress-grove-midnight-moon-cheese-0-45lb-32936",
                     _Session(page("pusateris_product_cheese.html"))))["content"]
    assert "- **Price:** $40.99 / lb, about $18.45 for 0.45 lb (CAD)" in out  # 0.45 x 40.99
    assert "- **Price:** $40.99 (CAD)" not in out
    listing = (await run(CATEGORY, _Session(page("pusateris_category_p1.html"))))["content"]
    assert "an item sold by weight shows its price per lb" in listing  # the grid's card has no unit to mark


async def test_a_page_past_a_single_page_listing_is_an_error_not_page_one_relabelled():
    # live 2026-12-09: /shop/page/5?search=peppermint bark answered its one page of 3 cards, with no pager
    url = f"{SITE}/shop/page/5?search=peppermint%20bark"
    result = await run(url, _Session(page("pusateris_search_single_page.html")))
    assert "has no page 5" in result["error"] and "single page" in result["error"]


async def test_short_plu_is_not_a_upc():
    out = (await run(f"{SITE}/shop/apples-fuji-0-5lb-68113", _Session(page("pusateris_product_apples.html"))))["content"]
    assert "- **UPC:**" not in out and "4131 is a produce PLU" in out


async def test_a_12_digit_field_that_fails_the_upc_check_is_completed_as_an_ean13():
    """2026-12-07, /shop/muraglia-ceramic-lobster-coratina-extra-virgin-olive-oil-500ml-83484: the Barcode field
    803392864277 fails the UPC-A check digit; it is an Italian EAN-13 with its check digit dropped."""
    url = f"{SITE}/shop/muraglia-ceramic-lobster-coratina-extra-virgin-olive-oil-500ml-83484"
    out = (await run(url, _Session(page("pusateris_product_oil.html"))))["content"]
    assert "- **UPC:** 8033928642771" in out
    assert "803392864277 (The site gives 803392864277 without its check digit; completed as EAN-13" in out


async def test_a_product_with_no_barcode_line_says_the_shop_gives_none():
    """2026-12-10, /shop/holiday-classic-turkey-package-64796: a catering package, with no "Barcode:" line."""
    url = f"{SITE}/shop/holiday-classic-turkey-package-64796"
    out = (await run(url, _Session(page("pusateris_product_turkey.html"))))["content"]
    assert "- **Barcode field:** the shop gives none for this item" in out and "- **UPC:**" not in out
    assert "- **Price:** $365.00 (CAD)" in out


async def test_unknown_product_is_a_404_error():
    url = f"{SITE}/shop/no-such-product-99999999"  # 2026-12-10: HTTP 404
    result = await run(url, _Session(_resp(404, fixture("pusateris_product_404.html"))))
    assert result == {"error": f"Pusateri's has no product at {url} (HTTP 404)"}


async def test_bare_domain_is_read_from_www():
    session = _Session(page("pusateris_product_saxon.html"))
    await run("https://pusateris.com/shop/saxon-peppermint-bark-300g-84298", session)
    assert session.urls() == [SAXON]


async def test_server_error_and_challenge_are_reported():
    assert "HTTP 502" in (await run(SAXON, _Session(_resp(502, "")))) ["error"]
    assert "challenge" in (await run(SAXON, _Session(_resp(403, "", challenge_type="akamai"))))["error"]


# ------------------------------------------------------------------ listings


async def test_category_listing_rows_and_the_sites_own_next_link():
    session = _Session(page("pusateris_category_p1.html"))
    out = (await run(CATEGORY, session))["content"]
    assert session.urls() == [CATEGORY]
    assert out.startswith("# Pusateri's category: What's New")
    assert "3 rows on this page (the site gives no total)." in out
    assert f"**Next page:** {CATEGORY}/page/2" in out
    assert "| 1 | Saxon Peppermint Bark 300g | - | - | $21.99 | - | - | - | - | " in out
    assert f"{SITE}/shop/saxon-peppermint-bark-300g-84298 | ribbon: New! |" in out  # no ?category= in the link
    assert "no result count" in out and "no barcode" in out


async def test_next_link_of_a_search_keeps_the_search_and_is_fetchable():
    session = _Session(page("pusateris_search_p1.html"))
    out = (await run(f"{SITE}/shop?search=chocolate", session))["content"]
    assert session.urls() == [f"{SITE}/shop?search=chocolate"]
    next_url = f"{SITE}/shop/page/2?search=chocolate"
    assert f"**Next page:** {next_url}" in out
    assert pusateris.parse_url(next_url) == pusateris.Target("search", "/shop/page/2", "chocolate", 2)
    assert "ranks rather than filters" in out and "| none of the query words" not in out


async def test_last_page_gives_the_exact_total():
    """2026-12-10, /shop/category/gift-boxes-2221 (reached by the shop's 301 from /shop/category/2221): its one page
    of 13 cards and no pager, so that page is the last and the count is exact."""
    session = _Session(page("pusateris_category_gift_boxes.html"))
    out = (await run(f"{SITE}/shop/category/gift-boxes-2221", session))["content"]
    assert "Showing rows 1-13 of 13." in out
    assert "**Last page:**" in out and "Next page" not in out


async def test_page_past_the_end_is_an_error_not_the_last_pages_rows():
    result = await run(f"{SITE}/shop/page/999", _Session(page("pusateris_shop_last.html")))
    assert "no page 999" in result["error"] and "clamps" in result["error"] and "page 215" in result["error"]


async def test_search_with_no_match_is_an_answer():
    out = (await run(f"{SITE}/shop?search=zzqxjv", _Session(page("pusateris_search_empty.html"))))["content"]
    assert "holds nothing matching this query" in out and "No rows on this page." in out
    assert "0 rows on this page of 0 total." in out


async def test_a_search_with_no_rows_says_nothing_about_row_prices():
    # review 2026-12-09: the empty search carried the note about how a weighed row's grid price reads
    out = (await run(f"{SITE}/shop?search=zzqxjv", _Session(page("pusateris_search_empty.html"))))["content"]
    assert "holds nothing matching this query" in out and "sold by weight" not in out


async def test_unknown_category_is_a_404_error():
    url = f"{SITE}/shop/category/2204"  # 2026-12-10: HTTP 404, no redirect to a slug
    result = await run(url, _Session(_resp(404, fixture("pusateris_category_404.html"))))
    assert result == {"error": f"Pusateri's has no category at {url} (HTTP 404)"}


async def test_a_category_the_shop_redirects_to_its_home_page_is_an_error():
    """2026-12-10, /shop/category/2218: the shop's own 302 to / (its "Redirecting..." body), then its home page (cut to
    the <title> and h1s). The home page was read and called a listing whose layout may have changed."""
    session = _Session(_resp(302, fixture("pusateris_redirect_home.html"), headers={"location": "/"}),
                       page("pusateris_home.html"))
    result = await run(f"{SITE}/shop/category/2218", session)
    assert "redirected /shop/category/2218 to / (its home page)" in result["error"]
    assert "layout" not in result["error"] and session.urls() == [f"{SITE}/shop/category/2218"]


async def test_a_category_id_the_shop_redirects_to_its_own_slug_is_read_there():
    """2026-12-10, /shop/category/2213: the shop's own 301 to /shop/category/sushi-2213, then that page (cut to its
    h1, three cards and the pager)."""
    session = _Session(_resp(301, fixture("pusateris_redirect_sushi.html"),
                             headers={"location": "/shop/category/sushi-2213"}),
                       page("pusateris_category_sushi.html"))
    out = (await run(f"{SITE}/shop/category/2213", session))["content"]
    assert session.urls() == [f"{SITE}/shop/category/2213", f"{SITE}/shop/category/sushi-2213"]
    assert out.startswith("# Pusateri's category: Sushi")
    assert f"**Next page:** {SITE}/shop/category/sushi-2213/page/2" in out


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    pusateris.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(SAXON, _Session(page("pusateris_product_saxon.html")), timeout=HANDLER_TIMEOUT)
    second = await run(CATEGORY, _Session(page("pusateris_category_p1.html")), timeout=HANDLER_TIMEOUT)
    third = await run(f"{SITE}/shop?search=chocolate", _Session(page("pusateris_search_p1.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout():
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    pusateris.transport.limiter = slow
    result = await run(SAXON, _Session(page("pusateris_product_saxon.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]
