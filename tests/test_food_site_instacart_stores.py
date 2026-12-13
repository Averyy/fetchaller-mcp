"""Instacart storefronts (Calgary Co-op, Rexall): URL matching, product pages, collection / search / storefront
listings, UPC restoration, error paths.

Fixtures tests/fixtures/food/instacart_*: real answers captured with plain wafer, trimmed to the fields the reader
uses (values unchanged). Calgary Co-op (its own default location, Deer Valley), 2026-12-07: the Apollo state of the
Cheerios and Catelli rotini product pages, the rotini ``ProductNutritionalInfo`` answer (every value it keeps the
same in a recording of that request on 2026-12-10), the Fresh Fruits shelf (all 110 ids) and the ``Items`` answer
for its first 60; 2026-12-09: the storefront, the whole "cheerios" and "cereal" searches with the ``Items`` answer
made for each (all 17 results; the first 60), the Cheerios ``ProductNutritionalInfo`` answer, the hash refusal and
the app's scripts; 2026-12-10: the unknown-collection answer, the "zzqxjvw" search with its ``Items`` answer, and,
at the shipped 60 rows a page, Fresh Fruits page 2 (the shelf, 112 ids, and the ``Items`` answer for 61-112) and
"cereal" pages 1-3 read in one process (the search, and the ``Items`` answer for each page's ids). Rexall,
2026-12-10, through the location fetchaller places its guest at (L5N5P9, Rexall's head-office city): the storefront
and Emergen-C pages, ``GetRetailerLocationAddress``, the Emergen-C panel, and the "chocolate" search with ``Items``
for its first 60 ids. Recorded 2026-12-10 later the same day: Calgary Co-op's Bananas, Cadbury Dairy Milk and
Coca-Cola 2 L product pages each with its own ``ProductNutritionalInfo`` answer, and its 401 "Not Authenticated"
answer to the Fresh Fruits ``CollectionProducts`` call from a session that had loaded no page; Rexall's
re-placement (the Emergen-C page and the storefront as drawn for the jar's own guest, the ``UpdateUserLocation``
answer, then the storefront and the Emergen-C page as placed).

Pages are cut to their <title>, their runtime and Stripe script tags and their Apollo state, whose JSON keeps the
site's own percent-encoding with only the members the reader does not read deleted (``lastUserLocation`` keeps its
ids and postal code); the product 404 page is whole. The two Rexall ``*_elsewhere`` pages keep only the context the
reader reads, with the postal code, zone, shop and retailer location the site picked from the caller's IP replaced by
``REDACTED``. Every ``Items`` call is answered only with the recorded answer to that same request (the same ids, in
order).
"""

import asyncio
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import wafer

from fetchaller import ratelimit
from fetchaller.food import page as food_page
from fetchaller.food.sites import instacart_stores as ic
from tests.conftest import SHIPPED_INTERVALS
from tests.food_fakes import fast_limiter as _fast
from tests.food_fakes import resp as _resp

FIXTURES = Path(__file__).parent / "fixtures" / "food"
CC = "https://shoponline.calgarycoop.com"
CC_STORE = f"{CC}/store/calgary-co-op"
RX = "https://shop.rexall.ca"
RX_STORE = f"{RX}/store/rexall"
PRODUCT = f"{CC_STORE}/products/18845484-cheerios-whole-grain-oat-cereal-350-g"
COLLECTION = f"{CC_STORE}/collections/n-fresh-fruits-51107"
SEARCH = f"{CC_STORE}/s?k=cheerios"
STOREFRONT = f"{CC_STORE}/storefront"


@pytest.fixture(autouse=True)
def _fresh():
    ic.reset_for_tests(_fast())
    yield
    ic.reset_for_tests()


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def gql(data):
    """A recorded GraphQL answer's ``data``, served as the site sent it."""
    return _resp(200, json.dumps({"data": data}))


def items_for(*names):
    """An ``Items`` handler: a call is answered with the recorded answer to that same request (its ids, in order),
    whole; any other request fails the test."""
    recorded = [json.loads(fixture(name)) for name in names]

    def answer(variables):
        source = next((r for r in recorded if [i["id"] for i in r["data"]["items"]] == variables["ids"]), None)
        assert source is not None, f"no Items answer was recorded for {variables['ids']}"
        return _resp(200, json.dumps(source))

    return answer


class Router:
    """A wafer session: pages by path, GraphQL by operation (a response, or a callable of its variables)."""

    def __init__(self, pages=None, ops=None):
        self.pages = pages or {}
        self.ops = dict(ops or {})
        self.calls: list[str] = []
        self.referers: list[str | None] = []
        self.bodies: list[str | None] = []

    async def request(self, method, url, **kwargs):
        self.calls.append(url)
        self.referers.append((kwargs.get("headers") or {}).get("Referer"))
        self.bodies.append(kwargs.get("body"))
        parts = urlsplit(url)
        if parts.path == "/graphql":
            qs = parse_qs(parts.query)
            op = qs["operationName"][0]
            if "variables" in qs:
                variables = json.loads(unquote(qs["variables"][0]))
            else:  # a mutation is POSTed with its variables in the body
                variables = json.loads(kwargs["body"])["variables"]
            handler = self.ops[op]
            if isinstance(handler, list):
                handler = handler.pop(0)
            return handler(variables) if callable(handler) else handler
        page = self.pages[parts.path]
        return page.pop(0) if isinstance(page, list) else page

    def ops_called(self):
        return [parse_qs(urlsplit(u).query)["operationName"][0] for u in self.calls if "/graphql" in u]

    def pages_called(self):
        return [urlsplit(u).path for u in self.calls if "/graphql" not in u]


def cc_storefront():
    return _resp(200, fixture("instacart_calgary_storefront.html"))


def cheerios_panel():
    return _resp(200, fixture("instacart_nutrition_cheerios.json"))


def rexall_session(**ops):
    """Rexall's storefront, as the site draws it for the guest fetchaller placed (L5N5P9, Mississauga)."""
    return Router(
        pages={"/store/rexall/storefront": _resp(200, fixture("instacart_rexall_storefront.html")),
               "/store/rexall/products/17997571-emergen-c-super-orange-30-ct":
                   _resp(200, fixture("instacart_rexall_product_emergenc.html"))},
        ops={"GetRetailerLocationAddress": _resp(200, fixture("instacart_rexall_location.json")), **ops},
    )


async def run(url, session, timeout=60, solver=None):
    for store in ic.STORES.values():
        store.transport.sessions[solver] = session
    return await ic.handle(url, timeout=timeout, browser_solver=solver)


def fruit_session(**extra):
    return Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"CollectionProducts": gql(json.loads(fixture("instacart_collection_fruit.json"))["data"]),
             "Items": items_for("instacart_items_fruit.json"), **extra},
    )


def search_session(answer="instacart_search_cheerios.json"):
    return Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"SearchResultsPlacements": gql(json.loads(fixture(answer))["data"]),
             "Items": items_for("instacart_items_cheerios.json")},
    )


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        PRODUCT,
        f"{CC_STORE}/products/18845484",
        COLLECTION,
        f"{CC_STORE}/collections/rc-weekly-flyer?page=3",
        SEARCH,
        f"{CC_STORE}/s?k=corn+flakes&page=2",
        STOREFRONT,
        f"{CC_STORE}",
        f"{RX_STORE}/products/17997571-emergen-c-super-orange-30-ct",
        f"{RX_STORE}/s?k=vitamin+c",
        f"{RX_STORE}/collections/n-chips-43429",
        # served as explicit errors rather than falling through to an empty shell
        f"{CC_STORE}/pages/support",
        f"{CC_STORE}/buy-it-again",
        f"{CC}/store/other-store/storefront",
        f"{CC_STORE}/s",
    ],
)
def test_store_urls_match(url):
    assert ic.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{CC}/",
        f"{CC}/graphql?operationName=Items",
        f"{CC}/help",
        f"{RX}/",
        f"{RX}/help/section/360007902831/360039162212",
        "https://www.instacart.ca/",
        "https://www.instacart.ca/help",
        "https://shop.dollarama.com/p/123",
        "https://www.calgarycoop.com/",
        "ftp://shop.rexall.ca/store/rexall/storefront",
    ],
)
def test_other_urls_fall_through(url):
    assert not ic.matches(url)


def test_parse_url_fields():
    t = ic.parse_url(f"{CC_STORE}/s?k=%20corn%20%20flakes&page=3&orderBy=priceAsc")
    assert (t.kind, t.query, t.page) == ("search", "corn flakes", 3)
    assert "orderBy" in t.notes[0] and "not applied" in t.notes[0]
    assert ic.parse_url(PRODUCT).product_id == "18845484"
    assert ic.parse_url(f"{CC_STORE}/collections/n-x-1").slug == "n-x-1"
    assert ic.parse_url(f"{CC_STORE}").kind == "storefront"


def test_registered_and_dispatched():
    food_page.load_sites()
    assert food_page.is_grocery(PRODUCT)
    assert food_page.is_grocery(f"{RX_STORE}/s?k=chips")
    assert not food_page.is_grocery(f"{RX}/help")


@pytest.mark.parametrize(
    "url,fragment",
    [
        (f"{CC_STORE}/pages/support", "is not read"),
        (f"{CC_STORE}/buy-it-again", "is not read"),
        (f"{CC}/store/other-store/storefront", "only /store/calgary-co-op/ is served"),
        (f"{CC_STORE}/s", "needs a query"),
        (f"{CC_STORE}/s?k=%20", "needs a query"),
        (f"{CC_STORE}/collections/x?page=0", "not a page number"),
        (f"{CC_STORE}/collections/x?page=abc", "not a page number"),
    ],
)
async def test_unserved_urls_are_explicit_errors_and_send_nothing(url, fragment):
    session = Router()
    result = await run(url, session)
    assert fragment in result["error"]
    assert session.calls == []


def test_marketplace_urls_are_an_explicit_error_not_an_empty_page():
    for url in ("https://www.instacart.ca/store/co-op/collections/dynamic_collection-sales",
                "https://www.instacart.ca/store/lakeshore-co-op/storefront"):
        assert ic.matches(url)
    result = asyncio.run(ic.handle("https://www.instacart.ca/store/co-op/collections/x", timeout=5))
    assert "marketplace" in result["error"] and "not read" in result["error"]
    assert "shoponline.calgarycoop.com" in result["error"]


# ------------------------------------------------------------------ UPC restoration


@pytest.mark.parametrize(
    "raw,upc,plu",
    [
        ("UPC: 6563313281", "065633132818", None),  # Cheerios: confirmed against Sobeys' catalogue
        ("UPC: 6563313465", "065633134652", None),
        ("UPC: 7157565001", "071575650013", None),
        ("UPC: 81209203012", "812092030120", None),
        ("UPC: 4011", None, "4011"),  # bananas: a PLU has no check digit
        ("UPC: 94237", None, "94237"),
        (None, None, None),  # Rexall's items carry no code
    ],
)
def test_restore_upc(raw, upc, plu):
    assert ic.restore_upc(raw)[:2] == (upc, plu)


def test_restore_upc_notes_what_it_did_and_what_it_cannot_read():
    _, _, note = ic.restore_upc("UPC: 6563313281")
    assert "without its check digit; completed as UPC-A 065633132818" in note
    _, _, store_code = ic.restore_upc("UPC: 23318600000")
    assert "assigned by the store" in store_code


# ------------------------------------------------------------------ product pages


async def test_product_page_price_store_upc_ingredients_and_its_panel():
    # the panel is ProductNutritionalInfo's real answer for Cheerios (2026-12-09, hash f5fd637f...): its serving is
    # "1", with no unit
    session = Router(pages={"/store/calgary-co-op/products/18845484-cheerios-whole-grain-oat-cereal-350-g":
                            _resp(200, fixture("instacart_calgary_product_cheerios.html"))},
                     ops={"ProductNutritionalInfo": cheerios_panel()})
    result = await run(PRODUCT, session)
    text = result["content"]
    assert text.startswith("# Cheerios Original Cereal")
    assert "- **UPC:** 065633132818" in text
    assert "completed as UPC-A 065633132818" in text
    assert "- **Brand:** cheerios" in text and "- **Size:** 350 g" in text
    assert "- **Price:** $4.00 (CAD)" in text and "- **Was:** $7.49" in text
    assert "- **Unit price:** $1.14/100g" in text
    assert "Deer Valley - Food" in text and "location 579125" in text and "assigns with none selected" in text
    assert "- **Availability:** Many in stock" in text
    assert "Sale: 47% off" in text and "Sale ends in 2 days (as of 20" in text  # relative: stamped with the read
    assert "Whole grain oats, Corn starch" in text
    assert "- **Serving size:** 1\n" in text and "- **Label complete:** no (serving size has no unit)" in text
    assert "| Fat | 2 g | 3% |" in text and "| Sodium | 170 mg | 7% |" in text and "| Fibre | 3 g | 11% |" in text
    assert "## Description" in text and "family favourite" in text
    assert session.pages_called() == ["/store/calgary-co-op/products/18845484-cheerios-whole-grain-oat-cereal-350-g"]
    assert session.ops_called() == ["ProductNutritionalInfo"]  # the location name is in the page; the panel is one call
    assert _hash_of(session, "ProductNutritionalInfo") == ic.HASH_NUTRITION


async def test_full_nutrition_panel_serving_size_and_allergen_statement():
    # Catelli Smart Rotini (Calgary Co-op, 2026-12-07): the card has highlights only; "All nutrition info" is the
    # ProductNutritionalInfo query (full panel with serving size) and the Details text carries the allergen advice.
    path = "/store/calgary-co-op/products/17886414-smart-rotini-pasta-375-g"
    session = Router(
        pages={path: _resp(200, fixture("instacart_calgary_product_rotini.html"))},
        ops={"ProductNutritionalInfo": gql(json.loads(fixture("instacart_nutrition_rotini.json"))["data"])},
    )
    text = (await run(f"{CC_STORE}/products/17886414-smart-rotini-pasta-375-g", session))["content"]
    assert "Per about 1/4 of the pack (85g)" in text
    for row in ("| Saturated fat | 0.3 g |", "| Trans fat | 0 g |", "| Cholesterol | 0 mg |", "| Fibre | 6 g |"):
        assert row in text
    assert "| Fat | 1.5 g |" in text and "| Carbohydrate | 61 g |" in text
    assert "Contains: wheat." in text and "no Contains or May contain statement" not in text
    assert "equipment that processes products containing eggs" in text
    assert "highlight nutrients" not in text
    ask = [u for u in session.calls if "ProductNutritionalInfo" in u][0]
    assert "16671597" in unquote(ask) and ic.HASH_NUTRITION in unquote(ask)


def test_parse_panel_skips_null_fields_and_an_absent_panel():
    assert ic.parse_panel(json.loads(fixture("instacart_nutrition_emergenc.json"))["data"]) is None  # Rexall: none
    nutrients, calories, serving, grams, per = ic.parse_panel(json.loads(fixture("instacart_nutrition_rotini.json"))["data"])
    names = [n.name for n in nutrients]
    assert "Monounsaturated fat" not in names and "Added sugars" not in names  # null in the answer: not given
    assert (calories, serving, grams, per) == (300.0, "Per about 1/4 of the pack (85g)", 85.0, None)


async def test_placeholder_ingredients_are_not_rendered_as_ingredients_and_missing_upc_is_said():
    session = rexall_session(ProductNutritionalInfo=_resp(200, fixture("instacart_nutrition_emergenc.json")))
    result = await run(f"{RX_STORE}/products/17997571-emergen-c-super-orange-30-ct", session)
    text = result["content"]
    assert "## Ingredients" not in text
    assert "which is not an ingredient list" in text
    assert "Rexall gives none for this item" in text  # no UPC
    assert "- **Price:** $17.99 (CAD)" in text and "- **Was:** $22.49" in text
    assert "which says nothing about this item" in text  # Directions / Warnings placeholders
    # the guest is placed first (the storefront), then the product page is read: the location is named once
    assert ("Rexall, Derry/10th Mississauga, 3221 Derry Road, Unit 16, Mississauga, ON L5N7L7 (location 150340) -- "
            "the location the site assigns to postal code L5N5P9 (in Mississauga, Rexall's head-office city), "
            "where fetchaller places the visitor") in text
    assert session.pages_called() == ["/store/rexall/storefront", "/store/rexall/products/17997571-emergen-c-super-orange-30-ct"]
    assert session.ops_called() == ["GetRetailerLocationAddress", "ProductNutritionalInfo"]


async def test_product_404_is_an_error_not_a_page():
    # Calgary Co-op, 2026-12-10: an unknown product id answers HTTP 404
    page = _resp(404, fixture("instacart_calgary_product_404.html"))
    result = await run(f"{CC_STORE}/products/99999999-none", Router(pages={"/store/calgary-co-op/products/99999999-none": page}))
    assert "no page at" in result["error"] and "HTTP 404" in result["error"]


def cc_product(path: str, page: str, panel: str) -> Router:
    """A Calgary Co-op product page and the ProductNutritionalInfo answer read for it, both recorded 2026-12-10."""
    return Router(pages={path: _resp(200, fixture(page))}, ops={"ProductNutritionalInfo": _resp(200, fixture(panel))})


async def test_a_product_with_no_ingredients_or_nutrients_says_so():
    # Calgary Co-op Bananas (/products/17533153-banana-1-lb, 2026-12-10): no ingredients, no card nutrients, a null
    # panel, and a PLU for a code
    path = "/store/calgary-co-op/products/17533153-banana-1-lb"
    session = cc_product(path, "instacart_calgary_product_bananas.html", "instacart_nutrition_bananas.json")
    text = (await run(f"{CC}{path}", session))["content"]
    assert text.startswith("# Bananas") and "**UPC:**" not in text and "- **PLU:** 4011 (a produce PLU" in text
    assert "Calgary Co-op gives no ingredients or Nutrition Facts for this item." in text
    assert session.ops_called() == ["ProductNutritionalInfo"]


async def test_a_contains_statement_inside_the_ingredients_is_the_allergen_statement():
    # Calgary Co-op, Cadbury Dairy Milk (/products/65270979-chocolat-familial-au-lait, 2026-12-10): the ingredients end
    # "... Artificial Flavour). Contains: Milk, Soy. May Contain: Peanut, Tree Nuts." on one line, and the page said
    # it had no Contains or May contain line
    path = "/store/calgary-co-op/products/65270979-chocolat-familial-au-lait"
    session = cc_product(path, "instacart_calgary_product_cadbury.html", "instacart_nutrition_cadbury.json")
    text = (await run(f"{CC}{path}", session))["content"]
    assert "**Allergens:** Contains: Milk, Soy. May contain: Peanut, Tree Nuts." in text
    assert "no Contains or May contain line" not in text


async def test_servings_per_container_do_not_give_a_bare_serving_a_unit():
    # Calgary Co-op, Coca-Cola Classic 2 L (/products/17876692-coca-cola-classic-soda-2-l, 2026-12-10): the panel's
    # serving is "1.5", no unit, with 5 servings per container. Joined as "1.5 (5 servings per container)", the words
    # passed for a unit and the label was called complete
    path = "/store/calgary-co-op/products/17876692-coca-cola-classic-soda-2-l"
    session = cc_product(path, "instacart_calgary_product_cola.html", "instacart_nutrition_cola.json")
    text = (await run(f"{CC}{path}", session))["content"]
    assert "- **Serving size:** 1.5\n" in text and "- **Label complete:** no (serving size has no unit)" in text
    assert "- **Servings per container:** 5" in text and "| Calories | 200 |" in text


# ------------------------------------------------------------------ collections


async def test_collection_page_rows_total_next_and_codes():
    session = fruit_session()
    result = await run(COLLECTION, session)
    text = result["content"]
    assert text.startswith("# Calgary Co-op collection: Fresh Fruits")
    assert "Showing rows 1-60 of 110." in text
    assert f"**Next page:** {COLLECTION}?page=2" in text
    assert "Deer Valley - Food" in text
    rows = [line for line in text.splitlines() if re.match(r"^\| \d+ \|", line)]
    assert len(rows) == 60
    raspberries = next(r for r in rows if "RASPBERRIES 170G" in r and "driscoll" in r)
    assert "$2.99" in raspberries and "$6.49" in raspberries and "715756100019" in raspberries
    assert "Sale: 54% off" in raspberries and "Sale ends in 2 days (as of 20" in raspberries
    assert "/products/25900221-driscoll-s-limited-edition-sweetest-batch-raspberries-6-oz" in raspberries
    bananas = next(r for r in rows if "Bananas" in r and "PLU 4011" in r)
    assert "$2.18 / kg" in bananas and "sold by weight" in bananas
    assert any("23318600000" in r and "assigned by the store" in r for r in rows)
    assert not any("| 233186000001 |" in r for r in rows)  # a store's own code is not shown as a UPC
    assert session.pages_called() == ["/store/calgary-co-op/storefront"]
    assert session.ops_called() == ["CollectionProducts", "Items"]


async def test_collection_later_page():
    # Calgary Co-op, 2026-12-10: Fresh Fruits page 2 at 60 rows a page, read cold (the shelf, then its ids 61-112)
    session = Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"CollectionProducts": gql(json.loads(fixture("instacart_collection_fruit_p2.json"))["data"]),
             "Items": items_for("instacart_items_fruit_p2.json")},
    )
    second = (await run(f"{COLLECTION}?page=2", session))["content"]
    assert "Showing rows 61-112 of 112." in second and "**Last page:**" in second
    rows = [line for line in second.splitlines() if re.match(r"^\| \d+ \|", line)]
    assert rows[0].startswith("| 61 | Apples Granny Smith 3 lb |") and len(rows) == 52
    assert session.ops_called() == ["CollectionProducts", "Items"]
    # 12 digits are an imported EAN-13 without its check digit (completed); 13 digits are a code given whole
    blackberries = next(r for r in rows if "| ORGANIC BLACKBERRIES |" in r)
    ambrosia = next(r for r in rows if "| APPLES AMBROSIA 3LB |" in r)
    assert "| 7503024287325 |" in blackberries and "| 7809623701539 |" in ambrosia


async def test_collection_page_beyond_the_end_is_an_error():
    result = await run(f"{COLLECTION}?page=9", fruit_session())
    assert "has no page 9" in result["error"] and "110 products" in result["error"]


async def test_unknown_collection_is_an_error_not_an_empty_shelf():
    # Calgary Co-op, 2026-12-10: an unknown slug answers 200 with a placeholder collection (id "0", no name or
    # slug) and no ids, which read as "the collection exists and holds no products"
    session = Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"CollectionProducts": _resp(200, fixture("instacart_collection_unknown.json"))},
    )
    result = await run(f"{CC_STORE}/collections/nope-12345", session)
    assert "content" not in result and "has no collection 'nope-12345'" in result["error"]


async def test_url_parameters_that_are_not_applied_are_named():
    result = await run(f"{COLLECTION}?filters=x", fruit_session())
    assert "filters parameter" in result["content"] and "not applied" in result["content"]


# ------------------------------------------------------------------ search


async def test_search_rows_dedupe_sections_and_ranking():
    session = search_session()
    result = await run(SEARCH, session)
    text = result["content"]
    assert text.startswith("# Calgary Co-op search: cheerios")
    assert "Showing rows 1-17 of 17." in text and "**Last page:**" in text
    assert "065633132818" in text and "065633134652" in text and "065633132948" in text
    # 18843030 fills a slot in the first grid and again in the last: one row
    assert text.count("/products/18843030-") == 1
    assert "The site's result grids hold 22 slots for 17 products: 5 repeat an earlier one" in text
    # the related grids hold 159 slots for 153 products: a product they repeat is one related item
    assert 'The site appends 153 "Related items"' in text
    assert "20 more item(s) appear only in carousels among the results" in text
    assert "3 sponsored display placement(s) are not listed." in text
    assert "Search ranks rather than filters" in text and "typo-tolerant" in text
    assert session.ops_called() == ["SearchResultsPlacements", "Items"]


async def test_search_variables_carry_the_query_and_store(monkeypatch):
    seen = {}

    def capture(variables):
        seen.update(variables)
        return gql(json.loads(fixture("instacart_search_cheerios.json"))["data"])

    session = search_session()
    session.ops["SearchResultsPlacements"] = capture
    await run(SEARCH, session)
    assert seen["query"] == "cheerios" and seen["shopId"] == "16671597"
    assert seen["zoneId"] == "857" and seen["postalCode"] == "T2J6G2" and seen["orderBy"] == "bestMatch"


async def test_a_nonsense_search_answers_guesses_and_each_is_marked():
    # Calgary Co-op, 2026-12-10: "zzqxjvw" answers four results (vitamins, an allergy pill, ZzzQuil), not none
    session = Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"SearchResultsPlacements": gql(json.loads(fixture("instacart_search_nonsense.json"))["data"]),
             "Items": items_for("instacart_items_nonsense.json")},
    )
    text = (await run(f"{CC_STORE}/s?k=zzqxjvw", session))["content"]
    assert "Showing rows 1-4 of 4." in text and "has no products matching" not in text
    assert "No row on this page has any of the query words in its name or brand." in text
    rows = [line for line in text.splitlines() if re.match(r"^\| \d+ \|", line)]
    assert len(rows) == 4 and all("none of the query words in the name or brand" in r for r in rows)


async def test_search_paging_slices_the_results_and_gives_exact_next_url():
    # Calgary Co-op "cereal", 2026-12-10, pages 1-3 read in one process at 60 rows a page: page 1 read the search,
    # and pages 2 and 3 were cut from the answer it kept (the site orders its results differently from one read to
    # the next), each with its own Items call. A second search read would fail here: one answer is recorded.
    search = f"{CC_STORE}/s?k=cereal"
    session = Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"SearchResultsPlacements": [gql(json.loads(fixture("instacart_search_cereal_paged.json"))["data"])],
             "Items": items_for("instacart_items_cereal_paged_p1.json", "instacart_items_cereal_paged_p2.json",
                                "instacart_items_cereal_paged_p3.json")},
    )
    first = (await run(search, session))["content"]
    assert "Showing rows 1-60 of 138." in first and f"**Next page:** {search}&page=2" in first
    second = (await run(f"{search}&page=2", session))["content"]
    assert "Showing rows 61-120 of 138." in second and f"**Next page:** {search}&page=3" in second
    assert "Rows continue the search answer the first page was cut from" in second
    third = (await run(f"{search}&page=3", session))["content"]
    assert "Showing rows 121-138 of 138." in third and "**Last page:**" in third
    beyond = await run(f"{search}&page=4", session)
    assert "has no page 4" in beyond["error"]
    assert session.ops_called() == ["SearchResultsPlacements", "Items", "Items", "Items"]


# ------------------------------------------------------------------ storefront and context


async def test_storefront_lists_departments_with_fetchable_urls():
    result = await run(STOREFRONT, Router(pages={"/store/calgary-co-op/storefront": cc_storefront()}))
    text = result["content"]
    assert text.startswith("# Calgary Co-op storefront")
    assert f"- **Fruits & Vegetables**: {CC_STORE}/collections/n-produce-33450" in text
    assert f"  - Fresh Fruits: {CC_STORE}/collections/n-fresh-fruits-51107" in text
    assert f"- On Sale: {CC_STORE}/collections/rc-weekly-flyer" in text
    assert "Deer Valley - Food" in text and "not read" in text


async def test_rexall_storefront_names_its_location_through_the_site():
    session = rexall_session()
    result = await run(f"{RX_STORE}/storefront", session)
    assert "Rexall, Derry/10th Mississauga, 3221 Derry Road, Unit 16, Mississauga, ON L5N7L7 (location 150340) --" in result["content"]
    # the page is already drawn for where fetchaller places the guest: nothing more is asked
    assert session.ops_called() == ["GetRetailerLocationAddress"]


async def test_a_location_name_call_that_fails_leaves_the_store_named_by_its_id():
    # Rexall's storefront (2026-12-10) carries no name for its location; the call that names it answers HTTP 500 here
    # (a status-only answer): the read goes on, the store named by its location id
    session = rexall_session(GetRetailerLocationAddress=_resp(500, ""))
    text = (await run(f"{RX_STORE}/storefront", session))["content"]
    store = next(line for line in text.splitlines() if line.startswith("- **Store:**"))
    assert store.startswith("- **Store:** Rexall, retailer location 150340 -- the location the site assigns to postal "
                            "code L5N5P9")


async def test_a_session_refused_as_not_authenticated_reads_the_storefront_again_once():
    # Calgary Co-op, 2026-12-10: this CollectionProducts call, from a session whose guest the site does not know (one
    # that had loaded no page), answered HTTP 401 "Not Authenticated"; the storefront page makes the guest again
    session = Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"CollectionProducts": [_resp(401, fixture("instacart_collection_not_authenticated.json")),
                                    gql(json.loads(fixture("instacart_collection_fruit.json"))["data"])],
             "Items": items_for("instacart_items_fruit.json")},
    )
    text = (await run(COLLECTION, session))["content"]
    assert "Showing rows 1-60 of 110." in text
    assert session.pages_called() == ["/store/calgary-co-op/storefront"] * 2
    assert session.ops_called() == ["CollectionProducts", "CollectionProducts", "Items"]


async def test_a_product_page_drawn_for_another_postal_code_is_placed_again_and_read_once_more():
    """Rexall, live 2026-12-10: the guest was placed at L5N5P9 (Mississauga), then the Emergen-C page was read through
    another cookie jar, whose guest the site had placed by the caller's IP (that page and the storefront read after it
    are scrubbed of its postal code, zone, shop and location). fetchaller read the storefront, placed the guest
    (UpdateUserLocation), read the storefront and the product page again, then the panel: each request here is answered
    with its own recording, in that order. The context comes first from the recorded storefront, as placed."""
    product = "/store/rexall/products/17997571-emergen-c-super-orange-30-ct"
    session = rexall_session()
    await run(f"{RX_STORE}/storefront", session)
    session.pages["/store/rexall/storefront"] = [_resp(200, fixture("instacart_rexall_storefront_elsewhere.html")),
                                                 _resp(200, fixture("instacart_rexall_storefront_placed.html"))]
    session.pages[product] = [_resp(200, fixture("instacart_rexall_product_emergenc_elsewhere.html")),
                              _resp(200, fixture("instacart_rexall_product_emergenc_placed.html"))]
    session.ops["UpdateUserLocation"] = _resp(200, fixture("instacart_rexall_update_location.json"))
    session.ops["ProductNutritionalInfo"] = _resp(200, fixture("instacart_nutrition_emergenc.json"))
    text = (await run(f"{RX}{product}", session))["content"]
    assert text.startswith("# Emergen-C Super Orange") and "- **Price:** $17.99 (CAD)" in text
    assert ("Rexall, Derry/10th Mississauga, 3221 Derry Road, Unit 16, Mississauga, ON L5N7L7 (location 150340) -- the "
            "location the site assigns to postal code L5N5P9") in text
    assert session.pages_called()[1:] == [product, "/store/rexall/storefront", "/store/rexall/storefront", product]
    assert session.ops_called()[1:] == ["UpdateUserLocation", "ProductNutritionalInfo"]
    sent = json.loads(next(kw for kw in session.bodies if kw))
    assert sent["operationName"] == "UpdateUserLocation" and sent["variables"] == {"postalCode": "L5N5P9"}


@pytest.mark.parametrize("still_elsewhere", ["storefront", "product"])
async def test_a_page_still_drawn_elsewhere_is_an_error_that_never_names_the_sites_postal_code(still_elsewhere,
                                                                                              capsys):
    """The postal code the site places a guest at is picked from the caller's IP: it is the server's location, so a
    page the re-placement did not fix is reported without it, in the answer and in the log. The ``*_elsewhere``
    recordings carry ``REDACTED`` where the site's pick was."""
    product = "/store/rexall/products/17997571-emergen-c-super-orange-30-ct"
    elsewhere = fixture("instacart_rexall_storefront_elsewhere.html")
    if still_elsewhere == "storefront":
        session = rexall_session()
        session.pages["/store/rexall/storefront"] = [_resp(200, elsewhere), _resp(200, elsewhere)]
    else:
        session = rexall_session()
        await run(f"{RX_STORE}/storefront", session)
        session.pages["/store/rexall/storefront"] = [_resp(200, elsewhere),
                                                     _resp(200, fixture("instacart_rexall_storefront_placed.html"))]
        page = fixture("instacart_rexall_product_emergenc_elsewhere.html")
        session.pages[product] = [_resp(200, page), _resp(200, page)]
    session.ops["UpdateUserLocation"] = _resp(200, fixture("instacart_rexall_update_location.json"))
    url = f"{RX_STORE}/storefront" if still_elsewhere == "storefront" else f"{RX}{product}"
    error = (await run(url, session))["error"]
    assert "L5N5P9" in error and "REDACTED" not in error
    assert "REDACTED" not in capsys.readouterr().err


async def test_second_listing_reuses_the_session_context():
    session = fruit_session()
    await run(COLLECTION, session)
    await run(COLLECTION, session)
    assert session.pages_called() == ["/store/calgary-co-op/storefront"]


# ------------------------------------------------------------------ transport errors and pacing


async def test_429_holds_the_site_and_is_reported():
    class Limited(Router):
        async def request(self, method, url, **kwargs):
            raise wafer.RateLimited(url, retry_after=30)

    result = await run(PRODUCT, Limited())
    assert "HTTP 429" in result["error"]
    again = await run(PRODUCT, Router(pages={urlsplit(PRODUCT).path: _resp(200, fixture("instacart_calgary_product_cheerios.html"))}))
    assert "on hold" in again["error"]


async def test_a_graphql_answer_that_is_not_json_is_an_error():
    session = fruit_session()
    session.ops["CollectionProducts"] = _resp(502, "")
    assert "HTTP 502 without JSON" in (await run(COLLECTION, session))["error"]


async def test_server_error_is_reported_with_its_status():
    result = await run(PRODUCT, Router(pages={urlsplit(PRODUCT).path: _resp(503, "")}))
    assert "HTTP 503" in result["error"]


async def test_consecutive_calls_fit_a_ten_second_timeout(virtual_clock):
    """At the site's own pacing (virtual time: nothing sleeps), a cold collection (page, shelf, items), a search
    on the warm session and a product page (page, nutrition panel), back to back, each fit fetch's default 10 s."""
    for store in ic.STORES.values():
        # the shipped interval, with the most the site's jitter (0.2-0.6 s) adds
        store.transport.limiter = ratelimit.DomainRateLimiter(min_interval=SHIPPED_INTERVALS[id(store.limiter)],
                                                              jitter=(0.6, 0.6))
    router = Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront(),
               urlsplit(PRODUCT).path: _resp(200, fixture("instacart_calgary_product_cheerios.html"))},
        ops={"CollectionProducts": gql(json.loads(fixture("instacart_collection_fruit.json"))["data"]),
             "SearchResultsPlacements": gql(json.loads(fixture("instacart_search_cheerios.json"))["data"]),
             "Items": items_for("instacart_items_fruit.json", "instacart_items_cheerios.json"),
             "ProductNutritionalInfo": cheerios_panel()},
    )
    first = await run(COLLECTION, router, timeout=9.5)  # what fetch gives a grocery handler at its default 10 s
    second = await run(SEARCH, router, timeout=9.5)
    third = await run(PRODUCT, router, timeout=9.5)
    assert "content" in first and "content" in second and "content" in third
    assert router.ops_called()[-1] == "ProductNutritionalInfo"  # the panel was asked for, not skipped for time


async def test_wait_longer_than_the_timeout_is_an_error_not_a_bare_timeout():
    slow = ratelimit.DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    slow._last_time = time.monotonic()
    for store in ic.STORES.values():
        store.transport.limiter = slow
    page = _resp(200, fixture("instacart_calgary_product_cheerios.html"))
    result = await run(PRODUCT, Router(pages={urlsplit(PRODUCT).path: page}), timeout=5)
    assert "allows one request every 30s" in result["error"]


# ------------------------------------------------------------------ review fixes (2026-12-09)


async def test_fibre_has_the_name_every_reader_uses():
    path = "/store/calgary-co-op/products/17886414-smart-rotini-pasta-375-g"
    session = Router(pages={path: _resp(200, fixture("instacart_calgary_product_rotini.html"))},
                     ops={"ProductNutritionalInfo": _resp(200, fixture("instacart_nutrition_rotini.json"))})
    text = (await run(f"{CC_STORE}/products/17886414-smart-rotini-pasta-375-g", session))["content"]
    assert "| Fibre | 6 g |" in text and "| Fiber |" not in text


# ------------------------------------------------------------------ live-check fixes (2026-12-09)


def cereal_session():
    # Calgary Co-op "cereal": "Load more" follows the first 50 result slots and the same answer carries the other
    # 130 before "Related items"; 41 of the 180 result slots repeat a product.
    return Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront()},
        ops={"SearchResultsPlacements": gql(json.loads(fixture("instacart_search_cereal.json"))["data"]),
             "Items": items_for("instacart_items_cereal.json")},
    )


async def test_a_load_more_mid_list_is_not_said_to_hide_results():
    text = (await run(f"{CC_STORE}/s?k=cereal", cereal_session()))["content"]
    assert "Showing rows 1-60 of 139." in text
    assert "may hold more" not in text
    # 50 tiles above "Load more" hold 45 products (the grids repeat ids)
    assert ('The site shows the first 45 results and reveals the rest with "Load more"; its answer carries all '
            "139, and all are listed here.") in text


async def test_the_visitors_postal_code_is_not_given_as_the_stores():
    # The store is at L5N7L7; the page's GetLastUserLocation code is where the visitor is placed (in Mississauga)
    text = (await run(f"{RX_STORE}/storefront", rexall_session()))["content"]
    store = next(line for line in text.splitlines() if line.startswith("- **Store:**"))
    assert store == ("- **Store:** Rexall, Derry/10th Mississauga, 3221 Derry Road, Unit 16, Mississauga, ON L5N7L7 "
                     "(location 150340) -- the location the site assigns to postal code L5N5P9 (in Mississauga, "
                     "Rexall's head-office city), where fetchaller places the visitor")


async def test_graphql_calls_name_the_page_they_are_made_for():
    session = search_session()
    await run(SEARCH, session)
    by_url = dict(zip(session.calls, session.referers, strict=True))
    assert [r for u, r in by_url.items() if "/graphql" not in u] == [""]  # the storefront page: a typed address
    assert {r for u, r in by_url.items() if "/graphql" in u} == {SEARCH}


# ------------------------------------------------------------------ persisted-query hashes (2026-12-09)


def _hash_of(session, op):
    url = next(u for u in session.calls if f"operationName={op}&" in u)
    return json.loads(parse_qs(urlsplit(url).query)["extensions"][0])["persistedQuery"]["sha256Hash"]


async def test_rexall_search_asks_with_the_hash_its_answer_was_recorded_under():
    # the app's operation map moved SearchResultsPlacements to b51473de...; the answer below came from it
    session = rexall_session(
        SearchResultsPlacements=gql(json.loads(fixture("instacart_search_chocolate.json"))["data"]),
        Items=items_for("instacart_items_chocolate.json"),
    )
    text = (await run(f"{RX_STORE}/s?k=chocolate", session))["content"]
    assert _hash_of(session, "SearchResultsPlacements") == "b51473de9100a48f8e7078b61f6d7746a664f04a203c7c7cacf7c2eded2bb801"
    assert "Showing rows 1-60 of 264." in text and f"**Next page:** {RX_STORE}/s?k=chocolate&page=2" in text
    assert 'The site shows the first 45 results and reveals the rest with "Load more"; its answer carries all 264' in text
    assert "The site's result grids hold 265 slots for 264 products: 1 repeats" in text
    assert 'The site appends 62 "Related items"' in text and "3 sponsored display placement(s)" in text
    assert "Rexall gives no UPC for these items (shown as -)." in text
    assert "ON L5N7L7 (location 150340) -- the location the site assigns to postal code L5N5P9" in text


# ------------------------------------------------------------------ a refused hash (2026-12-09)
# Recorded from Calgary Co-op: the site's HTTP 400 answer to a search hash it does not hold, the runtime script the
# storefront page names (its chunk maps cut to the operation-hashes entry and its neighbours; the storefront fixture
# is that page) and the operation-hashes chunk it builds the address of (cut to the operations read here and their
# neighbours).

RUNTIME = "/assets/rspack/runtime.webpack_bundle-9411dba1578e2514-v3.js"
OPERATION_MAP = "/assets/rspack/operation-hashes-26e892addf9a91b0-v3.webpack_chunk.js"
UNKNOWN_HASH = "1d27e269ea11de110a76faf68d71e66c96518185bb5318150535101d2b97e392"  # the hash the refusal answered
MAP_SEARCH_HASH = "b51473de9100a48f8e7078b61f6d7746a664f04a203c7c7cacf7c2eded2bb801"  # the map's SearchResultsPlacements


def refused():
    return _resp(400, fixture("instacart_hash_refused.json"))


def map_session(*search_answers):
    """Calgary Co-op with the app's scripts on its CDN; ``SearchResultsPlacements`` gives these answers in turn."""
    return Router(
        pages={"/store/calgary-co-op/storefront": cc_storefront(),
               RUNTIME: _resp(200, fixture("instacart_runtime.js")),
               OPERATION_MAP: _resp(200, fixture("instacart_operation_map.js"))},
        ops={"SearchResultsPlacements": list(search_answers),
             "Items": items_for("instacart_items_cheerios.json")},
    )


def _hashes_sent(session, op):
    return [json.loads(parse_qs(urlsplit(u).query)["extensions"][0])["persistedQuery"]["sha256Hash"]
            for u in session.calls if f"operationName={op}&" in u]


def _scripts_read(session):
    return [p for p in session.pages_called() if p.startswith("/assets/")]


async def test_a_refused_hash_is_replaced_from_the_apps_operation_map_and_kept(monkeypatch):
    monkeypatch.setattr(ic, "HASH_SEARCH", UNKNOWN_HASH)
    answer = gql(json.loads(fixture("instacart_search_cheerios.json"))["data"])
    session = map_session(refused(), answer, answer)
    first = await run(SEARCH, session)
    assert "Showing rows 1-17 of 17." in first["content"]
    assert _hashes_sent(session, "SearchResultsPlacements") == [UNKNOWN_HASH, MAP_SEARCH_HASH]
    second = await run(SEARCH, session)  # the map's hash is kept for the process: no refusal, no second read
    assert "Showing rows 1-17 of 17." in second["content"]
    assert _hashes_sent(session, "SearchResultsPlacements") == [UNKNOWN_HASH, MAP_SEARCH_HASH, MAP_SEARCH_HASH]
    assert _scripts_read(session) == [RUNTIME, OPERATION_MAP]


def test_only_the_apps_cdn_is_a_script_host():
    # Rexall's storefront (2026-12-10) loads scripts from the app's CDN and from js.stripe.com: these requests skip
    # fetch's SSRF check, so only the CDN may ever be read
    srcs = re.findall(r'<script\b[^>]*\bsrc="([^"]+)"', fixture("instacart_rexall_storefront.html"))
    assert {urlsplit(s).hostname for s in srcs} == {"d2guulkeunn7d8.cloudfront.net", "js.stripe.com"}
    assert [s for s in srcs if ic._asset_url(s)] == [s for s in srcs if "cloudfront.net" in s]


async def test_the_operation_map_is_read_at_most_once_in_ten_minutes(virtual_clock):
    session = map_session(refused(), refused(), refused())  # the map's own hash is refused too
    first = await run(SEARCH, session)
    assert "no longer knows the persisted query SearchResultsPlacements" in first["error"]
    assert "the app's current operation map names that same hash" in first["error"]
    assert _scripts_read(session) == [RUNTIME, OPERATION_MAP]
    second = await run(SEARCH, session)
    assert "read at most once every 10 minutes" in second["error"]
    assert _scripts_read(session) == [RUNTIME, OPERATION_MAP]  # refused again, and not read again
    await asyncio.sleep(ic.MAP_INTERVAL)  # virtual: the clock jumps to the timer, no time passes
    await run(SEARCH, session)
    assert _scripts_read(session) == [RUNTIME, OPERATION_MAP] * 2


async def test_a_map_read_the_timeout_cannot_finish_is_not_started(monkeypatch, virtual_clock):
    # Live at fetch's default 10 s (2026-12-09): a cold search was refused 2.6 s in, the map read began, and its
    # second script lost its slot to the deadline, which spent the ten-minute allowance for nothing.
    for store in ic.STORES.values():
        store.transport.limiter = ratelimit.DomainRateLimiter(min_interval=SHIPPED_INTERVALS[id(store.limiter)],
                                                              jitter=(0.6, 0.6))
    monkeypatch.setattr(ic, "HASH_SEARCH", UNKNOWN_HASH)
    answer = gql(json.loads(fixture("instacart_search_cheerios.json"))["data"])
    session = map_session(refused(), refused(), answer)
    short = await run(SEARCH, session, timeout=9.5)  # what fetch gives a grocery handler at its default 10 s
    assert _scripts_read(session) == []  # not begun, so the ten-minute allowance is not spent
    assert "raise the timeout" in short["error"]
    await asyncio.sleep(30)  # virtual: the next call comes later, as a caller's would
    longer = await run(SEARCH, session, timeout=60)
    assert "Showing rows 1-17 of 17." in longer["content"]
    assert _scripts_read(session) == [RUNTIME, OPERATION_MAP]
