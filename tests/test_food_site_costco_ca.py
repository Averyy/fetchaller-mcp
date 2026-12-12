"""Costco.ca food product pages (food/sites/costco_ca.py).

Fixtures tests/fixtures/food/costco_ca_*.html are real product pages captured with plain wafer, each the page with
every element its render does not need removed (the render is unchanged; what is left is the page's own text in
its order, chiefly its ``self.__next_f.push`` scripts). Each test reads a page under the URL it was answered for.
Captured 2026-12-07: granola, variety, french_sale (the Lindt page served in French although English was asked for),
lindt_en, cheerios_nolabel, igo_placeholder and yogurt_parent_placeholder. 2026-12-09: socks, granola_redirected (the
page the site's 301 for /granola-bars.product.100458150.html led to) and ``404`` (the 404 page's opening tag).
2026-12-10: leanfit_health, jacket_items and granola_item_url (the granola bars' page answered to their item number,
1212860). No fixture was edited.
"""

import inspect
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import wafer

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import _http, costco_ca
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session

FIXTURES = Path(__file__).parent / "fixtures" / "food"
P = "https://www.costco.ca/p/-"
# Each fixture's own URL: the page each was answered for.
URL = f"{P}/kirkland-signature-soft--chewy-granola-bars-64--24-g/100458150"
LINDT = f"{P}/lindt-lindor-assorted-chocolates-cornet-900-g/100462299"
LINDT_FR = f"{P}/lindt-lindor-assortiment-de-chocolats-cornet-900-g/100462299"
SOCKS = f"{P}/kirkland-signature-womens-merino-wool-crew-sock-4-pair/4000362349"
VARIETY = f"{P}/pure-protein-protein-bars-variety-pack-18-50-g/100417050"
CHEERIOS = f"{P}/honey-nut-cheerios-151-kg/100417842"
IGO = f"{P}/igo-assortiment-de-yogourt-crmeux-24-x-100-g/100556377"
YOGURT = f"{P}/kirkland-signature-organic-greek-yogurt-136-kg/4000260406"
JACKET = f"{P}/Weatherproof-Men&apos;s-Water-Resistant-Ultra-Tech-Jacket-with-Removable-Hood/4201014185"


@pytest.fixture(autouse=True)
def _own_limiter():
    costco_ca.transport.reset(ratelimit.DomainRateLimiter(min_interval=0.0, jitter=(0.0, 0.0)))
    yield
    costco_ca.transport.reset(ratelimit.costco_limiter)


def fixture(name: str) -> str:
    return (FIXTURES / f"costco_ca_{name}.html").read_text()


def _resp(status=200, text="", challenge_type=None, headers=None):
    return SimpleNamespace(status_code=status, text=text, challenge_type=challenge_type, headers=headers or {})


async def run(url, session, *, solver=None, timeout=60):
    costco_ca.transport.sessions[solver] = session
    return await costco_ca.handle(url, timeout=timeout, browser_solver=solver)


OWN_URL = {
    "granola": URL, "variety": VARIETY, "french_sale": LINDT_FR, "lindt_en": LINDT, "cheerios_nolabel": CHEERIOS,
    "igo_placeholder": IGO, "yogurt_parent_placeholder": YOGURT, "socks": SOCKS, "jacket_items": JACKET,
    "leanfit_health": f"{P}/Leanfit-Whey-Protein,-Chocolate,-2-kg/4000092336",
}


async def product(name):
    """The fixture read under the URL it was answered for."""
    return await run(OWN_URL[name], _Session(_resp(200, fixture(name))))


# ---------------------------------------------------------------- matching


@pytest.mark.parametrize("url", [
    "https://www.costco.ca/p/-/honey-nut-cheerios-151-kg/100417842",
    "https://costco.ca/p/-/honey-nut-cheerios-151-kg/100417842?langId=-24",
    "https://www.costco.ca/honey-nut-cheerios.product.100417842.html",
    "https://www.costco.ca/Honey-Nut.PRODUCT.4000260406.html",
])
def test_product_urls_match(url):
    assert costco_ca.matches(url)
    assert food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    "https://www.costco.ca/s?keyword=cheerios",
    "https://www.costco.ca/pantry-dry-goods.html",
    "https://www.costco.ca/c/grocery",
    "https://www.costco.ca/p/-/honey-nut-cheerios-151-kg",  # no id
    "https://www.costco.ca/p/100417842",  # no slug
    "https://www.costco.ca/",
    "https://www.costco.ca/CatalogSearch?keyword=x",
    "https://www.costco.com/p/-/honey-nut-cheerios-151-kg/100417842",  # Canada only
    "https://www.costco.com/honey.product.100417842.html",
    "https://www.costco.ca.evil.test/p/-/x/100417842",
    "https://www.costco.ca/robots.txt",
    "https://www.costco.ca/sitemap_p_1.xml",
])
def test_everything_else_falls_through(url):
    assert not costco_ca.matches(url)
    assert not any(s.name == "costco_ca" and s.matches(url) for s in food_page.SITES)


async def test_costco_search_and_category_are_left_to_the_catalogue_reader():
    assert await costco_ca.handle("https://www.costco.ca/s?keyword=cheerios", timeout=10) is None
    assert await food_page.get_grocery("https://www.costco.ca/pantry-dry-goods.html", timeout=10) is None


async def test_registered_site_name():
    costco_ca.transport.sessions[None] = _Session(_resp(200, fixture("granola")))
    result = await food_page.get_grocery(URL, timeout=10)
    assert result["site"] == "costco_ca" and "UPC:** 096619281954" in result["content"]


# ---------------------------------------------------------------- a label


async def test_granola_product_has_everything_and_says_multipack():
    result = await product("granola")
    content = result["content"]
    assert content.startswith("# Kirkland Signature Soft & Chewy Granola Bars, 64 × 24 g")
    assert "- **UPC:** 096619281954" in content
    assert "- **Brand:** Kirkland Signature" in content
    assert "- **Item number:** 1212860" in content
    assert "**Price:** $16.99 (CAD)" in content
    assert "Costco.ca online price, pricing location 894" in content
    assert "in-warehouse prices can differ" in content
    assert "Granola (whole rolled oats, sugar" in content
    assert "**Allergens:** Contains: Barley, Milk, Oat, Soybeans, Wheat" in content
    assert "| Fat | 2.5 g | 3% |" in content
    assert "| Sodium | 30 mg | 1% |" in content
    assert "| Potassium | 50 mg | 1% |" in content
    assert "Per 24 g." in content
    assert "| Calories | 100 | - |" in content
    assert "Servings per container: 64" in content
    assert "This is a multipack" in content and "may not scan for one unit" in content
    assert "Manufactured in a peanut free facility" in content
    assert "Container Size" in content
    # the template's blank rows (Ash, Biotin, Caffeine ...) are not listed
    assert "Biotin" not in content and "Chromium" not in content


async def test_a_serving_given_in_grams_has_its_weight():
    # live 2026-12-09: "Serving size: 24 g" (and "36 g") beside "Serving weight: -"
    content = (await product("granola"))["content"]
    assert "- **Serving size:** 24 g" in content and "- **Serving weight:** 24 g" in content


async def test_stock_is_never_taken_from_the_schema_tag():
    content = (await product("granola"))["content"]
    assert "OutOfStock" not in content and "out of stock" not in content.lower()
    assert "**Availability:** -" in content
    assert "Stock is not in the page data" in content


async def test_url_is_shown_without_its_query_and_fetched_without_it():
    session = _Session(_resp(200, fixture("granola")))
    result = await run(URL + "?utm=1#frag", session)
    assert f"- **URL:** {URL}\n" in result["content"]
    assert session.request.await_args.args[1] == URL + "?langId=-24"


async def test_english_is_asked_for_and_an_english_page_has_no_french_note():
    session = _Session(_resp(200, fixture("granola")))
    content = (await run(URL, session))["content"]
    assert session.request.await_args.args[1].endswith("?langId=-24")
    assert "French only" not in content
    assert "not a warehouse to visit" in content


async def test_a_page_still_french_after_asking_for_english_says_so():
    content = (await product("french_sale"))["content"]
    assert "English was asked for with langId=-24 and not served" in content


async def test_a_promotion_text_starting_with_a_dollar_sign_is_read_from_its_escape():
    # 2026-12-07: the English page's flight data writes the text "$6 OFF" as RSC's escaped "$$6 OFF"
    content = (await product("lindt_en"))["content"]
    assert "Promotion: $6 OFF Valid for orders placed 11/23/26 to 12/20/26." in content and "$$" not in content


async def test_variety_pack_resolves_the_referenced_ingredients_and_lists_every_panel():
    content = (await product("variety"))["content"]
    assert "$44" not in content and "$4" not in content.replace("$44.", "")
    assert "Chocolate Peanut Butter: Hydrolyzed Gelatin" in content
    assert "Chewy Chocolate Chip: Protein Blend" in content
    assert "3 Nutrition Facts panels" in content
    assert "## Nutrition Facts: Chocolate Deluxe" in content
    assert "## Nutrition Facts: Chewy Chocolate Chip" in content
    assert "| Fat | 4.5 g | 6% |" in content  # the second panel
    assert "| Fat | 7 g | 9% |" in content  # the first
    assert "(no name given) | 6 g" in content
    assert "UPC:** 067002307780" in content
    assert "multipack" in content


async def test_french_only_item_is_read_and_said_to_be_french_with_its_sale():
    content = (await product("french_sale"))["content"]
    assert content.startswith("# Lindt Lindor - Assortiment de chocolats cornet, 900 g")
    assert "gives this item's name, label and description in French only" in content
    assert "**Price:** $28.99 (CAD)" in content
    assert "**Was:** $34.99" in content
    assert "Instant savings of $6.00" in content
    assert "6 $ d'économie" in content
    assert "| Fat | 18 g | 24% |" in content
    assert "| Protein | 2 g | - |" in content
    assert "lists 'Total des glucides' more than once" in content
    assert "Sucres (sucre, lactose" in content


async def test_a_food_item_with_no_label_says_the_site_gives_none():
    content = (await product("cheerios_nolabel"))["content"]
    assert "UPC:** 065633496385" in content
    assert "Costco.ca gives no ingredients or Nutrition Facts for this item." in content
    assert "**Unit price:** $0.79 / 100 g" in content
    assert "General Mills" in content
    assert "multipack" not in content


async def test_placeholder_item_code_is_not_a_upc():
    content = (await product("igo_placeholder"))["content"]
    assert "- **UPC:**" not in content
    assert "4000001012726" in content and "item number padded, not a barcode" in content
    assert "Per 100 g" in content  # the French label is still read


async def test_parent_placeholder_is_ignored_and_the_items_upc_used():
    content = (await product("yogurt_parent_placeholder"))["content"]
    assert "- **UPC:** 196633785282" in content
    assert "4000001794181" not in content


async def test_a_labelled_item_outside_grocery_is_read_for_its_label():
    """2026-12-10, /p/-/Leanfit-Whey-Protein,-Chocolate,-2-kg/4000092336 (reached by the site's 301 from the
    .product. URL): filed under Health & Beauty only, with a full English panel."""
    content = (await product("leanfit_health"))["content"]
    assert "Health & Beauty > Nutrition & Weight Management > Protein > Protein Powder" in content
    assert "not a food item" not in content
    assert "- **Calories:** 140" in content and "- **Serving size:** 35 g" in content
    assert "- **Label complete:** yes" in content and "- **UPC:** 804642002459" in content


async def test_a_product_with_several_items_names_this_pages_item_and_the_others():
    """2026-12-10, /p/-/...Ultra-Tech-Jacket.../4201014185: fifteen childCatalogData items (sizes and colours)."""
    content = (await product("jacket_items"))["content"]
    assert "- **Item number:** 2034713" in content
    assert "The product has 15 items (variants); this page's is item 2034713. Others: item 2034714 " in content
    assert content.count("; item ") == 13


async def test_a_url_naming_the_products_item_number_reads_that_product():
    """2026-12-10, /p/-/<granola slug>/1212860 (the granola bars' item number, not their product id 100458150): the
    site answers the granola bars' page with that item selected. The product id differs from the URL's, and it is
    still the product asked for."""
    url = f"{P}/kirkland-signature-soft--chewy-granola-bars-64--24-g/1212860"
    content = (await run(url, _Session(_resp(200, fixture("granola_item_url")))))["content"]
    assert "- **Item number:** 1212860" in content and "- **Product id:** 100458150" in content
    assert "- **UPC:** 096619281954" in content and "**Price:** $16.99 (CAD)" in content


# ---------------------------------------------------------------- not food, no data


async def test_a_non_food_product_is_rendered_from_its_one_read():
    session = _Session(_resp(200, fixture("socks")))
    result = await run(SOCKS, session)
    assert "not a food item" in result["content"] and "**Price:** $24.99" in result["content"]
    assert "Costco.ca gives no ingredients or Nutrition Facts for this item." in result["content"]
    session.request.assert_awaited_once()


# ---------------------------------------------------------------- HTTP outcomes


async def test_unknown_product_is_a_404_error():
    url = "https://www.costco.ca/p/-/no-such-item/999999999"
    result = await run(url, _Session(_resp(404, fixture("404"))))
    assert result == {"error": "Costco.ca has no product 999999999 (HTTP 404)"}


async def test_legacy_url_follows_the_sites_own_redirect_and_says_so():
    legacy = "https://www.costco.ca/granola-bars.product.100458150.html"
    # the site's own 301 (2026-12-09), then the page it names
    moved = {"location": "/p/-/granola-bars/100458150?langId=-24"}
    session = _Session(_resp(301, "", headers=moved), _resp(200, fixture("granola_redirected")))
    result = await run(legacy, session)
    assert result["content"].startswith("Costco.ca redirected /granola-bars.product.100458150.html to /p/-/granola-bars/100458150")
    assert "UPC:** 096619281954" in result["content"]
    assert session.request.await_args.args[1] == "https://www.costco.ca/p/-/granola-bars/100458150?langId=-24"


async def test_other_http_errors_are_reported():
    assert "HTTP 500" in (await run(URL, _Session(_resp(500, ""))))["error"]


async def test_challenge_without_a_solver_is_an_error():
    result = await run(URL, _Session(_resp(403, "", challenge_type="akamai")))
    assert "answered with akamai challenge" in result["error"]


async def test_bare_403_then_solver_retry_succeeds_and_the_solver_is_kept():
    plain = _Session(_resp(403, ""))
    solved = _Session(_resp(200, fixture("granola")), _resp(200, fixture("granola")))
    solver = object()
    costco_ca.transport.sessions.update({None: plain, solver: solved})
    result = await costco_ca.handle(URL, timeout=60, browser_solver=solver)
    assert "UPC:** 096619281954" in result["content"]
    # the next read goes straight to the solver's session: no refused plain request first
    assert "content" in await costco_ca.handle(URL, timeout=60, browser_solver=solver)
    plain.request.assert_awaited_once()
    assert solved.request.await_count == 2


async def test_challenge_exception_is_a_refusal():
    session = SimpleNamespace(request=AsyncMock(side_effect=wafer.ChallengeDetected("akamai", "https://x/", 403)))
    assert "answered with akamai challenge" in (await run(URL, session))["error"]


async def test_timeout_is_reported():
    session = SimpleNamespace(request=AsyncMock(side_effect=wafer.WaferTimeout("https://x/", 30)))
    assert "no answer within 30s" in (await run(URL, session))["error"]


async def test_429_holds_costco_then_releases():
    result = await run(URL, _Session(_resp(429, "")))
    assert "rate limited (HTTP 429)" in result["error"]
    held = await run(URL, _Session(_resp(200, fixture("granola"))))
    assert "on hold after HTTP 429" in held["error"]


# ---------------------------------------------------------------- pacing


async def test_wait_that_cannot_fit_the_timeout_fails_at_once(virtual_clock):
    shipped = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.3, 1.0))
    costco_ca.transport.reset(shipped)
    shipped._last_time = time.monotonic()
    session = _Session()
    started = time.monotonic()
    result = await run(URL, session, timeout=2.5)
    assert time.monotonic() - started < 1.0
    assert "allows one request every 2s" in result["error"]
    session.request.assert_not_called()


async def test_consecutive_calls_both_complete_inside_the_default_timeout(virtual_clock):
    costco_ca.transport.reset(shipped_limiter(ratelimit.costco_limiter))
    first = await run(URL, _Session(_resp(200, fixture("granola"))), timeout=HANDLER_TIMEOUT)
    second = await run(VARIETY, _Session(_resp(200, fixture("variety"))), timeout=HANDLER_TIMEOUT)
    assert "content" in first and "content" in second


def test_the_shipped_limiter_is_the_shared_costco_one():
    source = (Path(__file__).parent.parent / "src" / "fetchaller" / "food" / "sites" / "costco_ca.py").read_text()
    assert "limiter = ratelimit.costco_limiter" in source
    assert ratelimit.costco_limiter.min_interval == 2.0 or ratelimit.costco_limiter.min_interval == 0.0


def test_session_has_no_cache_dir_and_does_not_follow_redirects():
    # Costco.ca's one session is the shared Transport's, which never takes a cache_dir or follows redirects
    # (conftest forbids building a real wafer session, so the constructor call is read rather than made).
    module = inspect.getsource(_http)
    source = module[module.index("def _session("):module.index("def ", module.index("def _session(") + 1)]
    assert isinstance(costco_ca.transport, _http.Transport)
    assert "cache_dir" not in source and "follow_redirects=False" in source

