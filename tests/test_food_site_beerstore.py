"""The Beer Store (thebeerstore.ca): which package a page means, stock, listings and their error cases.

Fixtures tests/fixtures/food/beerstore/: Algolia's answers to this reader's own requests for store 2007, recorded
on 2026-12-24 with no value changed: every package of Busch Light and of Heineken Silver, the search "heineken"
and its page 2, the search "zzqxjvw", "heineken" under an unknown category, the category
"-Import", page 2 of the Import cans sorted by price, an unknown slug and an unknown
category.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fetchaller.food import algolia
from fetchaller.food import page as food_page
from fetchaller.food.sites import beerstore

FIXTURES = Path(__file__).parent / "fixtures" / "food" / "beerstore"
SITE = "https://www.thebeerstore.ca"
BUSCH = f"{SITE}/beers/busch-light"


@pytest.fixture
def site(monkeypatch):
    async def read(url: str, fixture: str) -> tuple[dict, dict]:
        answer = SimpleNamespace(status_code=200, text=(FIXTURES / f"{fixture}.json").read_text(), challenge_type=None)
        session = SimpleNamespace(post=AsyncMock(return_value=answer))
        monkeypatch.setattr(algolia, "_get_session", AsyncMock(return_value=session))
        result = await beerstore.handle(url, timeout=30)
        return result, json.loads(session.post.call_args.kwargs["body"])["requests"][0]

    return read


def rows(content: str) -> list[list[str]]:
    return [[c.strip() for c in line.split("|")[1:-1]] for line in content.splitlines()
            if line.startswith("| ") and not line.startswith(("| #", "| ---"))]


def test_beer_addresses_are_claimed_and_other_pages_are_not():
    assert food_page.is_grocery(f"{BUSCH}_6-X-Can-473-ml")
    assert food_page.is_grocery("https://thebeerstore.ca/beers?query=busch")
    assert not food_page.is_grocery(f"{SITE}/locations/bolton")
    assert not food_page.is_grocery(f"{SITE}/")


async def test_product_quotes_the_package_in_the_address(site):
    result, request = await site(f"{BUSCH}_6-X-Can-473-ml", "product_busch")
    content = result["content"]
    assert request["filters"] == 'storeId:2007 AND pageSlug:"busch-light"'
    assert content.startswith("# BUSCH LIGHT 6 X Can 473 ml\n")
    assert "- **Price:** $13.29 (CAD)" in content
    assert "Total with HST and deposit: $15.62" in content
    assert "- **UPC:** -" in content
    assert "- **Article number:** 1046038" in content
    assert "#2007" in content and "differ by store" in content
    assert "- **Availability:** In stock: 121" in content
    assert "**Was:**" not in content
    assert "gives no ingredients" not in content
    claims = content.split("## Nutrition claims from the description")[1]
    assert "with 95 calories per 341ml.\"" in claims
    assert f"- 1 X Can 473 ml: $2.27, total $2.67, In stock: 765: {BUSCH}_1-X-Can-473-ml" in content


@pytest.mark.parametrize(("address", "fixture", "availability", "price", "was"), [
    ("busch-light_12-X-Can-355-ml", "product_busch", "Not carried at this store", "$21.99", None),
    ("busch-light_12-X-Can-473-ml", "product_busch", "None as this package; made up from smaller packs in stock",
     "$21.99", "$22.99"),
    ("heineken-silver_12-X-Can-330-ml", "product_heineken_silver", "Out of stock (count 0)", "$28.49", None),
])
async def test_stock_states_read_differently(site, address, fixture, availability, price, was):
    result, _ = await site(f"{SITE}/beers/{address}", fixture)
    content = result["content"]
    assert f"- **Availability:** {availability}\n" in content
    assert f"- **Price:** {price} (CAD)" in content
    assert (f"- **Was:** {was}" in content) if was else ("**Was:**" not in content)


@pytest.mark.parametrize("address", ["heineken-silver_7-X-Can-999-ml", "heineken-silver"])
async def test_a_package_the_beer_does_not_have_is_an_error_listing_those_it_does(site, address):
    result, _ = await site(f"{SITE}/beers/{address}", "product_heineken_silver")
    assert "content" not in result
    assert f"{SITE}/beers/heineken-silver_1-X-Can-500-ml" in result["error"]
    assert f"{SITE}/beers/heineken-silver_6-X-Bottle-330-ml" in result["error"]


async def test_an_unknown_beer_is_an_error(site):
    result, _ = await site(f"{SITE}/beers/zzqx-no-such-beer_6-X-Can-473-ml", "product_unknown")
    assert "lists no beer" in result["error"]


async def test_search_counts_what_the_site_shows(site):
    result, request = await site(f"{SITE}/beers?query=heineken", "search_heineken")
    content = result["content"]
    assert (request["query"], request["filters"], request["page"]) == ("heineken", "storeId:2007", 0)
    assert "Showing rows 1-30 of 30." in content
    assert "**Last page:**" in content
    table = rows(content)
    assert [r[0] for r in table] == [str(n) for n in range(1, 31)]
    assert "the site badges it Sponsored" in table[0][10]
    assert "Sponsored" not in table[1][10]
    zero = next(r for r in table if r[9].endswith("heineken-0-0_6-X-Bottle-330-ml"))
    assert "alcohol 0% by volume" in zero[10]


async def test_listing_applies_filters_sort_and_the_sites_page_numbers(site):
    url = (f"{SITE}/beers?refinementList%5BbeerCategory%5D%5B0%5D=Import&refinementList%5Bformat%5D%5B0%5D=Cans"
           "&sortBy=price_asc&page=2")
    result, request = await site(url, "listing_import_cans")
    content = result["content"]
    assert request["indexName"] == "Ecomm_Listing_Prod_price_asc"
    assert request["facetFilters"] == [["beerCategory:Import"], ["format:Cans"]]
    assert request["page"] == 1
    assert "Showing rows 41-80 of 313." in content
    assert "sortBy=price_asc&page=3" in content
    assert "The site hides them" in content


async def test_a_sort_that_would_drop_beers_is_not_applied_and_is_named(site):
    result, request = await site(f"{SITE}/beers?query=heineken&sortBy=name_asc", "search_heineken")
    assert request["indexName"] == "Ecomm_Listing_Prod_size"
    assert "Not applied: sortBy=name_asc." in result["content"]


async def test_a_page_past_the_end_is_an_error(site):
    result, _ = await site(f"{SITE}/beers?query=heineken&page=2", "search_past_end")
    assert "past the end" in result["error"]


async def test_a_search_with_no_match_is_an_empty_answer(site):
    result, _ = await site(f"{SITE}/beers?query=zzqxjvw", "search_none")
    assert "0 rows on this page of 0 total." in result["content"]


async def test_an_unknown_filter_value_is_an_error_not_an_empty_shelf(site):
    url = f"{SITE}/beers?refinementList%5BbeerCategory%5D%5B0%5D=Zzqx"
    result, _ = await site(url, "listing_unknown_category")
    assert "no package matching beerCategory = Zzqx" in result["error"]


async def test_blank_and_repeated_parameters_are_named(site):
    url = f"{SITE}/beers?query=busch&query=heineken&refinementList%5BbeerCategory%5D%5B0%5D="
    result, request = await site(url, "search_heineken")
    assert request["query"] == "heineken" and "facetFilters" not in request
    assert "Not applied: refinementList[beerCategory][0] (blank)." in result["content"]
    assert "query was given 2 times; 'heineken' was used." in result["content"]


async def test_a_search_emptied_by_a_filter_says_the_value_may_not_exist(site):
    url = f"{SITE}/beers?query=heineken&refinementList%5BbeerCategory%5D%5B0%5D=Zzqx"
    result, _ = await site(url, "search_unknown_category")
    assert "0 rows on this page of 0 total." in result["content"]
    assert "the filter value may not exist" in result["content"]


async def test_a_filter_value_with_a_leading_minus_is_not_an_exclusion(site):
    url = f"{SITE}/beers?refinementList%5BbeerCategory%5D%5B0%5D=-Import"
    result, request = await site(url, "listing_minus_category")
    assert request["facetFilters"] == [["beerCategory:\\-Import"]]
    assert "no package matching beerCategory = -Import" in result["error"]
