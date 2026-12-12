"""Bulk Barn (www.bulkbarn.ca): URL matching, product pages, category and search listings, error paths.

Fixtures tests/fixtures/food/bulkbarn_*: real pages and answers captured with plain wafer. A page is the page itself
with other products' grid items and ``bbp`` records removed (spans of its product script), then every element the
reader's answer does not need: what is left is the site's own text in its order (the script naming ``prodid``,
the province select, the product script, and the price script where the answer reads it). Captured 2026-12-07:
``bulkbarn_product_quinoa.html`` and ``_quinoa_fr.html`` (/en/ and /fr/ Organic Quinoa), ``bulkbarn_category_candy.html``
(Candy, four of its products: one with an 11-digit code, one with no label, one with "0" for its code, one with a
12-digit code: both barcodes without their check digit) and ``bulkbarn_index.html`` (/en/Products). 2026-12-09:
``bulkbarn_product_airheads/palomine/purgum.html``. 2026-12-10: ``bulkbarn_product_almonds.html``;
``bulkbarn_product_404.html`` and ``bulkbarn_category_404.html``, the <title> of the site's 404 page answered to
/en/Products/All/No-Such-Product-99999999 and /en/Products/Categories/No-Such-Category, the URLs their tests read.
The site's XML search answers for "quinoa" (9 items), "nut" (three
of its items kept, in its order) and a keyword with no match (2026-12-07); ``bulkbarn_search_almond.xml`` is the whole
"almond" answer of 2026-12-09. ``bulkbarn_search_blocked.html`` (2026-12-10) is the firewall's block page for kw='
cut to its title, heading and explanation (the visitor's IP and event id not kept). No fixture was edited.
"""

import re
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import bulkbarn
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.bulkbarn.ca"
PRODUCT = f"{SITE}/en/Products/All/Organic-Quinoa-1546"
CATEGORY = f"{SITE}/en/Products/Categories/Candy"
SEARCH = f"{SITE}/cmspages/bulkbarn/search.aspx?kw=quinoa&lang=en"


_SHIPPED_LIMITER = bulkbarn.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(bulkbarn, "limiter", _fast())
    bulkbarn.transport.reset(_fast())
    yield
    bulkbarn.transport.reset()


run = runner(bulkbarn)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        PRODUCT,
        f"{SITE}/Products/All/Organic-Quinoa-1546",
        f"{SITE}/fr/Products/All/Organic-Quinoa-1546",
        f"{SITE}/en/products/all/organic-quinoa-1546?language=fr",
        CATEGORY,
        f"{SITE}/en/Products/Categories/Sugars,Flours-Mixes",
        f"{SITE}/fr/Products/Categories/Nuts/",
        f"{SITE}/en/Products",
        SEARCH,
        f"{SITE}/cmspages/bulkbarn/search.aspx?kw=dark%20chocolate&lang=fr",
        f"{SITE}/cmspages/bulkbarn/search.aspx",
        f"{SITE}/en/Deals",
        f"{SITE}/en/deals/ontario?prov=2",
        f"{SITE}/en/Coupons",
        "https://bulkbarn.ca/en/Products/All/x",
    ],
)
def test_served_shapes_match(url):
    assert bulkbarn.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/",
        f"{SITE}/en/Home",
        f"{SITE}/en/Recipes",
        f"{SITE}/en/Our-Story",
        f"{SITE}/en/Stores/",
        f"{SITE}/en/Products/All",
        f"{SITE}/en/Products/Categories",
        f"{SITE}/en/Products/Categories/Nuts/Almonds",
        f"{SITE}/cmspages/bulkbarn/get_categories.aspx?lang=en",
        f"{SITE}/sitemap.xml",
        f"{SITE}/robots.txt",
        "https://example.com/en/Products/All/x",
        "ftp://www.bulkbarn.ca/en/Products/All/x",
    ],
)
def test_other_urls_fall_through(url):
    assert not bulkbarn.matches(url)


def test_parse_url_fields():
    t = bulkbarn.parse_url(f"{SITE}/fr/Products/All/Organic-Quinoa-1546?prov=13")
    assert (t.kind, t.slug, t.lang) == ("product", "Organic-Quinoa-1546", "fr")
    assert "prov parameter is not applied" in t.notes[0]
    t = bulkbarn.parse_url(f"{SITE}/Products/Categories/Sugars,Flours-Mixes")
    assert (t.kind, t.slug, t.lang) == ("category", "Sugars,Flours-Mixes", "en")
    t = bulkbarn.parse_url(f"{SITE}/cmspages/bulkbarn/search.aspx?kw=%20dark%20%20chocolate&lang=fr")
    assert (t.kind, t.query, t.lang) == ("search", "dark chocolate", "fr")


# ------------------------------------------------------------------ product pages


async def test_product_with_label():
    session = _Session(_resp(200, fixture("bulkbarn_product_quinoa.html")))
    out = (await run(PRODUCT, session))["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("# Organic White Quinoa")
    assert "- **PLU:** 001546" in out
    assert "Barcode (UPC):** - (the site gives no UPC)" in out
    assert "- **Store:** Bulk Barn, Ontario (the province the site assigned)" in out
    assert "publishes no price on its website" in out
    assert "## Ingredients\n\nQuinoa." in out
    assert "**Allergens:** May contain milk." in out
    assert "Per 100 g." in out
    for row in (
        "| Calories | 380 | - |", "| Fat | 6 g | 8% |", "| Saturated fat | 1 g | 5% |", "| Trans fat | 0 g | - |",
        "| Cholesterol | 0 mg | 0% |", "| Sodium | 0 mg | 0% |", "| Carbohydrate | 70 g | 23% |",
        "| Fibre | 7 g | 25% |", "| Sugars | 0 g | 0% |", "| Protein | 14 g | - |", "| Vitamin A | - | 0% |",
        "| Vitamin C | - | 0% |", "| Potassium | 550 mg | 16% |", "| Calcium | 50 mg | 4% |", "| Iron | 5 mg | 28% |",
    ):
        assert row in out
    assert "## Directions" in out and "2 cups Water" in out
    assert "## Usage tips" in out
    assert "Nunavut" not in out  # not one of the three items in the site's price table


async def test_a_serving_that_names_its_grams_has_its_weight():
    # live 2026-12-09: "Serving size: 1/3 cup (50 g)" beside "Serving weight: -"
    out = (await run(f"{SITE}/en/Products/All/Almonds-Dry-Roasted-and-Unsalted-120",
                     _Session(_resp(200, fixture("bulkbarn_product_almonds.html")))))["content"]
    assert "- **Serving size:** 1/3 cup (50 g)" in out and "- **Serving weight:** 50 g" in out


async def test_a_zero_sugar_alcohol_is_the_templates_default_and_not_a_label_row():
    # live 2026-12-09: "| Sugar alcohols | 0 g |"; the page's script hides that row unless the value is above 0
    out = (await run(f"{SITE}/en/Products/All/Almonds-Dry-Roasted-and-Unsalted-120",
                     _Session(_resp(200, fixture("bulkbarn_product_almonds.html")))))["content"]
    assert "| Sugars | 2 g | 2% |" in out and "Sugar alcohol" not in out


async def test_product_page_price_table_item_is_labelled_for_its_provinces_only():
    out = (await run(f"{SITE}/en/Products/All/Almonds-Dry-Roasted-and-Unsalted-120",
                     _Session(_resp(200, fixture("bulkbarn_product_almonds.html")))))["content"]
    assert "The page's own price table lists this item for Nunavut only: regular $13.95/lb ($3.08/100 g)" in out
    assert "for Yukon only: regular $12.95/lb" in out
    assert "Last updated 4/1/19" in out
    assert "- **Price:**" not in out  # no price is claimed for the assigned province
    assert "The site gives no price for this item at Bulk Barn, Ontario" in out


async def test_a_site_code_without_its_check_digit_is_completed_and_marked():
    # the shared rule (upc.site_code, stems): Airheads' 07339001646 is UPC-A 073390016463 less its check digit
    out = (await run(f"{SITE}/en/Products/All/AIRHEADS-SOUR-WATERMELON-20124",
                     _Session(_resp(200, fixture("bulkbarn_product_airheads.html")))))["content"]
    assert "- **UPC:** 073390016463\n" in out
    assert "The site gives 07339001646 without its check digit; completed as UPC-A 073390016463." in out
    assert "- **PLU:** 020124" in out and "Barcode (UPC)" not in out


async def test_product_without_label_says_so_and_does_not_print_zeros():
    out = (await run(f"{SITE}/en/Products/All/Pal-O-Mine-Bar-12554",
                     _Session(_resp(200, fixture("bulkbarn_product_palomine.html")))))["content"]
    assert "gives no ingredients or Nutrition Facts for this item" in out
    assert "| Calories |" not in out
    assert "site code 666593 (not a barcode: a short in-store code)" in out


async def test_zero_filled_placeholder_record_is_not_a_label():
    out = (await run(f"{SITE}/en/Products/All/PUR-Gum-Bubblegum-14451",
                     _Session(_resp(200, fixture("bulkbarn_product_purgum.html")))))["content"]
    assert "placeholder values, not a Nutrition Facts panel" in out
    assert "| Calories |" not in out
    assert "site code" not in out  # "0" means none


async def test_french_product_url_reads_the_french_page_and_notes_prov():
    session = _Session(_resp(200, fixture("bulkbarn_product_quinoa_fr.html")))
    out = (await run(f"{SITE}/fr/Products/All/Organic-Quinoa-1546?prov=13", session))["content"]
    assert session.urls() == [f"{SITE}/fr/Products/All/Organic-Quinoa-1546"]
    assert "prov parameter is not applied" in out


async def test_product_miss_and_server_errors():
    missing = f"{SITE}/en/Products/All/No-Such-Product-99999999"  # 2026-12-10: HTTP 404
    miss = await run(missing, _Session(_resp(404, fixture("bulkbarn_product_404.html"))))
    assert miss == {"error": "Bulk Barn has no product 'No-Such-Product-99999999' (HTTP 404)"}
    err = await run(PRODUCT, _Session(_resp(503, "")))
    assert "HTTP 503" in err["error"]


async def test_challenge_without_solver_is_an_error():
    result = await run(PRODUCT, _Session(_resp(200, "", challenge_type="akamai")))
    assert "challenge" in result["error"]


# ------------------------------------------------------------------ category listings


async def test_category_lists_every_row_and_is_one_page():
    session = _Session(_resp(200, fixture("bulkbarn_category_candy.html")))
    out = (await run(CATEGORY, session))["content"]
    assert session.urls() == [CATEGORY]
    assert out.startswith("# Bulk Barn: Candy")
    assert "Showing rows 1-4 of 4" in out
    assert "**Last page:** there is no next page." in out
    assert "- **Store:** Bulk Barn, Ontario (the province the site assigned)" in out
    for name in ("AIRHEADS SOUR WATERMELON", "Pal-O-Mine Bar", "PUR Gum Bubblegum", "HARIBO PICO BALLA"):
        assert name in out
    assert f"{SITE}/en/Products/All/AIRHEADS-SOUR-WATERMELON-20124" in out
    assert "PLU 020124 (the store's own item code, not a UPC)" in out
    assert "completed as EAN-13 8426617003449" in out
    # It sells nothing online: no Price, Was, Unit price or Availability columns of "-".
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out
    assert re.search(r"\| 1 \| AIRHEADS SOUR WATERMELON \| - \| - \| 073390016463 \| http", out)
    assert "gives no price" not in out and "publishes no price on its website" in out


async def test_unknown_category_is_a_404_error():
    url = f"{SITE}/en/Products/Categories/No-Such-Category"  # 2026-12-10: HTTP 404
    result = await run(url, _Session(_resp(404, fixture("bulkbarn_category_404.html"))))
    assert result == {"error": "Bulk Barn has no category 'No-Such-Category' (HTTP 404)"}


async def test_category_url_keeps_the_comma_of_its_name():
    session = _Session(_resp(503, ""))  # status only: the test is the URL asked for
    await run(f"{SITE}/Products/Categories/Sugars,Flours-Mixes", session)
    assert session.urls() == [f"{SITE}/en/Products/Categories/Sugars,Flours-Mixes"]


async def test_index_lists_categories():
    out = (await run(f"{SITE}/en/Products", _Session(_resp(200, fixture("bulkbarn_index.html")))))["content"]
    assert "# Bulk Barn product categories (" in out and f"- Candy: {SITE}/en/Products/Categories/Candy" in out
    assert "- **Store:** Bulk Barn, Ontario (the province the site assigned)" in out


# ------------------------------------------------------------------ search


async def test_search_lists_every_item_with_links():
    session = _Session(_resp(200, fixture("bulkbarn_search_quinoa.xml")))
    out = (await run(SEARCH, session))["content"]
    assert session.urls() == [SEARCH]
    assert out.startswith("# Bulk Barn search: quinoa")
    assert "Showing rows 1-9 of 9" in out
    assert "- **Store:** Bulk Barn, Ontario (the province the site assigned)" in out
    assert f"{SITE}/Products/All/Organic-Quinoa-1546" in out
    assert "item no. 1546" in out
    assert "The site's search filters, so its total counts matches" in out and "ranks rather than" not in out
    assert "none of the query words" not in out.split("## Notes")[1].split("| # |")[1]  # every row is a match


async def test_search_item_notes_say_only_what_the_values_are():
    # live 2026-12-09 ("almond"): "item no. 012714 (... the in-store PLU without leading zeros)" and "type 0"
    out = (await run(f"{SITE}/cmspages/bulkbarn/search.aspx?kw=almond&lang=en",
                     _Session(_resp(200, fixture("bulkbarn_search_almond.xml")))))["content"]
    rows = {line.split(" | ")[1]: line for line in out.splitlines() if line.startswith("| ") and line[2:3].isdigit()}
    extract = rows["Almond Extract, Artificial 43mL"]
    assert "item no. 012714 (the site's item number)" in extract and "without leading zeros" not in extract
    oil = rows["Aura Cacia Sweet Almond Skincare Oil 118ML"]
    assert "item no. 188613" in oil and "type 0" not in oil


async def test_search_marks_categories_and_rows_without_the_query_words():
    out = (await run(f"{SITE}/cmspages/bulkbarn/search.aspx?kw=nut&lang=en",
                     _Session(_resp(200, fixture("bulkbarn_search_nut.xml")))))["content"]
    assert "a category, not a product" in out
    # whole words only: "Peanut" is not the word "nut", so that row is marked as well as the almond butter
    assert out.count("none of the query words in the name, brand or type") == 2
    assert "Smooth Almond Butter" in out


async def test_search_with_no_match_is_stated_as_such():
    out = (await run(f"{SITE}/cmspages/bulkbarn/search.aspx?kw=zzqqxx&lang=en",
                     _Session(_resp(200, fixture("bulkbarn_search_none.xml")))))["content"]
    assert "No rows on this page." in out
    assert "search found nothing for this keyword" in out


async def test_a_keyword_the_sites_firewall_blocks_is_said_to_be_blocked():
    """2026-12-10, search.aspx?kw=%27&lang=en: HTTP 404 with the site firewall's "You have been blocked" page (cut to
    its title, heading and explanation; the visitor's IP and event id are not kept). It read as a missing page."""
    url = f"{SITE}/cmspages/bulkbarn/search.aspx?kw=%27&lang=en"
    result = await run(url, _Session(_resp(404, fixture("bulkbarn_search_blocked.html"))))
    assert "firewall blocked the search \"'\"" in result["error"]
    assert "a SQL command or malformed data" in result["error"]


async def test_search_without_keyword_and_deals_are_explicit_errors_and_send_nothing():
    session = _Session()
    no_kw = await run(f"{SITE}/cmspages/bulkbarn/search.aspx", session)
    assert "needs a keyword" in no_kw["error"]
    deals = await run(f"{SITE}/en/Deals", session)
    assert "flyer as page images" in deals["error"]
    session.request.assert_not_called()


# ------------------------------------------------------------------ transport


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    """The 2s site limiter: product, category and search back to back at the default timeout work."""
    bulkbarn.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(PRODUCT, _Session(_resp(200, fixture("bulkbarn_product_quinoa.html"))), timeout=HANDLER_TIMEOUT)
    second = await run(CATEGORY, _Session(_resp(200, fixture("bulkbarn_category_candy.html"))), timeout=HANDLER_TIMEOUT)
    third = await run(SEARCH, _Session(_resp(200, fixture("bulkbarn_search_quinoa.xml"))), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout():
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    bulkbarn.transport.limiter = slow
    result = await run(PRODUCT, _Session(), timeout=5)
    assert "allows one request every 30s" in result["error"]


async def test_registered_and_dispatched_through_the_grocery_registry():
    assert food_page.is_grocery(PRODUCT)
    assert not food_page.is_grocery(f"{SITE}/en/Recipes")
    bulkbarn.transport.sessions[None] = _Session(_resp(200, fixture("bulkbarn_product_quinoa.html")))
    out = await food_page.get_grocery(PRODUCT, timeout=30)
    assert out["site"] == "bulkbarn" and out["content"].startswith("# Organic White Quinoa")
