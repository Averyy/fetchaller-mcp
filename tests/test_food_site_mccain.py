"""McCain Canada (mccain.ca): URL matching, product pages, line and range listings, search, error paths.

Fixtures tests/fixtures/food/mccain_*: real pages captured with plain wafer on 2026-12-07, cut to the JSON-LD and
the product accordion (three products), the product cards (Superfries line of 12, whole range of 51) and the
search block (pizza 4, fries 22, no match). 2026-12-09: the Deep'n Delicious chocolate cake page (a serving of
"Per 1/6 cake (85 g)"), cut the same way, and the 404s for an unknown product, an unknown line and a misspelled
product (status and the page's title). 2026-12-10: Masala Fries (no barcode in its JSON-LD), cut the same way.
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import mccain
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://mccain.ca"
CRINKLE = f"{SITE}/products/superfries/crinkle-cut-fries/"
POCKET = f"{SITE}/products/pizza-pockets/pepperoni/"


_SHIPPED_LIMITER = mccain.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(mccain, "limiter", _fast())
    mccain.transport.reset(_fast())
    yield
    mccain.transport.reset()


run = runner(mccain)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> _resp:
    return _resp(text=fixture(name))


def recorded(name: str) -> _resp:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


@pytest.mark.parametrize("url", [
    CRINKLE, POCKET, f"{SITE}/products/superfries/crinkle-cut-fries", f"{SITE}/products/", f"{SITE}/products",
    f"{SITE}/products/superfries/", f"{SITE}/search/?s=fries", "https://www.mccain.ca/products/",
])
def test_served_urls_match(url):
    assert mccain.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/recipes/", f"{SITE}/buy-now/?upc=055773000689", f"{SITE}/about-us/",
    f"{SITE}/products/a/b/c/", "https://www.example.com/products/",
])
def test_other_pages_fall_through(url):
    assert not mccain.matches(url)


def test_parse_url_kinds():
    assert mccain.parse_url(CRINKLE).kind == "product"
    assert mccain.parse_url(f"{SITE}/products/superfries").kind == "line"
    assert mccain.parse_url(f"{SITE}/products").kind == "range"
    assert mccain.parse_url(f"{SITE}/fr/produits/").kind == "french"
    assert mccain.parse_url(f"{SITE}/search/?s=a+b").term == "a b"


# ---------------------------------------------------------------- products


async def test_product_with_full_label():
    session = _Session(page("mccain_product_crinkle.html"))
    out = (await run(CRINKLE, session))["content"]
    assert session.urls() == [CRINKLE]
    assert out.startswith("# McCain® Superfries® Crinkle Cut Fries")
    assert "- **Brand:** McCain" in out and "- **Size:** 650g" in out and "- **UPC:** 055773000689" in out
    assert "- **Product line:** Superfries®" in out
    assert "1.5kg (https://mccain.ca/products/superfries/crinkle-cut-fries-15kg/)" in out
    assert "- **Sold here:** none: this is the manufacturer's site and sells nothing" in out
    assert "- **Serving size:** Per 19 pieces (85 g)" in out and "- **Calories:** 110" in out
    assert "| Fat | 4 g | 5% |" in out and "| Iron | 0.3 mg | 2% |" in out
    assert "Potatoes, Canola oil, Sea salt" in out
    assert "Air Fryer Cooking Instructions" in out and "1. Preheat air fryer to 360°F (182°C)." in out


async def test_saturated_plus_trans_row_is_split_with_one_percent_and_a_note():
    out = (await run(CRINKLE, _Session(page("mccain_product_crinkle.html"))))["content"]
    assert "| Saturated fat | 0.3 g | 2% |" in out and "| Trans fat | 0 g | - |" in out
    assert "one figure for saturated and trans fat together" in out


async def test_contains_statement_is_the_allergens_line():
    out = (await run(POCKET, _Session(page("mccain_product_pepperoni_pocket.html"))))["content"]
    assert "**Allergens:** Contains: Milk, Soy, Wheat" in out
    assert "- **Size:** 600g / 6 Pk" in out and "- **UPC:** 055773003031" in out
    assert "Crust (wheat flour" in out and "| Sodium | 900 mg | 39% |" in out


async def test_large_pack_is_its_own_page_with_its_own_upc():
    out = (await run(f"{SITE}/products/superfries/crinkle-cut-fries-15kg/",
                     _Session(page("mccain_product_crinkle_15kg.html"))))["content"]
    assert "- **Size:** 1.5kg" in out and "- **UPC:** 055773000870" in out


async def test_a_product_whose_page_gives_no_barcode_says_so_and_keeps_its_label():
    """Masala Fries, captured 2026-12-10 from https://mccain.ca/products/flavours-of-the-world/masala-fries/: its
    JSON-LD Product carries a ``sku`` (the record number) and no ``gtin12``/``gtin13``."""
    out = (await run(f"{SITE}/products/flavours-of-the-world/masala-fries/",
                     _Session(page("mccain_product_masala.html"))))["content"]
    assert "- **UPC:** the page gives none for this item" in out and "- **UPC:** 0" not in out
    assert "- **Label complete:** yes" in out and "| Sodium | 320 mg | 14% |" in out


async def test_unknown_or_misspelled_product_and_unknown_line_are_404_errors():
    result = await run(f"{SITE}/products/superfries/zzqxjv-nope/", _Session(recorded("mccain_404_product.json")))
    assert result["error"] == f"McCain has no product at {SITE}/products/superfries/zzqxjv-nope/ (HTTP 404)"
    # a misspelled slug is a 404 too: the site does not redirect to a guess
    session = _Session(recorded("mccain_404_misspelled.json"))
    result = await run(f"{SITE}/products/superfries/crinkle-cut-frie/", session)
    assert "no product at" in result["error"] and "HTTP 404" in result["error"] and len(session.urls()) == 1
    result = await run(f"{SITE}/products/zzqxjv-nope/", _Session(recorded("mccain_404_line.json")))
    assert result["error"] == f"McCain has no product line at {SITE}/products/zzqxjv-nope/ (HTTP 404)"


async def test_server_error_and_challenge_are_reported():  # status-only answers
    assert "HTTP 503" in (await run(CRINKLE, _Session(_resp(status=503, text=""))))["error"]
    blocked = _Session(_resp(status=403, text="", challenge_type="cloudflare"))
    assert "challenge" in (await run(CRINKLE, blocked))["error"]


async def test_french_page_is_an_explicit_error_without_a_request():
    session = _Session()
    result = await run(f"{SITE}/fr/produits/superfries/", session)
    assert "French pages" in result["error"] and session.urls() == []


# ---------------------------------------------------------------- listings


async def test_line_listing_every_card_once():
    session = _Session(page("mccain_line_superfries.html"))
    out = (await run(f"{SITE}/products/superfries", session))["content"]
    assert session.urls() == [f"{SITE}/products/superfries/"]
    assert out.startswith("# McCain Canada: Superfries®") and "Showing rows 1-12 of 12" in out
    assert "**Last page:**" in out and "no paging" in out
    assert f"| Crinkle Cut Fries | McCain | - | - | {SITE}/products/superfries/crinkle-cut-fries/ |" in out
    assert out.count("\n| ") == 14


async def test_range_listing_has_all_products_and_their_line():
    out = (await run(f"{SITE}/products/", _Session(page("mccain_range.html"))))["content"]
    assert "Showing rows 1-51 of 51" in out and "line: pizza-pockets" in out
    links = [x for x in out.split() if x.startswith(f"{SITE}/products/")]
    assert len(links) == 51 == len(set(links))
    assert all(x.rstrip("/").count("/") == 5 for x in links)  # product cards only, not the line tiles


async def test_search_rows_total_unknown_and_unmatched_words_marked():
    session = _Session(page("mccain_search_fries.html"))
    out = (await run(f"{SITE}/search/?s=fries", session))["content"]
    assert session.urls() == [f"{SITE}/search/?s=fries"]
    assert "22 rows on this page (the site gives no total)" in out
    assert "none of the query words in the name or brand" in out and "Also matched and not listed here: 13 recipes" in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns


async def test_a_search_with_no_total_names_no_total_in_its_notes():
    # The live sweep (2026-12-09) printed "the site gives no total" and then "the total is the site's count"
    out = (await run(f"{SITE}/search/?s=fries", _Session(page("mccain_search_fries.html"))))["content"]
    notes = out.split("## Notes", 1)[1].split('"-" means', 1)[0]
    assert "Search ranks rather than filters" in notes and "total" not in notes


async def test_search_by_q_is_read_as_s_and_said():
    session = _Session(page("mccain_search_pizza.html"))
    out = (await run(f"{SITE}/search/?q=pizza", session))["content"]
    assert session.urls() == [f"{SITE}/search/?s=pizza"]
    assert "q= was read as s=" in out and "Pepperoni" in out


async def test_search_with_no_match_is_an_answer():
    out = (await run(f"{SITE}/search/?s=zzqxv", _Session(page("mccain_search_none.html"))))["content"]
    assert "0 rows on this page" in out and "holds no product matching 'zzqxv'" in out


async def test_short_or_missing_search_term_is_an_error_without_a_request():
    session = _Session()
    assert "at least 3 characters" in (await run(f"{SITE}/search/?s=ab", session))["error"]
    assert "needs a term" in (await run(f"{SITE}/search/", session))["error"]
    assert session.urls() == []


# ---------------------------------------------------------------- pacing


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    mccain.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(CRINKLE, _Session(page("mccain_product_crinkle.html")), timeout=HANDLER_TIMEOUT)
    second = await run(f"{SITE}/products/superfries/", _Session(page("mccain_line_superfries.html")), timeout=HANDLER_TIMEOUT)
    third = await run(f"{SITE}/search/?s=pizza", _Session(page("mccain_search_pizza.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    mccain.transport.limiter = slow
    result = await run(CRINKLE, _Session(page("mccain_product_crinkle.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]


async def test_a_fractional_serving_is_not_cut_at_its_slash():
    out = (await run(f"{SITE}/products/deepn-delicious-cakes/chocolate-cake/",
                     _Session(page("mccain_product_chocolate_cake.html"))))["content"]
    assert out.startswith("# McCain® Deep'n Delicious® Chocolate Cake") and "- **UPC:** 055773301427" in out
    assert "- **Serving size:** Per 1/6 cake (85 g)" in out and "- **Calories:** 300" in out
    assert "**Allergens:** Contains: Egg, Milk, Wheat. May Contain: Soy" in out
