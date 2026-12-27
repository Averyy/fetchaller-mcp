"""Best Buy Canada (www.bestbuy.ca): search, category and product pages read from the site's JSON feeds.

Fixtures tests/fixtures/shops/bestbuy_ca/: real answers captured with plain wafer on 2026-12-24, rows and keys
dropped, no value changed. Recorded from the reader's own requests: search.json and availability.json (query
"macbook pro m5 64gb", two of 24 rows), category.json and category_availability.json (categoryid 12746019 by price, page 2, three rows), french.json and
french_availability.json (/fr-ca/chercher "macbook" filtered to brandName:APPLE, three rows), search_redirect.json
(query "flyer"), product_sold_out.json (19791095), product_marketplace.json (19410198), rating_search.json (query
19791095), not_found.json (the 404 for SKU 99999999), category_ignored.json (categoryid 99999999, which the feed ignores,
three rows), search_empty.json (query "zzqxvkwjplorf") and search_past_end.json (page 9 of 5). From 2026-12-25:
search_pinned.json (query "tv" by price, the first nine rows), search_redirect_category.json (query "ps5" by price) and
category_redirected.json (the category it names, by price, three rows).
"""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from fetchaller.food import page as food_page
from fetchaller.shops import bestbuy_ca
from tests.food_fakes import FakeSession, fast_limiter, resp, runner

FIXTURES = Path(__file__).parent / "fixtures" / "shops" / "bestbuy_ca"
SITE = "https://www.bestbuy.ca"
SEARCH = f"{SITE}/en-ca/search?search=macbook+pro+m5+64gb"
CATEGORY = f"{SITE}/en-ca/category/apple-macbook-pro/12746019"


@pytest.fixture(autouse=True)
def _fresh():
    bestbuy_ca.transport.reset(fast_limiter())
    yield
    bestbuy_ca.transport.reset()


run = runner(bestbuy_ca)


def recorded(name: str, status: int = 200):
    return resp(status, (FIXTURES / name).read_text())


def row(content: str, sku: str) -> list[str]:
    line = next(line for line in content.splitlines() if line.startswith("|") and f"| {sku} |" in line)
    return [cell.strip() for cell in line.strip("|").split("|")]


def test_the_site_is_registered_and_leaves_other_pages_to_the_html_path():
    assert [s.name for s in food_page.handlers_for(SEARCH) if s.matches(SEARCH)] == ["bestbuy_ca"]
    for url in (f"{SITE}/", f"{SITE}/en-ca/search", f"{SITE}/en-ca/brand/apple", f"{SITE}/en-ca/collection/x/16074", f"{SITE}/api/v2/json/search?query=x",
                "https://www.bestbuy.com/en-ca/product/19791095"):
        assert not food_page.is_grocery(url), url


def test_a_category_id_may_hold_an_underscore():
    assert food_page.is_grocery(f"{SITE}/en-ca/category/coffee-espresso/coffee_espresso")


async def test_search_rows_carry_price_seller_stock_and_the_next_page():
    session = FakeSession(recorded("search.json"), recorded("availability.json"))
    result = await run(SEARCH, session)
    content = result["content"]

    feed, stock = (parse_qs(urlsplit(u).query) for u in session.urls())
    assert feed["query"] == ["macbook pro m5 64gb"] and feed["currentRegion"] == ["ON"]
    assert feed["page"] == ["1"] and feed["pageSize"] == ["24"]
    assert feed["include"] == ["facets, redirects"] and feed["noProductOnRedirect"] == ["true"]
    assert stock["skus"] == ["19495792|19410198"]
    assert "Ontario" in content and f"{SITE}/en-ca/search?search=macbook+pro+m5+64gb&page=2" in content
    assert "partial" not in result
    own = row(content, "19495792")
    assert own[2:8] == ["-", "$2,699.99", "$3,089.99", "19495792", "Best Buy", "In stock online"]
    assert "lacks some of the query words" in own[-1]
    other = row(content, "19410198")
    assert other[6:8] == ["Gizmodo Cellular", "In stock online (not sold in stores)"]


async def test_a_failed_stock_call_leaves_stock_unknown_and_is_not_kept():
    result = await run(SEARCH, FakeSession(recorded("search.json"), resp(503, "")))
    cells = row(result["content"], "19495792")
    assert cells[6:8] == ["-", "-"]
    assert "Stock could not be read" in result["content"] and "HTTP 503" in result["content"]
    assert result["partial"] is True


async def test_a_listing_and_its_product_page_name_the_same_toronto_sale_end():
    listing = await run(SEARCH, FakeSession(recorded("search.json"), recorded("availability.json")))
    product = await run(f"{SITE}/en-ca/product/19410198",
                        FakeSession(recorded("product_marketplace.json"), resp(503, "")))
    assert "sale ends 2026-12-28 (Toronto date)" in row(listing["content"], "19410198")[-1]
    assert "- **Sale ends:** 2026-12-28 (Toronto date)" in product["content"]


async def test_category_is_scoped_by_id_and_sorted_as_asked():
    session = FakeSession(recorded("category.json"), recorded("category_availability.json"))
    content = (await run(f"{CATEGORY}?sort=priceLowToHigh&page=2", session))["content"]

    sent = parse_qs(urlsplit(session.urls()[0]).query)
    assert sent["categoryid"] == ["12746019"] and sent["page"] == ["2"]
    assert (sent["sortBy"], sent["sortDir"]) == (["price"], ["asc"])
    assert "Apple MacBook Pro" in content and "| 25 |" in content
    assert f"{CATEGORY}?sort=priceLowToHigh&page=3" in content


async def test_a_french_address_with_a_filter_reads_french_names_and_names_what_it_dropped():
    address = f"{SITE}/fr-ca/chercher?search=macbook&path=brandName%3AAPPLE&color=red"
    session = FakeSession(recorded("french.json"), recorded("french_availability.json"))
    content = (await run(address, session))["content"]

    sent = parse_qs(urlsplit(session.urls()[0]).query)
    assert sent["lang"] == ["fr-CA"] and sent["path"] == ["brandName:APPLE"] and "color" not in sent
    assert "parameters not applied: color" in content
    assert "Minuit" in row(content, "19791102")[1]
    assert f"{SITE}/fr-ca/produit/19791102" in content
    assert f"{SITE}/fr-ca/chercher?search=macbook&path=brandName%3AAPPLE&page=2" in content


async def test_a_redirected_keyword_says_where_the_site_sends_it():
    session = FakeSession(recorded("search_redirect.json"))
    result = await run(f"{SITE}/en-ca/search?search=flyer", session)
    assert f"{SITE}/en-ca/collection/shop-all-deals/16074" in result["error"] and "content" not in result
    assert len(session.urls()) == 1


async def test_a_search_sent_to_a_category_keeps_its_sort_on_the_next_page():
    session = FakeSession(recorded("search_redirect_category.json"), recorded("category_redirected.json"), resp(503, ""))
    content = (await run(f"{SITE}/en-ca/search?search=ps5&sort=priceLowToHigh", session))["content"]
    assert 'redirects the search "ps5"' in content
    assert f"**Next page:** {SITE}/en-ca/category/playstation-5/17582853?sort=priceLowToHigh&page=2\n" in content


async def test_products_the_site_puts_above_a_price_sort_are_marked():
    session = FakeSession(recorded("search_pinned.json"), resp(503, ""))
    content = (await run(f"{SITE}/en-ca/search?search=tv&sort=priceLowToHigh", session))["content"]
    assert "6 rows are out of that order" in content
    assert "out of price order" in row(content, "19997813")[-1]
    assert "out of price order" not in row(content, "15630651")[-1]


async def test_an_unknown_category_is_not_answered_with_the_whole_catalogue():
    result = await run(f"{SITE}/en-ca/category/nope/99999999", FakeSession(recorded("category_ignored.json")))
    assert "no category 99999999" in result["error"]


async def test_a_nonsense_search_is_an_empty_result():
    content = (await run(f"{SITE}/en-ca/search?search=zzqxvkwjplorf",
                         FakeSession(recorded("search_empty.json"))))["content"]
    assert "0 rows on this page of 0 total" in content


async def test_a_page_past_the_end_is_an_error():
    result = await run(f"{SEARCH}&page=9", FakeSession(recorded("search_past_end.json")))
    assert "past the end" in result["error"]


async def test_a_sold_out_product_says_so_beside_its_price():
    session = FakeSession(recorded("product_sold_out.json"), recorded("rating_search.json"))
    content = (await run(f"{SITE}/en-ca/product/19791095", session))["content"]

    price = next(line for line in content.splitlines() if line.startswith("- **Price:**"))
    assert "$4,999.97" in price and "SOLD OUT" in price
    for line in ("- **Was:** $6,999.97", "- **Sold by:** Best Buy", "- **Model:** MGEE4LL/A",
                 "- **Rating:** 4.87 out of 5 (47 ratings)", "- Weight: 3.79 kg"):
        assert line in content


async def test_a_marketplace_product_names_its_seller():
    session = FakeSession(recorded("product_marketplace.json"), resp(503, ""))
    result = await run(f"{SITE}/en-ca/product/19410198", session)
    content = result["content"]
    assert "- **Sold by:** Gizmodo Cellular (marketplace seller)" in content
    assert "Battery & Power: Header" not in content
    assert "SOLD OUT" not in content
    assert "- **Rating:** - (could not be read" in content and result["partial"] is True


async def test_an_unknown_sku_is_an_error():
    result = await run(f"{SITE}/en-ca/product/99999999", FakeSession(recorded("not_found.json", 404)))
    assert "no product with SKU 99999999" in result["error"]


async def test_a_challenge_is_an_error_never_an_empty_listing():
    result = await run(SEARCH, FakeSession(resp(200, "<html></html>", challenge_type="akamai")))
    assert "akamai" in result["error"] and "content" not in result
