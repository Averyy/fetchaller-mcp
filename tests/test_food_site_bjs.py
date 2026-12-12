"""BJ's Wholesale Club (www.bjs.com): product pages, category and search listings.

Fixtures tests/fixtures/food/bjs_* are real answers, trimmed. bjs_pdp_*.html are product pages read through the
browser solver, cut to their ``__CSR_DATA__`` script, whose JSON keeps the site's bytes with only the members the
reader does not read deleted (``pdp_404`` is the 404 page's, cut the same way); bjs_price_* are api.bjs.com's club
price call, the rest Constructor (ac.cnstrc.com) search and browse answers with the fields the listing reads.
Captured 2026-12-07: search_nonsense, browse_unknown; 2026-12-09: pdp_oatly, range_oatly; 2026-12-10: the rest, with
club 0211 (Northborough, MA, beside BJ's head office in Marlborough) where a club is named. ``pdp_akamai_challenge``
is the interstitial www.bjs.com answered a plain read with, whole. Recorded 2026-12-10 (round 8, cut the same way):
pdp_chicken and range_chicken (Wellsley Farms chicken breasts, read with no club), pdp_chicken_club and
price_chicken_0211 (the same page read with ?clubId=0211), pdp_fritolay and range_fritolay (the Frito-Lay variety
pack), browse_meat_size5 (/category/grocery/meat/?pageSize=5), browse_wellsley_snacks_p99 (page 99 of
grocery>snacks>wellsley-farms-snacks) and price_cheerios_0211_cpr_chlge (api.bjs.com's answer to the Cheerios club
0211 price call from a session that had read no page), whole.
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import wafer

from fetchaller.food import page as food_page
from fetchaller.food.sites import _http, bjs
from fetchaller.food.sites.bjs import parse_url
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"
CHEERIOS = "https://www.bjs.com/product/general-mills-cheerios-407-oz/3000000000000178759/"
GOLDFISH = "https://www.bjs.com/product/pepperidge-farm-goldfish-cheddar-crackers-snack-packs-30-ct15-oz/3000000000000308551/"
CHICKEN = "https://www.bjs.com/product/wellsley-farms-boneless-skinless-chicken-breasts-45-65-lbs/3000000000000300065/"
FRITOLAY = "https://www.bjs.com/product/frito-lay-variety-pack-of-snacks-and-chips-classic-mix-50-ct1-oz/3000000000003847261/"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"bjs_{name}.json").read_text())


def page_html(name: str) -> str:
    """A recorded product page, as the site served it (cut)."""
    return (FIXTURES / f"bjs_{name}.html").read_text()


def _resp(status=200, text="", challenge_type=None):
    return SimpleNamespace(status_code=status, text=text, challenge_type=challenge_type)


def _json_resp(name: str):
    return _resp(200, json.dumps(fixture(name)))


def _page(name: str):
    return _resp(200, page_html(name))


class _Session:
    """A fake wafer session for both transports; ``get`` records each URL asked, ``solvers`` the session's solver."""

    def __init__(self, *responses):
        self.get = AsyncMock(side_effect=list(responses))
        self.solvers: list = []

    async def request(self, method, url, **kwargs):
        return await self.get(url, **kwargs)


async def _handle(url, session, solver=object(), timeout=60):
    def pick(s):
        session.solvers.append(s)
        return session

    with patch.object(bjs._SITE, "_session", pick), patch.object(bjs._CONSTRUCTOR, "_session", pick):
        return await bjs.handle(url, timeout=timeout, browser_solver=solver)


@pytest.fixture(autouse=True)
def _reset(request, monkeypatch):
    if not any(w in request.node.name for w in ("consecutive", "429")):  # these run the real limiter
        monkeypatch.setattr(_http, "wait_for_slot", AsyncMock())
    for limiter in (bjs.ratelimit.bjs_site_limiter, bjs.ratelimit.bjs_constructor_limiter):
        limiter._backoff_until = 0.0
        limiter._last_time = 0.0
    bjs._SITE.reset()
    bjs._CONSTRUCTOR.reset()
    yield


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize(
    "url,kind",
    [
        (CHEERIOS, "product"),
        ("https://bjs.com/product/x/282071/", "product"),  # an older short id
        ("https://www.bjs.com/search/cheerios", "search"),
        ("https://www.bjs.com/search/oat%20milk?page=2", "search"),
        ("https://www.bjs.com/category/grocery/snacks/", "category"),
        ("https://www.bjs.com/category/patio-and-garden/garden-and-landscaping/3000000000000262011", "category"),
        ("https://www.bjs.com/cg/grocery/snacks/", "unserved"),
    ],
)
def test_served_urls(url, kind):
    target = parse_url(url)
    assert target is not None and target.kind == kind


@pytest.mark.parametrize(
    "url",
    [
        "https://www.bjs.com/",
        "https://www.bjs.com/membership/club/",
        "https://www.bjs.com/product/no-id/",
        "https://www.bjs.com/category/",
        "https://www.bjs.com/sitemap.xml",
        "https://www.bjs.com/robots.txt",
        "https://www.example.com/product/x/3000000000000178759/",
    ],
)
def test_other_pages_fall_through(url):
    assert parse_url(url) is None and not food_page.is_grocery(url)


def test_registered_with_the_grocery_registry():
    assert food_page.is_grocery(CHEERIOS) and any(site.name == "bjs" for site in food_page.SITES)


def test_category_group_id_drops_a_numeric_tail_and_club_and_paging_are_validated():
    assert parse_url("https://www.bjs.com/category/a/b/3000000000000262011").group_id == "a>b"
    assert parse_url("https://www.bjs.com/category/grocery/snacks/").group_id == "grocery>snacks"
    assert parse_url(f"{CHEERIOS}?clubId=0211").club == "0211"
    for bad in ("clubId=211", "clubId=abcd", "page=0", "pageSize=101", "page=x"):
        assert parse_url(f"https://www.bjs.com/search/a?{bad}").problem


async def test_a_cg_menu_page_is_an_explicit_error_not_a_shell():
    result = await _handle("https://www.bjs.com/cg/grocery/snacks/", _Session())
    assert "menu landing page" in result["error"] and "/category/" in result["error"]


def test_collection_deals_and_brands_urls():
    target = parse_url("https://www.bjs.com/search/?facet=collection_id%3Agrocery-deals&rmp=no&clubId=0211")
    assert target.kind == "collection" and target.group_id == "grocery-deals" and target.club == "0211"
    assert parse_url("https://www.bjs.com/search?facet=brand:x").kind == "unserved"
    assert parse_url("https://www.bjs.com/deals/").kind == "unserved"
    assert parse_url("https://www.bjs.com/brands/kellogg/").kind == "unserved"


async def test_deals_page_is_an_explicit_error():
    out = await _handle("https://www.bjs.com/deals/", _Session())
    assert "deals or brands page" in out["error"]


# ------------------------------------------------------------------ product pages


async def test_product_with_upc_ingredients_and_the_range_across_clubs():
    session = _Session(_page("pdp_cheerios"), _json_resp("range_cheerios"))
    out = (await _handle(CHEERIOS, session))["content"]
    assert session.get.await_args_list[1].args[0].startswith("https://ac.cnstrc.com/search/3000000000000178759?")
    assert out.startswith("# General Mills Cheerios, 40.7 oz.")
    for fragment in (
        "- **Brand:** General Mills", "- **Size:** 40.7 oz.", "- **UPC:** 016000435094", "- **Item:** P_28292",
        "Category:** Grocery > Breakfast > Cereal, Oatmeal & Breakfast Bars", "- **Serving size:** 1 Cup",
        "Whole Grain Oats, Corn Starch, Sugar, Salt", "- **Gluten-Free:** Yes", "## Summary",
        # no club: the range across clubs, and the page's standard price, its highest, in a note
        "- **Price:** $5.79-$9.29 (USD)", "- **Store:** no club selected: the lowest-highest price across BJ's clubs",
        "the page's standard price is $9.29, the highest club price", "add ?clubId=<4 digits>",
    ):
        assert fragment in out
    # the page's unit price is its standard price's, not the range's
    assert "- **Unit price:** -" in out and "unit price, $0.23/oz, is at its standard price" in out
    assert "## Nutrition Facts\n\nBJ's gives no Nutrition Facts for this item." in out
    assert "## Nutrition note" in out and "filled client-side" in out


async def test_a_club_price_names_the_club_read_in_the_same_session():
    session = _Session(_page("pdp_cheerios"), _json_resp("price_cheerios_0211"))
    out = (await _handle(CHEERIOS + "?clubId=0211", session))["content"]
    assert "- **Price:** $9.29 (USD)" in out and "- **Unit price:** $0.23/oz" in out
    assert "- **Store:** Northborough (club 0211)" in out and "no club selected" not in out
    urls = [call.args[0] for call in session.get.await_args_list]
    assert urls == [
        CHEERIOS,
        "https://api.bjs.com/digital/live/api/v1.0/product/price/10201?productId=3000000000000178759&pageName=PDP&clubId=0211",
    ]
    page, price = session.get.await_args_list
    # the page is a typed address; the price call is cross-origin and carries only the site's origin
    assert page.kwargs["headers"]["Referer"] == "" and price.kwargs["headers"]["Referer"] == "https://www.bjs.com/"


async def test_one_price_at_every_club_is_not_called_a_price_clubs_differ_on():
    # Oatly Barista 6 pk., live 2026-12-09: Constructor's lowest and highest club price are both $16.99
    oatly = "https://www.bjs.com/product/oatly-oatmilk-barista-edition-oatmilk-cartons-6-pk32-fl-oz/3000000000006170319/"
    session = _Session(_page("pdp_oatly"), _json_resp("range_oatly"))
    out = (await _handle(oatly, session))["content"]
    assert "- **Price:** $16.99 (USD)" in out and "- **Unit price:** $0.09/fl oz" in out
    assert "- **Store:** no club selected: the one price every BJ's club charges" in out
    assert "clubs price differently" not in out


async def test_a_truncated_ingredient_attribute_is_completed_from_the_description_and_gives_allergens():
    out = bjs.render_product_page(parse_url(GOLDFISH), GOLDFISH, page_html("pdp_goldfish"))
    assert "Baking Soda. Contains: Wheat, Milk." in out
    assert "**Allergens:** Wheat, Milk" in out
    assert "- **UPC:** 014100046134" in out and "- **Price:** $14.99 (USD)" in out


async def test_a_404_is_a_miss_and_an_unknown_club_is_an_error():
    miss = await _handle("https://www.bjs.com/product/x/3000000000099999999/",
                         _Session(_resp(404, (FIXTURES / "bjs_pdp_404.html").read_text())))
    assert "no product page" in miss["error"] and "HTTP 404" in miss["error"]
    # club 9999 (2026-12-10): api.bjs.com answers 200 with the item and no in-club price
    bad = await _handle(CHEERIOS + "?clubId=9999", _Session(_page("pdp_cheerios"), _json_resp("price_cheerios_9999")))
    assert "content" not in bad and "no price for club 9999" in bad["error"]


async def test_a_challenge_without_a_solver_says_the_solver_is_needed():
    challenged = _resp(200, (FIXTURES / "bjs_pdp_akamai_challenge.html").read_text(), challenge_type="akamai")
    plain = await _handle(CHEERIOS, _Session(challenged), solver=None)
    assert "need the server's browser solver, which is not available" in plain["error"]


async def test_a_cpr_chlge_429_goes_to_the_solver_and_holds_nothing():
    # api.bjs.com, 2026-12-10: the club 0211 price call from a session that had read no page answered HTTP 429
    # {"cpr_chlge":"true",...}, Akamai's challenge, which wafer >= 0.8.0 flags as "akamai". Through the solver the
    # same call answers the club's price (bjs_price_cheerios_0211, recorded through the page's session).
    solver = object()
    refused = _resp(429, (FIXTURES / "bjs_price_cheerios_0211_cpr_chlge.json").read_text(), challenge_type="akamai")
    session = _Session(_page("pdp_cheerios"), refused, _json_resp("price_cheerios_0211"))
    out = (await _handle(CHEERIOS + "?clubId=0211", session, solver=solver))["content"]
    assert "- **Price:** $9.29 (USD)" in out and "Northborough (club 0211)" in out
    assert session.solvers == [None, None, solver]  # page plain, price plain, price again through the solver
    assert bjs.ratelimit.bjs_site_limiter.remaining_backoff == 0


async def test_a_weighed_item_is_priced_per_lb_and_a_zero_standard_price_is_none():
    # Wellsley Farms chicken breasts, 4.5-6.5 lbs. (2026-12-10): BJ's sells it by the pound (productUOM LB), so
    # Constructor's $2.19-$2.69 and club 0211's $2.19 are prices per lb, and the page's standard price is 0. They were
    # shown as package prices (a 5 lb pack for $2.19) beside "the page's standard price is $0.00".
    out = (await _handle(CHICKEN, _Session(_page("pdp_chicken"), _json_resp("range_chicken"))))["content"]
    assert "- **Price:** $2.19-$2.69/lb (USD)" in out and "$0.00" not in out
    assert "Sold by weight: BJ's prices it per lb" in out
    club = (await _handle(CHICKEN + "?clubId=0211", _Session(_page("pdp_chicken_club"),
                                                               _json_resp("price_chicken_0211"))))["content"]
    assert "- **Price:** $2.19/lb (USD)" in club and "$0.00" not in club and "Northborough (club 0211)" in club


async def test_a_contains_sentence_in_the_ingredients_is_the_allergen_statement():
    # Frito-Lay variety pack (2026-12-10): the description's ingredient list says "CONTAINS MILK INGREDIENTS." after
    # three of its six bags; with no "Contains:" at its end the page showed no allergen statement at all
    out = (await _handle(FRITOLAY, _Session(_page("pdp_fritolay"), _json_resp("range_fritolay"))))["content"]
    assert "- **UPC:** 028400697187" in out
    assert "**Allergens:** Contains: MILK INGREDIENTS" in out


async def test_a_429_holds_the_host():
    result = await _handle(CHEERIOS, _Session(wafer.RateLimited(CHEERIOS, retry_after=30)))
    assert "rate limited" in result["error"]
    again = await _handle(CHEERIOS, _Session())
    assert "on hold" in again["error"]


# ------------------------------------------------------------------ listings


async def test_search_without_a_club_shows_price_ranges_and_marks_the_semantic_fill():
    session = _Session(_json_resp("search_cheerios"))
    out = (await _handle("https://www.bjs.com/search/cheerios", session, solver=None))["content"]
    assert session.get.await_args.args[0].startswith("https://ac.cnstrc.com/search/cheerios?key=key_")
    # Constructor is cross-site: the browser sends only the page's origin
    assert session.get.await_args.kwargs["headers"]["Referer"] == "https://www.bjs.com/"
    assert out.startswith('# BJ\'s search: "cheerios"')
    assert "Showing rows 1-20 of 20." in out and "**Last page:** there is no next page." in out
    assert "5 of the 20 rows here match the query words" in out
    assert out.count("Not a keyword match") == 15
    assert "$5.79-$9.29" in out and "Coupon: $1.00 OFF\\|$4.00 off 2" in out
    assert "https://www.bjs.com/product/general-mills-cheerios-407-oz/3000000000000178759/" in out
    # the rows are each item's range across clubs, not BJ's standard price
    assert "- **Store:** no club selected: each row's price is its lowest-highest across BJ's clubs" in out
    assert "standard price" not in out


async def test_a_search_with_no_keyword_match_says_the_rows_are_guesses():
    out = (await _handle("https://www.bjs.com/search/zzqxkwvb", _Session(_json_resp("search_nonsense"))))["content"]
    assert "No row matches 'zzqxkwvb' by keyword" in out and out.count("Not a keyword match") == 5


async def test_a_club_search_requests_the_clubs_fields_and_shows_its_prices():
    session = _Session(_json_resp("search_cheerios_club"))
    out = (await _handle("https://www.bjs.com/search/cheerios?clubId=0211", session))["content"]
    url = session.get.await_args.args[0]
    assert "fmt_options%5Bhidden_fields%5D=prices.0211" in url and "inventory.0211" in url
    assert "- **Store:** club 0211 (named by the URL's clubId; BJ's listing service gives no club names" in out
    first = next(line for line in out.splitlines() if line.startswith("| 1 |"))
    assert "| $9.29 |" in first and "| Available |" in first


async def test_an_unknown_club_on_a_listing_is_an_error_not_unpriced_rows():
    out = await _handle("https://www.bjs.com/search/cheerios?clubId=9999", _Session(_json_resp("search_cheerios_club_9999")))
    assert "content" not in out and "no price for club 9999 on any" in out["error"]


async def test_category_page_numbers_rows_links_the_next_page_and_shows_a_sale():
    url = "https://www.bjs.com/category/grocery/snacks/?clubId=0211&page=3&pageSize=40"
    session = _Session(_json_resp("browse_snacks_p3"))
    out = (await _handle(url, session))["content"]
    asked = session.get.await_args.args[0]
    assert asked.startswith("https://ac.cnstrc.com/browse/group_id/grocery%3Esnacks?")
    assert "page=3" in asked and "num_results_per_page=40" in asked
    assert out.startswith("# BJ's: grocery > snacks")
    assert "Showing rows 81-120 of 762." in out
    assert "**Next page:** https://www.bjs.com/category/grocery/snacks/?page=4&clubId=0211" in out
    jerky = next(line for line in out.splitlines() if line.startswith("| 90 |"))
    assert "| $19.49 | $21.49 |" in jerky and "Sale 2026-12-02 to 2026-12-24" in jerky


async def test_page_size_is_kept_in_the_next_link():
    # /category/grocery/meat/?pageSize=5, 2026-12-10
    out = (await _handle("https://www.bjs.com/category/grocery/meat/?pageSize=5",
                         _Session(_json_resp("browse_meat_size5"))))["content"]
    assert "Showing rows 1-5 of 277." in out
    assert "**Next page:** https://www.bjs.com/category/grocery/meat/?page=2&pageSize=5" in out


async def test_a_weighed_items_listing_price_is_per_lb():
    # the same answer: every row is weighted_item Y, priced per lb across clubs ($2.19-$2.69 for a 4.5-6.5 lb pack)
    out = (await _handle("https://www.bjs.com/category/grocery/meat/?pageSize=5",
                         _Session(_json_resp("browse_meat_size5"))))["content"]
    chicken = next(line for line in out.splitlines() if line.startswith("| 1 |"))
    assert "| $2.19-$2.69/lb |" in chicken and "Sold by weight: the price is per lb (a pack weighs 4.50-6.5 lb)" in chicken


async def test_rows_counted_but_not_returned_are_an_error():
    # Constructor, 2026-12-10: page 99 of a 62-product category answers its count and no rows
    out = await _handle("https://www.bjs.com/category/grocery/snacks/wellsley-farms-snacks/?page=99",
                        _Session(_json_resp("browse_wellsley_snacks_p99")))
    assert "content" not in out and "counts 62 products but returned none for page 99" in out["error"]


async def test_service_errors():
    assert "HTTP 500" in (await _handle("https://www.bjs.com/search/a", _Session(_resp(500, ""))))["error"]


async def test_an_unknown_category_is_an_error_not_an_empty_shelf():
    result = await _handle("https://www.bjs.com/category/nope/nothing/", _Session(_json_resp("browse_unknown")))
    assert "lists no products for category nope/nothing" in result["error"]


async def test_a_collection_reads_constructor_browse_and_links_the_next_page():
    session = _Session(_json_resp("collection_grocery_deals"))
    out = (await _handle("https://www.bjs.com/search/?facet=collection_id%3Agrocery-deals&rmp=no", session))["content"]
    assert session.get.await_args_list[0].args[0].startswith(
        "https://ac.cnstrc.com/browse/collection_id/grocery-deals?")
    assert "# BJ's collection: grocery-deals" in out and "Showing rows 1-40 of 664." in out
    assert "**Next page:** https://www.bjs.com/search/?facet=collection_id%3Agrocery-deals&page=2" in out


async def test_an_unknown_collection_is_an_error_naming_it():
    # Constructor answers an unknown collection id with HTTP 404 and a message naming it (2026-12-10)
    miss = await _handle("https://www.bjs.com/search/?facet=collection_id%3Anope",
                         _Session(_resp(404, (FIXTURES / "bjs_collection_unknown.json").read_text())))
    assert "content" not in miss and "no collection nope" in miss["error"]


async def test_consecutive_fetches_fit_the_default_ten_second_timeout(monkeypatch, virtual_clock):
    for transport in (bjs._SITE, bjs._CONSTRUCTOR):  # the real limiters run here, at their shipped spacing
        monkeypatch.setattr(transport, "limiter", shipped_limiter(transport.limiter))
    session = _Session(_json_resp("search_cheerios"), _json_resp("browse_snacks_p3"), _page("pdp_cheerios"),
                       _json_resp("range_cheerios"))
    started = time.monotonic()
    for url in ("https://www.bjs.com/search/cheerios", "https://www.bjs.com/category/grocery/snacks/?clubId=0211&page=3",
                CHEERIOS):
        result = await _handle(url, session, timeout=HANDLER_TIMEOUT)
        assert "content" in result, result
    assert time.monotonic() - started < 10
