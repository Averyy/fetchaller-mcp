"""Staples Canada (www.staples.ca): search and collection pages read from the site's Algolia app.

Fixtures tests/fixtures/shops/staples_ca/: real Algolia answers recorded with plain wafer on 2026-12-24, rows and
unused keys dropped, no value changed. The search "macbook pro 64gb" (the site's composition and, for the
fallback, its plain index) and its page 2, the model number "MGDR4LL/A", the SKU 3166321, the macbook-pro-7131
collection and its page 2 by price, "office chair" by price (page 2), a search and a collection that find
nothing, page 200 of a 139-page search, and the answers to an unknown composition id (404) and a wrong key
(403). Product pages fetched the same day read OutOfStock for 3109714 (zero stock in its record) and InStock
for 3166321.
"""

import json
from pathlib import Path

import pytest

from fetchaller.food import page as food_page
from fetchaller.shops import staples_ca
from fetchaller.tools.fetch import default_timeout
from tests.food_fakes import FakeSession as _Session
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp
from tests.food_fakes import runner

FIXTURES = Path(__file__).parent / "fixtures" / "shops" / "staples_ca"
SITE = "https://www.staples.ca"
SEARCH = f"{SITE}/search?query=macbook%20pro%2064gb"
COLLECTION = f"{SITE}/collections/macbook-pro-7131"


@pytest.fixture(autouse=True)
def _fresh():
    staples_ca.transport.reset(_fast())
    yield
    staples_ca.transport.reset()


run = runner(staples_ca)


def answer(name: str, status: int = 200):
    return _resp(status, (FIXTURES / f"{name}.json").read_text())


def sent(session, call: int = 0) -> tuple[str, dict]:
    args, kwargs = session.request.call_args_list[call]
    return args[1], json.loads(kwargs["body"])


def row_for(content: str, sku: str) -> list[str]:
    line = next(line for line in content.splitlines() if line.startswith("|") and f"| {sku} |" in line)
    return [cell.strip() for cell in line.strip("|").split("|")]


def test_a_product_page_gets_time_for_its_browser_check():
    assert default_timeout(f"{SITE}/products/3166321-en-hp-laptop", 10) == 45


async def test_search_asks_as_the_site_does_and_lists_rows():
    session = _Session(answer("search"))
    result = await run(SEARCH, session)
    url, body = sent(session)
    assert "/1/compositions/" in url
    params = body["params"]
    assert (params["query"], params["page"], params["hitsPerPage"]) == ("macbook pro 64gb", 0, 32)
    assert 'tags:"en_CA"' in params["filters"] and "PCAM Only" in params["filters"]
    content = result["content"]
    assert "of 4447" in content
    assert f"**Next page:** {SEARCH}&indices%5Bshopify_products%5D%5Bpage%5D=2" in content
    cells = row_for(content, "3166321")
    assert cells[2:7] == ["Apple", "$3,499.99", "-", "3166321", "-"]
    assert cells[7].startswith("In stock: warehouses, ") and "sold" not in cells[7].lower()
    assert cells[8] == f"{SITE}/products/3166321-en-apple-macbook-pro-14-m5-pro-15-core-cpu-1-tb-ssd-24-gb-memory-space-black"
    assert row_for(content, "3143519")[7] == "None in stock; not sold in stores"


async def test_collection_filters_by_handle_and_reads_stock_and_the_card_refusals():
    session = _Session(answer("collection"))
    result = await run(COLLECTION, session)
    params = sent(session)[1]["params"]
    assert 'collections:"macbook-pro-7131"' in params["filters"] and params["query"] == ""
    content = result["content"]
    assert "of 34" in content
    assert row_for(content, "3095076")[3:5] == ["$1,599.97", "$2,099.99"]
    old = row_for(content, "2955722")
    assert old[7].startswith("In stock: ") and old[7].endswith("; not sold online; not sold in stores")
    assert "Clearance" in old[9]
    assert row_for(content, "3109714")[7] == "None in stock; not sold in stores"


async def test_a_record_without_stock_lists_is_unknown_not_none():
    content = (await run(f"{SEARCH}&page=2", _Session(answer("search_p2"))))["content"]
    assert row_for(content, "3115743")[7].startswith("stock -")
    assert "None in stock" not in row_for(content, "3115743")[7]


async def test_a_model_number_is_a_match():
    session = _Session(answer("search_model"))
    content = (await run(f"{SITE}/search?query=MGDR4LL%2FA", session))["content"]
    assert "none of the query words" not in row_for(content, "3166321")[9]


async def test_an_all_digit_search_is_a_sku_filter():
    session = _Session(answer("search_sku"))
    content = (await run(f"{SITE}/search?query=3166321", session))["content"]
    params = sent(session)[1]["params"]
    assert (params["query"], params["facetFilters"]) == ("", [["sku:3166321"]])
    assert "none of the query words" not in row_for(content, "3166321")[9]


async def test_a_collection_address_in_the_site_form_pages_and_sorts():
    session = _Session(answer("collection_price_asc_p2"))
    content = (await run(f"{COLLECTION}?page=2&sortBy=shopify_products_price_asc", session))["content"]
    endpoint, body = sent(session)
    assert "/1/indexes/shopify_products_price_asc/query" in endpoint and body["page"] == 1
    assert "Showing rows 33-34 of 34" in content and "Not applied" not in content


async def test_the_next_collection_page_is_in_the_site_form():
    content = (await run(COLLECTION, _Session(answer("collection"))))["content"]
    assert f"**Next page:** {COLLECTION}?page=2" in content


async def test_an_unsupported_parameter_is_named():
    content = (await run(f"{COLLECTION}?color=red&sort_by=price-ascending", _Session(answer("collection"))))["content"]
    assert "Not applied from the URL: color, sort_by." in content


async def test_the_site_long_address_pages_and_sorts():
    url = (f"{SITE}/search?query=office%20chair&indices%5Bshopify_products%5D%5Bconfigure%5D%5Bfilters%5D="
           "tags%3A%22en_CA%22&indices%5Bshopify_products%5D%5Bpage%5D=2"
           "&indices%5Bshopify_products%5D%5BsortBy%5D=shopify_products_price_asc")
    session = _Session(answer("search_price_asc_p2"))
    content = (await run(url, session))["content"]
    endpoint, body = sent(session)
    assert "/1/indexes/shopify_products_price_asc/query" in endpoint and body["page"] == 1
    assert "Showing rows 33-34 of 1976" in content
    assert "page%5D=3&indices%5Bshopify_products%5D%5BsortBy%5D=shopify_products_price_asc" in content
    assert "Not applied" not in content


async def test_a_refused_composition_is_read_from_the_index_and_says_so():
    session = _Session(answer("composition_404", 404), answer("search_index"))
    content = (await run(SEARCH, session))["content"]
    assert "/1/indexes/shopify_products/query" in sent(session, 1)[0]
    assert "HTTP 404" in content and "3166321" in content


async def test_a_search_that_finds_nothing_is_an_empty_result():
    result = await run(f"{SITE}/search?q=zzqxjvwk+qqzzy", _Session(answer("search_none")))
    assert "0 rows on this page of 0 total" in result["content"]


@pytest.mark.parametrize(
    ("url", "response", "said"),
    [
        (f"{SITE}/collections/zzqx-no-such-collection-0", answer("collection_unknown"), "unknown or misspelled"),
        (f"{SEARCH}&page=200", answer("search_past_end"), "no page 200"),
        (SEARCH, answer("key_403", 403), "HTTP 403"),
    ],
)
async def test_reads_that_fail_are_errors(url, response, said):
    result = await run(url, _Session(response))
    assert said in result["error"] and "content" not in result


async def test_french_listing_names_the_english_address():
    result = await run(f"{SITE}/fr/collections/macbook-pro-7131", _Session())
    assert COLLECTION in result["error"]


async def test_a_collection_handle_cannot_add_to_the_filter():
    session = _Session()
    result = await run(f"{SITE}/collections/x%22%20OR%20tags:%22en_CA", session)
    assert "error" in result and not session.urls()


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/products/1479722-en-office-star-soft-wheel-casters-5-pack",
        f"{COLLECTION}/products/1479722-en-office-star-soft-wheel-casters-5-pack",
        f"{COLLECTION}/products.json?limit=250",
        f"{SITE}/search/suggest.json?q=chair",
        f"{SITE}/",
    ],
)
def test_other_addresses_take_the_ordinary_path(url):
    assert not staples_ca.matches(url)


def test_fetch_finds_the_handler():
    assert [site.name for site in food_page.handlers_for(SEARCH)] == ["staples_ca"]
