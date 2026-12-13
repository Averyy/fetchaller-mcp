"""Voilà (voila.ca): URL matching, product pages (with the Sobeys UPC join), category and search listings.

Fixtures in tests/fixtures/food/ are real answers from voila.ca's ``api/webproductpagews`` and
Sobeys' Algolia index captured with plain wafer on 2026-12-07, 2026-12-09 and 2026-12-10, with image blocks removed
and product lists cut to a few rows (counts, tokens and totals are the site's own). The
``voila_category_walk_p*.json`` pages keep every row of one cold walk (2026-12-09), each cut to its id, name,
brand and price; ``voila_products_priced.json`` holds real products from that walk whose prices and
promotions take each branch. ``voila_join_<article>.json`` is Sobeys' answer to the module's own join request for
that article (2026-12-09 for 7647, 2026-12-10 for the rest); the product tests replay it, so the join is the
module's. ``voila_category_stale_cursor.json`` (status, request and body) and ``voila_category_restart_p{1,2}.json``
are the three answers, in order, to the module's own read of page 2 with yesterday's cursor remembered (2026-12-10),
the pages cut like the walk's. ``voila_home_page.html`` is the answer to the module's own region read (GET
https://voila.ca/ after a product read, 2026-12-10), cut to its state script and its ancestors and the state to
``session.metadata``, the session identifiers in it scrubbed; every test's plain session starts with that region read.
"""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import wafer

from fetchaller import ratelimit
from fetchaller.food import close_all
from fetchaller.food import page as food_page
from fetchaller.food._base import SourceError
from fetchaller.food.sites import voila
from fetchaller.food.sites.voila import parse_url

FIXTURES = Path(__file__).parent / "fixtures" / "food"
CHEERIOS = "811250EA"
MUSHROOMS = "192395EA"
TISSUE = "401093EA"
HOME = (FIXTURES / "voila_home_page.html").read_text()


def _json(name: str):
    return json.loads((FIXTURES / name).read_text())


def _resp(status: int, body, challenge_type=None):
    text = body if isinstance(body, str) else json.dumps(body)
    return SimpleNamespace(status_code=status, text=text, challenge_type=challenge_type, headers={})


class _Session:
    """A wafer-session stand-in that answers each call with the next response."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.get = AsyncMock(side_effect=self._next)

    async def _next(self, url, **kwargs):
        answer = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def request(self, method, url, **kwargs):
        return await self.get(url, **kwargs)

    def urls(self) -> list[str]:
        return [call.args[0] for call in self.get.await_args_list]


@pytest.fixture(autouse=True)
def _fresh_state():
    limiter = ratelimit.voila_limiter
    saved = (limiter._min_interval, limiter._jitter_min, limiter._jitter_max, limiter._last_time)
    limiter._min_interval = limiter._jitter_min = limiter._jitter_max = limiter._last_time = 0.0
    voila._chains.clear()
    voila.transport.reset()
    voila._regions.clear()
    voila._regions[None] = (voila.page_region(HOME), 0.0)  # the plain session's region, from the real home page
    yield
    voila._chains.clear()
    voila._regions.clear()
    voila.transport.reset()
    limiter._min_interval, limiter._jitter_min, limiter._jitter_max, limiter._last_time = saved
    limiter._backoff_until = 0.0


async def _handle(url, *responses, timeout=60, join=None, session=None):
    """Run the handler on a fake session; ``join`` names Sobeys' answer to the module's join request (a fixture, or
    an exception to raise), None when the read must not reach the join. A cursor belongs to the session that got
    it, so a test that reuses one passes the same ``session``."""
    if session is None:
        session = _Session(*responses)
    else:
        session.responses = list(responses)
        session.get.reset_mock()
    voila.transport.sessions[None] = session
    if isinstance(join, BaseException):
        search = AsyncMock(side_effect=join)
    else:
        search = AsyncMock(return_value=_json(join)["results"][0] if join else None)
    with patch.object(voila, "search_page", search):
        result = await voila.handle(url, timeout=timeout)
    if join is None:
        search.assert_not_awaited()
    return result, session


def _join_hits(article: str) -> list[dict]:
    return _json(f"voila_join_{article}.json")["results"][0]["hits"]


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url,kind,ident",
    [
        ("https://voila.ca/products/192395EA/details", "product", "192395EA"),
        ("https://www.voila.ca/products/192395ea/details", "product", "192395EA"),
        ("https://voila.ca/products/compliments-organic-mushrooms-whole-cremini-227-g/192395EA", "product", "192395EA"),
        ("https://voila.ca/products/some-carton/123456CAR/", "product", "123456CAR"),
        ("https://voila.ca/categories/fresh-fruits-vegetables/WEB1100606", "category", "WEB1100606"),
        ("https://voila.ca/categories/fresh-fruits-vegetables/fresh-vegetables/WEB2100622?sortBy=favorite", "category", "WEB2100622"),
        ("https://voila.ca/categories/prepared-meals-sides/fresh-pasta-pasta-sauce/fresh-pasta-sauce/WEB38795311", "category", "WEB38795311"),
        ("http://voila.ca/categories/dairy-eggs/WEB1100610?page=2", "category", "WEB1100610"),
        ("https://voila.ca/search?q=cheerios", "search", None),
        ("https://voila.ca/search?q=cheerios+honey&sortBy=priceAscending", "search", None),
        ("https://voila.ca/products/search?q=milk", "search", None),
    ],
)
def test_served_urls(url, kind, ident):
    target = parse_url(url)
    assert target is not None and target.kind == kind
    assert target.id == ident
    assert voila.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://voila.ca/",
        "https://voila.ca/login",
        "https://voila.ca/basket",
        "https://voila.ca/sitemaps/sitemap_index.xml",
        "https://voila.ca/robots.txt",
        "https://voila.ca.evil.example/products/192395EA/details",
        "https://www.sobeys.com/products/192395EA/details",
        "ftp://voila.ca/products/192395EA/details",
        "not a url",
    ],
)
def test_unserved_urls_fall_through(url):
    assert not voila.matches(url)


@pytest.mark.parametrize(
    "url,what",
    [
        ("https://voila.ca/offers/mothers-day/abc123", "promotion"),
        ("https://voila.ca/promotions", "promotion"),
        ("https://voila.ca/categories", "all-categories"),
        ("https://voila.ca/products", "all-products"),
        ("https://voila.ca/recipes/collections/x/abc", "recipe"),
        ("https://voila.ca/search", "no q="),
        ("https://voila.ca/products/compliments-mushrooms", "product URLs whose id is not"),
        ("https://voila.ca/products/131/details", "product URLs whose id is not"),
        ("https://voila.ca/products/192395/details", "product URLs whose id is not"),
        ("https://voila.ca/categories/fresh-fruits-vegetables", "do not end in a category id"),
        ("https://voila.ca/categories/a/b/WEB12x", "do not end in a category id"),
        ("https://voila.ca/search?q=", "no q="),
    ],
)
async def test_known_page_types_that_are_not_read_say_so_and_never_fall_through(url, what):
    assert voila.matches(url)
    result = await voila.handle(url, timeout=10)
    assert "does not read" in result["error"] and what in result["error"]


def test_filters_and_extra_parameters_are_parsed():
    target = parse_url("https://voila.ca/categories/x/WEB1?boolean=onOffer&brands=Dole,Del+Monte&foo=1&source=navigation")
    assert target.filters == (("boolean", ("onOffer",)), ("brands", ("Dole", "Del Monte")))
    assert target.extra == ("foo",)


def test_dispatcher_routes_voila_urls():
    assert food_page.is_grocery("https://voila.ca/categories/dairy-eggs/WEB1100610")
    assert any(site.name == "voila" for site in food_page.SITES)


# ------------------------------------------------------------------ price


def test_a_single_unit_offer_is_the_price_with_the_regular_price_as_was():
    product = _json("voila_bop_cheerios.json")["product"]
    price, was, unit, notes = voila.pricing(product)
    assert (price, was, unit) == ("$5.99", "$7.99", "$1.05 per 100g")
    assert notes == []


def test_a_multi_buy_offer_is_a_note_never_a_price():
    product = _json("voila_bop_mushrooms.json")["product"]
    price, was, unit, notes = voila.pricing(product)
    assert (price, was, unit) == ("$3.99", None, "$1.76 per 100g")
    assert notes == ["Promotion: Buy 1 Get 1 Free (Add 2)"]


def _priced(rid: str) -> dict:
    return next(p for p in _json("voila_products_priced.json")["products"] if p["retailerProductId"] == rid)


def test_loyalty_points_are_a_note_beside_the_sale():
    # Ginger turmeric shot: an OFFER with a promo price and SCENE+ points (2026-12-09)
    assert voila.pricing(_priced("776891EA")) == ("$13.99", "$14.99", "$5.83 per 100mL",
                                                  ["Loyalty: SCENE+ Buy 1 Earn 100 Points"])


def test_an_offer_with_no_sale_price_is_said_not_invented():
    # Mini carrots: an OFFER "SALE" with no promoPrice (2026-12-09)
    price, was, _unit, notes = voila.pricing(_priced("27546EA"))
    assert (price, was) == ("$3.99", None)
    assert "Promotion: SALE (the site gives no sale price for it)" in notes


@pytest.mark.parametrize(
    "rid,expected",
    [
        ("15227EA", "$0.44 per 100mL"),
        ("655583EA", "$0.02 per g"),
        ("130657EA", "$4.77 per kg"),
        ("958902EA", "$0.44 per item"),
    ],
)
def test_unit_price(rid, expected):
    assert voila._unit_price(_priced(rid)["unitPrice"]) == expected


# ------------------------------------------------------------------ label


def test_voila_nutrition_table_is_parsed_with_blank_rows_kept_as_unknown():
    content = next(f["content"] for f in _json("voila_bop_mushrooms.json")["bopData"]["fields"]
                   if f["title"] == "nutritionalData")
    serving, calories, nutrients = voila.parse_nutrition(content)
    assert serving == "85 g" and calories == 20
    by_name = {n.name: n for n in nutrients}
    assert (by_name["Fat"].amount, by_name["Fat"].unit, by_name["Fat"].percent_dv) == (0.3, "g", 1)
    assert by_name["Saturated fat"].amount == 0.1
    assert by_name["Sodium"].amount == 10 and by_name["Sodium"].unit == "mg"
    assert by_name["Potassium"].amount == 300 and by_name["Potassium"].percent_dv == 9
    assert "Sugar alcohols" not in by_name  # a 0 row is Sobeys' catalogue default, never printed on a label
    assert by_name["Trans fat"].amount is None and by_name["Cholesterol"].amount is None  # blank rows
    assert by_name["Calcium"].amount is None and by_name["Omega-6"].amount is None
    assert "Calories" not in by_name


def test_an_empty_label_template_is_not_a_label():
    content = next(f["content"] for f in _json("voila_bop_tissue.json")["bopData"]["fields"]
                   if f["title"] == "nutritionalData")
    assert "<table" in content
    assert voila.parse_nutrition(content) is None


# ------------------------------------------------------------------ the Sobeys join


def test_join_verifies_the_record_is_the_same_item():
    # Each product beside Sobeys' answer to the join for its own article (2026-12-10)
    cheerios = _json("voila_bop_cheerios.json")["product"]
    assert voila.verify_join(cheerios, _join_hits("811250")[0]) is None  # the same name
    kombucha = _json("voila_bop_940713.json")["product"]  # "340 ml" in Voilà's name, 325 ml in its size and Sobeys'
    hit = _join_hits("940713")[0]
    assert voila._norm(kombucha["name"]) != voila._norm(hit["name"])
    assert voila.verify_join(kombucha, hit) is None  # the same brand and size
    shots = _json("voila_bop_334892.json")["product"]  # Greenhouse "4 x 60ml" beside Sobeys' Greenhouse 60 ml
    assert "Greenhouse Detox Organic Wellness Shots" in voila.verify_join(shots, _join_hits("334892")[0])


def test_article_number_drops_the_unit_suffix():
    assert voila.article_number("811250EA") == "811250"
    assert voila.article_number("7647EA") == "7647"


def test_join_request_asks_for_the_article_number():
    request = voila.join_request("811250")
    assert request["filters"] == "articleNumber:811250" and request["indexName"] == "dxp_product_en"


async def test_join_sobeys_accepts_the_matching_record():
    # The module's own join request for article 7647 and Sobeys' answer to it (2026-12-09)
    product = _json("voila_bop_raspberries.json")["product"]
    answer = _json("voila_join_7647.json")["results"][0]
    with patch.object(voila, "search_page", AsyncMock(return_value=answer)) as search:
        joined = await voila.join_sobeys(product, deadline=time.monotonic() + 30)
    assert joined.hit["articleNumber"] == "7647" and "UPC from the Sobeys record for article 7647" in joined.note
    assert search.await_args.args[1]["filters"] == "articleNumber:7647"


async def test_join_sobeys_says_so_when_the_lookup_fails():
    product = _json("voila_bop_cheerios.json")["product"]
    with patch.object(voila, "search_page", AsyncMock(side_effect=SourceError("Sobeys search is rate limited"))):
        joined = await voila.join_sobeys(product, deadline=time.monotonic() + 30)
    assert joined.hit is None and "lookup for article 811250 failed" in joined.note


# ------------------------------------------------------------------ product pages


async def test_product_with_a_voila_label_gets_its_upc_from_sobeys():
    result, session = await _handle(
        "https://voila.ca/products/811250EA/details", _resp(200, _json("voila_bop_cheerios.json")),
        join="voila_join_811250.json",
    )
    page = result["content"]
    assert session.urls() == ["https://voila.ca/api/webproductpagews/v5/products/bop?retailerProductId=811250EA"]
    assert page.startswith("# Cheerios Cereal Original Whole Grains Family Size 570 g")
    assert "- **Brand:** Cheerios" in page and "- **Size:** 570g" in page
    assert "- **UPC:** 065633134652" in page and "UPC source:** Sobeys record, article 811250" in page
    assert "- **Price:** $5.99 (CAD)" in page and "- **Was:** $7.99" in page
    assert "- **Unit price:** $1.05 per 100g" in page
    assert "VoilaGTA" in page and "Price valid from 2026-12-03 to 2026-12-09" in page
    assert "Whole grain oats, Corn starch, Sugar, Salt" in page  # Voila's own ingredients
    assert "| Sodium | 170 mg | 7% |" in page and "| Calories | 100 | - |" in page
    assert "per 1 cup (27 g)" in page.lower() or "1 cup (27 g)" in page
    assert "General Mills Original Cheerios Cereal provides" in page  # the description
    assert "Product features" in page and "BREAKFAST CEREAL" in page
    assert "Category:** Pantry > Cereal & Breakfast Foods > Cold Cereal" in page
    assert "UPC from the Sobeys record for article 811250 (Voilà 811250EA)" in page


PRODUCT = "https://voila.ca/products/811250EA/details"
BOP = "https://voila.ca/api/webproductpagews/v5/products/bop?retailerProductId=811250EA"


async def test_prices_are_labelled_with_the_region_the_servers_session_data_names():
    """The region was a constant, VoilaGTA, whatever the server gave. The API answers name none; the page script reads
    the server's session.metadata. A session's first read takes it from the home page on that session, once."""
    voila._regions.clear()
    result, session = await _handle(PRODUCT, _resp(200, _json("voila_bop_cheerios.json")), _resp(200, HOME),
                                    join="voila_join_811250.json")
    assert session.urls() == [BOP, "https://voila.ca/"]
    assert session.get.await_args.kwargs["headers"]["Referer"] == ""  # a typed address, as a visit starts
    assert ("- **Store:** Voilà region VoilaGTA (region 3809), the delivery region voila.ca's server gave this "
            "session") in result["content"]
    result, session = await _handle("https://voila.ca/search?q=milk", _resp(200, _json("voila_search_milk.json")),
                                    session=session)
    assert len(session.urls()) == 1  # the session's region is kept with it
    assert "Prices are for Voilà region VoilaGTA (region 3809)" in result["content"]


async def test_a_region_page_that_cannot_be_read_leaves_the_region_unknown():
    voila._regions.clear()
    result, _ = await _handle(PRODUCT, _resp(200, _json("voila_bop_cheerios.json")), _resp(503, ""),
                              join="voila_join_811250.json")
    out = result["content"]
    assert "- **Store:** Voilà region unknown (its page answered HTTP 503)" in out
    assert "VoilaGTA" not in out


async def test_a_blank_row_in_voilas_label_renders_as_a_dash_not_zero():
    result, _ = await _handle(
        "https://voila.ca/products/192395EA/details", _resp(200, _json("voila_bop_mushrooms.json")),
        join="voila_join_192395.json",
    )
    page = result["content"]
    assert "| Cholesterol | - | - |" in page and "| Trans fat | - | - |" in page
    assert "| Fat | 0.3 g | 1% |" in page
    assert "- **UPC:** 055742386158, 056243001205" in page
    assert "files this item under several barcodes (the packers' own): 055742386158, 056243001205" in page
    assert "Promotion: Buy 1 Get 1 Free (Add 2)" in page
    assert "Country of origin:** Ontario/Canada" in page
    assert "Gives no ingredients" not in page


async def test_an_item_with_no_label_anywhere_says_so_and_keeps_the_upc():
    result, _ = await _handle(
        "https://voila.ca/products/401093EA/details", _resp(200, _json("voila_bop_tissue.json")),
        join="voila_join_401093.json",
    )
    page = result["content"]
    assert "- **UPC:** 061328342425" in page
    assert "Voilà gives no ingredients or Nutrition Facts for this item" in page
    assert "Neither Voilà nor the Sobeys record gives Nutrition Facts" in page
    assert "Cashmere is a high quality two-ply toilet paper" in page


async def test_a_join_to_another_item_gives_no_upc_and_borrows_nothing():
    # Greenhouse wellness shots "4 x 60ml" (2026-12-10): Sobeys' record for article 334892 is one 60 ml shot, with
    # its own ingredients; Voila lists none, and a record for another item lends it none
    result, _ = await _handle("https://voila.ca/products/334892EA/details", _resp(200, _json("voila_bop_334892.json")),
                              join="voila_join_334892.json")
    page = result["content"]
    assert "- **UPC:** -" in page and "629118310247" not in page and "UPC source" not in page
    assert "No UPC: Sobeys article 334892 is not the same item" in page
    assert "Fermented ginseng" not in page and "Voilà gives no ingredients" in page


async def test_sobeys_may_contain_is_borrowed_when_voila_gives_none_and_said():
    # Raspberries 170 g (2026-12-09): Voila's page has no allergen field; Sobeys' record for article 7647 carries
    # "May contain: Peanuts, Sesame seeds, ..."
    result, _ = await _handle("https://voila.ca/products/7647EA/details", _resp(200, _json("voila_bop_raspberries.json")),
                              join="voila_join_7647.json")
    page = result["content"]
    assert ("**Allergens:** May contain: Peanuts, Sesame seeds, Wheat, Egg, Milk, Soya, Mustard, Sulphites, Fish, "
            "Crustaceans, Molluscs, Tree nuts.") in page
    assert "The \"May contain\" allergen statement is the Sobeys record's; Voilà gives none." in page


async def test_no_sobeys_record_means_no_upc():
    # Farm Boy croutons: Sobeys answers the join for article 1294506 with no record (2026-12-10)
    result, _ = await _handle("https://voila.ca/products/1294506EA/details",
                              _resp(200, _json("voila_bop_1294506.json")), join="voila_join_1294506.json")
    assert "No UPC: Sobeys has no record for article 1294506." in result["content"]
    assert "- **UPC:** -" in result["content"]


async def test_unknown_product_is_a_clear_error():
    result, _ = await _handle("https://voila.ca/products/9999999EA/details", _resp(404, _json("voila_bop_404.json")))
    assert "no product 9999999EA" in result["error"] and "No productId exists" in result["error"]


async def test_the_site_slug_url_reads_the_same_product():
    result, session = await _handle(
        "https://voila.ca/products/compliments-organic-mushrooms-whole-cremini-227-g/192395EA",
        _resp(200, _json("voila_bop_mushrooms.json")), join="voila_join_192395.json",
    )
    assert session.urls() == ["https://voila.ca/api/webproductpagews/v5/products/bop?retailerProductId=192395EA"]
    assert "Compliments Organic Mushrooms" in result["content"]


# ------------------------------------------------------------------ category and search listings


CAT = "https://voila.ca/categories/fresh-fruits-vegetables/WEB1100606"


async def test_category_first_page_lists_every_row_with_the_sites_total_and_next_page():
    result, session = await _handle(CAT, _resp(200, _json("voila_category_page1.json")))
    page = result["content"]
    assert session.urls()[0].startswith("https://voila.ca/api/webproductpagews/v6/product-pages?retailerCategoryId=WEB1100606")
    assert "includeAdditionalPageInfo=true" in session.urls()[0] and "maxProductsToDecorate=300" in session.urls()[0]
    assert page.startswith("# Voilà: Fresh Fruits & Vegetables")
    assert "of 722" in page and "VoilaGTA" in page
    assert f"**Next page:** {CAT}?page=2" in page
    assert "https://voila.ca/products/1449154EA/details" in page
    assert "$5.99" in page and "$8.99" in page  # sale price and its was price
    assert "$1.94 per 100g" in page
    assert "| - | - |" not in page.split("| Product")[0]  # no empty header artefacts


async def test_featured_products_the_page_repeats_are_listed_once_and_ads_are_marked():
    # Page 1 of the walk: five featured products, four of them also in the page's own groups (2026-12-09)
    data = _json("voila_category_walk_p1.json")
    featured = [p["retailerProductId"] for p in data["productGroups"][0]["decoratedProducts"]]
    assert data["productGroups"][0]["type"] == "featured" and len(featured) == 5
    result, _ = await _handle(CAT, _resp(200, data))
    page = result["content"]
    assert all(page.count(f"/products/{rid}/details") == 1 for rid in featured)
    sponsored = [line for line in page.splitlines() if "(Sponsored)" in line]
    assert len(sponsored) == 1 and "1480501EA" in sponsored[0] and sponsored[0].startswith("| - |")


async def test_page_two_walks_from_page_one_when_the_cursor_is_not_remembered_then_reuses_it():
    # One cold walk of the category (2026-12-09): page 2 is asked with page 1's cursor, page 3 with page 2's
    p1, p2, p3 = (_json(f"voila_category_walk_p{n}.json") for n in (1, 2, 3))
    result, session = await _handle(CAT + "?page=2", _resp(200, p1), _resp(200, p2))
    urls = session.urls()
    assert len(urls) == 2 and "pageToken" not in urls[0]
    assert f"pageToken={p1['metadata']['nextPageToken']}" in urls[1] and "includeAdditionalPageInfo" not in urls[1]
    page = result["content"]
    assert "Showing rows 286-585 of 722." in page and f"**Next page:** {CAT}?page=3" in page
    # the cursor is remembered: page 3 is one request
    result, session = await _handle(CAT + "?page=3", _resp(200, p3), session=session)
    assert session.urls() == [urls[1].replace(p1["metadata"]["nextPageToken"], p2["metadata"]["nextPageToken"])]
    assert "Showing rows 586-719 of 719." in result["content"] and "**Last page:**" in result["content"]


async def test_a_cursor_the_site_no_longer_honours_restarts_the_walk_once():
    """2026-12-10, the module's own read of page 2 with page 1's cursor remembered from yesterday's walk: on this
    session the site answers that cursor 401 ("Unauthorized", CC-090); the walk starts again from page 1 and reads
    page 2 with the new cursor, the three answers in order."""
    stale = _json("voila_category_stale_cursor.json")
    p1, p2 = _json("voila_category_restart_p1.json"), _json("voila_category_restart_p2.json")
    remembered = _json("voila_category_walk_p1.json")["metadata"]["nextPageToken"]
    assert f"pageToken={remembered}" in stale["request"]
    voila._chains[("category", "WEB1100606", None, ())] = voila.Chain(
        None, time.monotonic(), 722, [voila.PageInfo(1, 285, remembered)])
    result, session = await _handle(CAT + "?page=2", _resp(stale["status"], stale["body"]), _resp(200, p1),
                                    _resp(200, p2))
    urls = session.urls()
    assert len(urls) == 3 and urls[0] == stale["request"].split(" ", 1)[1]
    assert "pageToken" not in urls[1] and f"pageToken={p1['metadata']['nextPageToken']}" in urls[2]
    page = result["content"]
    assert "Showing rows 286-585 of 722." in page and f"**Next page:** {CAT}?page=3" in page


async def test_row_numbers_continue_across_pages_by_the_rows_actually_shown():
    p1, p2 = _json("voila_category_page1.json"), _json("voila_category_page2.json")
    _, _ = await _handle(CAT, _resp(200, p1))
    first_page_rows = voila._chains[("category", "WEB1100606", None, ())].pages[0].rows
    result, _ = await _handle(CAT + "?page=2", _resp(200, p2))
    assert f"Showing rows {first_page_rows + 1}-" in result["content"]


async def test_a_last_page_that_falls_short_of_the_sites_count_is_still_the_last_page_and_says_so():
    # A cold walk to page 3 (2026-12-09): 285 + 300 + 134 rows where the site counts 722
    walk = [_resp(200, _json(f"voila_category_walk_p{n}.json")) for n in (1, 2, 3)]
    result, session = await _handle(CAT + "?page=3", *walk)
    assert len(session.urls()) == 3 and "pageToken" in session.urls()[2]
    page = result["content"]
    assert "Showing rows 586-719 of 719." in page
    assert "The site counts 722 products in this category; its pages held 719 rows in all" in page
    assert "**Last page:** there is no next page." in page and "No further page is reachable" not in page


async def test_a_page_the_timeout_cannot_walk_to_says_why_instead_of_timing_out():
    result, session = await _handle(CAT + "?page=3", _resp(200, _json("voila_category_page1.json")), timeout=3)
    assert "can only be reached by reading pages 1-3 in order" in result["error"] and "raise the timeout" in result["error"]
    session.get.assert_not_awaited()


async def test_a_page_past_the_end_is_an_error():
    last = "https://voila.ca/categories/fresh-fruits-vegetables/fresh-vegetables/WEB2100622"
    _, _ = await _handle(last, _resp(200, _json("voila_category_last.json")))
    result, session = await _handle(last + "?page=2")
    assert "does not exist" in result["error"]
    session.get.assert_not_awaited()  # page 1 named no next page: nothing is asked


@pytest.mark.parametrize("page", ["0", "-1", "abc", "1.5"])
async def test_bad_page_numbers_are_errors(page):
    result, session = await _handle(CAT + f"?page={page}")
    assert "is not a page number" in result["error"]
    session.get.assert_not_awaited()


async def test_unknown_category_is_an_error_naming_the_region_the_site_reported():
    result, _ = await _handle(
        "https://voila.ca/categories/nothing/WEB99999999", _resp(404, _json("voila_category_unknown.json"))
    )
    assert "no category WEB99999999" in result["error"] and "not found" in result["error"]


async def test_search_lists_every_row_and_gives_no_invented_total():
    result, session = await _handle("https://voila.ca/search?q=milk", _resp(200, _json("voila_search_milk.json")))
    page = result["content"]
    assert session.urls()[0].startswith("https://voila.ca/api/webproductpagews/v6/product-pages/search?q=milk&tag=web")
    assert page.startswith('# Voilà search: "milk"')
    assert "(the site gives no total)" in page and "**Last page:**" in page
    assert "gives no count for a search" in page
    first_cluster = next(g for g in _json("voila_search_milk.json")["productGroups"] if g["type"] == "cluster")
    assert f"https://voila.ca/products/{first_cluster['decoratedProducts'][0]['retailerProductId']}/details" in page


async def test_search_with_no_match_is_reported_as_none_with_the_caveat():
    result, _ = await _handle("https://voila.ca/search?q=zzqxkvjwp", _resp(200, _json("voila_search_nomatch.json")))
    page = result["content"]
    assert "no products for this term" in page and "check the spelling" in page and "0 rows" in page


async def test_an_expired_search_cursor_is_dropped_not_kept_until_shutdown(virtual_clock):
    # each search's cursors (its words included) were kept for the life of the server, read or not
    await _handle("https://voila.ca/search?q=zzqxkvjwp", _resp(200, _json("voila_search_nomatch.json")))
    await asyncio.sleep(voila.CHAIN_TTL + 1)
    await _handle("https://voila.ca/search?q=milk", _resp(200, _json("voila_search_milk.json")))
    assert [key[1] for key in voila._chains] == ["milk"]


async def test_sort_and_filters_reach_the_request_and_are_disclosed():
    # Fresh vegetables, organic, cheapest first: the site marks filterGroup2=organic selected (2026-12-09)
    result, session = await _handle(FRESH_VEG + "?filterGroup2=organic&sortBy=priceAscending&bogus=1",
                                    _resp(200, _json("voila_category_organic.json")))
    url = session.urls()[0]
    assert "sortOptionId=priceAscending" in url and "filters=filterGroup2%3Dorganic" in url
    page = result["content"]
    assert "Filters applied: filterGroup2=organic." in page and "Sorted by priceAscending" in page
    assert "read but not applied: bogus" in page


async def test_a_filter_the_site_did_not_mark_selected_is_called_out():
    # An unknown filterGroup2 value: the site answers its unfiltered list with nothing selected (2026-12-09)
    result, _ = await _handle(FRESH_VEG + "?filterGroup2=zzqx", _resp(200, _json("voila_category_filter_ignored.json")))
    assert "ignored the filter filterGroup2=zzqx" in result["error"] and "nothing is returned" in result["error"]
    assert "filterGroup1" in result["error"]  # names the ids the site does have


async def test_an_unknown_sort_is_an_error():
    result, session = await _handle("https://voila.ca/search?q=milk&sortBy=cheapest")
    assert "not one of Voilà's sorts" in result["error"]
    session.get.assert_not_awaited()


def test_a_long_search_term_is_cut_like_the_site_does():
    query = voila.listing_query(parse_url(f"https://voila.ca/search?q={'x' * 60}"), None)
    assert f"q={'x' * 50}&" in query and "q=" + "x" * 51 not in query


# ------------------------------------------------------------------ errors and limits


async def test_the_browser_solver_session_is_tried_after_a_challenge():
    plain = _Session(wafer.ChallengeDetected("awswaf", "https://voila.ca/", 202))
    solved = _Session(_resp(200, _json("voila_category_page1.json")), _resp(200, HOME))
    solver = object()
    voila.transport.sessions.update({None: plain, solver: solved})
    result = await voila.handle(CAT, timeout=60, browser_solver=solver)
    assert "of 722" in result["content"]
    plain.get.assert_awaited_once()
    # the solver's session answered, so its region is read there, not the plain session's
    assert solved.get.await_count == 2 and solved.urls()[1] == "https://voila.ca/"
    assert "Voilà region VoilaGTA (region 3809)" in result["content"]


async def test_a_wafer_challenge_exception_is_a_challenge():
    voila.transport.sessions[None] = _Session(wafer.ChallengeDetected("awswaf", "https://voila.ca/", 202))
    result = await voila.handle(CAT, timeout=60)
    assert "answered with awswaf challenge" in result["error"]


async def test_429_holds_the_host():
    result, _ = await _handle(CAT, wafer.RateLimited("https://voila.ca/api/webproductpagews", None))
    assert "rate limited (HTTP 429)" in result["error"]
    assert ratelimit.voila_limiter.remaining_backoff > 0
    result, _ = await _handle(CAT, _resp(200, _json("voila_category_page1.json")))
    assert "on hold after HTTP 429" in result["error"]


async def test_timeout_is_reported():
    voila.transport.sessions[None] = _Session(wafer.WaferTimeout("t", 40.0))
    result = await voila.handle(CAT, timeout=60)
    assert "no answer within 40s" in result["error"]


async def test_a_paced_second_call_fails_fast_with_the_reason_not_a_bare_timeout(virtual_clock):
    limiter = ratelimit.voila_limiter
    limiter._min_interval = 30.0
    limiter._last_time = time.monotonic()
    started = time.monotonic()
    result, session = await _handle(CAT, _resp(200, _json("voila_category_page1.json")), timeout=8)
    assert time.monotonic() - started < 1.0
    assert "allows one request every 30s" in result["error"] and "Raise the timeout" in result["error"]
    session.get.assert_not_awaited()


async def test_the_request_timeout_is_what_is_left_after_the_wait(virtual_clock):
    limiter = ratelimit.voila_limiter
    limiter._min_interval = 1.0
    limiter._last_time = time.monotonic()
    result, session = await _handle(CAT, _resp(200, _json("voila_category_page1.json")), timeout=8)
    assert "content" in result
    assert session.get.await_args.kwargs["timeout"] <= 8 - 0.9


async def test_sobeys_join_failure_does_not_fail_the_product_page():
    result, _ = await _handle(
        "https://voila.ca/products/811250EA/details", _resp(200, _json("voila_bop_cheerios.json")),
        join=SourceError("Sobeys search is rate limited (HTTP 429); not asking again for 60s"),
    )
    assert result["content"].startswith("# Cheerios")
    assert "No UPC: the Sobeys lookup for article 811250 failed" in result["content"]


async def test_a_filtered_category_does_not_claim_the_unfiltered_count():
    result, _ = await _handle(FRESH_VEG + "?filterGroup2=organic&sortBy=priceAscending",
                              _resp(200, _json("voila_category_organic.json")))
    page = result["content"]
    assert "of 243" not in page and "(the site gives no total)" in page and "No further page is reachable" not in page
    assert "gives no count for a filtered category" in page


# ------------------------------------------------------------------ review fixes (2026-12-07)

FRESH_VEG = "https://voila.ca/categories/fresh-fruits-vegetables/fresh-vegetables/WEB2100622"


def test_filter_group_parameters_are_filters_not_ignored_extras():
    target = parse_url(FRESH_VEG + "?filterGroup2=organic&filterGroup1=vegan,glutenFree&bogus=1")
    assert dict(target.filters) == {"filterGroup1": ("vegan", "glutenFree"), "filterGroup2": ("organic",)}
    assert target.extra == ("bogus",)


async def test_a_filter_key_the_site_does_not_know_is_an_error():
    # The site's answer to dietaryAndLifestyle=organic marks no filter selected (2026-12-10)
    result, _ = await _handle(FRESH_VEG + "?dietaryAndLifestyle=organic",
                              _resp(200, _json("voila_category_filter_key_unknown.json")))
    assert "ignored the filter dietaryAndLifestyle=organic" in result["error"]


async def test_the_cursor_goes_back_to_the_session_that_minted_it():
    p1, p2 = _json("voila_category_page1.json"), _json("voila_category_page2.json")
    plain = _Session(wafer.ChallengeDetected("awswaf", "https://voila.ca/", 202))
    solved = _Session(_resp(200, p1), _resp(200, p2))
    solver = object()
    voila.transport.sessions.update({None: plain, solver: solved})
    voila._regions[solver] = voila._regions[None]  # read already: this test is about the cursor
    result = await voila.handle(CAT + "?page=2", timeout=60, browser_solver=solver)
    assert "content" in result
    assert plain.get.await_count == 1  # only page 1's first attempt
    assert solved.get.await_count == 2 and "pageToken=" in solved.urls()[1]


async def test_a_solved_challenge_skips_the_plain_attempt_for_a_while():
    plain = _Session(wafer.ChallengeDetected("awswaf", "https://voila.ca/", 202))
    solved = _Session(_resp(200, _json("voila_category_page1.json")))
    solver = object()
    voila.transport.sessions.update({None: plain, solver: solved})
    voila._regions[solver] = voila._regions[None]  # read already: this test is about the plain attempt
    await voila.handle(CAT, timeout=60, browser_solver=solver)
    voila._chains.clear()
    await voila.handle(CAT, timeout=60, browser_solver=solver)
    assert plain.get.await_count == 1 and solved.get.await_count == 2


async def test_a_second_listing_read_fails_fast_when_the_first_still_holds_the_lock(virtual_clock):
    await voila._lock.acquire()
    try:
        started = time.monotonic()
        result, session = await _handle(CAT, _resp(200, _json("voila_category_page1.json")), timeout=5)
    finally:
        voila._lock.release()
    assert time.monotonic() - started < 5
    assert "Another Voilà listing read is in progress" in result["error"]
    session.get.assert_not_awaited()


async def test_recommendations_are_not_rows():
    # The milk search's personalized strip: products the site recommends to the shopper, not results
    data = _json("voila_search_milk.json")
    strip = next(g for g in data["productGroups"] if g["type"] == "personalized")
    result, _ = await _handle("https://voila.ca/search?q=milk", _resp(200, data))
    recommended = voila.recommendation_count(data)
    assert recommended > 0 and f"{recommended} product(s) the site recommends" in result["content"]
    listed = {p["retailerProductId"] for g in data["productGroups"] if g["type"] != "personalized"
              for p in g["decoratedProducts"]}
    for product in strip["decoratedProducts"]:
        if product["retailerProductId"] not in listed:
            assert f"/products/{product['retailerProductId']}/details" not in result["content"]


async def test_the_two_product_404s_are_told_apart():
    # 349286EA is known but not listed in the region; 9999999EA is no product at all (both real answers)
    result, _ = await _handle("https://voila.ca/products/349286EA/details", _resp(404, _json("voila_bop_not_listed.json")))
    assert "knows product 349286EA but does not list it" in result["error"] and "has no product" not in result["error"]
    result, _ = await _handle("https://voila.ca/products/9999999EA/details", _resp(404, _json("voila_bop_404.json")))
    assert "has no product 9999999EA" in result["error"]


async def test_an_in_store_code_is_named_as_one_and_never_printed_as_the_upc():
    # Raspberries 170 g: Sobeys' record lists packers' barcodes and the store's own 204054000003 (2026-12-09)
    hit = _json("voila_join_7647.json")["results"][0]["hits"][0]
    assert "204054000003" in hit["upc"].split(",")
    result, _ = await _handle("https://voila.ca/products/7647EA/details", _resp(200, _json("voila_bop_raspberries.json")),
                              join="voila_join_7647.json")
    page = result["content"]
    upc_line = next(line for line in page.splitlines() if line.startswith("- **UPC:**"))
    assert upc_line.startswith("- **UPC:** 033383210261") and "204054000003" not in upc_line
    assert "204054000003 is assigned by the store" in page


def test_saturated_and_trans_share_one_daily_value_as_on_the_label():
    # Cheerios: "Saturated 0.4 g | 2 %" and a blank "+ Trans" row, the label's one %DV for both
    content = next(f["content"] for f in _json("voila_bop_cheerios.json")["bopData"]["fields"]
                   if f["title"] == "nutritionalData")
    _s, _c, nutrients = voila.parse_nutrition(content)
    by_name = {n.name: n for n in nutrients}
    assert by_name["Saturated fat"].amount == 0.4 and by_name["Saturated fat"].percent_dv is None
    assert by_name["Trans fat"].amount is None and by_name["Trans fat"].percent_dv is None
    assert by_name["Saturated + trans fat"].percent_dv == 2 and by_name["Saturated + trans fat"].amount is None


def test_a_bare_product_id_url_is_a_product():
    target = parse_url("https://voila.ca/products/643000EA")
    assert target.kind == "product" and target.id == "643000EA"


async def test_close_all_closes_every_session_and_forgets_the_cursors():
    plain, solved = SimpleNamespace(close=AsyncMock()), SimpleNamespace(close=AsyncMock())
    voila.transport.sessions.update({None: plain, object(): solved})
    voila._chains[("x",)] = object()
    await close_all()
    assert not plain.close.called and not solved.close.called  # dropped: a wafer session has no close()
    assert not voila.transport.sessions and not voila._chains and not voila._regions


async def test_the_service_is_asked_with_the_page_being_read_as_referer():
    product = "https://voila.ca/products/811250EA/details"
    _, session = await _handle(product, _resp(200, _json("voila_bop_cheerios.json")), join="voila_join_811250.json")
    assert session.get.await_args.kwargs["headers"]["Referer"] == product
    walk = [_resp(200, _json(f"voila_category_walk_p{n}.json")) for n in (1, 2)]
    _, session = await _handle(CAT + "?page=2", *walk)
    # every page of the walk names the listing page the browser would be on: no fetchaller page= in it
    assert {c.kwargs["headers"]["Referer"] for c in session.get.await_args_list} == {CAT}
    # and the site's own parameters stay in it
    organic = FRESH_VEG + "?filterGroup2=organic&sortBy=priceAscending"
    _, session = await _handle(organic, _resp(200, _json("voila_category_organic.json")))
    assert session.get.await_args.kwargs["headers"]["Referer"] == organic


async def test_search_marks_the_rows_without_the_query_words():
    result, _ = await _handle("https://voila.ca/search?q=milk", _resp(200, _json("voila_search_milk.json")))
    marked = [line for line in result["content"].splitlines() if "none of the query words in the name or brand" in line]
    assert any("Egg Nog" in line for line in marked) and not any("Natrel 2% Milk" in line for line in marked)
