"""wkkellogg.ca (Kellogg's Canada): URL matching, product, brand, brand index and search pages, error paths.

Fixtures tests/fixtures/food/kellogg_*: real answers captured with plain wafer on 2026-12-07 from the Yext content
API (products, smartLabel) and Yext Search that wkkellogg.ca's own scripts call, with image URL lists and long
US-only GTIN lists cut. The brand page and the brand index are cut to the markup the handler reads.
kellogg_search_honey.json is Yext Search's answer for "honey" on 2026-12-09 (12 entries, Kashi and Bear Naked among
them), cut to the fields the handler reads; kellogg_search_cereal.json is its answer for "cereal" (all 50 entries
of page 1, of 551) on 2026-12-10, cut the same way. Recorded on 2026-12-09 and cut the same way: Special K Original's
catalogue entry and the smartLabel answer for its first GTIN, the French Froot Loops Less Sugar entry, the French
Froot Loops brand page and its catalogue answer, Yext Search for "kashi" (a name that starts with U+200B) and for
"cereal" at offset 900, and the status and title of an unknown brand page. Recorded on 2026-12-10: Yext's answer
for the Froot Loops brand line at ``pageToken=NTA=`` (past its 8 entries) and Yext Search for "special k" on the
French experience, cut the same way, and Mini-Wheats Brown Sugar's catalogue entry and smartLabel answer, whole. Yext Search's answers carry the visitor's IP-derived ``locationBias``: it is
removed from every fixture.
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller import ratelimit
from fetchaller.food import kellogg as label_reader
from fetchaller.food import page as food_page
from fetchaller.food.sites import _maker, kellogg
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SITE = "https://www.wkkellogg.ca"
LESS_SUGAR = f"{SITE}/en/products/froot-loops-less-sugar-cereal-froot-loops"
BRAND = f"{SITE}/en/our-foods/our-brands/froot-loops"
SEARCH = f"{SITE}/en/search-results?q=cereal"


_SHIPPED_LIMITERS = {"page_limiter": kellogg.page_limiter, "search_limiter": kellogg.search_limiter}  # as shipped


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(kellogg, "page_limiter", _fast())
    monkeypatch.setattr(kellogg, "search_limiter", _fast())
    kellogg.page_transport.reset(kellogg.page_limiter)
    kellogg.search_transport.reset(kellogg.search_limiter)
    kellogg.api_transport.reset()
    yield
    for transport in (kellogg.page_transport, kellogg.api_transport, kellogg.search_transport):
        transport.reset()


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def jfix(name: str) -> dict:
    return json.loads(fixture(name))


def ok(name: str):
    return _resp(text=fixture(name))


def recorded(name: str):
    """A recorded answer: its status, the headers the reader uses and its body."""
    data = jfix(name)
    return _resp(data["status"], data["body"], headers=data["headers"])


def labels(monkeypatch, *answers):
    """Stand in for food/kellogg.py's smartLabel call: each answer is the name of a recorded smartLabel answer."""
    seen: list[str] = []

    def send(url, timeout=20):
        seen.append(url)
        answer = answers[len(seen) - 1] if len(seen) <= len(answers) else answers[-1]
        return SimpleNamespace(status_code=200, text=fixture(answer), challenge_type=None, retry_after=None)

    monkeypatch.setattr(label_reader, "_send", send)
    return seen


async def run(url, *, api=None, page=None, search=None, timeout=60, solver=None):
    if api is not None:
        kellogg.api_transport.sessions[None] = api
    if page is not None:
        kellogg.page_transport.sessions[solver] = page
    if search is not None:
        kellogg.search_transport.sessions[None] = search
    return await kellogg.handle(url, timeout=timeout, browser_solver=solver)


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize("url", [
    LESS_SUGAR, LESS_SUGAR + "/", f"{SITE}/fr/produits/froot-loops-cocoa", BRAND, BRAND + "?pageToken=NTA%3D",
    f"{SITE}/fr/nos-aliments/nos-marques/froot-loops", f"{SITE}/en/our-foods/our-brands",
    f"{SITE}/fr/nos-aliments/nos-marques", f"{SITE}/en/products", f"{SITE}/fr/produits", SEARCH,
    f"{SITE}/fr/search-results?q=special", f"{SITE}/en/search-results", "https://wkkellogg.ca/en/products/x",
    "http://www.wkkellogg.ca/en/our-foods/our-brands/krave",
])
def test_served_urls_match(url):
    assert kellogg.matches(url) and food_page.is_grocery(url)


@pytest.mark.parametrize("url", [
    f"{SITE}/", f"{SITE}/en/", f"{SITE}/en/our-foods/recipes", f"{SITE}/en/recipes/recipe", f"{SITE}/en/where-to-buy",
    f"{SITE}/en/products/a/b", f"{SITE}/sitemap.xml", f"{SITE}/scripts/fetch.js", f"{SITE}/en/nav",
    f"{SITE}/en/our-foods/our-brands/a/b", f"{SITE}/media/company-products", "https://www.kellanova.ca/",
    "https://www.wkkellogg.com/products/froot-loops", "ftp://www.wkkellogg.ca/en/products/x",
    "https://cdn.yextapis.com/v2/accounts/me/content/products",
])
def test_other_pages_fall_through(url):
    assert not kellogg.matches(url)


def test_parse_url_kinds():
    t = kellogg.parse_url(f"{SITE}/fr/produits/froot-loops-cocoa")
    assert (t.kind, t.lang, t.slug) == ("product", "fr", "froot-loops-cocoa")
    t = kellogg.parse_url(BRAND + "?pageToken=NTA%3D")
    assert (t.kind, t.lang, t.slug, t.token) == ("brand", "en", "froot-loops", "NTA=")
    t = kellogg.parse_url(f"{SITE}/en/search-results?q=  froot   loops &offset=50&verticalKey=products")
    assert (t.kind, t.query, t.offset) == ("search", "froot loops", 50)
    assert kellogg.parse_url(f"{SITE}/en/search-results?q=x&verticalKey=recipes").kind == "unserved"
    assert kellogg.parse_url(f"{SITE}/en/search-results").kind == "unserved"
    assert kellogg.parse_url(f"{SITE}/en/our-foods/our-brands/x?pageToken=%3Cscript%3E").token == ""


# ------------------------------------------------------------------ product


async def test_product_with_label(monkeypatch):
    seen = labels(monkeypatch, "kellogg_smartlabel_less_sugar.json")
    api = _Session(ok("kellogg_product_less_sugar.json"))
    out = (await run(LESS_SUGAR, api=api))["content"]
    url = api.urls()[0]
    assert "c_SEOName=froot-loops-less-sugar-cereal-froot-loops&c_locale=en_CA" in url
    assert url.startswith(kellogg.PRODUCTS_API) and f"api_key={kellogg.CONTENT_KEY}" in url
    assert len(seen) == 1 and "c_GTINListContent=00059724103795" in seen[0]
    assert out.startswith("# Kellogg's® Froot Loops® Less Sugar Cereal")
    assert "- **Size:** 250 g" in out and "- **UPC:** 059724103795" in out
    assert "- **Image:** https://s7d9.scene7.com/is/image/wkkellogg/prod_img-382318_caen" in out
    assert "- **Sold here:** none: this is the manufacturer's site and sells nothing" in out
    # the label's own "Ingredients:" heading is not part of the list, and a shown size is never called missing
    assert "## Ingredients\n\nWhole grain corn flour, Wheat flour" in out and "Contains: Wheat, Oats." in out
    assert "package size" not in out and "shares one label across 3 pack sizes (GTINs)." in out
    assert "| Sodium | 160 mg | 7% |" in out and "| Iron | 4 mg | 22% |" in out
    # a Canadian label's one %DV on the saturated row covers trans fat too, said as on every maker label
    assert "| Saturated fat | 0.5 g | 3% |" in out and out.count(_maker.SAT_TRANS_NOTE) == 1
    assert "## Description" in out and "50% less sugar" in out


async def test_product_with_several_pack_sizes_lists_each_and_reads_one_label(monkeypatch):
    # Special K Original: three current Canadian GTINs among culled and US ones; one label, read from the first
    seen = labels(monkeypatch, "kellogg_smartlabel_special_k.json")
    out = (await run(f"{SITE}/en/products/special-k-original-cereal-product",
                     api=_Session(ok("kellogg_product_special_k_original.json"))))["content"]
    assert len(seen) == 1 and seen[0].endswith("c_GTINListContent=00059724101388")
    assert "- **Size:** -" in out
    assert "- **UPC:** 059724101388, 059724101746, 064100780170" in out
    # the declared net content (405 g), not the item's measured weight (404.604 g)
    assert "345 g (UPC 059724101388); 485 g (UPC 059724101746); 405 g (UPC 064100780170)" in out
    assert "404.604" not in out
    assert "- **Serving size:** Per 1 cup (32 g)" in out and "**Allergens:** Contains: Wheat, Barley." in out


async def test_the_label_is_asked_for_an_item_flagged_as_having_one_before_the_first_listed(monkeypatch):
    """Mini-Wheats Brown Sugar, recorded 2026-12-10: the catalogue entry for
    https://www.wkkellogg.ca/en/products/mini-wheats-brown-sugar-flavour-cereal-product lists its current Canadian
    items 1200 g (smartLabelComplete "No") first and 650 g (SmartLabelv2) second; smartLabel's answer for the
    650 g GTIN."""
    seen = labels(monkeypatch, "kellogg_smartlabel_mini_wheats_brown_sugar.json")
    out = (await run(f"{SITE}/en/products/mini-wheats-brown-sugar-flavour-cereal-product",
                     api=_Session(ok("kellogg_product_mini_wheats_brown_sugar.json"))))["content"]
    assert len(seen) == 1 and seen[0].endswith("c_GTINListContent=00064100142237")
    assert "- **UPC:** 064100120181, 064100142237, 064100144729, 059724100497, 059724101524" in out
    assert "- **Serving size:** Per 23 biscuits (55 g)" in out and "| Iron | 7.5 mg | 42% |" in out


async def test_product_with_no_current_canadian_item_has_no_label(monkeypatch):
    seen = labels(monkeypatch, "kellogg_smartlabel_less_sugar.json")
    out = (await run(f"{SITE}/en/products/special-k-fruit-yogurt-flavour-cereal-product",
                     api=_Session(ok("kellogg_product_fruit_yogurt.json"))))["content"]
    assert seen == []  # no GTIN to ask for, and a US-only one is never asked
    assert out.startswith("# Special K® Fruit & Yogurt Flavour Cereal")
    assert "no current Canadian item for this product" in out and "- **UPC:** 0" not in out
    assert "- **Brand:** Kellogg's" in out
    assert "gives no ingredients or Nutrition Facts" in out
    assert "## Description" in out


async def test_french_page_reads_the_french_catalogue_and_label(monkeypatch):
    seen = labels(monkeypatch, "kellogg_smartlabel_less_sugar.json")  # smartLabel answers every locale at once
    api = _Session(ok("kellogg_product_less_sugar_fr.json"))
    out = (await run(f"{SITE}/fr/produits/froot-loops-less-sugar-cereal-froot-loops", api=api))["content"]
    assert "c_locale=fr_CA" in api.urls()[0] and len(seen) == 1
    assert out.startswith("# Céréales Kellogg's Froot Loops® Moins de sucre")
    assert "https://www.wkkellogg.ca/fr/produits/froot-loops-less-sugar-cereal-froot-loops" in out
    assert "- **Serving size:** pour 1 tasse (31 g)" in out and "Farine de maïs entier, Farine de blé" in out
    assert "no en-CA" not in out and "no fr-CA" not in out


async def test_french_label_is_chosen_for_french_pages():
    docs = jfix("kellogg_smartlabel_less_sugar.json")["response"]["docs"]
    doc, locale = label_reader.select_doc(docs, "fr-CA")
    assert locale == "fr-CA" and doc["$key"]["locale"] == "fr-CA"
    assert label_reader.select_doc(docs)[1] == "en-CA"


async def test_unknown_product_is_an_error_not_an_empty_page():
    out = await run(f"{SITE}/en/products/nope-nothing", api=_Session(ok("kellogg_product_miss.json")))
    assert "content" not in out and "no product 'nope-nothing'" in out["error"] and "empty template" in out["error"]


async def test_label_fetch_failure_is_said_not_called_absent(monkeypatch):
    # smartLabel answers a status with no body (status-only)
    monkeypatch.setattr(label_reader, "_send", lambda url, timeout=20: SimpleNamespace(
        status_code=500, text="", challenge_type=None, retry_after=None))
    out = (await run(LESS_SUGAR, api=_Session(ok("kellogg_product_less_sugar.json"))))["content"]
    assert "gives a label for this item, but it could not be fetched" in out and "HTTP 500" in out
    assert "gives no ingredients" not in out


@pytest.mark.parametrize(("response", "needle"), [  # status-only answers of the product API
    (_resp(403, ""), "may have rotated"),
    (_resp(500, ""), "HTTP 500"),
])
async def test_api_errors_are_reported(response, needle):
    out = await run(LESS_SUGAR, api=_Session(response))
    assert needle in out["error"]


# ------------------------------------------------------------------ brand listing


async def test_brand_page_lists_every_drawn_product_with_gtins():
    page = _Session(ok("kellogg_brand_page_froot_loops.html"))
    api = _Session(ok("kellogg_brand_froot_loops.json"))
    out = (await run(BRAND, page=page, api=api))["content"]
    assert page.urls() == [BRAND]
    url = api.urls()[0]
    assert "c_consumerBrandIDs=Froot%20Loops%C2%AE" in url and "c_locale=en_CA" in url
    assert "c_webVisibility__neq=HIDDEN" in url and "limit=50" in url and "pageToken" not in url
    assert out.startswith("# Kellogg's® Froot Loops®: products (wkkellogg.ca)")
    assert "Showing rows 1-4 of 4." in out and "**Last page:**" in out
    assert "4 of the 8 catalogue entries are not drawn by the site" in out
    for slug in ("froot-loops-cocoa", "froot-loops-less-sugar-cereal-froot-loops", "froot-loops-marshmallow-product",
                 "froot-loops-cereal-product"):
        assert f"{SITE}/en/products/{slug}" in out
    assert "| Kellogg's® Cocoa Loops® Cereal | Kellogg's | 261 g, 879 g | 059724103757, 059724104389 |" in out
    assert out.count("no prices") == 1  # the brand site selling nothing is said once, in the Store line
    assert "825 g, 230 g" in out and "064100595705" in out
    assert "038000279027" not in out  # US-only GTINs never reach a row
    assert "Wonka" not in out  # an entry the site does not draw


async def test_a_page_token_past_the_end_is_that_error_not_a_malformed_answer():
    # Froot Loops has 8 entries; for the token of entry 50 Yext answers no docs and the count. That answer was once
    # reported as "without a list of docs", a malformed answer, rather than a page past the end.
    api = _Session(recorded("kellogg_brand_froot_loops_token.json"))
    out = await run(BRAND + "?pageToken=NTA%3D", page=_Session(ok("kellogg_brand_page_froot_loops.html")), api=api)
    assert "pageToken=NTA%3D" in api.urls()[0]
    assert "content" not in out and "past the end" in out["error"] and "counts 8" in out["error"]


async def test_french_brand_page_uses_french_catalogue_and_drops_the_sites_title_suffix():
    # The French page writes its title with non-breaking spaces ("WK\xa0Kellogg\xa0Co®"): the suffix was kept
    api = _Session(ok("kellogg_brand_froot_loops_fr.json"))
    out = (await run(f"{SITE}/fr/nos-aliments/nos-marques/froot-loops",
                     page=_Session(ok("kellogg_brand_page_froot_loops_fr.html")), api=api))["content"]
    assert "c_locale=fr_CA" in api.urls()[0] and f"{SITE}/fr/produits/froot-loops-cocoa" in out
    assert out.startswith("# Kellogg's® Froot Loops®: products (wkkellogg.ca)")
    assert "| 2 | Céréales Kellogg's Froot Loops® Moins de sucre | Kellogg's | 250 g | 059724103795 |" in out


async def test_unknown_brand_page_is_a_404_error():
    api = _Session()
    out = await run(f"{SITE}/en/our-foods/our-brands/nonexistent-brand", page=_Session(recorded("kellogg_brand_404.json")),
                    api=api)
    assert "no brand page" in out["error"] and "HTTP 404" in out["error"] and api.request.call_count == 0


async def test_brand_page_server_error_is_reported():
    api = _Session()
    out = await run(BRAND, page=_Session(_resp(500, "")), api=api)  # status-only
    assert "HTTP 500" in out["error"] and api.request.call_count == 0


# ------------------------------------------------------------------ brand index


async def test_brand_index_lists_brand_pages_not_products():
    out = (await run(f"{SITE}/en/our-foods/our-brands", page=_Session(ok("kellogg_brands_index.html"))))["content"]
    assert "Showing rows 1-13 of 13." in out and "lists brands, not products" in out
    assert f"| Froot Loops | - | - | - | {BRAND} | brand page |" in out  # it sells nothing: no price columns
    assert "| Mini Wheats |" in out and "| Kellogg S Cereal Collabs |" in out


async def test_products_index_is_an_empty_template_and_is_reported():
    out = await kellogg.handle(f"{SITE}/en/products", timeout=10)
    assert "empty template" in out["error"] and f"{SITE}/en/our-foods/our-brands" in out["error"]
    out = await kellogg.handle(f"{SITE}/fr/produits", timeout=10)
    assert "empty template" in out["error"] and "/fr/nos-aliments/nos-marques" in out["error"]


# ------------------------------------------------------------------ search


async def test_search_lists_drawn_rows_flags_unrelated_and_pages_by_offset():
    search = _Session(ok("kellogg_search_cereal.json"))
    out = (await run(SEARCH, search=search))["content"]
    url = search.urls()[0]
    assert "experienceKey=wkkc_en_ca" in url and "locale=en_CA" in url and "verticalKey=products" in url
    assert "input=cereal" in url and "limit=50" in url and "offset=0" in url
    assert "Showing rows 1-31 of 551." in out and "(19 of this page's 50)" in out
    assert f"**Next page:** {SITE}/en/search-results?q=cereal&verticalKey=products&offset=50" in out
    assert "Search ranks" in out and "counts catalogue entries" in out
    assert f"{SITE}/en/products/krave-cereal-cinnamon-sugar-churro" in out
    assert "licensed-brands-toy-story-cereal-vanilla" in out
    # an entity with no page name or image (Mini-Wheats Maple) and one with no SEO name are not drawn
    assert "mini-wheats-maple-flavour-cereal-product" not in out and "All-Bran® Frosted Bran Flakes" not in out


async def test_search_rows_with_no_query_word_are_marked():
    out = (await run(f"{SITE}/en/search-results?q=honey", search=_Session(ok("kellogg_search_honey.json"))))["content"]
    original = next(line for line in out.splitlines() if "kashi-goactive-original-cereal-product" in line)
    assert "none of the query words in the name or brand" in original
    honey = next(line for line in out.splitlines() if "kashi-organic-cereal-honey-oat" in line)
    assert "none of the query words" not in honey


async def test_rows_carry_the_brand_their_catalogue_items_name():
    # Live 2026-12-09: every row said "Kellogg's", Kashi's included, so a search for "kellogg" left them unmarked
    out = (await run(f"{SITE}/en/search-results?q=honey", search=_Session(ok("kellogg_search_honey.json"))))["content"]
    assert "| Kashi® Organic Honey Toasted Oat Cereal | Kashi |" in out
    assert "| Kellogg's Two Scoops Raisin Bran® Crunch Cereal | Kellogg's |" in out


async def test_a_name_loses_the_invisible_characters_the_catalogue_put_in_it():
    # the "kashi" search's "Kashi® Gut Happy™ ..." entry begins its name with a zero-width space (U+200B)
    assert "\u200bKashi® Gut Happy™" in fixture("kellogg_search_kashi.json")
    out = (await run(f"{SITE}/en/search-results?q=kashi", search=_Session(ok("kellogg_search_kashi.json"))))["content"]
    assert "| Kashi® Gut Happy™ Toasted Pecan with Chocolate Chips Granola | Kashi |" in out and "\u200b" not in out


async def test_search_with_no_match_is_reported_as_empty():
    out = (await run(f"{SITE}/en/search-results?q=zzqxv", search=_Session(ok("kellogg_search_zero.json"))))["content"]
    assert "No rows on this page." in out and "matched nothing" in out and "0 rows on this page of 0 total" in out


async def test_french_search_uses_the_french_experience():
    search = _Session(ok("kellogg_search_special_k_fr.json"))
    out = (await run(f"{SITE}/fr/search-results?q=special%20k", search=search))["content"]
    assert "experienceKey=wkkc_fr_ca" in search.urls()[0] and "locale=fr_CA" in search.urls()[0]
    assert "input=special%20k" in search.urls()[0]
    assert ("| 1 | Céréales Special K® Original | Kellogg's | 345 g, 485 g, 405 g | 059724101388, 059724101746, "
            f"064100780170 | {SITE}/fr/produits/c-r-ales-special-k-originales-product |") in out


async def test_unserved_search_shapes():
    out = await kellogg.handle(f"{SITE}/en/search-results", timeout=10)
    assert "needs a query" in out["error"]
    out = await kellogg.handle(f"{SITE}/en/search-results?q=x&verticalKey=recipes", timeout=10)
    assert "not read here" in out["error"]


# ------------------------------------------------------------------ deadline


async def test_consecutive_fetches_at_the_default_timeout_work(monkeypatch, virtual_clock):
    """A product (Yext product + smartLabel) then a brand (page + Yext), each under 10 s, behind real limiters."""
    labels(monkeypatch, "kellogg_smartlabel_less_sugar.json")
    for name in ("page_limiter", "search_limiter"):
        monkeypatch.setattr(kellogg, name, shipped_limiter(_SHIPPED_LIMITERS[name]))
    kellogg.page_transport.reset(kellogg.page_limiter)
    kellogg.api_transport.reset(shipped_limiter(ratelimit.yext_limiter))
    first = await run(LESS_SUGAR, api=_Session(ok("kellogg_product_less_sugar.json")), timeout=HANDLER_TIMEOUT)
    second = await run(BRAND, page=_Session(ok("kellogg_brand_page_froot_loops.html")),
                       api=_Session(ok("kellogg_brand_froot_loops.json")), timeout=HANDLER_TIMEOUT)
    assert "content" in first and "content" in second


async def test_a_slot_longer_than_the_timeout_is_an_error_not_a_hang(virtual_clock):
    slow = ratelimit.DomainRateLimiter(min_interval=60.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    kellogg.api_transport.reset(slow)
    out = await run(LESS_SUGAR, api=_Session(ok("kellogg_product_less_sugar.json")), timeout=10)
    assert "allows one request every 60s" in out["error"]


async def test_search_offset_past_the_end_is_an_error_naming_the_last_offset():
    out = await run(f"{SITE}/en/search-results?q=cereal&offset=900", search=_Session(ok("kellogg_search_offset900.json")))
    assert out["error"] == ("Kellogg's search (Yext): offset 900 is past the end of 551 results; the last valid "
                            "offset is 550")
