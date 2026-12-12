"""Sobeys-platform banner sites: URL matching, product pages, category and search listings.

Fixtures in tests/fixtures/food/ are real answers captured with plain wafer on 2026-12-07,
2026-12-09 and 2026-12-10 (store 0320, the default the Sobeys app assigns with none selected; IGA 8253) and
trimmed: ``site_sobeys_product_*.html`` and ``site_iga_product_*.html`` are the page's own markup cut to its head's
opening, title, Product JSON-LD and the stretch of its RSC push that carries the store and the page's hit (every kept
byte the page's, in its order); ``site_sobeys_listing_*.json`` are Algolia answers to the module's own listing request
for the URL a test reads, cut to a few hits with the site's real counts; ``site_sobeys_promotions.json`` holds real
hits whose promotions cover each reward shape the index uses (2026-12-09), cut to the fields the price reads.
``site_sobeys_sweep_hits.json`` holds two whole hits from a 2026-12-10 Algolia read of other stores' listings
(Safeway 4905's Compliments Cream Soda) and store 0320's snacks with their labels (Compliments Walnut Pieces).
``site_iga_*_redirect*.json`` are IGA's 307 answers (status, Location, body) to the module's own requests on
2026-12-10.
"""

import asyncio
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import wafer

from fetchaller.food import page as food_page
from fetchaller.food._base import SourceError
from fetchaller.food.sites import sobeys
from fetchaller.food.sites.sobeys import BANNERS, Target, parse_url

FIXTURES = Path(__file__).parent / "fixtures" / "food"
NOW = 1796700000  # 2026-12-07, inside the 12-07 fixtures' promotion windows
READ = 1796877600  # 2026-12-10T04:40Z: when the promotion hits were read
LISTED = 1796880419  # 2026-12-10T05:26:59Z: when the category and "honey" listings were read


def _text(name: str) -> str:
    return (FIXTURES / name).read_text()


def _listing(name: str) -> dict:
    return json.loads(_text(name))["results"][0]


ANNIE = "annie-s-vegan-macaroni---cheddar-flavour-170-g"
JUBES = "johnvince-foods-jubes-825-g"
SOBEYS = BANNERS["sobeys"]


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url,kind",
    [
        ("https://www.sobeys.com/products/johnvince-foods-jubes-825-g", "product"),
        ("https://www.safeway.ca/products/cheerios-cereal-honey-nut-416-g", "product"),
        ("https://www.thriftyfoods.com/products/cheerios-cereal-honey-nut-416-g", "product"),
        ("https://www.freshco.com/products/cheerios-cereal-honey-nut-416-g", "product"),
        ("https://www.foodland.ca/products/cheerios-cereal-honey-nut-416-g/", "product"),
        ("https://www.iga.ca/products/cheerios-cereal-protein-cookies---cr%C3%A8me--317-g", "product"),
        ("https://sobeys.com/products/johnvince-foods-jubes-825-g", "product"),
        ("https://www.sobeys.com/products/category/Pantry", "category"),
        ("https://www.sobeys.com/products/category/Pantry/Marinades__&__Sauces", "category"),
        ("https://www.sobeys.com/products/category/Snacks%20&%20Candy/Candy%20&%20Chocolate/Candy", "category"),
        ("https://www.iga.ca/products/category/Pantry/Marinades__&amp;__Sauces?page=2", "category"),
        ("https://www.sobeys.com/?query=cheerios&tab=products", "search"),
        ("https://www.freshco.com/?query=holiday&tab=products&page=3", "search"),
        ("https://www.iga.ca/?query=cheerios", "search"),
    ],
)
def test_served_urls(url, kind):
    target = parse_url(url)
    assert target is not None and target.kind == kind
    assert sobeys.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.sobeys.com/products",
        "https://www.sobeys.com/products/",
        "https://www.sobeys.com/products/category",
        "https://www.sobeys.com/products/category/",
        "https://www.sobeys.com/products/category/A/B/C/D",
        "https://www.sobeys.com/products/category//B",
        "https://www.sobeys.com/products/a/b",
        "https://www.sobeys.com/?query=cheerios&tab=recipes",
        "https://www.sobeys.com/?query=cheerios&tab=articles",
        "https://www.sobeys.com/?query=&tab=products",
        "https://www.sobeys.com/?tab=products",
        "https://www.sobeys.com/",
        "https://www.sobeys.com/flyer",
        "https://www.sobeys.com/recipes/some-recipe",
        "https://www.sobeys.com/sitemap/products/sitemap/0.xml",
        "https://www.sobeys.com/store-locator",
        "https://www.iga.ca/en/search?term=cheerios",
        "https://www.costco.ca/products/x",
        "https://www.mygroceryoffers.ca/products/x",
        "https://www.sobeys.com.evil.example/products/x",
        "ftp://www.sobeys.com/products/x",
        "not a url",
    ],
)
def test_unserved_urls_fall_through(url):
    assert not sobeys.matches(url)


def test_category_names_are_decoded():
    assert parse_url("https://www.sobeys.com/products/category/Snacks__&__Candy/Candy__&__Chocolate").categories == (
        "Snacks & Candy",
        "Candy & Chocolate",
    )
    assert parse_url("https://www.sobeys.com/products/category/Snacks%20&%20Candy").categories == ("Snacks & Candy",)
    assert parse_url("https://www.thriftyfoods.com/products/category/Thrifty__Kitchens").categories == (
        "Thrifty Kitchens",
    )


def test_registered_and_dispatched_by_the_grocery_registry():
    assert food_page.is_grocery("https://www.safeway.ca/products/x-1-g")
    assert not food_page.is_grocery("https://www.costco.ca/laptops.html")
    assert any(site.name == "sobeys" for site in food_page.SITES)


# ------------------------------------------------------------------ pricing (real hits, read 2026-12-10T04:40Z)


def _hit(article: str) -> dict:
    hits = json.loads(_text("site_sobeys_promotions.json"))["results"][0]["hits"]
    return next(h for h in hits if h["articleNumber"] == article)


def _price(article: str):
    return sobeys.pricing(_hit(article), READ, tz=SOBEYS.tz)


def test_a_current_customer_price_for_one_unit_is_the_sale_price():
    # Christie Crispers: regular $4.49, a VKA0 "Customer Price" $2.99 for one unit, 12-10 to 12-16
    price, was, notes = _price("645149")
    assert (price, was) == ("$2.99", "$4.49")
    assert notes[0] == "Sale price (ends 2026-12-16)"


def test_a_dearer_sale_that_outlasts_the_one_shown_is_what_the_price_becomes():
    # Cheerios Original 350 g: $3.99 (VKA0) to 12-16 inside a $4.99 (ZEDL) that runs to 12-31
    assert _price("811248") == ("$3.99", "$5.99", ["Sale price (ends 2026-12-16)", "Then $4.99 until 2026-12-31"])


def test_a_multi_buy_offer_is_a_note_never_the_item_price():
    # Oreo: "2 for $7.00" (QTY 2) beside a $3.99 shelf price; Del Monte: "3 for $10.00"
    assert _price("642950") == ("$3.99", None, ["Multi-buy: 2 for $7.00 (ends 2026-12-31)"])
    assert _price("505999") == ("$4.69", None, ["Multi-buy: 3 for $10.00 (ends 2026-12-31)"])


def test_expired_promotions_and_non_compliant_ones_are_ignored():
    # Ritz: a CMA $1.53 off and a $1.97 price both ended before the read; only the current multi-buy is left
    assert _price("20187") == ("$3.99", None, ["Multi-buy: 2 for $7.00 (ends 2026-12-31)"])
    # Poinsettia: a current $14.99 whose promotionComplianceFlag is false
    assert _price("470933") == ("$16.99", None, [])


def test_cma_amounts_are_cents_and_cma_percent_is_whole_percent():
    """A source "CMA" reward stores cents (the site's own code divides by 100): read as dollars it would be a
    100x price."""
    # E.D. Smith pie filling: CMA "PRICE" 599.00 for QTY 2 is 2 for $5.99, beside a $6.49 Customer Price
    assert _price("382110") == ("$6.49", "$7.79", ["Sale price (ends 2026-12-31)",
                                                     "Multi-buy: 2 for $5.99 (ends 2026-12-31)"])
    # The Laughing Cow: a members' CMA PRICE 399.00 is $3.99, a note, never the price
    assert _price("169521") == ("$6.29", None, [
        "Promotion (members only): PRICE: $3.99 [MP The Laughing Cheese 3.99] (ends 2026-12-31)"])
    # Christie Crispers: a members' CMA AMT OFF 100.00 is $1.00 off
    assert "Promotion (members only): $1.00 off [MP Save $1.00] (ends 2026-12-16)" in _price("645149")[2]
    # Cheerios Pumpkin Spice: CMA % OFF 50.00 is 50% off, open to all but not read as a price
    assert _price("903619")[2] == [
        "Promotion (not read as a price): 50% off [GEN MILLS HALLOWEEN CLEARANCE] (ends 2026-12-31)"]


def test_member_points_and_contests_are_notes():
    price, was, notes = _price("21585")
    assert (price, was) == ("$15.99", "$18.99")
    assert "Promotion (members only): Points: 200 [Buy 2 Earn 200 Points] (ends 2026-12-16)" in notes
    assert "Promotion (members only): SWEEPSTAKES [HOLIDAY GROCERIES CONTEST] (ends 2026-12-23)" in notes


SWEPT = 1797081487  # 2026-12-10T13:18:07Z: when the sweep hits were read


def _swept(article: str) -> dict:
    hits = json.loads(_text("site_sobeys_sweep_hits.json"))["results"][0]["hits"]
    return next(h for h in hits if h["articleNumber"] == article)


def test_a_single_unit_price_above_the_regular_price_is_a_note_not_a_sale():
    """Safeway 4905, Compliments Cream Soda 2 L (read 2026-12-10): regular $2.69, a ZEDL Customer Price $2.19, and a
    "Hot Case Value Meal" CMA PRICE 649.00 ($6.49, a meal-deal price) beside its FREE ITEM. The $6.49 is never the
    price, and like every other current reward it is named, not dropped."""
    price, was, notes = sobeys.pricing(_swept("245138"), SWEPT, tz=BANNERS["safeway"].tz)
    assert (price, was) == ("$2.19", "$2.69")
    assert "Promotion (not read as a price): PRICE: $6.49 [Hot Case Value Meal] (ends 2050-12-31)" in notes
    assert "Promotion (not read as a price): FREE ITEM: 1 [Hot Case Value Meal] (ends 2050-12-31)" in notes


# ------------------------------------------------------------------ product pages


def test_product_page_with_label():
    out = sobeys.render_product_page(SOBEYS, f"https://www.sobeys.com/products/{ANNIE}", _text("site_sobeys_product_annie.html"), ANNIE, now=NOW)
    assert out.startswith("# Annie's Vegan Macaroni & Cheddar Flavour 170 g")
    assert "- **Brand:** Annie's" in out
    assert "- **Size:** 170 g" in out
    assert "- **UPC:** 013562131280" in out
    assert "- **Price:** $4.99 (CAD)" in out
    assert "- **Store:** Sobeys Torbay Road, St. John's, NL (store 0320)" in out
    assert "- **Availability:** Out of stock" in out
    assert "Per 1/2 package (85 g)" in out
    assert "| Sodium | 690 mg | 30% |" in out
    assert "Organic Pasta (Organic Wheat Flour)" in out
    assert "- **Fetched via:** Sobeys product page (embedded product data)" in out
    assert "## Description" in out and "Everybunny will Love" in out
    assert "- **Category:** Plant Based > Plant Based Dinners & Entrees" in out
    assert "- **Storage:** 2 °C - 28 °C" in out
    assert "left out" not in out  # the price is shown here, so the algolia 'price left out' note is dropped


def test_product_page_with_sale_and_placeholder_label():
    out = sobeys.render_product_page(SOBEYS, "u", _text("site_sobeys_product_jubes.html"), JUBES, now=NOW)
    assert "- **Price:** $7.99 (CAD)" in out
    assert "- **Was:** $10.29" in out
    assert "Sale price (ends 2026-12-09)" in out
    # The site's label is zeros with no serving size: never rendered as nutrition data.
    assert "| Calories" not in out and "Fat |" not in out
    assert "gives no ingredients or Nutrition Facts" in out
    assert "carry no serving size" in out
    assert "- **Country of origin:** -" in out


def test_expired_promotion_falls_back_to_the_regular_price():
    out = sobeys.render_product_page(SOBEYS, "u", _text("site_sobeys_product_jubes.html"), JUBES, now=NOW + 10**7)
    assert "- **Price:** $10.29 (CAD)" in out
    assert "Was" not in out


JELLO = "jell-o-sugar-free-jelly-powder-raspberry-10-g"
CREMINI = "compliments-organic-mushrooms-whole-cremini-227-g"


def test_ingredients_without_a_serving_size_print_no_nutrition_table():
    # Jell-O sugar-free 10 g: the record lists ingredients and an empty servingSize (2026-12-09)
    out = sobeys.render_product_page(SOBEYS, "u", _text("site_sobeys_product_jello.html"), JELLO, now=READ)
    assert "## Ingredients\n\nGelatin, adipic acid" in out
    assert "| Calories" not in out and "| Sodium" not in out
    assert "gives no Nutrition Facts" in out and "carry no serving size" in out


def test_a_store_code_is_never_the_upc():
    # Baking Bananas: the record's only code is the store's own 204238000003
    out = sobeys.render_product_page(SOBEYS, "u", _text("site_sobeys_product_baking_bananas.html"), "baking-bananas",
                                     now=READ)
    assert "- **UPC:** -" in out and "UPC:** 204238000003" not in out
    assert "204238000003 is assigned by the store" in out
    assert "Priced per KG." in out


def test_several_upcs_are_reported_once():
    # Cremini mushrooms: the record lists two packers' barcodes (2026-12-09)
    out = sobeys.render_product_page(SOBEYS, "u", _text("site_sobeys_product_cremini.html"), CREMINI, now=READ)
    assert "- **UPC:** 055742386158" in out
    assert out.count("several UPCs") == 1 and "several UPCs: 055742386158, 056243001205" in out


def test_zero_omega_fields_are_defaults_not_label_rows():
    # The index holds 0 for omega-6 and omega-3 on nearly every record, unlabelled ones too, where
    # Voila's table for the same article leaves both blank: a 0 there is a default, not a label value.
    out = sobeys.render_product_page(SOBEYS, "u", _text("site_sobeys_product_annie.html"), ANNIE, now=NOW)
    assert "| Omega-6 |" not in out and "| Omega-3 |" not in out
    assert "| Fat | 4 g | 5% |" in out


ENSURE = "ensure-supplement-clear-apple-237-ml"


async def test_a_zero_price_is_no_price():
    # https://www.sobeys.com/products/ensure-supplement-clear-apple-237-ml, 2026-12-10: the store-0320 hit's price is 0
    # (the item is out of stock and hidden from listings); a 0 is no price, never "$0.00"
    session = _Session(_resp(200, _text("site_sobeys_product_ensure.html")))
    out = (await _handle(f"https://www.sobeys.com/products/{ENSURE}", session))["content"]
    assert "The site gives no price for this item at Sobeys Torbay Road, St. John's, NL (store 0320)." in out
    assert "$0.00" not in out and "**Price:**" not in out
    assert "- **UPC:** 055325004462" in out and "| Calories | 240 |" in out


def test_a_page_priced_for_another_store_names_that_store():
    # https://www.sobeys.com/products/thrifty-kitchens-chicken-feel-good-5-inch-pie-315-g, 2026-12-10: a Thrifty Foods
    # private-label pie; sobeys.com embeds store 9484's hit, not the default store's. The page's only store object is
    # {"storeId":"0320","storeRegion":"Newfoundland and Labrador"}: the province is the hit's own taxes[].provinceCode
    out = sobeys.render_product_page(SOBEYS, "u", _text("site_sobeys_product_thrifty_kitchens.html"),
                                     "thrifty-kitchens-chicken-feel-good-5-inch-pie-315-g", now=SWEPT)
    assert "- **Price:** $7.99 (CAD)" in out
    assert "- **Store:** store 9484 (BC)" in out and "Torbay" not in out and "Newfoundland" not in out


def _resp(status=200, text="", challenge_type=None):
    return SimpleNamespace(status_code=status, text=text, challenge_type=challenge_type)


class _Session:
    """A fake wafer session; ``get`` records each request (an exception in ``responses`` is raised)."""

    def __init__(self, *responses):
        self.get = AsyncMock(side_effect=list(responses))
        self.close = AsyncMock()

    async def request(self, method, url, **kw):
        return await self.get(url, **kw)


@pytest.fixture(autouse=True)
def _fresh_transports():
    for transport in sobeys.TRANSPORTS.values():
        transport.reset()
    yield
    for transport in sobeys.TRANSPORTS.values():
        transport.reset()


def _install(sessions: dict):
    """Every banner's transport, and every throwaway French one, answers from ``sessions`` (solver -> session)."""
    for transport in sobeys.TRANSPORTS.values():
        transport.sessions.update(sessions)

    def throwaway(banner):
        transport = sobeys._transport(banner)
        transport.sessions.update(sessions)
        return transport

    return patch.object(sobeys, "_throwaway", throwaway)


async def _handle(url, session=None, solver=None, **kw):
    with _install({None: session}):
        return await sobeys.handle(url, timeout=60, browser_solver=solver, **kw)


async def test_handle_product_ok():
    session = _Session(_resp(200, _text("site_sobeys_product_annie.html")))
    result = await _handle(f"https://www.sobeys.com/products/{ANNIE}", session)
    assert result["content"].startswith("# Annie's")
    assert session.get.await_args.args[0] == f"https://www.sobeys.com/products/{ANNIE}"


async def test_bare_host_is_requested_on_www():
    session = _Session(_resp(200, _text("site_sobeys_product_annie.html")))
    await _handle(f"https://sobeys.com/products/{ANNIE}", session)
    assert session.get.await_args.args[0].startswith("https://www.sobeys.com/")


async def test_handle_product_404_is_reported_against_the_asked_url():
    result = await _handle("https://www.sobeys.com/products/zzz-not-a-product-999-g",
                           _Session(_resp(404, _text("site_sobeys_product_404.html"))))
    assert result == {"error": "Sobeys has no product page at https://www.sobeys.com/products/zzz-not-a-product-999-g "
                               "(HTTP 404)"}


async def test_challenge_then_solver_session_reads_the_page():
    plain = _Session(wafer.ChallengeDetected("akamai", f"https://www.sobeys.com/products/{ANNIE}", 403))
    solved = _Session(_resp(200, _text("site_sobeys_product_annie.html")))
    solver = object()
    sessions = {None: plain, solver: solved}
    with _install(sessions):
        result = await sobeys.handle(f"https://www.sobeys.com/products/{ANNIE}", timeout=60, browser_solver=solver)
    assert result["content"].startswith("# Annie's")
    plain.get.assert_awaited_once()
    solved.get.assert_awaited_once()


async def test_wafer_challenge_exception_is_handled_like_a_challenge():
    error = wafer.ChallengeDetected("akamai", "https://www.sobeys.com/", 403)
    session = _Session(error)
    result = await _handle(f"https://www.sobeys.com/products/{ANNIE}", session)
    assert "answered with akamai challenge" in result["error"]


async def test_429_holds_the_host():
    session = _Session(wafer.RateLimited(f"https://www.sobeys.com/products/{ANNIE}", None))
    result = await _handle(f"https://www.sobeys.com/products/{ANNIE}", session)
    assert "rate limited (HTTP 429)" in result["error"]
    assert SOBEYS.page_limiter.remaining_backoff > 0
    result = await _handle(f"https://www.sobeys.com/products/{ANNIE}", _Session(_resp(200, _text("site_sobeys_product_annie.html"))))
    assert "on hold after HTTP 429" in result["error"]


async def test_timeout_is_reported():
    session = _Session(wafer.WaferTimeout("t", 30.0))
    result = await _handle(f"https://www.sobeys.com/products/{ANNIE}", session)
    assert "no answer within 30s" in result["error"]


# ------------------------------------------------------------------ listings


def test_category_request_mirrors_the_sites_filters():
    target = parse_url("https://www.sobeys.com/products/category/Pantry/Marinades__&__Sauces")
    request = sobeys.listing_request(SOBEYS, target, 2)
    assert request["indexName"] == "dxp_product_en"
    assert request["filters"] == (
        'storeId:0320 AND isVisible:true AND isMassOffers:false AND hierarchicalCategories.lvl0:"Pantry"'
    )
    assert request["facetFilters"] == [["hierarchicalCategories.lvl1:Pantry > Marinades & Sauces"]]
    assert (request["hitsPerPage"], request["page"]) == (100, 2)
    assert "query" not in request


def test_category_request_levels():
    one = sobeys.listing_request(SOBEYS, parse_url("https://www.sobeys.com/products/category/Pantry"), 0)
    assert one["facetFilters"] == [["hierarchicalCategories.lvl0:Pantry"]]
    three = sobeys.listing_request(
        SOBEYS, parse_url("https://www.sobeys.com/products/category/Snacks__&__Candy/Candy__&__Chocolate/Candy"), 0
    )
    assert three["facetFilters"] == [["hierarchicalCategories.lvl2:Snacks & Candy > Candy & Chocolate > Candy"]]
    assert 'lvl0:"Snacks & Candy"' in three["filters"]


def test_search_request_uses_the_banners_store():
    request = sobeys.listing_request(BANNERS["iga"], parse_url("https://www.iga.ca/?query=cheerios&tab=products"), 0)
    assert request["query"] == "cheerios"
    assert request["filters"] == "storeId:8253 AND isVisible:true AND isMassOffers:false"
    assert "facetFilters" not in request


def test_a_quote_in_a_category_name_cannot_break_the_filter():
    target = Target(SOBEYS, "category", categories=('He said "hi"',))
    assert 'lvl0:"He said \\"hi\\""' in sobeys.listing_request(SOBEYS, target, 0)["filters"]


async def _run_listing(url, *fixtures, **kw):
    search = AsyncMock(side_effect=[_listing(f) for f in fixtures])
    with patch.object(sobeys, "search_page", search):
        result = await sobeys.handle(url, timeout=60, **kw)
    return result, search


async def test_category_listing_renders_every_row_and_the_next_page():
    url = "https://www.sobeys.com/products/category/Pantry/Marinades__&__Sauces"
    data = _listing("site_sobeys_listing_category.json")
    search = AsyncMock(return_value=data)
    with patch.object(sobeys, "search_page", search):
        result = await sobeys.read_listing(parse_url(url), url, deadline=time.monotonic() + 60, now=LISTED)
    out = result["content"]
    assert out.startswith("# Sobeys: Pantry > Marinades & Sauces")
    assert f"Showing rows 1-{len(data['hits'])} of {data['nbHits']}." in out  # the site's own total
    assert f"**Next page:** {url}?page=2" in out
    assert "- **Store:** Sobeys Torbay Road, St. John's, NL (store 0320)" in out
    rows = [line for line in out.splitlines() if re.match(r"\| \d+ \|", line)]
    assert len(rows) == len(data["hits"])
    for hit in data["hits"]:
        assert f"https://www.sobeys.com/products/{hit['pageSlug']}" in out
        assert hit["upc"].split(",")[0] in out
    assert "| $1.99 | $2.99 |" in rows[3] and "Sale price (ends 2026-12-31)" in rows[3]
    assert search.await_args.args[0] is SOBEYS.source
    assert search.await_args.args[1] == sobeys.listing_request(SOBEYS, parse_url(url), 0)


async def test_listing_pages_by_the_page_parameter_and_algolias_page_count():
    # Pantry, page 10 of the 59 Algolia counts for its 5813 products (2026-12-09)
    url = "https://www.sobeys.com/products/category/Pantry?page=10"
    result, search = await _run_listing(url, "site_sobeys_listing_pantry_p10.json")
    assert search.await_args.args[1]["page"] == 9
    out = result["content"]
    assert "- **Page:** 10" in out and "Showing rows 901-" in out and "of 5813." in out
    assert "**Next page:** https://www.sobeys.com/products/category/Pantry?page=11" in out


async def test_search_listing_and_its_next_link_keep_the_query():
    url = "https://www.sobeys.com/?query=cheerios&tab=products"
    result, search = await _run_listing(url, "site_sobeys_listing_search.json")
    out = result["content"]
    assert out.startswith('# Sobeys search: "cheerios"')
    assert "**Next page:** https://www.sobeys.com/?query=cheerios&tab=products&page=2" in out
    assert search.await_args.args[1]["query"] == "cheerios"
    assert "cheerios-cereal-honey-nut-416-g" in out


async def test_percent_encoded_slugs_stay_valid_links():
    # The index's own slug carries "crème" (2026-12-09)
    result, _ = await _run_listing("https://www.sobeys.com/?query=cheerios&tab=products", "site_sobeys_listing_creme.json")
    assert "https://www.sobeys.com/products/cheerios-protein-cereal-cookies---cr%C3%A8me--317-g" in result["content"]


async def test_store_codes_in_a_listing_are_never_shown_as_upcs():
    # "banana" search: a bunch's record lists three packers' barcodes and the store's 204011000008; Baking Bananas
    # has only the store's 204238000003
    result, _ = await _run_listing("https://www.sobeys.com/?query=banana&tab=products", "site_sobeys_listing_banana.json")
    rows = [line for line in result["content"].splitlines() if line.startswith("| 1 |") or line.startswith("| 2 |")]
    assert "| 717524111128, 074904040110, 042003903605 |" in rows[0] and "204011000008 is assigned by the store" in rows[0]
    assert "Baking Bananas" in rows[1] and "| - | Out of stock |" in rows[1]
    assert "204238000003 is assigned by the store" in rows[1] and "| 204238000003 |" not in rows[1]


async def test_page_past_the_end_is_an_error():
    # "cheerios" counts 165 in 2 pages; page 6 answers no hits (2026-12-09)
    result, _ = await _run_listing("https://www.sobeys.com/?query=cheerios&tab=products&page=6",
                                   "site_sobeys_listing_past_end.json")
    assert result == {"error": "Sobeys counts 165 products for 'cheerios' but page 6 is empty (last page: 2)"}


async def test_empty_category_is_an_error_not_an_empty_listing():
    # A category the site does not have answers 0 hits; the store itself still holds its products (2026-12-09)
    result, search = await _run_listing("https://www.sobeys.com/products/category/Pantry/Breakfast__Unicorns",
                                        "site_sobeys_listing_unknown_category.json", "site_sobeys_store_probe_0320.json")
    assert "lists no products for category 'Pantry > Breakfast Unicorns'" in result["error"]
    probe = search.await_args_list[1].args[1]
    assert probe["filters"] == f"storeId:{SOBEYS.store_id}" and probe["hitsPerPage"] == 0


async def test_empty_search_is_a_stated_zero_not_an_error():
    result, search = await _run_listing("https://www.sobeys.com/?query=zzqxkvjw&tab=products",
                                        "site_sobeys_listing_nomatch.json", "site_sobeys_store_probe.json")
    assert "0 rows on this page of 0 total." in result["content"]
    assert "holds no product matching this query" in result["content"]
    assert search.await_count == 2  # the search, and the store's own count


@pytest.mark.parametrize("page", ["0", "-1", "x", ""])
async def test_bad_page_parameter_is_an_error(page):
    search = AsyncMock()
    with patch.object(sobeys, "search_page", search):
        result = await sobeys.handle(f"https://www.sobeys.com/?query=a&tab=products&page={page}", timeout=60)
    assert "not a page number" in result["error"]
    search.assert_not_awaited()


@pytest.mark.parametrize("message", ["Sobeys search is rate limited (HTTP 429); not asking again for 60s", "refused (HTTP 403)"])
async def test_source_errors_are_reported(message):
    with patch.object(sobeys, "search_page", AsyncMock(side_effect=SourceError(message))):
        result = await sobeys.handle("https://www.sobeys.com/products/category/Pantry", timeout=60)
    assert result == {"error": message}


async def test_unserved_url_returns_none():
    assert await sobeys.handle("https://www.sobeys.com/flyer", timeout=60) is None
    assert await food_page.get_grocery("https://www.sobeys.com/flyer", timeout=60) is None


async def test_get_grocery_tags_the_site():
    with patch.object(sobeys, "search_page", AsyncMock(return_value=_listing("site_sobeys_listing_search.json"))):
        result = await food_page.get_grocery("https://www.sobeys.com/?query=cheerios", timeout=60)
    assert result["site"] == "sobeys" and result["content"].startswith('# Sobeys search: "cheerios"')


async def test_every_banner_uses_its_own_key_origin_and_store():
    keys = {b.source.api_key for b in BANNERS.values()}
    assert len(keys) == len(BANNERS)
    for banner in BANNERS.values():
        assert banner.source.site == banner.origin
        assert banner.source.headers["Origin"] == banner.origin
    assert BANNERS["iga"].source.app_id == "L0APUSIH50"
    assert {b.source.app_id for k, b in BANNERS.items() if k != "iga"} == {"ACSYSHF8AU"}
    assert len({b.store_id for b in BANNERS.values()}) == len(BANNERS)
    # a promotion's end is the store's calendar day, in the store's province
    assert BANNERS["safeway"].tz == "America/Vancouver" and BANNERS["sobeys"].tz == "America/St_Johns"


# ------------------------------------------------------------------ algolia.search_page


async def test_search_page_sends_one_request_and_returns_the_result():
    from fetchaller.food import algolia

    answer = _text("site_sobeys_listing_search.json")
    request = sobeys.listing_request(SOBEYS, parse_url("https://www.sobeys.com/?query=cheerios&tab=products"), 0)
    session = SimpleNamespace(post=AsyncMock(return_value=_resp(200, answer)))
    with patch.object(algolia, "_get_session", AsyncMock(return_value=session)):
        result = await algolia.search_page(SOBEYS.source, request)
    assert result["nbHits"] == json.loads(answer)["results"][0]["nbHits"]
    body = json.loads(session.post.await_args.kwargs["body"])
    assert body == {"requests": [request]}
    assert session.post.await_args.kwargs["headers"]["Origin"] == "https://www.sobeys.com"


# --- the limiters and the caller's deadline


async def test_a_paced_second_call_fails_fast_with_the_reason_not_a_bare_timeout(virtual_clock):
    """With a real interval and a deadline that cannot cover the wait, the error names the limiter."""
    limiter = SOBEYS.page_limiter
    limiter._min_interval = 30.0
    limiter._last_time = time.monotonic()
    session = _Session(_resp(200, _text("site_sobeys_product_annie.html")))
    started = time.monotonic()
    async with asyncio.timeout(10):
        result = await _handle_timeout(f"https://www.sobeys.com/products/{ANNIE}", session, timeout=5)
    assert time.monotonic() - started < 1.0
    assert "allows one request every 30s" in result["error"] and "Raise the timeout" in result["error"]
    session.get.assert_not_awaited()


async def test_the_request_timeout_is_what_is_left_after_the_wait(virtual_clock):
    limiter = SOBEYS.page_limiter
    limiter._min_interval = 1.0
    limiter._last_time = time.monotonic()
    session = _Session(_resp(200, _text("site_sobeys_product_annie.html")))
    result = await _handle_timeout(f"https://www.sobeys.com/products/{ANNIE}", session, timeout=6)
    assert "content" in result
    sent = session.get.await_args.kwargs["timeout"]
    assert sent <= 6 - 0.9  # a stale 6.0 would be sent if the wait were not subtracted


async def test_a_paced_algolia_call_fails_fast_when_the_deadline_cannot_cover_the_wait(virtual_clock):
    SOBEYS.source.limiter._min_interval = 30.0
    SOBEYS.source.limiter._last_time = time.monotonic()
    started = time.monotonic()
    result = await sobeys.handle("https://www.sobeys.com/products/category/Pantry", timeout=5)
    assert time.monotonic() - started < 1.0
    assert "allows one request every 30s" in result["error"]


async def _handle_timeout(url, session, timeout):
    with _install({None: session}):
        return await sobeys.handle(url, timeout=timeout)


# --- French IGA pages


IGA_FR_SLUG = "cheerios-céréales-au-miel-et-aux-noix-416-g"
IGA_FR = "https://www.iga.ca/fr/produits/cheerios-c%C3%A9r%C3%A9ales-au-miel-et-aux-noix-416-g"


@pytest.mark.parametrize("url,kind", [
    (IGA_FR, "fr_product"),
    ("https://www.iga.ca/fr/produits/categorie/Epicerie", "fr_unserved"),
    ("https://www.iga.ca/fr/?query=lait&tab=products", "fr_unserved"),
])
def test_french_iga_shapes_are_recognised(url, kind):
    assert parse_url(url).kind == kind


@pytest.mark.parametrize("url", ["https://www.sobeys.com/fr/produits/x", "https://www.iga.ca/fr/", "https://www.iga.ca/fr/produits"])
def test_french_shapes_elsewhere_fall_through(url):
    assert parse_url(url) is None


async def test_french_iga_product_is_read_from_its_own_embedded_record_in_one_request():
    # A real French page (2026-12-09): its embedded record carries the French slug
    session = _Session(_resp(200, _text("site_iga_product_fr_cheerios.html")))
    result = await _handle(IGA_FR, session)
    out = result["content"]
    assert out.startswith("# Cheerios Céréales au miel et aux noix 416 g")
    assert "- **UPC:** 065633234512" in out and "IGA Sobeys Capital inc. (Westmount), QC (store 8253)" in out
    assert session.get.await_count == 1
    assert session.get.await_args.args[0] == IGA_FR


async def test_french_listings_are_reported_with_the_english_url():
    for url, needle in (("https://www.iga.ca/fr/?query=lait&tab=products", "iga.ca/?query=lait&tab=products"),
                        ("https://www.iga.ca/fr/produits/categorie/Epicerie", "/products/category/")):
        with patch.object(sobeys, "search_page", AsyncMock()) as search:
            result = await sobeys.handle(url, timeout=60)
        assert needle in result["error"] and "French" in result["error"]
        search.assert_not_awaited()


def _throwaways(page: str, transports=None):
    """Patch the French transport factory: each French read gets a new session answering ``page``."""
    made = []

    def throwaway(banner):
        transport = sobeys._transport(banner)
        session = _Session(_resp(200, page))
        transport.sessions[None] = session
        made.append(session)
        if transports is not None:
            transports.append(transport)
        return transport

    return patch.object(sobeys, "_throwaway", throwaway), made


async def test_french_pages_use_a_throwaway_session_and_english_pages_the_shared_one():
    # IGA's English page for the same cereal (2026-12-09)
    shared = _Session(_resp(200, _text("site_iga_product_cheerios.html")))
    sobeys.TRANSPORTS["iga"].sessions[None] = shared
    patcher, made = _throwaways(_text("site_iga_product_fr_cheerios.html"))
    with patcher:
        assert "content" in await sobeys.handle(IGA_FR, timeout=60)
        english = await sobeys.handle("https://www.iga.ca/products/cheerios-cereal-honey-nut-416-g", timeout=60)
    assert english["content"].startswith("# Cheerios Cereal Honey Nut 416 g")
    assert len(made) == 1 and made[0].get.await_count == 1 and shared.get.await_count == 1


def _redirect(name: str):
    """A recorded 307: its status, Location and body."""
    data = json.loads(_text(name))
    return SimpleNamespace(status_code=data["status"], text=data["body"], challenge_type=None,
                           headers={"location": data["location"]})


async def test_a_french_redirect_is_followed_once_within_the_banner():
    """2026-12-10, the module's own read of https://www.iga.ca/fr/produits/cheerios-cereal-honey-nut-416-g (an English
    slug on a French path): IGA answers 307 to the French slug, encoding its é twice (c%25C3%25A9), and the page there
    is the product. The hop is sent as IGA wrote it, shown at the page's single-encoded address."""
    english_slug = "https://www.iga.ca/fr/produits/cheerios-cereal-honey-nut-416-g"
    session = _Session(_redirect("site_iga_fr_redirect.json"), _resp(200, _text("site_iga_product_fr_redirected.html")))
    out = (await _handle(english_slug, session))["content"]
    assert out.startswith("# Cheerios Céréales au miel et aux noix 416 g") and "- **UPC:** 065633234512" in out
    assert [c.args[0] for c in session.get.await_args_list] == [
        english_slug, "https://www.iga.ca/fr/produits/cheerios-c%25C3%25A9r%25C3%25A9ales-au-miel-et-aux-noix-416-g"]
    assert (f"IGA redirected {english_slug} to {IGA_FR}; that page is shown.") in out
    assert f"- **URL:** {IGA_FR}" in out


async def test_a_redirect_onto_another_kind_of_page_is_an_error_naming_it():
    # 2026-12-10: IGA's answer to https://www.iga.ca/products/cheerios-cereal-honey-nut-416-g on a session holding its
    # French language cookie (NEXT_LOCALE=fr): a 307 to the French path, which is not an English product page
    result = await _handle("https://www.iga.ca/products/cheerios-cereal-honey-nut-416-g",
                           _Session(_redirect("site_iga_en_redirect_to_fr.json")))
    assert result == {"error": "IGA product page answered HTTP 307, redirecting to "
                               "/fr/produits/cheerios-cereal-honey-nut-416-g"}


async def test_a_french_product_iga_does_not_have_is_its_404():
    # https://www.iga.ca/fr/produits/zzqx-produit-inexistant-999-g, 2026-12-10
    url = "https://www.iga.ca/fr/produits/zzqx-produit-inexistant-999-g"
    result = await _handle(url, _Session(_resp(404, _text("site_iga_product_fr_404.html"))))
    assert result == {"error": f"IGA has no product page at {url} (HTTP 404)"}


async def test_the_throwaway_french_session_is_dropped_after_the_read():
    transports = []
    patcher, made = _throwaways(_text("site_iga_product_fr_cheerios.html"), transports)
    with patcher:
        assert "content" in await sobeys.handle(IGA_FR, timeout=60)
    assert made[0].get.await_count == 1 and not transports[0].sessions


async def test_search_marks_the_rows_without_the_query_words():
    # "honey" (2026-12-10): honeys first, then syrups and jams the index ranks on other fields
    result, _ = await _run_listing("https://www.sobeys.com/?query=honey&tab=products", "site_sobeys_listing_honey.json")
    marked = [line for line in result["content"].splitlines() if "none of the query words in the name or brand" in line]
    assert len(marked) == 3 and not any("Honey" in line.split("|")[2] for line in marked)
