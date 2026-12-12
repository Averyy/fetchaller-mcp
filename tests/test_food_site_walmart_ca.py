"""Walmart Canada (www.walmart.ca): URL matching, product, search and category pages, error answers.

Fixtures tests/fixtures/food/walmart_ca_*.html are real pages captured with plain wafer (2026-12-07 unless noted;
the Cheerios product page 2026-12-09, the "cheerios" search whose count outruns its rows 2026-12-09, the Special K
page 2026-12-10), trimmed to the page's own markup around ``__NEXT_DATA__`` (head opening, title, the head/body
boundary, the script tag, the page's closing) and that data to the ``initialData`` the reader uses, listings cut to a
few rows with the site's real counts and paging. The visitor's location (``pageMetadata.location``,
``product.location``, ``pageProperties.stores``, the ads' tracking blobs) is removed: the site set it from the capture
machine's IP. ``walmart_ca_*_redirect.json`` are recorded 3xx answers (status, Location, body). Every read here is
one GET of the page itself.
"""

import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import wafer

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import walmart_ca
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
BASE = "https://www.walmart.ca"
CHEERIOS = f"{BASE}/en/ip/Original-Cheerios-Breakfast-Cereal-Family-Size/6000198309628"
CATEGORY = f"{BASE}/en/browse/grocery/pantry-food/cereal-breakfast/0_10019_6000194326346_6000194328506"
FROOT_LOOPS = f"{BASE}/en/ip/Kellogg-s-Froot-Loops-Cereal-Family-Size-480g/5DZR3UXA7W8X"


def fx(name: str):
    return json.loads((FIXTURES / f"walmart_ca_{name}.json").read_text())


def answer(name: str, status: int = 200):
    """A recorded page (``walmart_ca_<name>.html``) with the status the site answered it with."""
    return _resp(status, (FIXTURES / f"walmart_ca_{name}.html").read_text())


class _Session:
    def __init__(self, *responses):
        self.get = AsyncMock(side_effect=list(responses))

    async def request(self, method, url, **kw):
        return await self.get(url, **kw)

    def urls(self):
        return [c.args[0] for c in self.get.call_args_list]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    walmart_ca.transport.reset(_fast())
    yield
    walmart_ca.transport.reset(walmart_ca.limiter)


async def run(url, session, solver=None, timeout=60):
    walmart_ca.transport.sessions[solver] = session
    return await walmart_ca.handle(url, timeout=timeout, browser_solver=solver)


# ---------------------------------------------------------------- matching


@pytest.mark.parametrize(
    "url",
    [
        CHEERIOS,
        f"{BASE}/en/ip/6000198309628",
        f"{BASE}/fr/ip/Cheerios/6000198309628",
        "https://walmart.ca/en/ip/Cheerios/5DZR3UXA7W8X?classType=REGULAR",
        f"{BASE}/en/search?q=cheerios",
        f"{BASE}/fr/recherche?q=cheerios&page=2",
        CATEGORY,
        f"{BASE}/fr/parcourir/epicerie/0_10019",
        f"{BASE}/en/cp/grocery/pantry-food/cereal-breakfast/6000194328506",
    ],
)
def test_matches_served_shapes(url):
    assert walmart_ca.matches(url)
    assert food_page.is_grocery(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{BASE}/",
        f"{BASE}/en",
        f"{BASE}/en/search",  # no query: nothing to read
        f"{BASE}/en/search?q=",
        f"{BASE}/sitemap-product-1p-en.xml",
        f"{BASE}/en/ip/Cheerios/6000198309628/reviews",
        f"{BASE}/en/ip/6000198309628/reviews",
        f"{BASE}/en/shop/something",
        f"{BASE}/robots.txt",
        "https://www.walmart.com/ip/Cheerios/123",
        "https://example.com/en/ip/Cheerios/6000198309628",
        "ftp://www.walmart.ca/en/ip/Cheerios/6000198309628",
    ],
)
def test_other_urls_fall_through(url):
    assert not walmart_ca.matches(url)


async def test_unmatched_url_returns_none():
    assert await walmart_ca.handle(f"{BASE}/en/shop/x", timeout=10) is None


# ---------------------------------------------------------------- product


async def test_product_without_label_text_says_so():
    session = _Session(answer("product_cheerios"))
    result = await run(CHEERIOS, session)
    out = result["content"]
    assert session.urls() == [CHEERIOS]
    assert out.startswith("# Original Cheerios Breakfast Cereal, Family Size")
    assert "- **Brand:** Cheerios" in out
    assert "- **Size:** 570 g" in out
    assert "- **UPC:** 065633134652" in out  # 12 digits, the leading zero kept
    assert "- **Price:** $5.97 (CAD)" in out
    assert "- **Unit price:** $1.05/100g" in out
    # the fixture's location is removed, so the store is not named; the price is still said to be one store's
    assert "- **Store:** a Walmart store: the online price for the store the site assigns from the visitor's location" in out
    assert "- **Availability:** In stock" in out
    assert "- **Walmart item #:** 31541353" in out
    assert "Grocery > Pantry Food > Cereal & Breakfast" in out
    # the stray leading quote is gone, the ingredients and the allergen statement are kept
    assert "## Ingredients\n\nWhole Grain Oats, Corn Starch" in out
    assert "Contains Oat Ingredients." in out
    assert '"Whole Grain' not in out
    assert "gives no Nutrition Facts as text for this item" in out and "3 product images" in out
    assert "BREAKFAST CEREAL" in out  # the description


async def test_images_alone_never_claim_a_label():
    # Only the item's images are known, not that one of them is a label: live 2026-12-09 read "Walmart.ca gives a
    # label for this item, but ...", a claim the page does not support.
    out = (await run(CHEERIOS, _Session(answer("product_cheerios"))))["content"]
    assert out.split("## Nutrition Facts\n\n")[1].split("\n")[0] == (
        "Walmart.ca gives no Nutrition Facts as text for this item (where shown, the label is one of the item's 3 "
        "product images, which fetchaller does not read).")


async def test_allergen_statement_is_read_from_the_ingredients():
    # Walmart.ca has no allergen field: the statement closes the ingredients ("... Contains Oat Ingredients.").
    out = (await run(CHEERIOS, _Session(answer("product_cheerios"))))["content"]
    assert "\n**Allergens:** Contains: Oat Ingredients.\n" in out


async def test_product_with_no_ingredients_and_no_label():
    out = (await run(FROOT_LOOPS, _Session(answer("product_froot_loops"))))["content"]
    assert "- **UPC:** 059724101647" in out
    assert "Walmart.ca gives no ingredients or Nutrition Facts as text for this item" in out
    assert "product images" in out


async def test_product_with_an_unbalanced_quote_in_ingredients_is_cleaned():
    out = (await run(f"{BASE}/en/ip/Quaker-Quick-Oats/10284599", _Session(answer("product_quaker"))))["content"]
    assert "100% ROLLED OATS." in out and '"' not in out.split("## Ingredients")[1].split("##")[0]


async def test_product_miss_is_404_error():
    result = await run(f"{BASE}/en/ip/Nothing-Here/6000100000999", _Session(answer("product_miss", 404)))
    assert result == {"error": "Walmart.ca has no item 6000100000999 (HTTP 404)"}


def test_an_emptied_product_object_is_no_item():
    # https://www.walmart.ca/en/ip/Nothing-Here/6000100000999, 2026-12-07: the not-found page's product is not null
    # but an emptied object (name "", usItemId "", upc null, "Out of stock"); it is no item, never a nameless product
    page = (FIXTURES / "walmart_ca_product_miss.html").read_text()
    result = walmart_ca.render_product_page(walmart_ca.next_data(page), "6000100000999", "u")
    assert result == {"error": "Walmart.ca has no item 6000100000999"}


async def test_a_product_on_sale_shows_its_regular_price_as_was():
    # https://www.walmart.ca/en/ip/Kellogg-s-Special-K-Fruit-and-Yogurt-Cereal-360g/10303617, 2026-12-10: the page's
    # saving is priceInfo.savingsAmount ("You save $2.00"); its priceInfo.savings is null
    url = f"{BASE}/en/ip/Kellogg-s-Special-K-Fruit-and-Yogurt-Cereal-360g/10303617"
    out = (await run(url, _Session(answer("product_sale"))))["content"]
    assert "- **Price:** $3.97 (CAD)\n- **Was:** $5.97\n- **Unit price:** $1.10/100g" in out
    assert "You save $2.00" in out
    assert "- **UPC:** 064100351349" in out


# ---------------------------------------------------------------- search


async def test_search_lists_every_row_with_store_and_notes():
    session = _Session(answer("search_cheerios"))
    out = (await run(f"{BASE}/en/search?q=cheerios", session))["content"]
    assert session.urls() == [f"{BASE}/en/search?q=cheerios"]
    assert "- **Kind:** search" in out
    assert "- **Store:** a Walmart store: the online price for the store the site assigns from the visitor's location" in out
    rows = [ln for ln in out.split("\n") if ln.startswith("| ") and "/en/ip/" in ln]
    assert len(rows) == 4 + 4  # the fixture keeps four rows of each stack
    assert "https://www.walmart.ca/en/ip/Original-Cheerios-Breakfast-Cereal-Family-Size/6000198309628 " in out  # no query string
    assert "$5.97" in out and "$1.05/100g" in out
    assert "gives no UPC, brand or size per row" in out
    assert "Search ranks" in out
    # a result count, never a match count, beside "Search ranks rather than filters" (live 2026-12-09 said both)
    assert "Rows marked (other option) are Walmart's other options, a second list outside its count;" in out
    assert "exact match" not in out
    assert "(Sponsored)" not in out


async def test_other_options_are_outside_the_numbered_rows_and_the_count():
    out = (await run(f"{BASE}/en/search?q=cheerios", _Session(answer("search_cheerios"))))["content"]
    assert "plus 4 other options (not numbered)." in out
    assert sum(ln.startswith("| - |") and "(other option)" in ln for ln in out.split("\n")) == 4


async def test_search_rows_lacking_the_query_words_are_flagged():
    out = (await run(f"{BASE}/en/search?q=cheerios", _Session(answer("search_cheerios"))))["content"]
    cheerios_rows = [ln for ln in out.split("\n") if "Cheerios" in ln and ln.startswith("| ")]
    assert cheerios_rows and not any("none of the query words" in r for r in cheerios_rows)
    flagged = [ln for ln in out.split("\n") if "none of the query words" in ln]
    assert flagged and all("Cheerios" not in r for r in flagged)


async def test_search_page_two_has_exact_next_url_and_stays_honest_about_the_count():
    url = f"{BASE}/en/search?q=cereal&page=2"
    out = (await run(url, _Session(answer("search_cereal_p2"))))["content"]
    assert "**Next page:** https://www.walmart.ca/en/search?q=cereal&page=3" in out
    assert "- **Page:** 2" in out
    assert "Showing rows 41-45 of 179." in out  # the site's 40 a page: page 2 starts at row 41
    assert "pages past the count" not in out


async def test_search_with_no_match_is_empty_and_says_so():
    out = (await run(f"{BASE}/en/search?q=zzqxkvw", _Session(answer("search_nomatch"))))["content"]
    assert "0 rows on this page of 0 total" in out and "No rows on this page." in out


async def test_a_count_past_the_rows_served_is_said_not_implied():
    # https://www.walmart.ca/en/search?q=cheerios, 2026-12-09: the site counts 23, its only page serves 21 of them
    out = (await run(f"{BASE}/en/search?q=cheerios", _Session(answer("search_cheerios_short"))))["content"]
    assert "Showing rows 1-21 of 23, plus 8 other options (not numbered)." in out
    assert "(Walmart.ca serves no page past row 21)" in out and "**Next page:**" not in out


async def test_a_page_past_the_rows_is_an_error_not_an_empty_page():
    # https://www.walmart.ca/en/search?q=peanut%20butter&page=3, 2026-12-07: page 1 counted 68 in 3 pages; page 3
    # answers 200 with no items and a count of 0
    result = await run(f"{BASE}/en/search?q=peanut%20butter&page=3", _Session(answer("search_past_rows")))
    assert result == {"error": "Walmart.ca has no rows on page 3 of /en/search?q=...: its last page with rows is page 2 "
                               "(its paging says 3 pages, its count is 0)"}


async def test_marketplace_seller_is_named():
    # The cereal category's Quaker variety pack is sold by a marketplace seller, not Walmart (2026-12-07).
    out = (await run(CATEGORY, _Session(answer("category_cereal"))))["content"]
    row = next(ln for ln in out.split("\n") if "Quaker Oats Lower Sugar Instant Oatmeal" in ln)
    assert "sold by Chicken Pieces (marketplace)" in row
    assert sum("(marketplace)" in ln for ln in out.split("\n")) == 1


async def test_french_search_keeps_its_own_paths():
    url = f"{BASE}/fr/recherche?q=cheerios"
    out = (await run(url, _Session(answer("search_fr"))))["content"]
    assert "Résultats pour" in out and "/fr/ip/" in out


# ---------------------------------------------------------------- category


async def test_category_lists_rows_and_next_page():
    session = _Session(answer("category_cereal"))
    out = (await run(CATEGORY, session))["content"]
    assert session.urls() == [CATEGORY]
    assert out.startswith("# Cereal & breakfast foods")
    assert "- **Kind:** category" in out
    assert "Showing rows 1-7 of 564" in out
    assert f"**Next page:** {CATEGORY}?page=2" in out
    assert "$3.97" in out and "$5.97" in out and "You save $2.00" in out  # a sale: was and savings
    assert "Search ranks" not in out


async def test_category_page_two_links_to_three():
    out = (await run(f"{CATEGORY}?page=2", _Session(answer("category_cereal_p2"))))["content"]
    assert f"**Next page:** {CATEGORY}?page=3" in out


async def test_page_two_continues_the_numbering_and_sponsored_rows_stay_unnumbered():
    out = (await run(f"{CATEGORY}?page=2", _Session(answer("category_cereal_p2"))))["content"]
    assert "Showing rows 41-41 of 564, plus 3 sponsored placements (not numbered)." in out
    rows = [ln for ln in out.split("\n") if ln.startswith("| ") and "/en/ip/" in ln]
    assert [ln.split(" | ")[0] for ln in rows] == ["| -", "| -", "| -", "| 41"]


async def test_unknown_category_is_an_error_not_an_empty_shelf():
    result = await run(f"{BASE}/en/browse/grocery/nothing/10019_6999999999", _Session(answer("category_unknown")))
    assert "has no category" in result["error"]


async def test_a_cp_page_is_followed_to_its_browse_page_on_the_site():
    # 2026-12-10, the module's own read: the /cp/ page answered 301 to its /browse/ page, and that page answered 307 to
    # PerimeterX's /blocked, which with no solver is the error
    first, second = fx("cp_redirect")
    cp = first["request"].split(" ", 1)[1]
    session = _Session(*(_resp(r["status"], r["body"], {"location": r["location"]}) for r in (first, second)))
    result = await run(cp, session)
    assert session.urls() == [cp, first["location"]]
    assert result == {"error": "Walmart.ca was answered with a PerimeterX (a redirect to /blocked) challenge and no "
                               "browser solver is available to clear it"}


async def test_bad_page_parameter_is_rejected_before_a_request():
    session = _Session()
    result = await run(f"{BASE}/en/search?q=cereal&page=abc", session)
    assert "whole number" in result["error"] and not session.get.called


# ---------------------------------------------------------------- transport


async def test_a_redirect_to_the_block_page_is_a_perimeterx_refusal():
    # Live 2026-12-09: a category page answered 307 to /blocked?url=<base64 path>&uuid=..., which wafer does not
    # flag. It is a refusal for the solver, never a redirect to read, and the error names it.
    f = fx("blocked_redirect")
    blocked = _resp(f["status"], f["body"], {"location": f["location"]})
    result = await run(f["url"], _Session(blocked))
    assert "PerimeterX" in result["error"] and "/blocked" in result["error"]
    assert "not a category or search page" not in result["error"]


async def test_a_refusal_goes_to_the_solver_once_then_the_solver_session_is_trusted():
    f = fx("blocked_redirect")
    solver = object()
    plain = _Session(_resp(f["status"], f["body"], {"location": f["location"]}))
    solved = _Session(answer("category_cereal_p2"), answer("category_cereal_p2"))
    walmart_ca.transport.sessions[None] = plain
    walmart_ca.transport.sessions[solver] = solved
    out = (await walmart_ca.handle(f["url"], timeout=60, browser_solver=solver))["content"]
    assert plain.get.call_count == 1 and "# Cereal & breakfast foods" in out
    assert "content" in await walmart_ca.handle(f["url"], timeout=60, browser_solver=solver)
    assert plain.get.call_count == 1 and solved.get.call_count == 2  # the second read skips the plain session


async def test_wafer_errors_are_reported():
    session = _Session(wafer.WaferTimeout(CHEERIOS, 30.0))
    assert "no answer within 30s" in (await run(CHEERIOS, session))["error"]


async def test_consecutive_fetches_fit_the_default_timeout(monkeypatch, virtual_clock):
    """The real 2 s limiter: two reads in a row at the default 10 s timeout must both be answered."""
    walmart_ca.transport.reset(shipped_limiter(walmart_ca.limiter))
    session = _Session(answer("product_cheerios"), answer("product_froot_loops"))
    walmart_ca.transport.sessions[None] = session
    start = time.monotonic()
    one = await walmart_ca.handle(CHEERIOS, timeout=HANDLER_TIMEOUT)
    two = await walmart_ca.handle(FROOT_LOOPS, timeout=HANDLER_TIMEOUT)
    assert "content" in one and "content" in two
    assert 1.5 < time.monotonic() - start < 8


async def test_slot_beyond_the_timeout_fails_fast_with_the_pacing_reason(monkeypatch, virtual_clock):
    lim = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    walmart_ca.transport.reset(lim)
    walmart_ca.transport.sessions[None] = _Session(answer("product_cheerios"), answer("product_cheerios"))
    assert "content" in await walmart_ca.handle(CHEERIOS, timeout=10)
    start = time.monotonic()
    result = await walmart_ca.handle(CHEERIOS, timeout=10)
    assert "allows one request every 30s" in result["error"] and time.monotonic() - start < 2


async def test_get_grocery_names_the_site():
    walmart_ca.transport.sessions[None] = _Session(answer("product_cheerios"))
    result = await food_page.get_grocery(CHEERIOS, timeout=60)
    assert result["site"] == "walmart_ca" and "content" in result


async def test_product_page_says_each_thing_once():
    out = (await run(CHEERIOS, _Session(answer("product_cheerios"))))["content"]
    # no Nutrition Facts as text: one heading, one statement, naming where the label is
    assert out.count("## Nutrition Facts") == 1 and "## Label" not in out
    assert out.count("Nutrition Facts as text") == 1 and "gives a label" not in out
    # the long description holds the brand's bullets and Walmart.ca's own list of the same features
    description = out.split("## Description\n")[1].split("\n## ")[0]
    for feature in ("BREAKFAST CEREAL:", "ORIGINAL FLAVOUR:", "PANTRY FAVOURITE:", "CONTAINS:"):
        assert description.count(feature) == 1, feature
    assert "DELICIOUS SNACK:" in description and "100% WHOLE GRAIN OATS:" in description
    assert "•" not in description
    # the specifications' "UPC check" is the UPC without its leading zero, not a second code
    assert "UPC check" not in out and out.count("65633134652") == 1
