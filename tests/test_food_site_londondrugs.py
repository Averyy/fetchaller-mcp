"""London Drugs (www.londondrugs.com): URL matching, product pages, category and search listings paged by the
site's Next server actions, a search the site redirects to a category, action-id refresh and error paths.

Fixtures tests/fixtures/food/londondrugs_*: real answers captured with plain wafer. A page is the page with every
element the reader's answer does not need removed: what is left is its own ``self.__next_f.push`` scripts, whole and
in order (a page whose answer is an error keeps the scripts naming it). A paging action's answer is whole, or cut
to its first three items (``action_category.txt``, ``action_search.txt``, ``action_category_live.txt``: the
result row re-encoded without the other items and facets, the other rows as served). Script chunks are excerpts.
Captured 2026-12-06: the Triscuit product page, /category/snacks/c/656, and the searches for 066721007438 (one
product) and 000000000017 (none). 2026-12-07: the Kettle Chips Honey Dijon product page, Potato Chips (136 products
on 9 pages) with its page 2 action answer, the "kettle chips" search the site redirects to its category, the
"chocolate" search (1129 on 71 pages) with its page 2 action answer, and the chunk excerpts. 2026-12-09:
``robots.txt``; a cold page 2 read with a stale action id (``action_stale.html``, the page's first tag;
``category_live.html``; ``chunk_category_live.js``; ``action_category_live.txt``); ``nogrid.html`` (a content page
under /category/). 2026-12-10: ``product_hardbite.html`` (the page the site's 307 for a wrong slug led to),
``product_madegood.html``, ``action_redirect.txt`` (the search action's answer for "kettle chips" page 2) and
``product_materna.html`` (the page the site's 307 for a wrong slug led to; its "Ingredients" specification is HTML).
No fixture was edited.
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import londondrugs
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession, runner
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.londondrugs.com"
PRODUCT = f"{SITE}/products/kettle-chips-honey-dijon-198g/p/L2111430"
CATEGORY = f"{SITE}/category/potato-chips/c/659"
RSC = {"content-type": "text/x-component"}


def fx(name: str) -> str:
    return (FIXTURES / f"londondrugs_{name}").read_text()


ORIGINAL_ACTIONS = dict(londondrugs._actions)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    londondrugs.transport.reset(_fast())
    londondrugs._categories.clear()
    londondrugs._scanned_chunks.clear()
    londondrugs._actions.update(ORIGINAL_ACTIONS)
    monkeypatch.setattr(londondrugs, "_warm_until", 0.0)
    yield
    londondrugs.transport.reset()


class _Session(FakeSession):
    def calls(self):
        return [(c.args[0], c.args[1]) for c in self.request.call_args_list]

    def kwargs(self, index):
        return self.request.call_args_list[index].kwargs


run = runner(londondrugs)


def page(name):
    return _resp(200, fx(name))


def action(name):
    return _resp(200, fx(name), headers=RSC)


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        PRODUCT,
        f"{SITE}/products/x/p/L2111430/",
        CATEGORY,
        f"{CATEGORY}?page=3",
        f"{SITE}/search?q=chocolate",
        f"{SITE}/search?q=chocolate&page=2",
        f"{SITE}/search",
        "https://londondrugs.com/search?q=a",
    ],
)
def test_served_shapes_match(url):
    assert londondrugs.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/",
        f"{SITE}/flyer",
        f"{SITE}/stores",
        f"{SITE}/our-services",
        f"{SITE}/category/potato-chips",
        f"{SITE}/products/kettle-chips",
        f"{SITE}/sitemap.xml",
        f"{SITE}/_next/static/chunks/x.js",
        "https://pharmacy.londondrugs.com/",
        "https://example.com/products/x/p/L1",
        "ftp://www.londondrugs.com/search?q=a",
    ],
)
def test_other_urls_fall_through(url):
    assert not londondrugs.matches(url)


def test_parse_url_fields():
    t = londondrugs.parse_url(f"{SITE}/search?q=%20kettle%20%20chips&page=3")
    assert (t.kind, t.query, t.page) == ("search", "kettle chips", 3)
    t = londondrugs.parse_url(f"{CATEGORY}?page=2")
    assert (t.kind, t.slug, t.code, t.page) == ("category", "potato-chips", "659", 2)
    t = londondrugs.parse_url(PRODUCT)
    assert (t.kind, t.slug, t.code) == ("product", "kettle-chips-honey-dijon-198g", "L2111430")


@pytest.mark.parametrize("raw", ["0", "abc", "-2"])
async def test_bad_page_sends_nothing(raw):
    session = _Session()
    assert "not a page number" in (await run(f"{CATEGORY}?page={raw}", session))["error"]
    session.request.assert_not_called()


async def test_empty_search_is_an_explicit_error():
    session = _Session()
    assert "needs a query" in (await run(f"{SITE}/search", session))["error"]
    session.request.assert_not_called()


def test_registered_and_dispatched():
    food_page.load_sites()
    assert food_page.is_grocery(PRODUCT) and food_page.is_grocery(f"{SITE}/search?q=a")
    assert not food_page.is_grocery(f"{SITE}/flyer")


# ------------------------------------------------------------------ product pages


async def test_product_with_upc_sale_price_and_no_label():
    session = _Session(page("product.html"))
    out = (await run(PRODUCT, session))["content"]
    assert session.calls() == [("GET", PRODUCT)]
    assert out.startswith("# Kettle Chips Honey Dijon - 198g")
    assert "- **Brand:** KETTLE CHIPS" in out
    assert "- **Size:** 198g" in out
    assert "- **UPC:** 084114902931" in out
    assert "- **Product code:** L2111430" in out
    assert "- **Price:** $3.99 (CAD)" in out and "- **Was:** $4.49" in out
    assert "Buy 2+: $3.50 each." in out
    assert "London Drugs online" in out and "no store selected" in out
    assert "Available online (online stock 3811); fulfilment: DirectShip, InStorePickup" in out
    assert "gives no ingredients or Nutrition Facts for this item" in out
    assert "no Nutrition Facts as text for this item and no ingredient list" in out
    assert "- Item Type: Kettle Chips" in out
    assert "Department: CHIPS" in out
    # the page repeats the name as its description: not printed as one
    assert "## Description" not in out


async def test_an_ingredients_specification_is_the_ingredient_list():
    """2026-12-10, /products/madegood-soft-baked-cookie-bites-chocolate-chip-5-x-24g/p/L0225844 (plain wafer): the
    product's "Ingredients" specification holds its list; it is the Ingredients section, not a specification row."""
    url = f"{SITE}/products/madegood-soft-baked-cookie-bites-chocolate-chip-5-x-24g/p/L0225844"
    out = (await run(url, _Session(page("product_madegood.html"))))["content"]
    assert "## Ingredients\n\nGluten free flour blend* (oat flour*, tapioca flour*, potato starch*)" in out
    assert "- Ingredients:" not in out and "no ingredient list" not in out
    assert "- **Size:** 5x24g" in out and "- **UPC:** 687456283104" in out


async def test_an_ingredients_specification_written_as_html_is_read_as_text():
    """2026-12-10, /products/materna-prenatal-combo-pack-...-2-x-60s/p/L0048394 (plain wafer): the "Ingredients"
    specification is HTML (lines split by <br />, &nbsp; and &amp; in the text). It was printed with its tags."""
    url = f"{SITE}/products/materna-prenatal-combo-pack-multivitamin-and-docosahexaenoic-acid-dha-2-x-60s/p/L0048394"
    out = (await run(url, _Session(page("product_materna.html"))))["content"]
    assert "## Ingredients\n\nVITAMINS\nBeta-Carotene 5400mcg\nVitamin A (vitamin A acetate) 462mcg RAE\n" in out
    assert "Zinc (zinc oxide) 2.4mg\n\nNon-Medicinal Ingredients: BHT, carmine," in out
    assert "Iron (ferrous fumarate) 24mg" in out and "gelatin (bovine & porcine)" in out
    assert "<br" not in out and "&nbsp;" not in out and "&amp;" not in out


async def test_an_ingredients_specification_holding_the_products_flavour_is_not_the_ingredient_list():
    """2026-12-06, /products/christie-triscuit-crackers-cracked-pepper-and-olive-oil-200g/p/L0039078 (plain wafer):
    the "Ingredients" specification holds "Cracked Pepper & Olive Oil", the flavour in the product's name."""
    url = f"{SITE}/products/christie-triscuit-crackers-cracked-pepper-and-olive-oil-200g/p/L0039078"
    out = (await run(url, _Session(page("product_triscuit.html"))))["content"]
    assert "## Ingredients\n" not in out and "no ingredient list" in out
    assert "- Ingredients: Cracked Pepper & Olive Oil" in out
    assert "repeats part of the product's name" in out


async def test_a_listing_name_the_site_sends_html_escaped_is_shown_as_text():
    """2026-12-06, /category/snacks/c/656 page 1 (plain wafer): the feed names "Walkers Fruit &amp; Lemon Biscuits"."""
    out = (await run(f"{SITE}/category/snacks/c/656", _Session(page("category_snacks.html"))))["content"]
    assert "| Walkers Fruit & Lemon Biscuits - 150g |" in out and "&amp;" not in out
    assert f"{SITE}/products/walkers-fruit-and-lemon-biscuits-150g/p/L0256875 |" in out
    assert "Showing rows 1-16 of 911." in out


async def test_unknown_product_is_an_error():
    assert "no product L2111430" in (await run(PRODUCT, _Session(_resp(404, "")))) ["error"]


async def test_redirect_to_the_right_slug_is_followed():
    # the site's own 307 for a wrong slug (2026-12-10; its body, a Next.js error page, is not read), then its page
    right = f"{SITE}/products/hardbite-chips-smoked-paprika-and-garlic-128g/p/L0408125"
    session = _Session(
        _resp(307, "", headers={"location": "/products/hardbite-chips-smoked-paprika-and-garlic-128g/p/L0408125"}),
        page("product_hardbite.html"),
    )
    out = (await run(f"{SITE}/products/wrong/p/L0408125", session))["content"]
    assert out.startswith("# Hardbite Chips - Smoked Paprika & Garlic - 128g")
    assert [c[1] for c in session.calls()][1] == right


async def test_a_redirect_to_the_maintenance_page_is_reported_not_read_as_a_missing_product():
    """2026-12-11 (wafer 0.7.22): the product page answered 307 to /scheduled-maintenance, which was followed and
    read as a page without the product. Status-only answers: the 307 with its target, then an empty 200 standing for
    the maintenance page (not recorded)."""
    maintenance = f"{SITE}/scheduled-maintenance"
    session = _Session(_resp(307, "", headers={"location": maintenance}), _resp(200, ""))
    result = await run(PRODUCT, session)
    assert result["error"] == (
        f"London Drugs redirected {PRODUCT} to {maintenance} (its scheduled-maintenance page), so product L2111430 "
        "could not be read; try again later"
    )
    assert session.calls() == [("GET", PRODUCT)]


def test_a_slug_naming_maintenance_is_still_the_page_asked_for():
    """Pure logic on literal URLs: only the site's ``/scheduled-maintenance`` page is maintenance, so a slug-correcting
    redirect to a product or category whose slug holds the word is followed."""
    product = londondrugs.hop_check("product L1", "product", "L1")
    assert product(f"{SITE}/products/wrong/p/L1", f"{SITE}/products/bike-maintenance-kit/p/L1") is None
    category = londondrugs.hop_check("category 'x'", "category", "1500")
    assert category(f"{SITE}/category/x/c/1500", f"{SITE}/category/car-maintenance/c/1500") is None


def test_a_redirect_to_the_same_code_in_another_case_is_followed():
    """Pure logic on literal URLs: a code typed in lower case and redirected to the site's own spelling is the
    same product, so the hop is followed (every on-site hop was, before redirects were checked)."""
    product = londondrugs.hop_check("product l2111430", "product", "l2111430")
    assert product(f"{SITE}/products/x/p/l2111430", f"{SITE}/products/y/p/L2111430") is None


# ------------------------------------------------------------------ category listings


async def test_category_first_page():
    session = _Session(page("category.html"))
    out = (await run(CATEGORY, session))["content"]
    assert session.calls() == [("GET", CATEGORY)]
    assert out.startswith("# London Drugs category: Potato Chips")
    assert "Showing rows 1-16 of 136." in out
    assert f"**Next page:** {CATEGORY}?page=2" in out
    assert "| 1 | Hardbite Chips - Sweet Ghost Pepper - 128g | HARDBITE | 128g | $3.99 |" in out
    assert "/products/hardbite-chips-sweet-ghost-pepper-128g/p/L0059342" in out
    # "&" is "and" in the site's own slug: its canonical link and its 307 for a wrong slug (2026-12-10)
    assert f"{SITE}/products/hardbite-chips-smoked-paprika-and-garlic-128g/p/L0408125 |" in out
    assert "Listing rows carry no UPC" in out


async def test_category_page_two_uses_the_paging_action_after_the_page():
    session = _Session(page("category.html"), action("action_category.txt"))
    out = (await run(f"{CATEGORY}?page=2", session))["content"]
    assert session.calls() == [("GET", CATEGORY), ("POST", CATEGORY)]
    post = session.kwargs(1)
    assert post["headers"]["Next-Action"] == ORIGINAL_ACTIONS["category"]
    assert json.loads(post["body"]) == ["3396", {"pageSize": "16", "startIndex": "16"}]
    assert "Showing rows 17-19 of 136." in out
    assert "Hardbite Chips - Wasabi Ranch - 128g" in out
    assert f"**Next page:** {CATEGORY}?page=3" in out


async def test_next_page_after_a_read_needs_only_a_warm_post():
    """The category id is remembered from the page read: page 2 is then the action alone (the session is warm)."""
    await run(CATEGORY, _Session(page("category.html")))
    londondrugs.transport.sessions[None] = _Session(action("action_category.txt"))
    out = (await londondrugs.handle(f"{CATEGORY}?page=2", timeout=60))["content"]
    assert [c[0] for c in londondrugs.transport.sessions[None].calls()] == ["POST"]
    assert "Showing rows 17-19 of 136." in out


async def test_cold_next_page_warms_the_session_first_when_the_id_is_known():
    londondrugs._categories["659"] = ("3396", "Potato Chips")
    session = _Session(_resp(200, fx("robots.txt")), action("action_category.txt"))
    out = (await run(f"{CATEGORY}?page=2", session))["content"]
    assert session.calls() == [("GET", f"{SITE}/robots.txt"), ("POST", CATEGORY)]
    assert "London Drugs category: Potato Chips" in out


async def test_page_past_the_end_is_an_error_naming_the_size():
    result = await run(f"{CATEGORY}?page=40", _Session(page("category.html")))
    assert "9 pages (136 products); there is no page 40" in result["error"]


async def test_category_without_a_grid_is_reported_not_rendered_empty():
    # live 2026-12-09: a content page under /category/ (its rows naming the page kept)
    result = await run(f"{SITE}/category/deals-and-events/c/1027", _Session(page("nogrid.html")))
    assert "no product grid" in result["error"]


# ------------------------------------------------------------------ stale action ids


CHUNK_PATH = "static/chunks/app/(catalog-pages)/category/%5Bslug%5D/c/%5BcategoryCode%5D/page-abc-B.js"


STALE_ID = "7f" + "0" * 40  # an id the site does not hold, as after a deployment (set before the live read)


async def test_stale_action_id_is_re_read_from_the_bundle(monkeypatch):
    # live 2026-12-09, page 2 with the category known: robots.txt warms, the stale id's POST answers the page
    # (text/html), the page's grid chunk is read for the current id, and the POST is made again with it
    londondrugs._categories["659"] = ("3396", "Potato Chips")
    monkeypatch.setitem(londondrugs._actions, "category", STALE_ID)
    stale = _resp(200, fx("action_stale.html"), headers={"content-type": "text/html; charset=utf-8"})
    session = _Session(_resp(200, fx("robots.txt")), stale, page("category_live.html"),
                       _resp(200, fx("chunk_category_live.js")), action("action_category_live.txt"))
    out = (await run(f"{CATEGORY}?page=2", session))["content"]
    assert [c[0] for c in session.calls()] == ["GET", "POST", "GET", "GET", "POST"]
    assert session.calls()[3][1].startswith(f"{SITE}/_next/static/chunks/app/(catalog-pages)/category/")
    assert session.kwargs(1)["headers"]["Next-Action"] == STALE_ID
    assert session.kwargs(4)["headers"]["Next-Action"] == londondrugs._actions["category"] == ORIGINAL_ACTIONS["category"]
    # the script is loaded by the page the action runs on, so it names that page as its Referer
    assert session.kwargs(3)["headers"]["Referer"] == CATEGORY
    assert "Showing rows 17-19 of 137." in out


def test_action_ids_are_read_from_the_real_chunk_excerpts():
    assert londondrugs.action_id_from_category_chunk(fx("chunk_category.js")) == ORIGINAL_ACTIONS["category"]
    located = londondrugs.search_action_module(fx("chunk_search_page.js"))
    assert located == ("55553", "Lr")
    assert londondrugs.action_id_from_module(fx("chunk_actions.js"), *located) == ORIGINAL_ACTIONS["search"]
    assert londondrugs.action_id_from_module(fx("chunk_actions.js"), "99999", "Lr") is None
    assert londondrugs.action_id_from_category_chunk("function(){}") is None


# ------------------------------------------------------------------ search


async def test_search_first_page():
    session = _Session(page("search.html"))
    out = (await run(f"{SITE}/search?q=chocolate", session))["content"]
    assert session.calls() == [("GET", f"{SITE}/search?q=chocolate")]
    assert out.startswith("# London Drugs search: chocolate")
    assert "Showing rows 1-16 of 1129." in out
    assert f"**Next page:** {SITE}/search?q=chocolate&page=2" in out
    assert "search order" in out


async def test_search_rows_without_a_query_word_in_the_name_are_marked():
    """2026-12-06, /search?q=066721007438 (plain wafer): a barcode search answers the one product whose name, of
    course, lacks the barcode."""
    out = (await run(f"{SITE}/search?q=066721007438", _Session(page("search_upc.html"))))["content"]
    assert out.count("none of the query words in the name or brand") == 1
    assert "Christie Triscuit Crackers - Cracked Pepper & Olive Oil - 200g" in out
    ok = (await run(f"{SITE}/search?q=chocolate", _Session(page("search.html"))))["content"]
    assert "none of the query words in the name or brand" not in ok


async def test_search_page_two_warms_then_posts_the_search_action():
    session = _Session(_resp(200, fx("robots.txt")), action("action_search.txt"))
    out = (await run(f"{SITE}/search?q=chocolate&page=2", session))["content"]
    assert session.calls() == [("GET", f"{SITE}/robots.txt"), ("POST", f"{SITE}/search?q=chocolate")]
    post = session.kwargs(1)
    assert post["headers"]["Next-Action"] == ORIGINAL_ACTIONS["search"]
    assert json.loads(post["body"]) == ["chocolate", {"q": "chocolate", "pageSize": "16", "startIndex": "16"}]
    assert "Showing rows 17-19 of 1129." in out
    assert "Whittakers Milk Chocolate Almond Gold - 200g" in out
    assert f"**Next page:** {SITE}/search?q=chocolate&page=3" in out


async def test_search_page_two_of_a_redirected_search_is_an_error_naming_the_category():
    session = _Session(_resp(200, fx("robots.txt")), action("action_redirect.txt"))
    result = await run(f"{SITE}/search?q=kettle+chips&page=2", session)
    assert "redirects the search 'kettle chips' to https://www.londondrugs.com/category/kettle-chips/c/1417" in result["error"]


async def test_redirected_search_is_disclosed_and_paged_as_the_category():
    out = (await run(f"{SITE}/search?q=kettle+chips", _Session(page("redirect.html"))))["content"]
    assert "(redirected to category Kettle Chips)" in out
    assert "redirected the search 'kettle chips' to its category 'Kettle Chips'" in out
    assert "/category/kettle-chips/c/1417" in out
    assert "| 1 | Kettle Chips Honey Dijon - 198g | KETTLE CHIPS | 198g | $3.99 | $4.49 |" in out
    assert "Kettle Chips Cheddar - 198g" in out


async def test_zero_results_is_a_result():
    """2026-12-06, /search?q=000000000017 (plain wafer): the site's search page for a query matching nothing."""
    out = (await run(f"{SITE}/search?q=000000000017", _Session(page("search_empty.html"))))["content"]
    assert "0 rows on this page of 0 total" in out and "holds nothing matching" in out


# ------------------------------------------------------------------ transport errors and pacing


async def test_cold_post_challenge_is_reported():
    session = _Session(_resp(200, fx("robots.txt")), _resp(403, "", challenge_type="datadome"))
    result = await run(f"{SITE}/search?q=a&page=2", session)
    assert "answered with datadome challenge" in result["error"]


async def test_with_a_solver_no_request_goes_out_without_it():
    plain = londondrugs.transport.sessions[None] = _Session()
    out = await run(PRODUCT, _Session(page("product.html")), solver=object())
    assert "Kettle" in out["content"] and plain.urls() == []


async def test_429_holds_the_site():
    first = await run(PRODUCT, _Session(_resp(429, "")))
    assert "HTTP 429" in first["error"]
    again = await run(PRODUCT, _Session(page("product.html")))
    assert "on hold" in again["error"]


async def test_server_error_names_its_status():
    assert "HTTP 503" in (await run(PRODUCT, _Session(_resp(503, ""))))["error"]
    assert "HTTP 500" in (await run(f"{SITE}/search?q=a", _Session(_resp(500, ""))))["error"]


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    londondrugs.transport.limiter = shipped_limiter(londondrugs.limiter)
    start = time.monotonic()
    first = await run(PRODUCT, _Session(page("product.html")), timeout=HANDLER_TIMEOUT)
    second = await run(f"{SITE}/search?q=chocolate", _Session(page("search.html")), timeout=HANDLER_TIMEOUT)
    assert "content" in first and "content" in second
    assert time.monotonic() - start < 10


async def test_a_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout():
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    londondrugs.transport.limiter = slow
    result = await run(PRODUCT, _Session(page("product.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]


def test_slugify_matches_the_site_slugs():
    assert londondrugs.slugify("Kettle Chips Honey Dijon - 198g") == "kettle-chips-honey-dijon-198g"



def test_a_page_is_searched_through_at_most_twenty_listing_candidates():
    """Each malformed candidate costs a decode that scans the page; a real page carries one or two."""

    def page_with(malformed: int) -> str:
        grid = json.dumps({"products": "$1", "totalCount": 1, "query": "milk", "pageCount": 1}, separators=(",", ":"))
        payload = "0:[" + '{"products":"$1",' * malformed + "]\n9:" + grid + "\n1:[]\n"
        return "<script>self.__next_f.push([1," + json.dumps(payload) + "])</script>"

    assert londondrugs.read_page_listing(page_with(19)).query == "milk"  # the grid is the 20th candidate
    assert londondrugs.read_page_listing(page_with(20)) is None  # the 21st is never decoded
