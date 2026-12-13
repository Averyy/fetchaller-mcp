"""Kroger family storefronts (US): URL matching, product pages, search / category listings, departments,
transport errors.

Fixtures tests/fixtures/food/kroger_site_*.html are the pages wafer read on 2026-12-10, each through fetchaller's
default store for its banner (``PINNED_STORES``: kroger.com Oakley, Cincinnati; harristeeter.com Plantation Market,
Matthews NC; kingsoopers.com Virginia Village, Denver), cut to the page's own <h1> and its state script: the
``JSON.parse('...')`` literal keeps the site's bytes and escaping, with only the members the reader does not read
deleted (listing rows kept whole, store coordinates dropped). ``department.html`` is King Soopers' /d/breakfast cut
to its <h1> and the category links' opening tags; ``search_akamai_challenge`` is the Akamai interstitial kroger.com
answered a cold search with (2026-12-10, plain wafer, headers dropped); ``product_chicken`` (kroger.com
/p/heritage-farm-boneless-skinless-chicken-breasts/0028334900000) and ``search_none`` (kroger.com/search?query=
qxjzvkwpq) were read on 2026-12-10 through the Oakley store cookie and cut the same way, to the members of the honeynut
and category_unknown pages; ``kroger_reader_honeynut.html`` is the page
the UPC lookup's own request (www.kroger.com/p/x/0001600012479, plain wafer, no store cookie) read on 2026-12-10,
cut to the product record alone (no store).
"""

import dataclasses
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import wafer

from fetchaller.food import kroger as core
from fetchaller.food import page as food_page
from fetchaller.food.sites import kroger
from fetchaller.food.upc import parse_barcode
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"
ORIGIN = "https://www.kroger.com"
HT = "https://www.harristeeter.com"
KS = "https://www.kingsoopers.com"
HONEYNUT = f"{ORIGIN}/p/general-mills-honey-nut-cheerios-cereal/0001600012479"  # the product page recorded


def reply(text: str, status: int = 200, challenge=None):
    return wafer.WaferResponse(status_code=status, headers={}, url=ORIGIN, text=text, challenge_type=challenge)


def page(name: str):
    """The recorded page, as the site served it (cut)."""
    return reply((FIXTURES / f"kroger_site_{name}.html").read_text())


class FakeSession:
    def __init__(self, *results):
        self.results = list(results)
        self.get = AsyncMock(side_effect=self._next)
        self.cookies: list[tuple[str, str]] = []

    async def _next(self, url, **kwargs):
        item = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(item, Exception):
            raise item
        return item

    def add_cookie(self, raw, url):
        self.cookies.append((raw, url))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for b in kroger.BANNERS.values():
        monkeypatch.setattr(b.limiter, "_min_interval", 0.0)
        monkeypatch.setattr(b.limiter, "_jitter_min", 0.0)
        monkeypatch.setattr(b.limiter, "_jitter_max", 0.0)
        monkeypatch.setattr(b.limiter, "_backoff_until", 0.0)
    core._sessions.clear()
    core._session_solvers.clear()
    core._session_cache_dirs.clear()
    yield
    core._sessions.clear()
    core._session_solvers.clear()
    core._session_cache_dirs.clear()


def serve(monkeypatch, *results) -> FakeSession:
    session = FakeSession(*results)

    async def fake(banner, solver):
        return session

    monkeypatch.setattr(core, "_get_solver_session", fake)
    return session


async def read(url: str, timeout: float = 30.0, solver=None) -> dict:
    return await food_page.get_grocery(url, timeout=timeout, browser_solver=solver)


def rows(text: str) -> list[str]:
    return [r for r in text.splitlines() if r.startswith("| ") and not r.startswith(("| #", "| ---"))]


# --- matching ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        f"{ORIGIN}/p/cheerios/0001600027564",
        f"{ORIGIN}/search?query=cheerios",
        f"{ORIGIN}/search?query=cheerios&page=3",
        f"{ORIGIN}/q/cheerios",
        f"{ORIGIN}/pl/cereal-granola/03001",
        f"{ORIGIN}/pl/cereal-granola/03001?brandName=Cheerios&page=2",
        f"{ORIGIN}/d/breakfast",
        f"{ORIGIN}/pb/cheerios/cereal-granola/03001",
        "https://kroger.com/d/breakfast",
        "https://www.fredmeyer.com/search?query=oats",
        "https://www.harristeeter.com/p/x/0001600027564",
        "https://www.picknsave.com/pl/cereal-granola/03001",
        "https://www.metromarket.net/search?query=milk",
        "https://www.foodsco.net/p/x/0001600027564",
        "https://www.pay-less.com/p/x/0002100065883",
        "https://www.food4less.com/p/x/0002100065883",
        f"{ORIGIN}/search?monet=false&brandName=Heritage%20Farm&fulfillment=all",
        f"{ORIGIN}/search?keyword=Chips&query=Chips&searchType=mktg%20attribute&monet=curated",
    ],
)
def test_matches(url):
    assert food_page.is_grocery(url)
    assert kroger.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{ORIGIN}/",
        f"{ORIGIN}/weeklyad",
        f"{ORIGIN}/weeklyad?page=0",
        f"{ORIGIN}/stores/search",
        f"{ORIGIN}/sitemap.xml",
        f"{ORIGIN}/savings/cl/coupons/",
        "https://www.payless4u.com/p/x/0001600027564",
        "https://www.kroger.com.evil.test/search?query=x",
        "https://example.com/search?query=x",
    ],
)
def test_other_pages_fall_through(url):
    assert not kroger.matches(url)


def test_bad_urls_are_explicit_errors():
    assert "13 digits" in kroger.parse_url(f"{ORIGIN}/p/x/abc").problem
    assert "needs a query or a brand" in kroger.parse_url(f"{ORIGIN}/search").problem
    assert "positive integer" in kroger.parse_url(f"{ORIGIN}/search?query=a&page=0").problem
    assert "brandName" in kroger.parse_url(f"{ORIGIN}/pb/a/b/c").problem


def test_bad_page_only_matters_on_a_listing():
    assert kroger.parse_url(f"{ORIGIN}/p/x/0001600027564?page=abc").kind == "product"
    assert "positive integer" in kroger.parse_url(f"{ORIGIN}/pl/a/1?page=0").problem


async def test_bad_url_makes_no_request(monkeypatch):
    session = serve(monkeypatch)
    result = await read(f"{ORIGIN}/p/x/abc")
    assert "13 digits" in result["error"] and result["site"] == "kroger"
    session.get.assert_not_awaited()


# --- product -------------------------------------------------------------------------------------------------------


async def test_product_with_label_both_preparation_states_and_the_default_store(monkeypatch):
    session = serve(monkeypatch, page("product_honeynut"))
    text = (await read(HONEYNUT))["content"]
    assert session.get.await_args.args[0] == HONEYNUT
    # the read asks for fetchaller's default store, in the site's own store cookie, and the page prices for it
    raw, url = session.cookies[-1]
    assert raw.startswith('x-active-modality={"type":"PICKUP","locationId":"01400465",') and "Domain=.kroger.com" in raw
    assert url == f"{ORIGIN}/"
    assert ("**Store:** Kroger Oakley OH Marketplace, 4613 Marburg Ave, Cincinnati, OH 45209 (store 01400465); "
            "fetchaller's default store for Kroger, in its head-office city (Cincinnati, OH)") in text
    assert "# General Mills® Honey Nut Cheerios™ Cereal" in text and "**UPC:** 016000124790" in text
    assert "**Size:** 10.8 oz" in text and "**Servings per container:** about 8" in text
    assert "**Price:** $3.99 (USD)" in text and "**Was:** $4.29" in text and "$0.37/oz" in text
    assert "Pickup: available (high stock)" in text
    assert "Whole Grain Oats, Sugar, Corn Starch, Honey" in text and "| Sodium | 210 mg | 9% |" in text
    # the label lists Prepared first; the Unprepared facts are the record's, the Prepared ones a section of their own
    assert "Nutrition Facts shown for Unprepared (1 cup)" in text
    assert "## Nutrition Facts (Prepared)" in text and "| Calories | 210 | - |" in text
    assert "Price and stock are per store" not in text


async def test_product_plu_is_not_a_barcode(monkeypatch):
    serve(monkeypatch, page("product_banana"))
    text = (await read(f"{ORIGIN}/p/banana/0000000004011"))["content"]
    assert "**PLU:** 4011" in text and "**UPC:**" not in text
    assert "**Price:** about $1.03 each (USD)" in text and "**Unit price:** $0.49/lb" in text
    assert "Sold by weight." in text


async def test_product_without_price_says_so_and_names_store(monkeypatch):
    serve(monkeypatch, page("product_harristeeter"))
    text = (await read(f"{HT}/p/x/0001600027564"))["content"]
    assert ("Harris Teeter Plantation Market, 3100 Weddington Rd, MATTHEWS, NC 28105 (store 09700147); "
            "fetchaller's default store for Harris Teeter") in text
    assert "does not offer this item" in text and "not a free item" in text
    assert "**Price:**" not in text


async def test_a_store_assigned_code_on_a_product_page_is_not_a_upc(monkeypatch):
    # kroger.com/p/heritage-farm-boneless-skinless-chicken-breasts/0028334900000, 2026-12-10 (Oakley store cookie):
    # random-weight chicken whose GTIN is the store's own 2... code
    serve(monkeypatch, page("product_chicken"))
    text = (await read(f"{ORIGIN}/p/heritage-farm-boneless-skinless-chicken-breasts/0028334900000"))["content"]
    assert text.startswith("# Heritage Farm® Boneless Skinless Chicken Breasts") and "**UPC:**" not in text
    assert "The site's code 00283349000003 is assigned by the store" in text
    assert "| Protein | 25 g | - |" in text and "Sold by weight." in text


async def test_product_miss_is_an_error_naming_the_store(monkeypatch):
    serve(monkeypatch, page("product_miss"))
    out = await read(f"{KS}/p/x/0009999999999")
    assert "has no product 0009999999999" in out["error"] and "King Soopers Virginia Village" in out["error"]


# --- listings ------------------------------------------------------------------------------------------------------


async def test_search_page_two(monkeypatch):
    session = serve(monkeypatch, page("search_p2"))
    text = (await read(f"{ORIGIN}/search?query=cheerios&page=2"))["content"]
    assert session.get.await_args.args[0] == f"{ORIGIN}/search?query=cheerios&page=2"
    assert '# Search: "cheerios"' in text and "**Page:** 2" in text and "Showing rows 25-48 of 522." in text
    assert f"**Next page:** {ORIGIN}/search?query=cheerios&page=3" in text
    assert "Search ranks rather than filters" in text
    chex = next(r for r in rows(text) if "Honey Nut Chex" in r)
    # a sale ends 2026-12-16T04:59:59.999Z: the 15th in Cincinnati
    assert "| $4.29 | $4.99 |" in chex and "Sale price, ends 2026-12-15 (America/New_York)." in chex
    assert "none of the query words in the name or brand" in chex
    assert [r.split(" | ")[0] for r in rows(text)] == [f"| {n}" for n in range(25, 49)]
    for row in rows(text):  # every row links to a fetchable product page on the banner
        assert f"{ORIGIN}/p/" in row


async def test_a_regular_multi_buy_price_says_how_many_it_takes(monkeypatch):
    # kroger.com, 2026-12-10: Honey Nut Cheerios cups' regular price is "4 For $5.00" (nfor 4, $1.25 each), with no
    # promotion; it was shown as the price with nothing saying one cup does not cost $5.00
    serve(monkeypatch, page("search_p2"))
    text = (await read(f"{ORIGIN}/search?query=cheerios&page=2"))["content"]
    cup = next(r for r in rows(text) if "Cereal Cup" in r)
    assert "| 4 For $5.00 |" in cup and "Multi-buy: the price applies when 4 are bought." in cup


async def test_category_rows_plu_and_a_row_without_a_record(monkeypatch):
    serve(monkeypatch, page("category_fruit"))
    text = (await read(f"{ORIGIN}/pl/fresh-fruit/06111"))["content"]
    assert "# Fresh Fruit" in text and "**Kind:** category" in text
    assert "Showing rows 1-24 of 287." in text and f"**Next page:** {ORIGIN}/pl/fresh-fruit/06111?page=2" in text
    assert "PLU 4011" in text
    bare = next(r for r in rows(text) if r.startswith("| 14 |"))
    assert "0005410722101" in bare and "the page gives no record for this product" in bare


async def test_last_page_numbers_sponsored_rows_that_hold_a_slot(monkeypatch):
    serve(monkeypatch, page("category_last"))
    text = (await read(f"{KS}/pl/pop-tartstoaster-pastries/0300200006?page=2"))["content"]
    assert "Pop-Tarts & Toaster Pastries" in text and "Showing rows 25-48 of 48" in text
    assert "**Last page:**" in text and "**Next page:**" not in text
    numbered = [r for r in rows(text) if not r.startswith("| - |")]
    assert [r.split(" | ")[0] for r in numbered] == [f"| {n}" for n in range(25, 49)]
    assert "(Sponsored)" in next(r for r in numbered if r.startswith("| 26 |"))  # a placement holding rank 26
    extras = [r for r in rows(text) if r.startswith("| - |")]
    assert len(extras) == 6 and all("(Sponsored)" in r for r in extras)  # rank 0: not numbered


async def test_a_sort_the_page_does_not_apply_is_said_and_kept_in_the_next_link(monkeypatch):
    serve(monkeypatch, page("category_pzn"))
    text = (await read(f"{HT}/pl/cereal-granola/03001?pzn=price"))["content"]
    assert "Not applied: the URL parameter(s) pzn" in text
    assert f"**Next page:** {HT}/pl/cereal-granola/03001?pzn=price&page=2" in text


async def test_buy_one_get_one_is_an_offer_not_a_markdown(monkeypatch):
    # Harris Teeter, 2026-12-10: Cap'n Crunch's promo is "BUY 1 GET 1 FREE" at USD 2.89 against a regular $5.79. One
    # box still costs $5.79, so that is the price with no Was; its unit price is the regular block's structured
    # 49.49 CENT PER OUNCE (the page words none, and the fulfilment line gives the size, "11.7 oz")
    serve(monkeypatch, page("category_pzn"))
    text = (await read(f"{HT}/pl/cereal-granola/03001?pzn=price"))["content"]
    crunch = next(r for r in rows(text) if "/0003000057322" in r)
    assert "| $5.79 | - | $0.49/oz |" in crunch
    assert "Offer: BUY 1 GET 1 FREE: $2.89 each when 2 are bought; ends 2026-12-15 (America/New_York)." in crunch


async def test_a_search_with_no_result_is_an_empty_listing_that_says_so(monkeypatch):
    # kroger.com/search?query=qxjzvkwpq, 2026-12-10 (Oakley store): 200 with a count of 0, no rows
    serve(monkeypatch, page("search_none"))
    text = (await read(f"{ORIGIN}/search?query=qxjzvkwpq"))["content"]
    assert '# Search: "qxjzvkwpq"' in text and "0 rows on this page of 0 total." in text
    assert "Kroger lists no products for this query at this store." in text and "No rows on this page." in text


async def test_unknown_category_is_an_error_not_an_empty_shelf(monkeypatch):
    serve(monkeypatch, page("category_unknown"))
    out = await read(f"{KS}/pl/nothing/99999")
    assert "content" not in out and "has no category 99999" in out["error"]


async def test_a_page_past_the_end_is_an_error_not_an_empty_listing(monkeypatch):
    serve(monkeypatch, page("category_past_end"))
    out = await read(f"{HT}/pl/pop-tartstoaster-pastries/0300200006?page=9")
    assert "content" not in out and "past the end" in out["error"]


async def test_a_filter_that_empties_a_category_is_an_error(monkeypatch):
    serve(monkeypatch, page("category_filter_empty"))
    out = await read(f"{HT}/pl/cereal-granola/03001?brandName=Kellogg%27s")
    assert "content" not in out and "brandName=Kellogg's" in out["error"]
    assert "filter matched nothing" in out["error"] and "may not exist" in out["error"]


async def test_curated_collection_is_a_list_not_a_ranked_search(monkeypatch):
    serve(monkeypatch, page("collection"))
    url = (f"{KS}/search?keyword=ChipsPuffsMore&query=ChipsPuffsMore&searchType=mktg%20attribute&monet=curated"
           "&fulfillment=all&pzn=relevance")
    text = (await read(url))["content"]
    assert "# Collection: ChipsPuffsMore" in text and "curated collection" in text and "Showing rows 1-24 of 68." in text
    assert "ranks rather than filters" not in text and "none of the query words" not in text
    assert "Not applied" not in text and "monetization" not in text
    assert "monet=curated" in text.split("**Next page:**")[1].splitlines()[0]
    pringles = next(r for r in rows(text) if r.startswith("| 13 |"))
    assert "| 10 For $10.00 | $1.89 |" in pringles and "Multi-buy: the price applies when 10 are bought." in pringles


async def test_brand_list_url_is_served(monkeypatch):
    session = serve(monkeypatch, page("brand_list"))
    text = (await read(f"{ORIGIN}/search?monet=false&brandName=Heritage%20Farm&fulfillment=all"))["content"]
    assert session.get.await_args.args[0] == f"{ORIGIN}/search?monet=false&brandName=Heritage%20Farm&fulfillment=all"
    assert "# Brand: Heritage Farm" in text and "Filters applied by the site: brandName=Heritage Farm." in text
    assert "ranks rather than filters" not in text and "Not applied" not in text
    # random-weight chicken: a store-assigned 2... code, never shown as a UPC
    split = next(r for r in rows(text) if "Split Chicken Breasts" in r)
    assert "| - | Pickup" in split and "assigned by the store" in split


# --- department ------------------------------------------------------------------------------------------------------


async def test_department_lists_category_links(monkeypatch):
    serve(monkeypatch, reply((FIXTURES / "kroger_site_department.html").read_text()))
    text = (await read(f"{KS}/d/breakfast"))["content"]
    assert text.startswith("# BREAKFAST (King Soopers department)") and "not a product list" in text
    assert f"- Cereal & Granola: {KS}/pl/cereal-granola/03001" in text
    assert text.count(f"{KS}/pl/cereal-granola/03001") == 1  # the tile and its caption link: one category
    # the brand tiles (Simple Truth, Private Selection, Kroger) link to the department's own list with a query
    # (pzn, brandName, query): a filtered list, not a category
    assert "Simple Truth" not in text and "Private Selection" not in text and "pzn" not in text
    assert "/pl/breakfast/03" not in text


# --- transport -------------------------------------------------------------------------------------------------------


def _challenge():
    capture = json.loads((FIXTURES / "kroger_site_search_akamai_challenge.json").read_text())
    return reply(capture["text"], status=capture["status"], challenge=capture["challenge_type"])


async def test_challenge_without_solver_says_so(monkeypatch):
    serve(monkeypatch, _challenge())
    out = await read(f"{ORIGIN}/search?query=cheerios")
    assert "needs the server's browser solver" in out["error"]


async def test_unresolved_challenge_with_solver(monkeypatch):
    # the recorded interstitial, as wafer would hand it back unflagged: the page itself says it is Akamai's
    capture = json.loads((FIXTURES / "kroger_site_search_akamai_challenge.json").read_text())
    serve(monkeypatch, reply(capture["text"], status=capture["status"]))
    out = await read(f"{ORIGIN}/search?query=cheerios", solver=object())
    assert "browser solve did not clear" in out["error"]


async def test_a_solve_the_timeout_cut_short_says_to_raise_it(monkeypatch):
    # wafer (>= 0.8.0) returns the challenge its solve did not clear with how the solve ended: "failed" (no
    # verdict, the time ran out) is the caller's timeout; "refused" is Akamai's answer.
    capture = json.loads((FIXTURES / "kroger_site_search_akamai_challenge.json").read_text())

    class Solving:
        outcome = "failed"

        async def get(self, url, *, timeout, **kwargs):
            return wafer.WaferResponse(status_code=capture["status"], headers={}, url=ORIGIN, text=capture["text"],
                                       challenge_type=capture["challenge_type"], browser_outcome=self.outcome)

        def add_cookie(self, raw, url):
            pass

    session = Solving()

    async def solver_session(banner, solver):
        return session

    monkeypatch.setattr(core, "_get_solver_session", solver_session)
    short = (await read(f"{ORIGIN}/search?query=cheerios", timeout=HANDLER_TIMEOUT, solver=object()))["error"]
    assert "too little to clear it" in short and "retry with a timeout of 60" in short
    session.outcome = "refused"  # Akamai refused the browser: its answer, not the timeout's
    refused = (await read(f"{ORIGIN}/search?query=cheerios", timeout=HANDLER_TIMEOUT, solver=object()))["error"]
    assert "akamai challenge" in refused and "browser outcome: refused" in refused and "timeout of 60" not in refused


async def test_solver_is_passed_to_the_banner_session(monkeypatch):
    seen = {}

    async def fake(banner, solver):
        seen["banner"], seen["solver"] = banner, solver
        return FakeSession(page("category_last"))

    monkeypatch.setattr(core, "_get_solver_session", fake)
    solver = object()
    await read(f"{KS}/pl/pop-tartstoaster-pastries/0300200006?page=2", solver=solver)
    assert seen == {"banner": "kingsoopers", "solver": solver}


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (reply("", status=429), "rate limited"),
        (reply("", status=404), "HTTP 404"),
        (reply("", status=301), "redirected"),
    ],
)
async def test_http_errors(monkeypatch, result, expected):
    serve(monkeypatch, result)
    out = await read(f"{ORIGIN}/p/x/0001600027564")
    assert expected in out["error"]


async def test_a_timeout_is_reported(monkeypatch):
    serve(monkeypatch, wafer.WaferTimeout("t", 5.0))
    out = await read(f"{ORIGIN}/p/x/0001600012479")
    assert "no answer within" in out["error"]


async def test_429_holds_the_banner(monkeypatch):
    serve(monkeypatch, wafer.RateLimited(f"{ORIGIN}/p/x/0001600012479", retry_after=30))
    first = await read(f"{ORIGIN}/p/x/0001600012479")
    assert "rate limited" in first["error"]
    out = await read(f"{ORIGIN}/p/x/0001600012479")
    assert "on hold after HTTP 429" in out["error"]


async def test_a_429_wafer_names_a_challenge_is_reported_as_one_not_held_as_a_rate_limit(monkeypatch):
    # a status-only answer: wafer returns (max_rotations=0) a challenge it flagged, whatever its status
    serve(monkeypatch, reply("", status=429, challenge="akamai"))
    out = await read(f"{ORIGIN}/p/x/0001600012479")
    assert "akamai challenge" in out["error"] and "rate limited" not in out["error"]
    assert kroger.BANNERS["kroger"].limiter.remaining_backoff == 0


async def test_consecutive_calls_fit_the_default_timeout(monkeypatch, virtual_clock):
    """Two reads back to back at the default 10 s timeout, with a real 2 s limiter on the banner."""
    real = shipped_limiter(kroger.BANNERS["kroger"].limiter)
    monkeypatch.setitem(kroger.BANNERS, "kroger", dataclasses.replace(kroger.BANNERS["kroger"], limiter=real))
    serve(monkeypatch, page("product_honeynut"))
    start = time.monotonic()
    for _ in range(2):
        assert "content" in await read(HONEYNUT, timeout=HANDLER_TIMEOUT)
    assert time.monotonic() - start == pytest.approx(real.min_interval + real._jitter_max)  # one full slot waited


def test_banner_table():
    extra = [b for k, b in kroger.BANNERS.items() if k not in core.BANNERS]
    assert len(extra) == 14
    assert len({id(b.limiter) for b in kroger.BANNERS.values()}) == len(kroger.BANNERS)
    assert all(b.host.startswith("www.") for b in kroger.BANNERS.values())


async def test_a_replaced_banner_session_is_dropped(monkeypatch):
    made = []

    class Session:
        def __init__(self, **kwargs):
            self.closed = False
            made.append(self)

        async def close(self):
            self.closed = True

    monkeypatch.setattr(core.wafer, "AsyncSession", Session)
    await core._get_solver_session("fredmeyer", object())
    await core._get_solver_session("fredmeyer", object())  # another solver: a new session
    assert len(made) == 2 and core._sessions["fredmeyer"] is made[1] and not made[0].closed


async def test_page_reads_send_no_referer(monkeypatch):
    """Every Kroger read is a page GET: a typed address sends no Referer, where wafer would add the last URL it read
    on the host (live, 2026-12-09: a category page sent the product page read before it).

    The banner reader (``core.find_record`` for Harris Teeter) reads through the banner session the site's own read
    used, whose cookie jar still holds the store cookie that read set: its request is that read's request
    (www.harristeeter.com/p/x/0001600027564, 2026-12-10), answered with that read's recorded page."""
    solver = object()
    session = serve(monkeypatch, page("product_harristeeter"), page("category_fruit"), page("product_harristeeter"))
    await read(f"{HT}/p/x/0001600027564", solver=solver)
    await read(f"{ORIGIN}/pl/fresh-fruit/06111", solver=solver)
    banner = await core.find_record(parse_barcode("016000275645"), "harristeeter", browser_solver=solver)
    assert banner is not None and banner.name == "Cheerios" and banner.source == "harristeeter"
    plain = MagicMock()  # the UPC lookup's own request, www.kroger.com/p/x/0001600012479, as recorded
    plain.return_value.__enter__.return_value.get.return_value = reply(
        (FIXTURES / "kroger_reader_honeynut.html").read_text())
    monkeypatch.setattr(core.wafer, "SyncSession", plain)
    assert await core.find_record(parse_barcode("016000124790"), "kroger") is not None  # plain wafer, one session a read
    sent = [c.kwargs.get("headers") for c in session.get.await_args_list]
    sent.append(plain.return_value.__enter__.return_value.get.call_args.kwargs.get("headers"))
    assert sent == [{"Referer": ""}] * 4
