"""Oikos Canada (oikos.ca): URL matching, product pages (single and variety pack), range lists, error paths.

Fixtures tests/fixtures/food/oikos_*: real pages captured with plain wafer, cut to the blocks the reader uses:
2026-12-07 the products and the range (all 4 groups and every card); 2026-12-09 the index (all 8 groups, 46 cards
for 42 products), the French strawberry product, an unknown page's 404 (status and title) and the 301 a misspelled
slug answers.
"""

import json
import time
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import oikos
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.oikos.ca"
PRODUCT = f"{SITE}/en/original-2-and-more/vanilla-2"
VARIETY = f"{SITE}/en/original-2-and-more/raspberry-pomegranate-key-lime-vanilla-strawberry-banana-2"
INDEX = f"{SITE}/en/products"
RANGE = f"{SITE}/en/original-2-and-more"


@pytest.fixture(autouse=True)
def _fresh():
    oikos.transport.reset(_fast())
    yield
    oikos.transport.reset()


run = runner(oikos)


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
    PRODUCT, VARIETY, INDEX, RANGE, f"{SITE}/fr/produits", f"{SITE}/fr/original-2-et-plus/fraises-2",
    f"{SITE}/en/cherry-mixed-berries-strawberry-raspberry-pomegranate-2", "https://oikos.ca/en/oikos/cherry",
    f"{SITE}/en/oikos-pro", f"{SITE}/en/oikos-pro/high-protein-caramel-yogurt",
])
def test_served_urls_match(url):
    assert oikos.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/en", f"{SITE}/fr", f"{SITE}/en/recipe/breakfast", f"{SITE}/en/recipe", f"{SITE}/fr/recette/salades",
    f"{SITE}/en/lifestyle/proteins", f"{SITE}/en/about-us", f"{SITE}/en/faq", f"{SITE}/en/feed", f"{SITE}/en/a/b/c/d",
    f"{SITE}/wp-content/uploads/x.png", f"{SITE}/de/x/y", f"{SITE}/en/x.xml",
    "https://www.oikos.com/en/original-2-and-more/vanilla-2", "ftp://www.oikos.ca/en/original-2-and-more/vanilla-2",
])
def test_other_pages_fall_through(url):
    assert not oikos.matches(url)


# ------------------------------------------------------------------ product


async def test_product_with_a_label_and_no_upc():
    session = _Session(page("oikos_product_vanilla.html"))
    out = (await run(PRODUCT, session))["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("# Vanilla 2%")
    assert "- **Brand:** Oikos" in out and "- **Size:** 4 x 100 g, 12 x 100 g, 750 g" in out
    assert "- **UPC:** not given by oikos.ca (it publishes none)" in out
    assert "none: this is the manufacturer's site and sells nothing" in out
    assert "## Price" not in out and "no price" not in out  # said once, in the Sold here line
    assert "- **Serving size:** PER ½ CUP (115 G)" in out and "- **Serving weight:** 115 g" in out
    assert "- **Calories:** 100" in out and "- **Label complete:** yes" in out
    for row in ("| Fat | 2 g | 3% |", "| Saturated fat | 1.5 g | - |", "| Saturated + Trans fat | - | 8% |",
                "| Carbohydrate | 12 g | - |", "| Fibre | 0 g | 0% |", "| Sugars | 10 g | 10% |", "| Iron | 0 mg | 0% |"):
        assert row in out
    assert "Yogurt (skim milk, cream, active bacterial cultures); Vanilla preparation (water, cane sugar" in out
    assert "classics never die" in out
    assert "3 pack sizes (4 x 100 g, 12 x 100 g, 750 g) with one label, and gives no UPC for any of them" in out


async def test_variety_pack_shows_a_label_per_flavour_with_the_sites_own_heading():
    out = (await run(VARIETY, _Session(page("oikos_product_variety.html"))))["content"]
    assert "- **Size:** 12 x 100 g" in out
    assert "gives it for each flavour (below), not one label for the pack" in out
    for flavour in ("VANILLA", "KEY LIME", "RASPBERRY-POMEGRANATE", "STRAWBERRY-BANANA"):
        assert f"## Nutrition Facts: PER 1 CONTAINER {flavour} (100 G)" in out
    vanilla = out.split("## Nutrition Facts: PER 1 CONTAINER VANILLA")[1].split("## Nutrition Facts: PER 1 CONTAINER KEY")[0]
    key_lime = out.split("## Nutrition Facts: PER 1 CONTAINER KEY LIME")[1].split("## Nutrition Facts: PER 1 CONTAINER RASP")[0]
    assert "| Sodium | 25 mg | 1% |" in vanilla and "| Sodium | 35 mg | 2% |" in key_lime
    assert "Vanilla :Yogurt (skim milk" in out and "Key-Lime :Yogurt" in out  # the site's own lines, kept as written


async def test_french_product_pages_are_read_too():
    session = _Session(page("oikos_product_fraises_fr.html"))
    out = (await run(f"{SITE}/fr/original-2-et-plus/fraises-2", session))["content"]
    assert session.urls() == [f"{SITE}/fr/original-2-et-plus/fraises-2"]
    assert out.startswith("# Fraises 2%") and "- **Size:** 4 x 100 g, 12 x 100 g" in out
    assert "- **Serving size:** POUR 1 CONTENANT (100 G)" in out and "| Lipides | 1.5 g | 2% |" in out
    assert "Yogourt (lait écrémé, crème, cultures bactériennes actives)" in out


# ------------------------------------------------------------------ lists


async def test_index_lists_every_card_with_its_range():
    session = _Session(page("oikos_list_products.html"))
    out = (await run(INDEX, session))["content"]
    assert session.urls() == [INDEX]
    assert out.startswith("# Oikos Canada: Taste the Connection") and "42 rows on this page (the site gives no total)." in out
    assert "**Last page:** there is no next page." in out
    assert "| 1 | Cherry 0% | Oikos | - | - | https://www.oikos.ca/en/oikos/cherry | Range: Original 0% |" in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns
    assert "oikos.ca publishes no UPC" in out and "the manufacturer's site sells nothing" in out


async def test_range_page_uses_its_size_headings_as_sizes():
    out = (await run(RANGE, _Session(page("oikos_list_range.html"))))["content"]
    assert out.startswith("# Oikos Canada: Oikos Original 2% and more") and "12 rows on this page" in out
    assert "| 1 | Blueberry 2% | Oikos | 4 x 100 g |" in out
    assert "| 11 | Raspberry-Pomegranate / Key Lime / Vanilla / Strawberry Banana 2% | Oikos | 12 x 100 g |" in out
    # a card under several pack-size headings is one row with every one of its sizes, not its first group's alone
    assert "| 7 | Plain 2% | Oikos | 4 x 100 g, 750 g, 1.5 kg |" in out
    assert "| 8 | Vanilla 2% | Oikos | 4 x 100 g, 750 g |" in out and "Range:" not in out


async def test_a_card_linked_from_two_groups_is_shown_once():
    # the index's 8 groups draw 46 cards for 42 products (Plain 2% is in two of them)
    out = (await run(INDEX, _Session(page("oikos_list_products.html"))))["content"]
    assert "42 rows on this page" in out and out.count("https://www.oikos.ca/en/original-2-and-more/plain-2 |") == 1


async def test_unknown_page_is_a_404_error():
    result = await run(f"{SITE}/en/zzqxjv/nope", _Session(recorded("oikos_404.json")))
    assert result["error"] == f"Oikos Canada has no page at {SITE}/en/zzqxjv/nope (HTTP 404)"


@pytest.mark.parametrize("url", [PRODUCT, INDEX])
async def test_server_error_is_reported(url):  # a status-only answer
    assert "HTTP 503" in (await run(url, _Session(_resp(503, ""))))["error"]


# ------------------------------------------------------------------ transport


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    oikos.transport.limiter = shipped_limiter(oikos.limiter)
    start = time.monotonic()
    first = await run(PRODUCT, _Session(page("oikos_product_vanilla.html")), timeout=HANDLER_TIMEOUT)
    second = await run(INDEX, _Session(page("oikos_list_products.html")), timeout=HANDLER_TIMEOUT)
    third = await run(RANGE, _Session(page("oikos_list_range.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    oikos.transport.limiter = slow
    session = _Session()
    result = await run(PRODUCT, session, timeout=5)
    assert "allows one request every 30s" in result["error"] and session.request.call_count == 0


PRO = f"{SITE}/en/oikos-pro/high-protein-caramel-yogurt"


async def test_a_pro_product_reads_a_percent_in_the_amount_column_as_a_daily_value():
    out = (await run(PRO, _Session(page("oikos_product_pro.html"))))["content"]
    assert out.startswith("# High Protein Caramel Yogurt") and "- **Size:** 650 g" in out
    assert "| Saturated + Trans fat | - | 3% |" in out
    assert "| Fat | 1 g | 1% |" in out and "| Protein | 13 g | - |" in out and "- **Calories:** 80" in out
    assert "%)" not in out and "3 %" not in out


async def test_a_redirect_to_a_different_page_is_an_error_not_that_page():
    guess = f"{SITE}/en/original-0/coconut-0"
    session = _Session(recorded("oikos_redirect_misspelled.json"))
    out = await run(f"{SITE}/en/original-2-and-more/coconut", session)
    assert "has no page at" in out["error"] and guess in out["error"] and "guess" in out["error"]
    assert session.request.call_count == 1
