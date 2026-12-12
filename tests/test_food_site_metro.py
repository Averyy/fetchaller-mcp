"""The Metro family (Metro, Food Basics, Super C): URL matching, the store each session selects, product pages,
aisle and search listings, and the 24 s Cloudflare-driven pacing.

Fixtures tests/fixtures/food/{metro,foodbasics,superc}_*.html: real pages captured with plain wafer on 2026-12-10
through the module itself (each session's first request is the banner's store picker), the page itself pruned to the
elements the reader uses and their own ancestors, every kept tag the page's own and in its order (searches whole,
aisles to a few tiles with the site's real count and pager; scripts, styles and SVGs inside kept elements dropped but
the page's own inline scripts stating its search results; Criteo's per-visit beacon URLs dropped from sponsored
tiles; 404 pages cut to their head and title). superc_*_store98*.html and superc_product_out_of_stock.html are Super C
store 98, read while it was the selected store: it has no online shelf. metro_product_404.html, metro_aisle_404.html,
metro_search_empty_selected_store.html, metro_product_multibuy.html and metro_product_banana_plu.html are Metro 131's.
metro_store_select.json: the site's answers to its own store picker (``POST /stores/my-store/<id>``), 2026-12-10.
"""

import json
import time
from pathlib import Path

import pytest
import wafer

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import metro
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
METRO = "https://www.metro.ca/en/online-grocery"
FB = "https://www.foodbasics.ca"
SC = "https://www.superc.ca/en"
METRO_PRODUCT = f"{METRO}/aisles/pantry/cereals-spreads-syrups/family-cereals/oats-cereal/p/065633134652"
FB_PRODUCT = f"{FB}/aisles/pantry/cereals-spreads-syrups/family-cereals/oats-cereal/p/065633134652"
SC_PRODUCT = f"{SC}/aisles/pantry/cereals-spreads-syrups/family-cereals/multi-grain-cereal/p/065633134157"
AISLE = "aisles/pantry/cereals-spreads-syrups/family-cereals"
SELECTED = json.loads((FIXTURES / "metro_store_select.json").read_text())


@pytest.fixture(autouse=True)
def _fresh():
    for banner in metro.BANNERS.values():
        banner.reset(_fast())
    yield
    for banner in metro.BANNERS.values():
        banner.reset()


def fx(name: str) -> str:
    return (FIXTURES / name).read_text()


def selected(url: str):
    """The site's real answer to its store picker on ``url``'s host."""
    answer = SELECTED[metro.parse_url(url).banner.host]
    return _resp(answer["status"], answer["body"])


async def run(url, *responses, timeout=60, solver=None):
    """Read ``url`` on a fresh session: the store picker's answer comes first, then ``responses``."""
    session = _Session(selected(url), *responses)
    target = metro.parse_url(url)
    target.banner.transport.sessions[solver] = session
    result = await metro.handle(url, timeout=timeout, browser_solver=solver)
    return result, session


def page(name: str):
    return _resp(200, fx(name))


# ---------------------------------------------------------------- matching


@pytest.mark.parametrize("url,kind", [
    (METRO_PRODUCT, "product"),
    (f"{METRO}/{AISLE}", "category"),
    (f"{METRO}/{AISLE}-page-3", "category"),
    (f"{METRO}/search?filter=cheerios", "search"),
    (f"{METRO}/search-page-2?&filter=cheerios", "search"),
    ("https://metro.ca/en/online-grocery/search?filter=milk", "search"),
    (FB_PRODUCT, "product"),
    (f"{FB}/{AISLE}", "category"),
    (f"{FB}/search?filter=cheerios", "search"),
    (SC_PRODUCT, "product"),
    (f"{SC}/{AISLE}-page-2", "category"),
    (f"{SC}/search?filter=cheerios", "search"),
])
def test_served_urls(url, kind):
    assert metro.parse_url(url).kind == kind
    assert metro.matches(url)
    assert food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    "https://www.metro.ca/", "https://www.metro.ca/en", f"{METRO}/flyer", f"{METRO}",
    "https://www.metro.ca/en/find-a-grocery/131", "https://www.metro.ca/en/recipes",
    "https://www.metro.ca/sitemap.xml", "https://www.metro.ca/robots.txt",
    f"{FB}/flyer", f"{FB}/find-a-grocery/100928", f"{FB}/sitemap.xml",
    f"{SC}/recipes", "https://www.superc.ca/en", f"{SC}/sitemap.xml",
    # another host, and a Metro path without its prefix, are not this module's
    "https://www.example.com/aisles/pantry/family-cereals", "https://www.metro.ca/aisles/pantry/cereals",
    "ftp://www.metro.ca/en/online-grocery/search?filter=x",
])
def test_unserved_urls_fall_through(url):
    assert metro.parse_url(url) is None


async def test_unserved_url_is_not_handled():
    assert await metro.handle("https://www.metro.ca/en/flyer", timeout=60) is None
    assert await food_page.get_grocery("https://www.metro.ca/en/flyer", timeout=60) is None


@pytest.mark.parametrize("url", [
    "https://www.metro.ca/epicerie-en-ligne/recherche?filter=lait",
    "https://www.foodbasics.ca/fr/recherche?filter=lait",
    "https://www.superc.ca/recherche?filter=lait",
    "https://www.superc.ca/allees/garde-manger/cereales-tartinades-et-sirops",
])
async def test_french_pages_are_an_error_with_no_request(url):
    result = await food_page.get_grocery(url, timeout=60)
    assert "French pages are not read" in result["error"]
    assert result["site"] == "metro"


@pytest.mark.parametrize("url", [f"{METRO}/aisles", f"{FB}/aisles/", f"{SC}/aisles"])
async def test_aisle_index_is_an_error(url):
    result = await metro.handle(url, timeout=60)
    assert "list of aisles, not products" in result["error"]


async def test_search_without_text_is_an_error():
    result = await metro.handle(f"{METRO}/search", timeout=60)
    assert "no filter=" in result["error"]


# ---------------------------------------------------------------- the store


@pytest.mark.parametrize("url,store,fixture", [
    (METRO_PRODUCT, "131", "metro_product.html"),
    (FB_PRODUCT, "100928", "foodbasics_product.html"),
    (SC_PRODUCT, "634", "superc_product.html"),
])
async def test_a_session_first_selects_the_banners_store_with_the_sites_picker_once(url, store, fixture):
    """The site picks a store from the visitor's IP; each session selects the banner's fixed one first."""
    banner = metro.parse_url(url).banner
    session = _Session(selected(url), page(fixture), page(fixture))
    banner.transport.sessions[None] = session
    assert "content" in await metro.handle(url, timeout=60)
    first = session.request.call_args_list[0]
    assert first.args == ("POST", f"{banner.origin}/stores/my-store/{store}")
    assert first.kwargs["body"] == "userConfirmation=true&lang=en"
    assert session.request.call_args_list[1].args == ("GET", url)
    await metro.handle(url, timeout=60)
    assert [c.args[0] for c in session.request.call_args_list] == ["POST", "GET", "GET"]  # selected once


def test_the_session_the_store_picker_opens_can_hold_a_page():
    """Live 2026-12-09: the picker and the page share a session and whichever sends first builds it. The picker's
    smaller response limit built it, and every page read after it failed with ResponseTooLarge."""
    for banner in metro.BANNERS.values():
        assert banner.picker.sessions is banner.transport.sessions
        assert banner.picker.max_size == banner.transport.max_size


def test_each_banner_selects_its_own_store():
    assert {b.key: b.store_id for b in metro.BANNERS.values()} == {"metro": "131", "foodbasics": "100928",
                                                                    "superc": "634"}


# ---------------------------------------------------------------- product pages


async def test_metro_product_with_sale():
    result, session = await run(METRO_PRODUCT, page("metro_product.html"))
    out = result["content"]
    assert session.urls() == [f"{metro.BANNERS['www.metro.ca'].origin}/stores/my-store/131", METRO_PRODUCT]
    assert out.startswith("# Oats Cereal, Value Pack")
    assert "- **Brand:** Cheerios" in out and "- **Size:** 570 g" in out
    assert "- **UPC:** 065633134652" in out
    assert "- **Price:** $6.99 ea. (CAD)" in out and "- **Was:** $9.29 ea." in out
    assert "- **Unit price:** $1.23 /100g" in out
    # the page's footer names the store the session selected
    assert "- **Store:** Metro Plus De La Rousselière (store 131), the store fetchaller selects for Metro" in out
    assert "On sale until December 30, 2026" in out
    assert "## Ingredients\n\nWhole grain oats, corn starch" in out
    assert "gives no Nutrition Facts as text for this item" in out
    assert "Whole Grains, Excellent Source of Iron, Low FODMAP, Kosher" in out
    assert "- https://product-images.metro.ca/images/hbb/h48/14307690250270.jpg" in out
    assert "A delicious way to start the day" in out  # the description's "&nbsp;" is a space
    assert "- **Aisle:** pantry > cereals, spreads & syrups > family cereals > oats cereal" in out


async def test_food_basics_product_without_sale():
    result, _ = await run(FB_PRODUCT, page("foodbasics_product.html"))
    out = result["content"]
    assert "- **Price:** $6.99 ea. (CAD)" in out
    assert "**Was:**" not in out
    assert "- **Store:** Food Basics - Etobicoke (store 100928), the store fetchaller selects for Food Basics" in out
    assert "## Ingredients" in out


async def test_an_out_of_stock_product_page_is_read_without_its_schema_block():
    """Live 2026-12-10: Super C's page for an item out of stock at the store (98) has no schema.org block (the
    product number, the description), and the reader answered that it had no product record."""
    result, session = await run(SC_PRODUCT, page("superc_product_out_of_stock.html"))
    out = result["content"]
    assert session.urls()[1:] == [SC_PRODUCT]
    assert out.startswith("# Multi Grain Cereal, Value Pack")
    assert "- **UPC:** 065633134157" in out
    assert "- **Price:** $5.99 ea. (CAD)" in out and "- **Was:** $6.99 ea." in out
    assert "- **Availability:** The product you selected is out of stock" in out
    assert "Whole grain oats, whole grain corn" in out
    assert "Multi-Grain Cheerios has 5 whole grains" in out


async def test_photos_alone_never_claim_a_label():
    # Only the item's photos are known, not that one is the label: live 2026-12-09 read "Metro gives a label
    # for this item, but ...", a claim the page does not support.
    result, _ = await run(METRO_PRODUCT, page("metro_product.html"))
    assert result["content"].split("## Nutrition Facts\n\n")[1].split("\n")[0] == (
        "Metro gives no Nutrition Facts as text for this item (a label, where the site shows one, is a product "
        "photo, which fetchaller does not read).")


async def test_allergen_statement_is_read_from_the_ingredients():
    # The page has no allergen field: its statement is the ingredients' closing "Contains: oats".
    result, _ = await run(METRO_PRODUCT, page("metro_product.html"))
    assert "\n**Allergens:** Contains: oats.\n" in result["content"]


async def test_a_multi_buy_product_page_prices_one_unit_and_notes_the_multi_buy():
    """Metro 131, Cheerios Oats Cereal 350 g, 2026-12-10: "2 / $9.00" on sale, "or $6.99 ea." for one alone and
    "$1.29 /100g" (the multi-buy rate: $4.50 for 350 g) in the secondary price block. Price is one unit's, as on every
    other site; the multi-buy and its unit price are a note, never beside one unit's price."""
    url = f"{METRO}/aisles/pantry/cereals-spreads-syrups/family-cereals/oats-cereal/p/065633132818"
    out = (await run(url, page("metro_product_multibuy.html")))[0]["content"]
    assert "- **Price:** $6.99 ea. (CAD)\n" in out and "- **Unit price:** -\n" in out
    assert "**Was:**" not in out
    assert ("- Multi-buy: 2 / $9.00 ($4.50 each; the site's unit price at that rate is $1.29 /100g), on sale until "
            "December 30, 2026\n") in out


async def test_a_produce_page_is_read_with_its_plu_never_as_a_upc():
    """Metro 131, Banana, 2026-12-10: the page's address and product number are the PLU 4011; the price is per average
    banana, with the per-kg and per-lb prices beside it."""
    url = f"{METRO}/aisles/fruits-vegetables/fruits/bananas-plantains/banana/p/4011"
    assert metro.parse_url(url).kind == "product"
    out = (await run(url, page("metro_product_banana_plu.html")))[0]["content"]
    assert out.startswith("# Banana\n") and "- **UPC:**" not in out
    assert "- **Note:** The site's code 4011 is a produce PLU, not a UPC." in out
    assert "- **Price:** $0.41 avg. ea. (CAD)\n" in out and "- **Unit price:** $2.18 /kg, $0.99 /lb.\n" in out
    assert "priced for an average 190 g" in out


async def test_a_product_the_site_does_not_have_is_its_404():
    # 2026-12-10: a Cheerios aisle path with a product number the site does not know
    url = f"{METRO}/aisles/pantry/cereals-spreads-syrups/family-cereals/oats-cereal/p/065633139992"
    result, _ = await run(url, _resp(404, fx("metro_product_404.html")))
    assert result == {"error": f"Metro has no such product: HTTP 404 for {url}"}


# ---------------------------------------------------------------- listings


async def test_metro_search_rows_and_ranking_flags():
    url = f"{METRO}/search?filter=cheerios"
    result, session = await run(url, page("metro_search.html"))
    out = result["content"]
    assert session.urls()[1:] == [url]
    assert out.startswith("# Metro search: cheerios")
    assert "Showing rows 1-18 of 18" in out
    assert "**Next page:**" not in out
    assert "Prices are for Metro Plus De La Rousselière (store 131), the store fetchaller selects for Metro." in out
    assert "Search ranks rather than filters" in out
    assert "| 1 | Oats Cereal, Value Pack | Cheerios | 570 g | $6.99 ea. | $9.29 ea. | $1.23 /100g | 065633134652 |" in out
    assert f"{METRO}/aisles/pantry/cereals-spreads-syrups/family-cereals/oats-cereal/p/065633134652" in out
    # General Mills' "Cookies and Cream Protein Cereal, Cheerios" does carry the word; a row that does not is marked
    assert "lacks some of the query words in the name or brand" not in out
    # a multi-buy row is priced for one unit; the multi-buy and its unit price (at the multi-buy rate) are its note
    row = next(line for line in out.splitlines() if line.startswith("| 3 |"))
    assert "| Oats Cereal | Cheerios | 350 g | $6.99 ea. | - | - | 065633132818 |" in row
    assert "Multi-buy: 2 / $9.00 ($4.50 each; the site's unit price at that rate is $1.29 /100g)" in row


async def test_sponsored_tiles_are_counted_apart():
    # Super C store 634 answered 12 results for "cheerios" and four sponsored tiles among them (2026-12-10)
    url = f"{SC}/search?filter=cheerios"
    result, _ = await run(url, page("superc_search.html"))
    out = result["content"]
    assert "Showing rows 1-12 of 12, plus 4 sponsored placements (not numbered)" in out
    assert "- **Store:** Super C - Pointe-aux-Trembles (store 634), the store fetchaller selects for Super C" in out
    lines = [line for line in out.splitlines() if line.startswith("| ") and "---" not in line][1:]
    sponsored = [line for line in lines if "(Sponsored)" in line]
    assert len(sponsored) == 4 and all(line.startswith("| - |") for line in sponsored)
    assert "Kraft" in sponsored[1]
    # numbering runs on past a sponsored tile: the counted rows are 1-12 whatever sits between them
    assert [line.split(" | ")[0] for line in lines if "(Sponsored)" not in line] == [f"| {n}" for n in range(1, 13)]
    assert "Sponsored tiles are paid placements" in out


@pytest.mark.parametrize("url,fixture", [
    (f"{SC}/{AISLE}", "superc_aisle_store98_empty.html"),
    (f"{SC}/search?filter=cheerios", "superc_search_store98_empty.html"),
])
async def test_an_empty_listing_from_a_store_with_no_online_shelf_is_an_error_naming_it(url, fixture):
    """Live 2026-12-10: Super C store 98 has no online shelf. Its aisle counted 0 products and its "cheerios" search
    drew only sponsored tiles, and both read as an empty shelf."""
    result, _ = await run(url, page(fixture))
    assert "content" not in result
    assert "Super C - Rivière-des-Prairies (store 98)" in result["error"]
    assert "nothing was read" in result["error"]


async def test_aisle_first_page_has_next_url_and_total():
    result, _ = await run(f"{METRO}/{AISLE}", page("metro_aisle_p1.html"))
    out = result["content"]
    assert out.startswith("# Metro aisle: Family Cereals")
    assert "Showing rows 1-4 of 121" in out  # four tiles kept in the fixture, the site's real count
    assert f"**Next page:** {METRO}/{AISLE}-page-2" in out


async def test_food_basics_aisle_next_url_has_no_prefix():
    result, _ = await run(f"{FB}/{AISLE}", page("foodbasics_aisle_p1.html"))
    out = result["content"]
    assert f"**Next page:** {FB}/{AISLE}-page-2" in out
    assert "Showing rows 1-3 of 95" in out


async def test_food_basics_search_next_url_and_facets():
    result, _ = await run(f"{FB}/search?filter=cheerios", page("foodbasics_search.html"))
    assert "Showing rows 1-15 of 15" in result["content"]


def test_facet_filter_is_not_a_text_search():
    target = metro.parse_url(f"{METRO}/search?filter=%3Arelevance%3Abrand%3ACheerios")
    assert target.query is None and target.filter == ":relevance:brand:Cheerios"


async def test_an_empty_search_at_the_selected_store_is_a_stated_zero():
    # https://www.metro.ca/en/online-grocery/search?filter=zzqxjvwk, 2026-12-10, Metro 131 (the store the picker
    # selected, named in the footer): nothing matches
    result, _ = await run(f"{METRO}/search?filter=zzqxjvwk", page("metro_search_empty_selected_store.html"))
    out = result["content"]
    assert "- **Store:** Metro Plus De La Rousselière (store 131), the store fetchaller selects for Metro" in out
    assert "0 rows on this page of 0 total." in out and "Metro reports no results for this search." in out
    assert "No rows on this page." in out


async def test_an_aisle_the_site_does_not_have_is_its_404():
    # 2026-12-10: the site answers an unknown aisle with its 404 page
    url = f"{METRO}/aisles/pantry/zzqx-nothing-here"
    result, _ = await run(url, _resp(404, fx("metro_aisle_404.html")))
    assert result == {"error": f"Metro has no such aisle: HTTP 404 for {url}"}


# ---------------------------------------------------------------- transport, pacing and holds


def test_shipped_pace_clears_the_cloudflare_floor():
    assert metro.PAGE_INTERVAL >= 18.0
    for banner in metro.BANNERS.values():
        banner.reset()
        assert banner.limiter.min_interval == metro.PAGE_INTERVAL
        assert banner.picker_limiter.min_interval == metro.PAGE_INTERVAL
        assert banner.transport.limiter is banner.limiter


async def test_second_consecutive_fetch_fails_fast_naming_the_interval(virtual_clock):
    banner = metro.BANNERS["www.metro.ca"]
    banner.reset(ratelimit.DomainRateLimiter(min_interval=24.0, jitter=(0.0, 0.0)))
    session = _Session(selected(METRO_PRODUCT), page("metro_product.html"))
    banner.transport.sessions[None] = session
    first = await metro.handle(METRO_PRODUCT, timeout=10)
    assert "content" in first  # the store selection and the page: two requests, no wait between them
    started = time.monotonic()
    second = await metro.handle(f"{METRO}/{AISLE}", timeout=10)
    assert time.monotonic() - started < 1.0
    assert "allows one request every 24s" in second["error"]
    assert "Raise the timeout" in second["error"]
    assert "Cloudflare rate limit" in second["error"]
    assert len(session.urls()) == 2


async def test_second_fetch_waits_when_the_timeout_allows(virtual_clock):
    banner = metro.BANNERS["www.foodbasics.ca"]
    banner.reset(ratelimit.DomainRateLimiter(min_interval=1.0, jitter=(0.0, 0.0)))
    session = _Session(selected(FB_PRODUCT), page("foodbasics_product.html"), page("foodbasics_product.html"))
    banner.transport.sessions[None] = session
    assert "content" in await metro.handle(FB_PRODUCT, timeout=10)
    assert "content" in await metro.handle(FB_PRODUCT, timeout=10)
    assert len(session.urls()) == 3


async def test_hosts_are_paced_independently():
    metro.BANNERS["www.metro.ca"].reset(ratelimit.DomainRateLimiter(min_interval=24.0, jitter=(0.0, 0.0)))
    await run(METRO_PRODUCT, page("metro_product.html"))
    result, _ = await run(FB_PRODUCT, page("foodbasics_product.html"))
    assert "content" in result


async def test_wafer_rate_limited_exception_holds_the_host():
    banner = metro.BANNERS["www.superc.ca"]
    session = _Session(selected(SC_PRODUCT), wafer.RateLimited("https://www.superc.ca/en/search", None))
    banner.transport.sessions[None] = session
    result = await metro.handle(f"{SC}/search?filter=milk", timeout=60)
    assert "rate limited" in result["error"] and "held for 5 minutes" in result["error"]
    assert 290 < banner.limiter.remaining_backoff <= 300
    again = await metro.handle(f"{SC}/search?filter=milk", timeout=60)
    assert "on hold after HTTP 429" in again["error"] and len(session.urls()) == 2


async def test_unsolved_challenge_is_an_error_and_holds():
    banner = metro.BANNERS["www.metro.ca"]
    session = _Session(selected(METRO_PRODUCT), wafer.ChallengeDetected("cloudflare", METRO_PRODUCT, 403))
    banner.transport.sessions[None] = session
    result = await metro.handle(METRO_PRODUCT, timeout=60)
    assert "challenge" in result["error"]
    assert banner.limiter.remaining_backoff > 290


async def test_dispatch_through_the_grocery_registry():
    banner = metro.BANNERS["www.metro.ca"]
    banner.transport.sessions[None] = _Session(selected(METRO_PRODUCT), page("metro_product.html"))
    result = await food_page.get_grocery(METRO_PRODUCT, timeout=60)
    assert result["site"] == "metro" and result["content"].startswith("# Oats Cereal")
