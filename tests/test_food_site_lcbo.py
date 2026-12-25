"""LCBO (www.lcbo.com): product pages (page plus search index), search and category listings, and the traps.

Fixtures tests/fixtures/food/lcbo/ are real answers captured 2026-12-24 with plain wafer: pages trimmed to the
elements the reader reads (and the page's placeholder stock block), index answers to fewer rows and the fields
read; the counts are the site's own and no value is edited. key_refused.json is the search service's answer to a
wrong key sent on purpose.
"""

from pathlib import Path

import pytest
import wafer

from fetchaller.cache.response_cache import ResponseCache
from fetchaller.food.sites import lcbo
from fetchaller.security.ssrf import HostVerdict
from fetchaller.tools.fetch import _fetch_url_impl
from tests.food_fakes import FakeSession, fast_limiter, resp, runner

FIXTURES = Path(__file__).parent / "fixtures" / "food" / "lcbo"
SITE = "https://www.lcbo.com"
SILVER = f"{SITE}/en/heineken-silver-37302"
LAGER = f"{SITE}/en/products/beer/lager"
run = runner(lcbo)


@pytest.fixture(autouse=True)
def _fresh():
    lcbo.transport.reset(fast_limiter())
    yield
    lcbo.transport.reset()


def fx(name: str):
    return resp(200, (FIXTURES / name).read_text())


def row(text: str, number: str) -> list[str]:
    line = next(x for x in text.splitlines() if f"LCBO# {number};" in x)
    return [c.strip() for c in line.strip("|").split("|")]


async def test_a_product_takes_price_from_the_page_and_upc_and_stock_from_the_index():
    session = FakeSession(fx("product_37302.html"), fx("index_37302.json"))
    result = await run(SILVER, session)
    text = result["content"]
    assert "partial" not in result
    assert "- **Price:** $18.50 (CAD)" in text
    assert "- **UPC:** 072890006882" in text
    assert "- **Size:** 6 x 330 ml bottle" in text
    assert "At store 217: 27 units. Online: 4 units." in text
    assert '"This refreshing brew has only 3g of carbs and 90 calories per 330mL serving at 4% ABV."' in text
    assert "24 available" not in text
    assert "74.00" not in text
    asked = session.request.call_args_list[1].kwargs["json"]
    assert asked["dictionaryFieldContext"]["stores_inventory"] == "217"


async def test_a_sale_gives_both_prices_and_its_end_date():
    session = FakeSession(fx("product_302810.html"), fx("index_302810.json"))
    text = (await run(f"{SITE}/en/heineken-302810", session))["content"]
    assert "- **Price:** $19.00 (CAD)" in text and "- **Was:** $20.50" in text
    assert "Sale ends 2027-01-03 (America/Toronto" in text


async def test_an_index_sugar_of_zero_with_no_sugar_on_the_page_is_not_a_measurement():
    session = FakeSession(fx("product_254946.html"), fx("index_254946.json"))
    text = (await run(f"{SITE}/en/dab-original-254946", session))["content"]
    assert "- **Sugar:** -" in text


async def test_the_french_page_is_read_from_the_french_index():
    session = FakeSession(fx("product_37302_fr.html"), fx("index_37302_fr.json"))
    text = (await run(f"{SITE}/fr/heineken-silver-37302", session))["content"]
    assert "- **UPC:** 072890006882" in text and "- **Size:** bouteille de 6 x 330 ml" in text
    assert '"Seulement 3 g de glucides et 90 calories par 330 ml."' in text
    assert "ProductsFR" in session.request.call_args_list[1].kwargs["json"]["aq"]


async def test_without_the_index_the_page_is_given_and_stock_and_upc_are_said_unread():
    session = FakeSession(fx("product_37302.html"), wafer.WaferTimeout("https://platform.cloud.coveo.com", 30))
    result = await run(SILVER, session)
    text = result["content"]
    assert result["partial"] is True
    assert "- **Brand:** - (not read)" in text and "- **Country:** - (not read)" in text
    assert "- **Price:** $18.50 (CAD)" in text
    assert "- **UPC:** - (not read:" in text
    assert "Store stock and online stock could not be read" in text
    assert "24 available" not in text


async def test_a_product_number_the_site_does_not_have_is_an_error():
    session = FakeSession(resp(404, (FIXTURES / "missing.html").read_text()))
    result = await run(f"{SITE}/en/no-such-bottle-999999999", session)
    assert "HTTP 404" in result["error"]


async def test_a_search_reads_the_fragment_keeps_stock_answers_apart_and_names_what_it_did_not_apply():
    session = FakeSession(fx("search_heineken.json"))
    text = (await run(f"{SITE}/en/catalogsearch/result/#q=heineken&f:@ec_category=%5BBeer%5D", session))["content"]
    assert session.request.call_args.kwargs["json"]["q"] == "heineken"
    assert "of 13" in text
    assert row(text, "300020")[4:6] == ["$51.95", "$56.95"]
    assert row(text, "616102")[8] == "store: -, online: 0"
    assert row(text, "531392")[8] == "store: 0, online: 0"
    assert "f:@ec_category=[Beer]" in text


async def test_a_search_with_no_results_is_an_error_not_an_empty_shelf():
    result = await run(f"{SITE}/en/catalogsearch/result/#q=zzqxjvqqk", FakeSession(fx("search_nothing.json")))
    assert "no products" in result["error"]


async def test_fetch_does_not_serve_page_one_for_page_two(monkeypatch):
    async def allow(hostname):
        return HostVerdict(hostname, False, [])

    monkeypatch.setattr("fetchaller.tools.fetch.check_host", allow)
    session = FakeSession(fx("category_lager.html"), fx("category_lager_1.json"),
                          fx("category_lager.html"), fx("category_lager_2.json"))
    lcbo.transport.sessions[None] = session
    cache = ResponseCache()
    first = (await _fetch_url_impl(LAGER, timeout=30, cache=cache))["content"]
    assert f"**Next page:** {LAGER}#first=48" in first
    second = (await _fetch_url_impl(f"{LAGER}#first=48", timeout=30, cache=cache))["content"]
    assert "Showing rows 49-" in second and "Carlsberg Pilsner" in second and "Carlsberg Pilsner" not in first
    body = session.request.call_args.kwargs["json"]
    assert body["firstResult"] == 48 and "@ec_category=='Products|Beer|Lager'" in body["aq"]


async def test_a_french_category_is_read_under_produits():
    session = FakeSession(fx("category_lager_fr.html"), fx("category_lager_fr.json"))
    text = (await run(f"{SITE}/fr/produits/biere/lager", session))["content"]
    assert "of 622" in text and f"{SITE}/fr/produits/biere/lager#first=48" in text
    asked = session.request.call_args.kwargs["json"]
    assert "ProductsFR" in asked["cq"] and "@ec_category=='Produits|Bière|Lager'" in asked["aq"]


async def test_a_barcode_the_index_gives_rounded_is_not_printed_as_digits():
    session = FakeSession(fx("category_lager.html"), fx("category_lager_2.json"))
    text = (await run(f"{LAGER}#first=48", session))["content"]
    assert row(text, "34148")[7] == "-"
    assert "rounded (6.28505E+11)" in text


async def test_a_refused_key_is_read_from_a_page_once_and_the_search_asked_again(monkeypatch):
    monkeypatch.setattr(lcbo, "API_KEY", "xx00000000-0000-0000-0000-000000000000")
    refused = resp(401, (FIXTURES / "key_refused.json").read_text())
    session = FakeSession(refused, fx("search_page.html"), fx("search_heineken.json"))
    text = (await run(f"{SITE}/en/catalogsearch/result/#q=heineken", session))["content"]
    assert "of 13" in text
    assert session.urls()[1] == f"{SITE}/en/catalogsearch/result/"
    assert session.request.call_args.kwargs["headers"]["Authorization"].startswith("Bearer xx4463273b")
