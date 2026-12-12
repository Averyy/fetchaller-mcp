"""Danone Canada yogurts (danoneyogurt.ca): URL matching, a Two Good product page, a range list, error paths.

Fixtures tests/fixtures/food/danone_*: real pages captured with plain wafer on 2026-12-07, cut to the product block
(title, h1, description, the page's product_eans field, the Nutrition Facts and ingredients) and to the range heading
with its three cards. ``danone_404_misspelled.json`` is the recorded answer (2026-12-09) for a misspelled flavour
slug: the site answers 404, it does not redirect to a guess; ``danone_redirect_guess.json`` (2026-12-10) is its
301 for a slug that starts a real one. ``danone_product_danino_strawberry.html`` (2026-12-10) is a Danino page cut
the same way as Two Good's, with its breadcrumb.
"""

import json
from pathlib import Path

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import danoneyogurt as dy
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.danoneyogurt.ca"
PRODUCT = f"{SITE}/en/product/two-good/vanilla/"
RANGE = f"{SITE}/en/products/two-good/"
DANINO = f"{SITE}/en/products/danino/yogurt-drink/strawberry/"


@pytest.fixture(autouse=True)
def _fresh():
    dy.transport.reset(ratelimit.DomainRateLimiter(min_interval=0.0, jitter=(0.0, 0.0)))
    yield
    dy.transport.reset()


async def run(url, session, timeout=60):
    dy.transport.sessions[None] = session
    return await dy.handle(url, timeout=timeout)


def page(name: str) -> _resp:
    return _resp(text=(FIXTURES / name).read_text())


def recorded(name: str) -> _resp:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads((FIXTURES / name).read_text())
    return _resp(data["status"], data["body"], headers=data["headers"])


@pytest.mark.parametrize("url", [PRODUCT, RANGE, "https://danoneyogurt.ca/en/product/danino/strawberry",
                                 f"{SITE}/fr/produits/two-good/", DANINO,
                                 f"{SITE}/en/products/danone-creamy/the-vanilla-mix/"])
def test_served_urls_match(url):
    assert dy.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [f"{SITE}/en/", f"{SITE}/en/products/", f"{SITE}/en/recipes/snacks/",
                                 f"{SITE}/en/products/two-good/feed/", f"{SITE}/en/about-us/real-goodness/",
                                 "https://www.danone.ca/en/product/two-good/vanilla/"])
def test_other_pages_fall_through(url):
    assert not dy.matches(url)


async def test_french_pages_say_so_without_a_request():
    session = _Session()
    out = await run(f"{SITE}/fr/produits/two-good/", session)
    assert "French" in out["error"] and "/en/products/<range>/" in out["error"] and session.request.call_count == 0


async def test_product_with_label_ingredients_and_a_padded_upc():
    session = _Session(page("danone_product_twogood.html"))
    out = (await run(PRODUCT, session))["content"]
    assert session.urls() == [PRODUCT]
    assert out.startswith("# Vanilla Yogurt with Low Sugar")
    assert "- **Brand:** Two Good" in out and "- **Size:** 4 x 95 g" in out
    assert "- **UPC:** 056800820621" in out and "The site gives 56800820621 without its leading zero; read as UPC-A 056800820621." in out
    assert "- **Serving size:** Per 1 container (95 g)" in out and "- **Calories:** 60" in out
    assert "- **Label complete:** yes" in out
    for row in ("| Fat | 1.5 g | 2% |", "| ↳ Saturated fat | 1 g | 5% |", "| ↳ Trans fat | 0 g | - |",
                "| Carbohydrate | 3 g | - |", "| ↳ Fibre | 0 g | 0% |", "| ↳ Sugars | 2 g | 2% |",
                "| Protein | 8 g | - |", "| Sodium | 20 mg | 1% |", "| Iron | 0 mg | 0% |"):
        assert row in out
    assert "Ultrafiltered skim milk, Water, Cream" in out and "none: this is the manufacturer's site" in out


async def test_a_product_at_the_address_its_range_page_links_is_read():
    """Danino Strawberry, captured 2026-12-10 from https://www.danoneyogurt.ca/en/products/danino/yogurt-drink/strawberry/,
    the address the Danino range page links (Danone Creamy's cards link /en/products/danone-creamy/<flavour>/ the
    same way). Its label grid opens with an empty full-width cell before the Calories row."""
    session = _Session(page("danone_product_danino_strawberry.html"))
    out = (await run(DANINO, session))["content"]
    assert session.urls() == [DANINO]
    assert "- **Brand:** Danino" in out and "- **UPC:** 056800843705" in out
    assert "- **Serving size:** Per 1 bottle (93 mL)" in out and "- **Calories:** 50" in out
    assert "- **Label complete:** yes" in out
    for row in ("| Fat | 1 g | 1% |", "| ↳ Saturated fat | 0.5 g | 3% |", "| ↳ Fibre | 0 g | 0% |",
                "| Vitamin B12 | 0.175 µg | 7% |", "| Phosphorus | 75 mg | 6% |"):
        assert row in out
    assert "Skim milk and/or Modified milk ingredients, Water" in out


async def test_range_lists_every_card_once():
    out = (await run(RANGE, _Session(page("danone_range_twogood.html"))))["content"]
    assert out.startswith("# Danone Canada: Two Good")
    for flavour in ("vanilla", "raspberry", "strawberry"):
        assert out.count(f"{SITE}/en/product/two-good/{flavour}/") == 1
    assert "Every card on the page is listed" in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns


async def test_a_misspelled_product_is_a_404_error():
    session = _Session(recorded("danone_404_misspelled.json"))
    out = await run(f"{SITE}/en/product/two-good/vanila/", session)
    assert out["error"] == f"Danone Canada has no page at {SITE}/en/product/two-good/vanila/ (HTTP 404)"
    assert session.request.call_count == 1


async def test_a_redirect_to_a_guessed_page_is_an_error_naming_it():
    """The site's 301 for https://www.danoneyogurt.ca/en/product/two-good/vanil/, recorded 2026-12-10: WordPress
    guesses vanilla/, which is not read in its place."""
    session = _Session(recorded("danone_redirect_guess.json"))
    out = await run(f"{SITE}/en/product/two-good/vanil/", session)
    assert "has no page at" in out["error"] and f"{SITE}/en/product/two-good/vanilla/" in out["error"]
    assert session.request.call_count == 1


async def test_server_errors_and_challenges_are_errors():  # status-only answers
    assert "HTTP 503" in (await run(PRODUCT, _Session(_resp(503))))["error"]
    assert "challenge" in (await run(PRODUCT, _Session(_resp(403, challenge_type="akamai"))))["error"]
