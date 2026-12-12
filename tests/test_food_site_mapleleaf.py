"""Maple Leaf (www.mapleleaf.ca): URL matching, product pages, the FacetWP product list, error paths.

Fixtures tests/fixtures/food/mapleleaf_*: real pages captured with plain wafer, cut to the parts the reader uses.
2026-12-07: products cut to the ``article.mlf_product`` block plus the JSON-LD product (bacon: full bilingual label;
hotdogs: the site's label lists Potassium twice; nolabel: Prime ground chicken, a pack size and no ingredients or
label; fr: a French page with text ingredients, an allergen item and the label as an image); lists keep the
``FWP_JSON`` pager and facets and their cards (``list_per100``: ``?fwp_per_page=100``, all 88 cards on one page;
``list_zzz``: an unknown filter value at ``fwp_per_page=100``). 2026-12-09: pages 1 and 4 at ``fwp_per_page=25``
(every card), the searches for "ham" (12 cards) and for a word that matches nothing at ``fwp_per_page=100``, a
misspelled product's 301 and an unknown product's 404 (status, headers and the page's title). 2026-12-10: the
bacon filter (7 cards) and ``fwp_paged=11`` (no cards, ``total_rows`` 0), both at ``fwp_per_page=100``, the search
for "smoked" (11 cards), and two products cut to their article and JSON-LD product (stuffed chicken: ingredients
as paragraphs in a tab; protein kit: a ``sku`` with a leading space). Lists from 2026-12-09 on are cut to the
title, the card list and the ``FWP_JSON`` script, verbatim.
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import mapleleaf
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.mapleleaf.ca"
BACON = f"{SITE}/products/maple-leaf-original-natural-bacon/"
LIST = f"{SITE}/products/"


_SHIPPED_LIMITER = mapleleaf.limiter  # as shipped: the fixture below swaps in a fast one


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(mapleleaf, "limiter", _fast())
    mapleleaf.transport.reset(_fast())
    yield
    mapleleaf.transport.reset()


run = runner(mapleleaf)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def page(name: str) -> SimpleNamespace:
    return _resp(text=fixture(name))


def recorded(name: str) -> SimpleNamespace:
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = json.loads(fixture(name))
    return _resp(data["status"], data["body"], headers=data["headers"])


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    BACON, BACON.rstrip("/"), LIST, f"{SITE}/products", f"{SITE}/products/?fwp_paged=2", f"{SITE}/products/?fwp_search=bacon",
    f"{SITE}/products/?fwp_mlf_protein_type=bacon", f"{SITE}/fr/produits/", f"{SITE}/fr/produits/bacon-naturel-original-maple-leaf/",
    "https://mapleleaf.ca/products/", "http://www.mapleleaf.ca/products/x/",
])
def test_served_urls_match(url):
    assert mapleleaf.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/recipes/", f"{SITE}/where-to-buy/", f"{SITE}/promotions/", f"{SITE}/fr/", f"{SITE}/?s=bacon",
    f"{SITE}/products/a/b/", "https://www.mapleleaffoods.com/", "https://lookfortheleaf.ca/", "ftp://www.mapleleaf.ca/products/",
])
def test_other_pages_fall_through(url):
    assert not mapleleaf.matches(url)


def test_parse_url_reads_facetwps_own_parameters():
    t = mapleleaf.parse_url(f"{SITE}/products/?fwp_paged=3&fwp_search=maple+bacon&fwp_mlf_brand_type=maple-leaf,prime&fwp_foo=1&utm=x")
    assert (t.kind, t.page, t.search, t.facets, t.ignored) == (
        "list", 3, "maple bacon", (("fwp_mlf_brand_type", "maple-leaf,prime"),), ("fwp_foo (the site has no such facet)",))
    assert mapleleaf.parse_url(f"{SITE}/products/?fwp_paged=abc").page == 1
    assert mapleleaf.parse_url(f"{SITE}/fr/produits/").french


# ------------------------------------------------------------------ product


async def test_product_with_bilingual_label_ingredients_and_no_price_or_upc():
    session = _Session(page("mapleleaf_product_bacon.html"))
    out = (await run(BACON.rstrip("/"), session))["content"]
    assert session.urls() == [BACON]
    assert out.startswith("# Maple Leaf® Original Natural Bacon")
    assert "- **Brand:** Maple Leaf" in out and "- **Category:** Bacon" in out
    assert "- **UPC:** not given by mapleleaf.ca (its SKU below is a site code, not a UPC)" in out
    assert "- **Site SKU (not a UPC):** 63100219441" in out
    assert "- **UPC:** 63100219441" not in out
    assert "- **Sold here:** none: this is the manufacturer's site and sells nothing" in out and "- **Price:**" not in out
    assert "Pork, Water, Sea salt, Cultured celery extract, Spice, Naturally smoked using hardwood chips" in out
    assert "Per 2 slices (50 g)" in out and "pour 2 tranches" not in out
    assert "| Calories | 200 | - |" in out and "| Fat | 20 g | 27% |" in out and "| Saturated fat | 7 g | 35% |" in out
    assert "| Trans fat | 0 g | - |" in out and "| Carbohydrate | 0 g | - |" in out and "| Protein | 7 g | - |" in out
    assert "| Sodium | 310 mg | 13% |" in out and "| Iron | 0.2 mg | 1% |" in out
    assert "| Vitamin A | - | - |" in out  # named with no figure: not zero
    assert "Made with natural ingredients, Sugar free" in out
    assert "bilingual; English names are shown" in out


async def test_a_nutrient_the_label_lists_twice_is_shown_once_and_said():
    out = (await run(f"{SITE}/products/maple-leaf-natural-top-dogs-original-hot-dogs/",
                     _Session(page("mapleleaf_product_hotdogs.html"))))["content"]
    assert out.count("| Potassium | 150 mg | 4% |") == 1
    assert "lists Potassium twice, identically; shown once" in out
    assert "Maple Leaf, Top Dogs" in out


async def test_product_with_no_label_gives_size_and_says_nothing_else_is_given():
    out = (await run(f"{SITE}/products/maple-leaf-prime-extra-lean-ground-chicken/",
                     _Session(page("mapleleaf_product_nolabel.html"))))["content"]
    assert "- **Size:** 454g" in out and "- **Site SKU (not a UPC):** 77262745433" in out
    assert "Maple Leaf gives no ingredients or Nutrition Facts for this item." in out
    assert "carries no ingredients or Nutrition Facts" in out
    assert "With Rosemary Extract" in out
    assert "| Calories |" not in out


async def test_serving_weight_is_read_from_the_serving_line():
    out = (await run(BACON, _Session(page("mapleleaf_product_bacon.html"))))["content"]
    assert "- **Serving weight:** 50 g" in out


async def test_ingredients_written_as_paragraphs_in_the_first_tab_are_read_with_their_allergen_statement():
    """Prime chicken stuffed with ham and mozzarella, captured 2026-12-10 from
    https://www.mapleleaf.ca/products/maple-leaf-prime-chicken-stuffed-with-ham-mozzarella/: an English page whose
    Ingredients tab is paragraphs (a breading and a stuffing, then "Contains: soy, milk, wheat."), not a list."""
    url = f"{SITE}/products/maple-leaf-prime-chicken-stuffed-with-ham-mozzarella/"
    out = (await run(url, _Session(page("mapleleaf_product_stuffed.html"))))["content"]
    ingredients = out.split("## Ingredients\n\n")[1].split("\n\n")[0]
    assert ingredients.startswith("Chicken, water, soy flour, salt, chicken broth")
    assert "In a breading of: Toasted wheat crumbs" in ingredients and "Stuffed with: Mozzarella cheese" in ingredients
    assert "Refer to the package" not in out  # the page's disclaimer, not an ingredient
    assert "**Allergens:** Contains: soy, milk, wheat." in out


async def test_the_site_sku_is_shown_without_the_space_the_page_puts_before_it():
    """Oven roasted turkey protein kit, captured 2026-12-10 from
    https://www.mapleleaf.ca/products/maple-leaf-natural-selections-oven-roasted-turkey-protein-kit/: its JSON-LD
    ``sku`` is " 63100426788"."""
    url = f"{SITE}/products/maple-leaf-natural-selections-oven-roasted-turkey-protein-kit/"
    out = (await run(url, _Session(page("mapleleaf_product_protein_kit.html"))))["content"]
    assert "- **Site SKU (not a UPC):** 63100426788\n" in out


async def test_a_redirect_to_another_product_is_an_error_naming_it():
    # WordPress answers a misspelled slug with a 301 to its guess
    session = _Session(recorded("mapleleaf_redirect_misspelled.json"), page("mapleleaf_product_bacon.html"))
    result = await run(f"{SITE}/products/maple-leaf-original-natural-baco/", session)
    assert BACON in result["error"] and "content" not in result and len(session.urls()) == 1


async def test_unknown_product_is_a_404_error():
    result = await run(f"{SITE}/products/zzqxjv-nothing/", _Session(recorded("mapleleaf_404.json")))
    assert result["error"] == f"Maple Leaf has no product at {SITE}/products/zzqxjv-nothing/ (HTTP 404)"


async def test_server_error_and_challenge_are_reported():  # status-only answers
    assert "HTTP 503" in (await run(BACON, _Session(_resp(503, ""))))["error"]
    assert "challenge" in (await run(BACON, _Session(_resp(403, "", challenge_type="akamai"))))["error"]


# ------------------------------------------------------------------ list


PER = "fwp_per_page=100"


async def test_the_whole_list_is_one_request_with_the_sites_own_page_size():
    session = _Session(page("mapleleaf_list_per100.html"))
    out = (await run(LIST, session))["content"]
    assert session.urls() == [f"{LIST}?{PER}"]
    assert out.startswith("# Maple Leaf products\n") and "**Store:** none: the manufacturer's site sells nothing" in out
    assert out.count("sells nothing") == 1  # said once, in the Store line
    assert "Showing rows 1-88 of 88." in out and "Next page" not in out
    assert "| 1 | Maple Leaf® Original Natural Bacon | Maple Leaf | - | - | https://" in out
    assert "| # | Product | Brand | Size | UPC | Link | Notes |" in out  # it sells nothing: no price columns
    assert "site SKU 63100219441 (not a UPC)" in out
    # positions 8 and 9 were on no page of the site's default 7/9 paging
    assert "| 8 | Maple Leaf Prime" in out and "chicken-breast/" in out and "chicken-thighs-2/" in out
    assert "| 9 | Maple Leaf Prime" in out
    assert "on no page" not in out and "Not applied" not in out


async def test_a_valid_fwp_per_page_is_sent_and_kept_in_the_next_url():
    session = _Session(page("mapleleaf_list_per25_p1.html"))
    out = (await run(f"{LIST}?fwp_per_page=25", session))["content"]
    assert session.urls() == [f"{LIST}?fwp_per_page=25"]
    assert "Showing rows 1-25 of 88." in out
    assert f"**Next page:** {SITE}/products/?fwp_per_page=25&fwp_paged=2" in out
    assert "Not applied" not in out


async def test_an_unsupported_fwp_per_page_is_replaced_and_said():
    session = _Session(page("mapleleaf_list_per100.html"))
    out = (await run(f"{LIST}?fwp_per_page=7", session))["content"]
    assert session.urls() == [f"{LIST}?{PER}"]
    assert "Not applied: fwp_per_page=7 (the site offers 10, 25, 50, 100; 100 is used)" in out


async def test_the_last_page_is_numbered_from_the_pagers_own_page_size_and_has_no_next():
    session = _Session(page("mapleleaf_list_per25_p4.html"))
    out = (await run(f"{LIST}?fwp_per_page=25&fwp_paged=4", session))["content"]
    assert session.urls() == [f"{LIST}?fwp_per_page=25&fwp_paged=4"]
    assert "Showing rows 76-88 of 88." in out and "| 76 | Maple Leaf Prime® Raised Without Antibiotics Chicken Meatballs |" in out
    assert "**Last page:** there is no next page." in out and "Next page" not in out


async def test_page_past_the_end_is_an_error_not_an_empty_list():
    session = _Session(page("mapleleaf_list_p11_per100.html"))
    result = await run(f"{LIST}?fwp_paged=11", session)
    assert session.urls() == [f"{LIST}?{PER}&fwp_paged=11"]
    assert "no page 11" in result["error"] and "not an empty list" in result["error"]
    assert f"{LIST}?{PER}&fwp_paged=1" in result["error"]


async def test_search_keeps_its_terms_in_the_next_url_and_marks_nothing_when_all_match():
    session = _Session(page("mapleleaf_list_search_ham.html"))
    out = (await run(f"{LIST}?fwp_search=ham", session))["content"]
    assert session.urls() == [f"{LIST}?fwp_search=ham&{PER}"]
    assert out.startswith("# Maple Leaf products: search ham") and "**Kind:** search" in out
    assert "Showing rows 1-12 of 12." in out
    assert "relevance order" in out and "none of the query words" not in out.split("| # |")[1]


async def test_search_marks_the_rows_whose_name_lacks_the_query_word():
    """The search for "smoked", captured 2026-12-10 from
    https://www.mapleleaf.ca/products/?fwp_search=smoked&fwp_per_page=100: the site matches descriptions too, and
    two of its 11 rows name no smoking."""
    session = _Session(page("mapleleaf_list_search_smoked.html"))
    out = (await run(f"{LIST}?fwp_search=smoked", session))["content"]
    assert session.urls() == [f"{LIST}?fwp_search=smoked&fwp_per_page=100"]
    assert "Showing rows 1-11 of 11." in out
    marked = [line.split(" | ")[1] for line in out.splitlines() if "none of the query words in the name or brand" in line]
    assert marked == ["Maple Leaf Prime® Raised Without Antibiotics Chicken Stuffed with Ham & Mozzarella",
                      "Maple Leaf® Natural Selections® Black Forest Ham – Family Size"]


async def test_filter_value_is_validated_against_the_pages_own_facet_values():
    result = await run(f"{LIST}?fwp_mlf_protein_type=zzz", _Session(page("mapleleaf_list_zzz.html")))
    assert "no protein type value 'zzz'" in result["error"] and "bacon, deli, fresh-chicken" in result["error"]


async def test_known_filter_lists_its_rows_and_titles_itself():
    session = _Session(page("mapleleaf_list_bacon.html"))
    out = (await run(f"{LIST}?fwp_mlf_protein_type=bacon", session))["content"]
    assert session.urls() == [f"{LIST}?fwp_mlf_protein_type=bacon&{PER}"]
    assert out.startswith("# Maple Leaf products (protein type: bacon)") and "Showing rows 1-7 of 7." in out
    assert "**Last page:**" in out and "on no page" not in out


async def test_a_search_matching_nothing_is_an_answer():
    session = _Session(page("mapleleaf_list_search_none.html"))
    out = (await run(f"{LIST}?fwp_search=zzqxjv", session))["content"]
    assert session.urls() == [f"{LIST}?fwp_search=zzqxjv&{PER}"]
    assert "No product matches this search." in out and "No rows on this page." in out


# ------------------------------------------------------------------ pacing


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    mapleleaf.transport.limiter = shipped_limiter(_SHIPPED_LIMITER)
    start = time.monotonic()
    first = await run(BACON, _Session(page("mapleleaf_product_bacon.html")), timeout=HANDLER_TIMEOUT)
    second = await run(LIST, _Session(page("mapleleaf_list_per100.html")), timeout=HANDLER_TIMEOUT)
    third = await run(f"{LIST}?fwp_search=ham", _Session(page("mapleleaf_list_search_ham.html")), timeout=HANDLER_TIMEOUT)
    assert all("content" in r for r in (first, second, third))
    assert time.monotonic() - start < 10


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    mapleleaf.transport.limiter = slow
    result = await run(BACON, _Session(page("mapleleaf_product_bacon.html")), timeout=5)
    assert "allows one request every 30s" in result["error"]


# ------------------------------------------------------------------ French pages


async def test_french_product_reads_ingredients_allergen_and_names_the_label_image():
    out = (await run(f"{SITE}/fr/produits/saucisses-a-dejeuner-naturelles-maple-leaf/",
                     _Session(page("mapleleaf_product_fr.html"))))["content"]
    # the label's "Contient: lait" keeps its word (a bare "lait" does not say Contains or May contain), and it is
    # not an ingredient
    assert "Porc, Eau, Sel de mer, Sucre de canne, Poudre de lait écrémé, Vinaigre, Épices\n\n**Allergens:** Contient: lait." in out
    assert "only as an image (https://www.mapleleaf.ca/fr/wp-content/uploads/sites/5/2021/10/Maple-Leaf-Natural-Breakfast-Sausages-nf.png)" in out
    assert "carries no ingredients or Nutrition Facts" not in out and "gives no ingredients" not in out


def test_the_language_switch_url_is_a_product_url():
    t = mapleleaf.parse_url(f"{SITE}/fr/?mlf_product=saucisses-a-dejeuner-naturelles-maple-leaf")
    assert (t.kind, t.path, t.french) == ("product", "/fr/produits/saucisses-a-dejeuner-naturelles-maple-leaf/", True)
    t = mapleleaf.parse_url(f"{SITE}/?mlf_product=maple-leaf-original-natural-bacon")
    assert (t.kind, t.path, t.french) == ("product", "/products/maple-leaf-original-natural-bacon/", False)
    assert mapleleaf.parse_url(f"{SITE}/fr/") is None and mapleleaf.parse_url(f"{SITE}/?mlf_product=") is None
