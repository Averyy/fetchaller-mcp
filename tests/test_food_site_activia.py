"""Activia Canada (activia.com/en-ca, activia.ca): URL matching, product pages, category lists, error paths.

Fixtures tests/fixtures/food/activia_*: real pages captured with plain wafer, cut to the product's header block
(2026-12-07: a single-flavour tub, and a 12 x 100 g multi-flavour pack whose data holds 5 nutrition blocks against
4 drawn labels) and, for the lists (2026-12-09), to every card with only the attributes the reader uses (Probiotics:
24 cards of 24; all products: 48 cards in 7 sections, 4 of them repeats). ``activia_redirect_fibre.json`` and
``activia_404.json`` are recorded answers (status, headers, body). ``activia_product_shot.html`` (2026-12-10) is the
strawberry probiotic shot's page cut to its content fragment, whole.
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import activia
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.activia.com/en-ca/all-products"
PLAIN = f"{SITE}/probiotics/product/plain-650g/"
MULTI = f"{SITE}/probiotics/product/peach-strawberry-raspberry-blueberry-12-100g/"
CATEGORY = f"{SITE}/probiotics/"
SHOT = f"{SITE}/probiotic-shots/product/strawberry-8-93ml/"


@pytest.fixture(autouse=True)
def _fresh():
    activia.transport.reset(_fast())
    yield
    activia.transport.reset()


run = runner(activia)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> _resp:
    return _resp(text=fixture(name))


def recorded(name: str) -> _resp:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    PLAIN, MULTI, CATEGORY, f"{SITE}/", f"{SITE}/fibre/fibre-plus/", f"{SITE}/fibre/fibre-plus/product/plain-625g/",
    "https://activia.com/en-ca/all-products/", "https://www.activia.ca/en-ca/all-products/probiotics/",
    "https://www.activia.com/fr-ca/tous-les-produits/", "https://www.activia.ca/en/all-products/plain/",
    "https://activia.ca/en/all-products/probiotics/product/plain-650g/", "https://www.activia.ca/fr/produits/x/",
    "https://www.activia.com/fr-ca/produits/probiotiques/",
])
def test_served_urls_match(url):
    assert activia.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    "https://www.activia.com/en-ca/", "https://www.activia.com/en-ca/blog/", "https://www.activia.com/en-ca/faq/",
    "https://www.activia.com/en-us/all-products/", "https://www.activia.com/fr-ca/", f"{SITE}/a/b/c/",
    f"{SITE}/probiotics/product/", f"{SITE}/product/x/", "https://www.activia.fr/en-ca/all-products/",
    "ftp://www.activia.com/en-ca/all-products/",
])
def test_other_pages_fall_through(url):
    assert not activia.matches(url)


def test_parse_url_kinds():
    p = activia.parse_url(PLAIN)
    assert (p.kind, p.key, p.path) == ("product", "plain-650g", "/en-ca/all-products/probiotics/product/plain-650g/")
    assert activia.parse_url(f"{SITE}").kind == "category"
    assert activia.parse_url("https://activia.ca/en-ca/all-products/probiotics").redirected is True


async def test_french_product_pages_say_so_without_a_request():
    session = _Session()
    result = await run("https://www.activia.com/fr-ca/produits/probiotiques/", session)
    assert "French" in result["error"] and "/en-ca/all-products/" in result["error"] and session.request.call_count == 0


# ------------------------------------------------------------------ product


async def test_single_flavour_product():
    session = _Session(page("activia_product_plain.html"))
    out = (await run(PLAIN, session))["content"]
    assert session.urls() == [PLAIN]
    assert out.startswith("# Plain Probiotic Yogurt")
    assert "- **Brand:** Activia" in out and "- **Size:** 650 g" in out and "- **UPC:** 056800249170" in out
    assert "- **Category:** Probiotic" in out
    assert "none: this is the manufacturer's site and sells nothing" in out
    assert "## Price" not in out and "no price" not in out  # said once, in the Sold here line
    assert "- **Serving size:** Per 1 container (100 g)" in out and "- **Calories:** 70" in out
    assert "- **Label complete:** yes" in out
    for row in ("| Fat | 3 g | 4% |", "| ↳ Saturated fat | 2 g | 10% |", "| ↳ Trans fat | 0 g | - |",
                "| Carbohydrate | 5 g | - |",
                "| ↳ Sugars | 5 g | 5% |", "| Calcium | 175 mg | 13% |", "| Iron | 0.1 mg | 1% |"):
        assert row in out
    assert "one figure for saturated and trans fat together" in out  # the one convention every maker site uses
    assert "| Vitamin A | 50 µg | 6% |" in out and "Vitamin A, Vitamin D are in the page's data but not drawn" in out
    assert "Skim milk (skim milk, vitamin D3, vitamin A acetate)" in out and "Ingredients:" not in out.split("## Ingredients")[1][:30]
    assert "Active probiotic culture (Bifidobacterium lactis CNCM I-2494)" in out
    assert "Activia Plain Probiotic" in out and "perfect addition to your daily routine" in out


async def test_multi_flavour_pack_has_one_upc_and_a_label_per_flavour():
    out = (await run(MULTI, _Session(page("activia_product_multi.html"))))["content"]
    assert "- **Size:** 12 x 100 g" in out and "- **UPC:** 056800430318" in out
    assert "the pack's, shared by all its flavours" in out
    assert "gives it for each flavour (below), not one label for the pack" in out
    for flavour in ("Peach", "Strawberry", "Raspberry", "Blueberry"):
        assert f"## {flavour}: label" in out
    peach = out.split("## Peach: label")[1].split("## Strawberry: label")[0]
    assert "Peaches, Modified corn starch" in peach and "| Carbohydrate | 13 g | - |" in peach
    blueberry = out.split("## Blueberry: label")[1]
    assert "Fruits (strawberries, blueberries, raspberry puree, peaches)" in blueberry
    assert "5 nutrition blocks against 4 labels drawn" in out
    # the page's notes sit under their own heading, not under the last flavour's table; a flavour's own
    # Ingredients and Nutrition Facts are headed one level below the flavour
    assert "5 nutrition blocks" in out.split("\n## Notes")[1] and "5 nutrition blocks" not in blueberry.split("\n## Notes")[0]
    assert "### Ingredients" in peach and "### Nutrition Facts" in peach
    # The data's blocks cannot be tied to a flavour, but every block gives the same vitamin A and D figures, so
    # those rows are every flavour's (they used to be dropped from all four, unnamed).
    for flavour in ("Peach", "Strawberry", "Raspberry", "Blueberry"):
        label = out.split(f"## {flavour}: label")[1].split(": label")[0]
        assert "| Vitamin A | 50 µg | 6% |" in label and "| Vitamin D | 1 µg | 5% |" in label
    assert "Vitamin A, Vitamin D are in the page's data but not drawn" in out.split("\n## Notes")[-1]


async def test_a_data_row_named_with_a_slash_and_no_space_is_named_in_english():
    """The strawberry probiotic shot, captured 2026-12-10 from
    https://www.activia.com/en-ca/all-products/probiotic-shots/product/strawberry-8-93ml/: its page data names a row
    "Vitamin D /Vitamine D" (no space after the slash), a row its popover does not draw. The data also names rows
    the popover draws under other names ("Saturated fat" drawn as "Saturated", "Carbohydrates" as "Carbohydrate",
    "Sugars" indented): those are the same rows, so only vitamins A and D are added."""
    out = (await run(SHOT, _Session(page("activia_product_shot.html"))))["content"]
    assert "| Vitamin D | 1.5 µg | 8% |" in out and "Vitamine" not in out
    assert "\n- Vitamin A, Vitamin D are in the page's data but not drawn on its label.\n" in out
    assert "| Saturated fat |" not in out and "| Carbohydrates |" not in out and "| Sugars |" not in out


async def test_activia_ca_is_read_from_activia_com_and_says_so():
    session = _Session(page("activia_product_plain.html"))
    out = (await run("https://www.activia.ca/en-ca/all-products/probiotics/product/plain-650g/", session))["content"]
    assert session.urls() == [PLAIN]
    assert "- **URL:** https://www.activia.com/en-ca/all-products/probiotics/product/plain-650g/" in out
    assert "activia.ca redirects to www.activia.com/en-ca/" in out


# ------------------------------------------------------------------ category


async def test_category_lists_every_product_with_its_upc():
    session = _Session(page("activia_category_probiotics.html"))
    out = (await run(CATEGORY, session))["content"]
    assert session.urls() == [CATEGORY]
    assert out.startswith("# Activia Canada: Probiotics") and "Showing rows 1-24 of 24." in out
    assert "**Last page:** there is no next page." in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns
    assert "| 1 | Plain Probiotic Yogurt | Activia | 650 g | 056800249170 | " \
           "https://www.activia.com/en-ca/all-products/probiotics/product/plain-650g/ |" in out
    assert "Flavour: Plain" in out and "Category: Probiotic" in out


async def test_all_products_has_no_upcs_and_repeats_are_shown_once():
    # the page's sections list some products twice (the plain tubs and packs, under two categories each)
    out = (await run(SITE + "/", _Session(page("activia_all_products.html"))))["content"]
    assert "The cards on this page carry no UPC" in out and "Showing rows 1-44 of 44." in out
    assert "The page draws 48 product cards and 4 repeat a product already listed" in out and "Category:" in out
    assert "the site's own count" not in out
    assert out.count("/probiotics/product/plain-650g/") == 1


async def test_a_redirected_category_is_disclosed():
    session = _Session(recorded("activia_redirect_fibre.json"), page("activia_all_products.html"))
    out = (await run(f"{SITE}/fibre/", session))["content"]
    assert session.urls()[1].endswith("/en_ca/all-products.html")
    assert "answered https://www.activia.com/en-ca/all-products/fibre/ with a redirect" in out
    assert "not a list of the requested category alone" in out


async def test_unknown_category_is_a_404_error():
    result = await run(f"{SITE}/zzqxjv/", _Session(recorded("activia_404.json")))
    assert result["error"] == f"Activia Canada has no page at {SITE}/zzqxjv/ (HTTP 404)"


@pytest.mark.parametrize("url", [PLAIN, CATEGORY])
async def test_server_error_is_reported(url):  # a status-only answer
    assert "HTTP 503" in (await run(url, _Session(_resp(503, ""))))["error"]


# ------------------------------------------------------------------ transport


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    activia.transport.limiter = shipped_limiter(activia.limiter)
    start = time.monotonic()
    first = await run(PLAIN, _Session(page("activia_product_plain.html")), timeout=HANDLER_TIMEOUT)
    second = await run(CATEGORY, _Session(page("activia_category_probiotics.html")), timeout=HANDLER_TIMEOUT)
    third = await run(MULTI, _Session(page("activia_product_multi.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    activia.transport.limiter = slow
    session = _Session()
    result = await run(PLAIN, session, timeout=5)
    assert "allows one request every 30s" in result["error"] and session.request.call_count == 0


async def test_activia_cas_own_en_addresses_are_read_from_en_ca_on_activia_com():
    t = activia.parse_url("https://www.activia.ca/en/all-products/probiotics/")
    assert (t.kind, t.path, t.redirected) == ("category", "/en-ca/all-products/probiotics/", True)
    session = _Session(page("activia_product_plain.html"))
    out = (await run("https://www.activia.ca/en/all-products/probiotics/product/plain-650g/", session))["content"]
    assert session.urls() == [PLAIN] and "activia.ca redirects to www.activia.com/en-ca/" in out
    assert activia.parse_url("https://www.activia.ca/fr/produits/probiotiques/").kind == "unserved"
    assert activia.parse_url("https://www.activia.ca/en/blog/") is None
