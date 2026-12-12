"""Loblaw (PC Express) banner sites: URL matching, product, category and search pages.

Fixtures in tests/fixtures/food/loblaw_site_*.json are real api.pcexpress.ca answers, trimmed to the fields
the reader reads (images, descriptions of rows and analytics dropped; some tile and row lists cut, with the
site's real counts; a last page keeps every row). Captured with plain wafer through each banner's default store:
No Frills 3787 (2026-12-06/07: ``product_kefir``/``_kg``/``_yop``, ``listing_leaf``, ``search``, ``search_p1``/``_p2``,
``search_none``, ``search_past_end``, the two ``loblaw_error_*``; 2026-12-10: ``product_sale``), Valu-mart 7975
(2026-12-07: ``listing_member``, ``search_last``), Atlantic Superstore 0379 (2026-12-09: ``listing_past_end``),
and on 2026-12-10 Loblaws 1050 (``listing_parent``), Superstore 1033 (``listing_capped``, ``listing_unknown``),
Zehrs 0515 (``product_cereal``), Your Independent Grocer 2682 (``product_fats``), Dominion 0924
(``search_deposit``, ``product_deposit``), No Frills 3787 (``product_bananas``) and Atlantic Superstore 0379
(``listing_empty_leaf``, ``listing_empty_parent``, its ad slots dropped); Independent City Market 7522 on 2026-12-07
(``listing_last_page``).
A test renders a fixture as its own banner's page; a request test that needs no answer gets a status-only failure.
No fixture was edited.
"""

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import wafer

from fetchaller.food import loblaw as pcx
from fetchaller.food import page as food_page
from fetchaller.food._base import SourceError
from fetchaller.food.sites import loblaw as site
from fetchaller.food.sites.loblaw import BANNERS, parse_url
from tests.conftest import HANDLER_TIMEOUT

FIXTURES = Path(__file__).parent / "fixtures" / "food"
KEFIR = "https://www.nofrills.ca/en/kefir-plain-probiotic-fermented-milk/p/20840914003_EA"
BACON = "https://www.nofrills.ca/en/food/meat/bacon/c/59252"
BEEF = "https://www.nofrills.ca/en/food/meat/beef/c/28174"
MEAT = "https://www.loblaws.ca/en/food/meat/c/27998"
SEARCH = "https://www.nofrills.ca/en/search?search-bar=kefir"
ZEHRS = "https://www.zehrs.ca/en/cinnamon-toast-crunch-breakfast-cereal-family-size/p/21103492_EA"
VINTA = "https://www.nofrills.ca/en/vinta-snacks-original-crackers/p/20326033004_EA"
YOP = "https://www.nofrills.ca/en/yop-drinkable-yogurt-1-5-m-f-mango/p/21757951_EA"
HUMMUS = "https://www.yourindependentgrocer.ca/en/traditional-hummus/p/20501132_EA"


def fx(name: str) -> dict:
    return json.loads((FIXTURES / f"loblaw_site_{name}.json").read_text())


def _on_day(monkeypatch, day: int) -> None:
    """The ``date`` a recorded request carried: noon in Ontario on 2026-12-<day>."""
    monkeypatch.setattr(pcx, "_now", lambda: datetime(2026, 12, day, 17, tzinfo=UTC))


def _no_answer(*args, **kwargs):
    """A request test's status-only failure: no site data stands in for an answer the site never gave."""
    raise SourceError("answered HTTP 503")


def _grid(data: dict) -> dict:
    return data["layout"]["sections"]["productListingSection"]["components"][0]["data"]["productGrid"]


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize("banner", list(BANNERS.values()), ids=list(BANNERS))
def test_every_banner_serves_its_three_page_types(banner):
    assert banner.key in pcx.BANNERS and pcx.BANNERS[banner.key][0] == f"https://{banner.host}"
    for host in (banner.host, banner.host.removeprefix("www.")):
        product = parse_url(f"https://{host}/en/some-slug/p/20840914003_EA")
        assert (product.banner, product.kind, product.code, product.lang) == (banner, "product", "20840914003_EA", "en")
        category = parse_url(f"https://{host}/en/food/meat/c/27998?navid=flyout-L2-meat")
        assert (category.kind, category.code, category.page) == ("category", "27998", 1)
        assert category.ignored == ()
        search = parse_url(f"https://{host}/en/search?search-bar=kefir")
        assert (search.kind, search.query) == ("search", "kefir")


def test_french_and_paged_urls():
    fr = parse_url("https://www.maxi.ca/fr/alimentation/viandes/c/28000?page=3")
    assert (fr.lang, fr.kind, fr.page) == ("fr", "category", 3)
    assert parse_url("https://www.maxi.ca/fr/produit/p/20840914003_KG").code == "20840914003_KG"
    assert parse_url("https://www.nofrills.ca/en/search?search-bar=  kefir   milk ").query == "kefir milk"


def test_unapplied_parameters_are_named():
    target = parse_url("https://www.nofrills.ca/en/food/meat/c/27998?sort=price-asc&page=2&utm_source=x&navid=y")
    assert target.ignored == ("sort",) and target.page == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://www.nofrills.ca/",
        "https://www.nofrills.ca/en/",
        "https://www.nofrills.ca/sitemap.xml",
        "https://www.nofrills.ca/robots.txt",
        "https://www.nofrills.ca/en/help/contact",
        "https://www.nofrills.ca/en/cart",
        "https://www.nofrills.ca/en/food/meat/c/27998?page=0",
        "https://www.nofrills.ca/en/food/meat/c/27998?page=abc",
        "https://www.nofrills.ca/en/food/meat/c/not-a-number",
        "https://www.nofrills.ca/en/x/p/",
        "https://www.nofrills.ca/en/x/p/abc?x=1#top",
        "https://www.nofrills.ca/en/a/b/p/20840914003_EA",
        "https://www.nofrills.ca/de/x/p/20840914003_EA",
        "ftp://www.nofrills.ca/en/x/p/20840914003_EA",
        "https://api.pcexpress.ca/pcx-bff/api/v1/products/20840914003_EA",
        "https://www.sobeys.com/products/some-slug",
        "https://www.costco.ca/search?keyword=kefir",
        "https://example.com/en/x/p/20840914003_EA",
    ],
)
def test_other_urls_fall_through(url):
    assert not site.matches(url)


def test_category_without_a_path_before_c_is_served():
    target = parse_url("https://www.fortinos.ca/en/c/59853?navid=flyout-L3-Feminine-care")
    assert (target.kind, target.code, target.lang, target.path) == ("category", "59853", "en", "/en/c/59853")
    assert site._category_url(target, 2) == "https://www.fortinos.ca/en/c/59853?page=2"
    assert parse_url("https://www.maxi.ca/fr/c/28000").lang == "fr"


def test_urls_without_a_language_segment_default_to_en():
    product = parse_url("https://www.loblaws.ca/protein-chocolate-granola-boost-cereal/p/20631288004_EA")
    assert (product.kind, product.lang, product.code) == ("product", "en", "20631288004_EA")
    search = parse_url("https://www.loblaws.ca/search?search-bar=kefir")
    assert (search.kind, search.lang, search.query) == ("search", "en", "kefir")
    assert site._search_url(search, 2) == "https://www.loblaws.ca/en/search?search-bar=kefir&page=2"
    cat = parse_url("https://www.loblaws.ca/food/pantry/cereal-breakfast/c/28183")
    assert (cat.kind, cat.code, cat.path) == ("category", "28183", "/en/food/pantry/cereal-breakfast/c/28183")
    assert site._category_url(cat, 2) == "https://www.loblaws.ca/en/food/pantry/cereal-breakfast/c/28183?page=2"
    assert not site.matches("https://www.loblaws.ca/de/x/p/20631288004_EA")
    assert not site.matches("https://www.loblaws.ca/a/b/p/20631288004_EA")


@pytest.mark.parametrize("path", ["/en/collection/mart-asia", "/fr/collection/x", "/en/deals/all", "/deals", "/collection/y"])
async def test_collection_and_deals_pages_are_an_explicit_error_not_a_challenge(path):
    url = f"https://www.atlanticsuperstore.ca{path}"
    assert site.matches(url)
    result = await site.handle(url, timeout=5)
    assert "not read by fetchaller" in result["error"] and "Atlantic Superstore" in result["error"]


def test_registered_for_fetch_dispatch():
    assert any(s.name == "loblaw" for s in food_page.SITES)
    assert food_page.is_grocery(KEFIR)


# ------------------------------------------------------------------ product


def _product_text(name: str, url: str = KEFIR) -> str:
    return site.render_product_page(fx(name), parse_url(url), url)


def test_product_page_gives_every_field_and_names_the_store():
    out = _product_text("product_kefir")
    assert out.startswith("# Kefir Plain Probiotic Fermented Milk")
    for expected in (
        "**Brand:** President's Choice", "**Size:** 1 l", "**UPC:** 060383138011",
        "**Category:** Food > Dairy & Eggs > Yogurt > Probiotic & Health Yogurt",
        "**Price:** $4.79 (CAD)", "**Unit price:** $0.48/100ml",
        "Chris & Tanya's NOFRILLS Renfrew, ON (store 3787)", "**Availability:** In stock",
        "Special price until 2026-12-30", "**Calories:** 90", "| Calcium | 250 mg | 19% |",
        "## Description", "The lore goes, kefir",
    ):
        assert expected in out
    # The ingredients are French on the English page, and the output says so.
    assert "Ingrédients : Lait Écrémé" in out
    assert "appear to be in French on the English product page" in out
    assert "<p>" not in out and "<br" not in out


def test_french_page_does_not_call_french_ingredients_a_mismatch():
    # a /fr/ product page sends the same request as its /en/ page (lang=en), so the No Frills answer is its own
    out = _product_text("product_kefir", "https://www.nofrills.ca/fr/kefir-plain-probiotic-fermented-milk/p/20840914003_EA")
    assert "Ingrédients : Lait Écrémé" in out
    assert "English product page" not in out
    assert "read from the site's English record" in out
    assert "Chris & Tanya's NOFRILLS Renfrew, ON (store 3787)" in out


def test_item_without_a_label_says_so_instead_of_rendering_empty():
    out = _product_text("product_yop", YOP)
    assert "**Price:** $1.00 (CAD)" in out and "**Availability:** Low stock" in out
    assert "Loblaw gives no ingredients for this item." in out
    assert "Loblaw gives no Nutrition Facts for this item." in out
    assert "**Label complete:** no" in out
    assert "Special price" not in out  # a REGULAR price is not a sale


def test_product_page_says_each_note_once_under_one_notes_heading():
    # live 2026-12-09: maxi.ca /fr/ yop had two "## Notes" and said "gives no ingredients" twice;
    # a weighed item repeated its UPC line under Notes
    yop = _product_text("product_yop", YOP.replace("/en/", "/fr/"))
    assert yop.count("## Notes") == 1 and "read from the site's English record" in yop
    assert yop.count("Loblaw gives no ingredients for this item.") == 1
    assert yop.count("Loblaw gives no Nutrition Facts for this item.") == 1
    kg = _product_text("product_kg", "https://www.nofrills.ca/en/x/p/21389491_KG")
    assert kg.count("23799301 is assigned by the store") == 1 and "- **UPC:** - (" in kg


def test_the_upc_line_gives_its_reason_without_repeating_its_dash():
    # live 2026-12-09: "- **UPC:** - (The site's code ... not a manufacturer's UPC. No UPC is shown.)"
    kg = _product_text("product_kg", "https://www.nofrills.ca/en/x/p/21389491_KG")
    line = next(x for x in kg.splitlines() if x.startswith("- **UPC:**"))
    assert line.endswith("not a manufacturer's UPC.)") and "No UPC is shown" not in kg


def test_weighted_item_price_is_the_pack_estimate_with_both_unit_prices():
    out = _product_text("product_kg", "https://www.nofrills.ca/en/x/p/21389491_KG")
    assert "**Price:** about $13.51 (CAD)" in out
    assert "$26.43/kg ; $11.99/lb" in out
    assert "average weight (0.511 kg)" in out
    assert "**Size:** -" in out and "**Brand:** -" in out
    assert "**Availability:** Out of stock" in out


def test_store_assigned_gtin_of_a_weighed_item_is_not_shown_as_a_upc():
    out = _product_text("product_kg", "https://www.nofrills.ca/en/x/p/21389491_KG")
    assert "**UPC:** 000023799301" not in out and "23799301 is assigned by the store" in out


async def test_search_url_without_a_query_is_an_error_not_the_challenged_page():
    result = await site.handle("https://www.nofrills.ca/en/search?search-bar=", timeout=10)
    assert "needs a query" in result["error"]


def test_sale_member_price_promotion_and_badge_come_from_the_offer():
    # No Frills 3787, 2026-12-10: a SPECIAL price with its WAS price, a member-only price, a PC Optimum promotion
    out = site.render_product_page(fx("product_sale"), parse_url(VINTA), VINTA)
    for expected in ("- **Price:** $2.25 (CAD)", "- **Was:** $2.50", "Special price until 2026-12-16",
                     "Member-only price: $2.00", "Promotion: PC Optimum Points", "Badge: SAVE $0.25",
                     "Chris & Tanya's NOFRILLS Renfrew, ON (store 3787)"):
        assert expected in out


def test_every_nutrient_the_panel_gives_is_rendered():
    # Zehrs 0515 and Your Independent Grocer 2682, 2026-12-10
    out = site.render_product_page(fx("product_cereal"), parse_url(ZEHRS), ZEHRS)
    for row in ("| Thiamine | 0.075 mg | 6% |", "| Vitamin B6 | 0.25 mg | 15% |", "| Vitamin B12 | 0 µg | 0% |",
                "| Phosphorus | 100 mg | 8% |", "| Zinc | 0.5 mg | 5% |", "| Calcium | 150 mg | 12% |"):
        assert row in out
    # the panel's "0 %" beside 33 g of carbohydrate is PC Express's filler, not a daily value
    assert "| Carbohydrate | 33 g | - |" in out
    assert "Zehrs Hiway Centre, Kitchener, ON (store 0515)" in out
    fats = site.render_product_page(fx("product_fats"), parse_url(HUMMUS), HUMMUS)
    assert "| Monounsaturated fat | 2 g | - |" in fats and "| Polyunsaturated fat | 1.5 g | - |" in fats


# ------------------------------------------------------------------ category


def test_leaf_category_lists_every_tile_with_site_count_and_next_page():
    target = parse_url(BEEF + "?navid=flyout&page=2")
    out = site.render_category(fx("listing_leaf"), target, BEEF)
    assert "# No Frills: Beef" in out and "- **Page:** 2" in out
    assert "Showing rows 49-50 of 97." in out
    # The next page keeps the category's own path and drops the navigation parameter.
    assert f"**Next page:** {BEEF}?page=3" in out
    assert "| 49 | Beef Outside Round Fast Fry Steaks, Club Pack | - | - | about $13.51 | - | $26.43/1kg $11.99/1lb |" in out
    assert "| 50 | Angus Beef Meatballs | President's Choice | 907 g | $20.00 | $20.99 | $2.21/100g |" in out
    assert "Out of Stock" in out and "SAVE $0.99 (until 2026-12-30)" in out
    assert "Chris & Tanya's NOFRILLS Renfrew, ON (store 3787)" in out
    assert "carry no UPC" in out
    assert out.count("/p/") == 2


def test_last_page_has_no_next_page():
    """Independent City Market 7522 (the banner's own default), 2026-12-07: page 2 of Pantry & Spices
    (POST v2/listingPage/58310, from 2), hasMore false, 20 counted tiles and one sponsored."""
    url = "https://www.independentcitymarket.ca/en/food/international-foods/south-asian-foods/pantry-spices/c/58310"
    out = site.render_category(fx("listing_last_page"), parse_url(url + "?page=2"), url)
    assert "Showing rows 49-68 of 68, plus 1 sponsored placement (not numbered)." in out
    assert "**Last page:** there is no next page." in out
    assert "Next page" not in out
    assert "Independent City Market Bloor, Toronto, ON (store 7522)" in out


def test_parent_category_shows_carousels_and_its_subcategories():
    # Loblaws 1050, 2026-12-10: the second carousel's second tile is sponsored
    out = site.render_category(fx("listing_parent"), parse_url(MEAT), MEAT)
    assert "# Loblaws: Meat" in out
    assert "5 rows on this page, plus 1 sponsored placement (not numbered) (the site gives no total)." in out
    assert "curated carousels" in out
    assert "Subcategories: Bacon: https://www.loblaws.ca/en/food/meat/bacon/c/59252" in out
    assert "| 1 | Beef Wellie Bites |" in out and "| 5 | Popcorn Chicken, Fully Cooked |" in out
    assert "| - | Chicken Thighs Southern Style Bbq Tennessee Whisky (Sponsored) |" in out
    assert "Loblaws Baseline Road, Ottawa, ON (store 1050)" in out


def test_counted_but_empty_category_page_is_an_error():
    # Atlantic Superstore 0379, 2026-12-09: Beef page 9 answered its count of 134 and no tiles
    url = "https://www.atlanticsuperstore.ca/en/food/meat/beef/c/28174"
    with pytest.raises(SourceError, match="counts 134 products in Beef but page 9 has none"):
        site.render_category(fx("listing_past_end"), parse_url(url + "?page=9"), url)


def test_french_listing_says_its_names_are_english():
    # a category request carries no language, so the /fr/ page of No Frills' Beef sends the request of its /en/ page
    url = "https://www.nofrills.ca/fr/food/meat/beef/c/28174"
    out = site.render_category(fx("listing_leaf"), parse_url(url + "?page=2"), url)
    assert "English strings" in out and "https://www.nofrills.ca/fr/beef-outside" in out


def test_unapplied_url_parameter_is_stated_in_the_listing():
    out = site.render_category(fx("listing_leaf"), parse_url(BEEF + "?sort=price-asc&page=2"), BEEF)
    assert "not applied by this reader: sort" in out


# ------------------------------------------------------------------ search


def test_search_rows_carry_upc_with_check_digit_and_mark_sponsored():
    out = site.render_search(fx("search"), parse_url(SEARCH), SEARCH)
    assert "# No Frills: search kefir" in out
    assert "Showing rows 1-4 of 118, plus 1 sponsored placement (not numbered)." in out
    assert f"**Next page:** {SEARCH}&page=2" in out
    # 06038313801 + GS1 check digit 1; the product page's own GTIN confirms it.
    assert "| 060383138011 |" in out
    assert fx("product_kefir")["gtin"].endswith("060383138011")
    assert "(Sponsored)" in out and "| $6.99 |" in out
    assert "Out of stock" in out and "Special price" in out
    assert out.count("/p/") == 5


def test_search_marks_the_rows_without_the_query_words():
    out = site.render_search(fx("search"), parse_url(SEARCH), SEARCH)
    marked = [line for line in out.splitlines() if "none of the query words in the name or brand" in line]
    assert len(marked) == 1 and "Frozen Greek Yogurt" in marked[0] and "Search ranks rather than filters" in out


def test_a_middle_search_page_links_on_and_the_last_page_does_not():
    crackers = "https://www.nofrills.ca/en/search?search-bar=crackers"
    two = site.render_search(fx("search_p2"), parse_url(crackers + "&page=2"), crackers)
    assert "Showing rows 49-96 of 315." in two and f"**Next page:** {crackers}&page=3" in two
    soup = "https://www.valumart.ca/en/search?search-bar=soup"  # Valu-mart 7975, 2026-12-07: 42 results, one page
    last = site.render_search(fx("search_last"), parse_url(soup), soup)
    assert "Showing rows 1-39 of 42" in last and "**Last page:** there is no next page." in last


def test_search_with_no_results_says_so():
    url = "https://www.nofrills.ca/en/search?search-bar=00065684116157"
    out = site.render_search(fx("search_none"), parse_url(url), url)
    assert "The site finds no products for '00065684116157'." in out and "No rows on this page." in out


def test_search_counting_results_it_does_not_return_is_an_error():
    # No Frills 3787, 2026-12-06: page 49 of "yogurt" answered its count of 227 and no rows
    url = "https://www.nofrills.ca/en/search?search-bar=yogurt"
    with pytest.raises(SourceError, match="counts 227 results for 'yogurt' but page 49 has none"):
        site.render_search(fx("search_past_end"), parse_url(url + "&page=49"), url)


# ------------------------------------------------------------------ requests


@pytest.fixture
def request_mock(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(pcx, "_request", mock)
    monkeypatch.setattr(pcx, "_now", lambda: datetime(2026, 12, 7, 17, tzinfo=UTC))  # noon in Ontario
    return mock


async def test_product_request_and_not_carried_error(request_mock):
    request_mock.return_value = fx("product_kefir")
    result = await site.handle(KEFIR, timeout=30)
    assert "# Kefir Plain Probiotic Fermented Milk" in result["content"]
    args, kwargs = request_mock.call_args
    assert args == ("nofrills", "GET", "20840914003_EA")
    assert kwargs["params"] == {"lang": "en", "date": "07122026", "pickupType": "STORE", "storeId": "3787",
                                "banner": "nofrills"}
    request_mock.side_effect = SourceError("No Frills product 20840914003_EA is not carried at this store (3787, HTTP 404)")
    result = await site.handle(KEFIR, timeout=30)
    assert "not found at Chris & Tanya's NOFRILLS Renfrew, ON (store 3787)" in result["error"]
    assert "or the code does not exist" in result["error"]
    assert KEFIR in result["error"]


async def test_french_product_page_reads_the_english_record(request_mock):
    # lang=fr answers no ingredients and a "0 g" serving size, which would render as an empty label.
    request_mock.side_effect = _no_answer
    await site.handle("https://www.maxi.ca/fr/kefir/p/20840914003_EA", timeout=30)
    assert request_mock.call_args.args[0] == "maxi"
    assert request_mock.call_args.kwargs["params"]["lang"] == "en"
    assert request_mock.call_args.kwargs["params"]["storeId"] == "3911"


async def test_category_request_uses_the_listing_page_endpoint_with_a_one_based_page(request_mock):
    request_mock.return_value = fx("listing_leaf")
    await site.handle(BEEF + "?page=2", timeout=30)
    args, kwargs = request_mock.call_args
    assert args == ("nofrills", "POST", "listingPage/28174")
    assert kwargs["base"] == "https://api.pcexpress.ca/pcx-bff/api/v2"
    body = kwargs["json"]
    assert body["listingInfo"]["pagination"] == {"from": 2, "size": 48}
    assert body["fulfillmentInfo"]["storeId"] == "3787" and body["banner"] == "nofrills"
    assert body["fulfillmentInfo"]["date"] == "07122026"


async def test_search_request_uses_a_zero_based_page(request_mock):
    request_mock.side_effect = _no_answer
    await site.handle(SEARCH + "&page=3", timeout=30)
    args, kwargs = request_mock.call_args
    assert args == ("nofrills", "POST", "search")
    assert kwargs["json"]["pagination"] == {"from": 2, "size": 48}
    assert kwargs["json"]["term"] == "kefir" and kwargs["json"]["banner"] == "nofrills"
    assert kwargs["json"]["storeId"] == "3787"


async def test_the_date_sent_is_the_stores_own_calendar_day_not_the_servers(request_mock, monkeypatch):
    # 03:45 UTC on 2026-12-08: still the 7th in Ontario, already the 8th in Newfoundland. The image's clock is UTC,
    # so its own date asked an Ontario store for tomorrow every evening.
    monkeypatch.setattr(pcx, "_now", lambda: datetime(2026, 12, 8, 3, 45, tzinfo=UTC))
    request_mock.side_effect = _no_answer
    await site.handle(SEARCH, timeout=30)
    assert request_mock.call_args.kwargs["json"]["date"] == "07122026"
    await site.handle("https://www.newfoundlandgrocerystores.ca/en/food/meat/beef/c/28174", timeout=30)
    assert request_mock.call_args.kwargs["json"]["fulfillmentInfo"]["date"] == "08122026"


async def test_unmatched_url_returns_none():
    assert await site.handle("https://www.nofrills.ca/en/help", timeout=5) is None


async def test_dispatcher_hands_matching_urls_to_this_site(request_mock):
    request_mock.return_value = fx("search")
    result = await food_page.get_grocery(SEARCH, timeout=30)
    assert result["site"] == "loblaw" and "search kefir" in result["content"]


# ------------------------------------------------------------------ transport errors


@pytest.fixture
def transport(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(wafer, "SyncSession", factory)
    monkeypatch.setattr(pcx.pcexpress_limiter, "_backoff_until", 0.0)
    monkeypatch.setattr(pcx.pcexpress_limiter, "wait", AsyncMock())
    return factory.return_value.__enter__.return_value.request


def _resp(data, status=200, challenge=None, retry_after=None):
    return SimpleNamespace(text=json.dumps(data), status_code=status, challenge_type=challenge,
                           retry_after=retry_after)


async def test_listing_request_goes_to_v2_with_the_banner_headers(transport, monkeypatch):
    _on_day(monkeypatch, 7)  # the day listing_leaf was asked for
    transport.return_value = _resp(fx("listing_leaf"))
    result = await site.handle(BEEF + "?page=2", timeout=30)
    assert "Showing rows 49-50 of 97." in result["content"]
    assert transport.call_args.args == ("POST", "https://api.pcexpress.ca/pcx-bff/api/v2/listingPage/28174")
    assert transport.call_args.kwargs["headers"]["Site-Banner"] == "nofrills"
    assert wafer.SyncSession.call_args.kwargs["embed_origin"] == "https://www.nofrills.ca"


def _real(name: str, status: int):
    """A real PC Express error answer (tests/fixtures/food/loblaw_error_*.json) with the status it came with."""
    return SimpleNamespace(text=(FIXTURES / f"loblaw_error_{name}.json").read_text(), status_code=status,
                           challenge_type=None, retry_after=None)


@pytest.mark.parametrize(
    ("response", "message"),
    [  # a 429 and a challenge are transport conditions (status only, no site data)
        (_resp({}, 429, retry_after=30), "HTTP 429"),
        (_resp({}, 403, challenge="akamai"), "akamai challenge"),
    ],
)
async def test_refusals_are_errors_naming_the_page(transport, response, message):
    transport.return_value = response
    result = await site.handle(BEEF, timeout=30)
    assert message in result["error"]
    assert "No Frills category 28174" in result["error"]


async def test_a_refused_search_gives_the_sites_reason(transport, monkeypatch):
    # No Frills 3787, 2026-12-06: "yogurt" from 960 (page 961) answered 400 with its validation error
    _on_day(monkeypatch, 6)
    transport.return_value = _real("400", 400)
    result = await site.handle("https://www.nofrills.ca/en/search?search-bar=yogurt&page=961", timeout=30)
    assert transport.call_args.kwargs["json"]["pagination"] == {"from": 960, "size": 48}
    assert "HTTP 400 (INVALID_INPUT_PARAMS)" in result["error"] and "No Frills search 'yogurt'" in result["error"]


async def test_product_404_says_not_carried_at_the_store(transport, monkeypatch):
    _on_day(monkeypatch, 6)
    transport.return_value = _real("404", 404)  # No Frills 3787, 2026-12-06, for 99999999_EA
    result = await site.handle("https://www.nofrills.ca/en/x/p/99999999_EA", timeout=30)
    assert "not found at" in result["error"] and "the code does not exist" in result["error"]


# ------------------------------------------------------------------ review fixes


def test_unknown_category_id_is_an_error_not_an_empty_shelf():
    # Superstore 1033, 2026-12-10: 200 with an empty page, a null name and the id echoed back
    url = "https://www.realcanadiansuperstore.ca/en/food/meat/beef/c/28174999"
    with pytest.raises(SourceError, match="Real Canadian Superstore has no category 28174999"):
        site.render_category(fx("listing_unknown"), parse_url(url), url)


def test_sponsored_rows_are_extra_to_the_numbered_organic_rows():
    # No Frills 3787, 2026-12-07: page 1 of "crackers" held 42 organic rows and 8 sponsored ones in its 50 slots
    crackers = "https://www.nofrills.ca/en/search?search-bar=crackers"
    one = site.render_search(fx("search_p1"), parse_url(crackers), crackers)
    assert "Showing rows 1-42 of 313, plus 8 sponsored placements (not numbered)." in one
    assert "| 42 |" in one and "| 43 |" not in one and one.count("(Sponsored)") == 8
    assert f"**Next page:** {crackers}&page=2" in one
    two = site.render_search(fx("search_p2"), parse_url(crackers + "&page=2"), crackers)
    assert "| 49 |" in two and "| 96 |" in two and "| 97 |" not in two


@pytest.mark.parametrize(("upcs", "upc", "note"), [  # codes from real search rows (2026-12-06/07)
    (["4889"], None, "PLU 4889"), (["2616900"], None, "26169002 is assigned by the store"),
    (["307378111253"], "3073781112535", None), (["06810090531"], "068100905311", None),
    (["06038313801"], "060383138011", None),
])
def test_upc_check_digit_only_for_barcode_lengths(upcs, upc, note):
    shown, notes = site._upc_text(upcs)
    assert shown == upc
    assert (note is None and not notes) or any(note in n for n in notes)


def test_member_price_deal_offer_and_deposit_appear_on_search_rows():
    # No Frills 3787, 2026-12-07: the row's dealBadge and its PC Optimum promotion were dropped from search listings
    crackers = "https://www.nofrills.ca/en/search?search-bar=crackers"
    out = site.render_search(fx("search_p1"), parse_url(crackers), crackers)
    vinta = next(line for line in out.splitlines() if "| Vinta Snacks Original Crackers |" in line)
    for text in ("Member price: $2.00", "SAVE $0.25 (until 2026-12-09)", "PC Optimum Offer: PC Optimum Points"):
        assert text in vinta
    soda = "https://www.newfoundlandgrocerystores.ca/en/search?search-bar=soda"  # Dominion 0924, 2026-12-10
    out = site.render_search(fx("search_deposit"), parse_url(soda), soda)
    assert "Deposit: $0.96" in out and "Deposit: $0.08" in out


def test_member_price_and_deals_appear_on_category_tiles():
    # Valu-mart 7975, 2026-12-07: the site sends pcoDeal as plain text ("PC Optimum Offer"), mopDeal as an object
    url = "https://www.valumart.ca/en/food/bakery/cookies-muffins-desserts/c/28148"
    out = site.render_category(fx("listing_member"), parse_url(url + "?page=2"), url)
    muffins = next(line for line in out.splitlines() if "| Banana Chocolate Chunk Muffins |" in line)
    for text in ("Member price: $4.49 Member Price", "Limit 99, after limit $7.50", "PC Optimum Offer"):
        assert text in muffins


def test_a_plu_the_site_writes_as_a_gtin_is_named_as_that_plu():
    """No Frills 3787, 2026-12-10, GET v1/products/20175355001_KG: bananas' GTIN is 00000000040112, PLU 4011 with
    its GS1 check digit. It was called "the store's own item code (40112)"."""
    url = "https://www.nofrills.ca/en/bananas-bunch/p/20175355001_KG"
    out = site.render_product_page(fx("product_bananas"), parse_url(url), url)
    line = next(x for x in out.splitlines() if x.startswith("- **UPC:**"))
    assert "a produce PLU (4011)" in line and "40112" not in line.replace("00000000040112", "")


def test_a_leaf_category_the_store_lists_nothing_in_says_so():
    """Atlantic Superstore 0379, 2026-12-10, POST v2/listingPage/29855 (Wine): totalResults 0, no tiles."""
    url = "https://www.atlanticsuperstore.ca/en/food/beer-wine/wine/c/29855"
    out = site.render_category(fx("listing_empty_leaf"), parse_url(url), url)
    assert "0 rows on this page of 0 total." in out
    assert ("The site lists no products in this category at Atlantic Superstore Joseph Howe Drive, Halifax, NS "
            "(store 0379)") in out


def test_a_parent_category_with_nothing_at_the_store_names_the_store_and_its_subcategories():
    """Atlantic Superstore 0379, 2026-12-10, POST v2/listingPage/28236 (Beer & Wine): navigation and an FAQ, no
    grid and no carousel. The error named neither the store nor where to go."""
    url = "https://www.atlanticsuperstore.ca/en/food/beer-wine/c/28236"
    with pytest.raises(SourceError) as caught:
        site.render_category(fx("listing_empty_parent"), parse_url(url), url)
    message = str(caught.value)
    assert "no products at Atlantic Superstore Joseph Howe Drive, Halifax, NS (store 0379)" in message
    assert "Wine: https://www.atlanticsuperstore.ca/en/food/beer-wine/wine/c/29855" in message


def test_product_offer_shows_a_deposit():
    # Dominion 0924, 2026-12-10
    url = "https://www.newfoundlandgrocerystores.ca/en/low-sodium-club-soda/p/20311645012_EA"
    assert "Deposit: $0.08" in site.render_product_page(fx("product_deposit"), parse_url(url), url)


# ------------------------------------------------------------------ count cap and pacing

FOOD = "https://www.realcanadiansuperstore.ca/en/food/c/27985"


def test_capped_category_count_is_a_floor_and_a_full_page_still_links_on():
    # Superstore 1033, 2026-12-10: page 209 of Food, 48 tiles, totalResults 10000 and hasMore false
    data = fx("listing_capped")
    assert len(_grid(data)["productTiles"]) == 48 and _grid(data)["pagination"]["hasMore"] is False
    out = site.render_category(data, parse_url(FOOD + "?page=209"), FOOD)
    assert "of at least 10000 (the site caps its count)" in out
    assert f"**Next page:** {FOOD}?page=210" in out
    assert "stops counting at 10000" in out


def test_a_count_below_the_cap_is_unchanged():
    out = site.render_category(fx("listing_leaf"), parse_url(BEEF + "?page=2"), BEEF)
    assert "at least" not in out and "caps" not in out


@pytest.fixture
def paced(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(wafer, "SyncSession", factory)
    limiter = pcx.pcexpress_limiter
    monkeypatch.setattr(limiter, "_backoff_until", 0.0)
    monkeypatch.setattr(limiter, "_min_interval", 2.0)
    monkeypatch.setattr(limiter, "_jitter_min", 0.6)  # the most the shipped jitter adds
    monkeypatch.setattr(limiter, "_jitter_max", 0.6)
    monkeypatch.setattr(limiter, "_last_time", 0.0)
    return factory.return_value.__enter__.return_value.request


async def test_a_wait_the_timeout_cannot_cover_fails_fast_naming_the_interval(paced, monkeypatch, virtual_clock):
    monkeypatch.setattr(pcx.pcexpress_limiter, "_min_interval", 30.0)
    monkeypatch.setattr(pcx.pcexpress_limiter, "_last_time", time.monotonic())
    started = time.monotonic()
    result = await site.handle(BEEF, timeout=10)
    assert time.monotonic() - started < 1.0
    assert "allows one request every 30s" in result["error"] and "Raise the timeout" in result["error"]
    paced.assert_not_called()


async def test_two_consecutive_reads_with_a_ten_second_budget_both_succeed(paced, virtual_clock, monkeypatch):
    _on_day(monkeypatch, 7)
    paced.return_value = _resp(fx("listing_leaf"))  # page 2 of Beef, asked for twice
    first = await site.handle(BEEF + "?page=2", timeout=HANDLER_TIMEOUT)
    second = await site.handle(BEEF + "?page=2", timeout=HANDLER_TIMEOUT)
    assert "content" in first and "content" in second
    assert paced.call_count == 2
    assert pcx.pcexpress_limiter.min_interval == 2.0
