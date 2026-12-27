"""Dollarama (shop.dollarama.com): URL matching, category / search listings, product pages, the retired
www shop shapes, and the transport's holds and error answers.

Fixtures tests/fixtures/food/dollarama_* are real answers captured with plain wafer, all through store 43129820
(Dollarama, 9000 Boul Perras, Montreal). 2026-12-09: ``page.html`` (the store page's title, the same on its
category, sub-category, search and fr-CA pages), ``category_p1``/``_p2`` and ``search_doritos`` (cut to a few cards,
the site's counts and cursors kept), ``category_chips_last`` and ``pdp_oreo`` (whole); ``page_not_a_store.html`` is
the title the shop answered for store 24918206 (a DoorDash marketplace id, not one of its stores).
2026-12-10: ``category_subunknown`` (sub-category bogus-999), ``category_unknown`` (pantry-9), ``search_nomatch``
(cut to three cards), ``search_peanut_butter``, ``search_doritos_page2`` (read with ``search_doritos``' own cursor)
and ``pdp_doritos_fr`` (whole). A later page is read with the cursor the site gave the page before it
(``P1_CURSOR``, ``SEARCH_CURSOR``); 2026-12-09's Chips page was read with ``P1_CURSOR`` too.
``page_set_cookie.txt`` is the two cookies the pdp call reads, from the 2026-12-09 page's Set-Cookie, their device
and session ids scrubbed. 2026-12-10, round 8: ``page_search_doritoes.html`` (the /search/doritoes page cut to its
<title>), ``search_doritoes_corrected`` (cut to three cards) and ``pdp_halls`` (whole). No fixture was edited.
"""

import json
import time
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
import wafer

from fetchaller import ratelimit
from fetchaller.food import close_all
from fetchaller.food import page as food_page
from fetchaller.food._base import MIN_REQUEST_BUDGET
from fetchaller.food.sites import dollarama
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter
from tests.food_fakes import fast_limiter as _fast

_SHIPPED_LIMITERS = (dollarama.limiter.min_interval, dollarama.www_limiter.min_interval)
FIXTURES = Path(__file__).parent / "fixtures" / "food"
SHOP = "https://shop.dollarama.com"
STORE = f"{SHOP}/convenience/store/43129820"
SNACKS = f"{STORE}/category/snacks-758"
PAGE_HTML = (FIXTURES / "dollarama_page.html").read_text()


def fx(name: str) -> dict:
    return json.loads((FIXTURES / f"dollarama_{name}.json").read_text())


# The cursors the site gave Snacks' first page and "doritos"' first page: the next page is read with them.
P1_CURSOR = quote(fx("category_p1")["data"]["retailStoreCategoryFeed"]["pageInfo"]["cursor"], safe="")
SEARCH_CURSOR = quote(fx("search_doritos")["data"]["retailSearch"]["pageInfo"]["cursor"], safe="")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """No real spacing in tests (the pacing tests install their own limiter)."""
    dollarama.transport.reset(_fast())
    dollarama.www_transport.reset(_fast())
    dollarama._warm_until.clear()
    dollarama._store_names.clear()
    yield
    dollarama.transport.reset(dollarama.limiter)
    dollarama.www_transport.reset(dollarama.www_limiter)
    dollarama._warm_until.clear()
    dollarama._store_names.clear()


def _install(solver, session):
    """One session answers both hosts (shop and www), as the tests' scripted responses expect."""
    dollarama.transport.sessions[solver] = session
    dollarama.www_transport.sessions[solver] = session


def _resp(status=200, text="", data=None, headers=None, challenge_type=None):
    if data is not None:
        text = json.dumps(data)
    return SimpleNamespace(
        status_code=status, text=text, headers=headers or {}, challenge_type=challenge_type,
        json=lambda: json.loads(text),
    )


def _page_cookies() -> dict:
    """The page's own Set-Cookie for the two cookies the pdp call reads (ids scrubbed): what the jar holds after it."""
    jar = SimpleCookie()
    for line in (FIXTURES / "dollarama_page_set_cookie.txt").read_text().splitlines():
        jar.load(line)
    return {name: morsel.value for name, morsel in jar.items()}


class _Session:
    def __init__(self, *responses, cookies=None):
        self.request = AsyncMock(side_effect=list(responses))
        self.cookies = cookies if cookies is not None else _page_cookies()
        self.closed = False

    def get_cookie(self, name, url):
        return self.cookies.get(name)

    def close(self):
        self.closed = True

    def methods(self):
        return [c.args[0] for c in self.request.call_args_list]


async def run(url, session, solver=None, timeout=60):
    _install(solver, session)
    return await dollarama.handle(url, timeout=timeout, browser_solver=solver)


def page():
    return _resp(200, PAGE_HTML)


def gql(name):
    return _resp(200, data=fx(name))


# ------------------------------------------------------------------ URL matching


@pytest.mark.parametrize(
    "url",
    [
        SNACKS,
        f"{STORE}/category/candy-750/sub-category/chocolate-766",
        f"{STORE}/search/doritos",
        f"{STORE}/search/sour%20patch",
        f"{SNACKS}?product_id=1000002009688723",
        f"{STORE}/collection/anything",
        STORE,
        f"{SHOP}/",
        f"{SHOP}/fr-CA/convenience/store/43129820/category/candy-750",
        "https://www.dollarama.com/en-ca/search/?keywords=cheerios",
        "https://www.dollarama.com/en-CA/category/food",
        "https://www.dollarama.com/fr-ca/categorie/epicerie/",
        "https://dollarama.com/en-ca/product/cheerios/123",
    ],
)
def test_served_shapes_match(url):
    assert dollarama.matches(url)


@pytest.mark.parametrize(
    "url",
    [
        f"{SHOP}/graphql/categorySearch",
        f"{SHOP}/store/43129820",
        "https://www.dollarama.com/",
        "https://www.dollarama.com/en-ca/",
        "https://www.dollarama.com/en-ca/store-locator",
        "https://www.dollarama.com/en-ca/gift-cards",
        "https://www.dollarama.com/sitemap.xml",
        "https://shop.example.com/convenience/store/1/category/x",
        "ftp://shop.dollarama.com/convenience/store/1/category/x",
    ],
)
def test_other_urls_do_not_match(url):
    assert not dollarama.matches(url)


def test_parse_url_fields():
    t = dollarama.parse_url(f"{STORE}/category/candy-750/sub-category/dried%20fruit-774?cursor=abc%3D")
    assert (t.kind, t.store, t.category, t.sub, t.cursor) == ("category", "43129820", "candy-750", "dried fruit-774", "abc=")
    t = dollarama.parse_url(f"{STORE}/search/sour%20patch")
    assert (t.kind, t.query) == ("search", "sour patch")
    t = dollarama.parse_url(f"{STORE}/search/doritos?product_id=1000002009688813")
    assert (t.kind, t.item) == ("product", "1000002009688813")


def test_language_prefix_is_accepted_and_kept_in_the_row_links():
    t = dollarama.parse_url(f"{SHOP}/fr-CA/convenience/store/43129820/search/chips")
    assert (t.kind, t.query, t.path) == ("search", "chips", "/fr-CA/convenience/store/43129820/search/chips")


@pytest.mark.parametrize(
    "path", ["/item/1000002009688723/store/43129820", "/convenience/item/1000002009688723/store/43129820"],
)
def test_item_routes_are_not_served_pages_and_are_left_to_the_generic_path(path):
    # the site answered 404 for both shapes (checked 2026-12-07): never render a product for them
    assert dollarama.parse_url(f"{SHOP}{path}") is None
    assert not dollarama.matches(f"{SHOP}{path}")


def test_language_follows_the_url_prefix():
    assert dollarama.parse_url(f"{STORE}/search/a").lang == "en-CA"
    assert dollarama.parse_url(f"{SHOP}/fr-CA/convenience/store/1/search/a").lang == "fr-CA"
    assert dollarama.parse_url(f"{SHOP}/fr/convenience/store/1/search/a").lang == "fr-CA"


async def test_bad_product_id_is_reported():
    result = await dollarama.handle(f"{SNACKS}?product_id=abc", timeout=10)
    assert "must be digits" in result["error"]


@pytest.mark.parametrize("url,needle", [(f"{STORE}/collection/deals", "collection pages are not read"), (STORE, "home page")])
async def test_unserved_shop_urls_are_explicit_errors(url, needle):
    session = _Session()
    result = await run(url, session)
    assert needle in result["error"]
    assert "category" in result["error"]
    session.request.assert_not_called()


def test_registered_and_dispatched():
    food_page.load_sites()
    assert food_page.is_grocery(SNACKS)
    assert food_page.is_grocery("https://www.dollarama.com/en-ca/search/?keywords=x")
    assert not food_page.is_grocery("https://www.dollarama.com/en-ca/gift-cards")


# ------------------------------------------------------------------ category listings


async def test_category_first_page_gets_page_then_rows():
    session = _Session(page(), gql("category_p1"))
    result = await run(SNACKS, session)
    out = result["content"]
    assert session.methods() == ["GET", "POST"]
    post = session.request.call_args_list[1]
    assert post.args[1] == f"{SHOP}/graphql/categorySearch?operation=categorySearch"
    variables = post.kwargs["json"]["variables"]
    assert variables["categoryId"] == "snacks-758" and variables["cursor"] == "" and variables["limit"] == 50
    assert post.kwargs["headers"]["referer"] == SNACKS
    assert "# Snacks" in out
    assert "**Store:** Dollarama (9000 Boul Perras) (store 43129820)" in out
    assert "Showing rows 1-3 of 496" in out
    assert "**Next page:** " + SNACKS + "?cursor=" in out
    assert "Sub-categories:" in out and "sub-category/dried%20fruit-774" in out
    # a UPC the site gives without its leading zero comes back as the 12-digit UPC-A
    assert "| 066721005694 |" in out and "| 757528028268 |" in out
    assert "$3.25" in out and "?product_id=1000002009688723" in out
    assert "at least" not in out  # a category count is real, not a cap


async def test_category_later_page_skips_the_page_get_and_numbers_rows_from_the_cursor():
    first = await run(SNACKS, _Session(page(), gql("category_p1")))
    cursor_url = next(ln for ln in first["content"].splitlines() if ln.startswith("**Next page:**")).split("** ", 1)[1].strip()
    session = _Session(gql("category_p2"))
    result = await run(cursor_url, session)
    assert session.methods() == ["POST"]
    # the first page's next cursor carries offset 50: page 2 of 50, rows 51-53 (the fixture keeps 3 cards)
    assert "Showing rows 51-53 of 496" in result["content"]
    assert "**Page:** 2" in result["content"]
    sent = session.request.call_args.kwargs["json"]["variables"]["cursor"]
    assert sent and sent in dollarama.parse_url(cursor_url).cursor


async def test_sub_category_title_and_variables():
    session = _Session(page(), gql("category_chips_last"))
    result = await run(f"{CHIPS}?cursor={P1_CURSOR}", session)
    variables = session.request.call_args_list[1].kwargs["json"]["variables"]
    assert variables["subCategoryId"] == "chips-765"
    assert result["content"].startswith("# Snacks > Chips")


async def test_unknown_category_is_an_error_not_an_empty_shelf():
    session = _Session(page(), _resp(200, data=fx("category_unknown")))
    result = await run(f"{STORE}/category/pantry-9", session)
    assert "has no category pantry-9" in result["error"]
    assert "content" not in result


async def test_page_that_does_not_name_a_store_is_an_error():
    # 2026-12-09: the shop answered a DoorDash marketplace store id with a generic DoorDash page
    not_a_store = (FIXTURES / "dollarama_page_not_a_store.html").read_text()
    result = await run(f"{SHOP}/convenience/store/24918206/category/snacks-758", _Session(_resp(200, not_a_store)))
    assert "did not name a store" in result["error"]


async def test_page_404_is_an_error():
    result = await run(SNACKS, _Session(_resp(404, "")))
    assert "HTTP 404" in result["error"]


async def test_stale_cookies_warm_again_and_retry_once():
    # a first call warms the session; a later call that skips the page GET meets a refusal
    first = _Session(page(), gql("category_p1"))
    await run(SNACKS, first)
    session = _Session(_resp(500, ""), page(), gql("category_p2"))
    result = await run(f"{SNACKS}?cursor={P1_CURSOR}", session)
    assert session.methods() == ["POST", "GET", "POST"]
    assert "content" in result


async def test_failed_post_on_a_fresh_page_is_not_retried():
    session = _Session(page(), _resp(500, ""))
    result = await run(SNACKS, session)
    assert "answered HTTP 500" in result["error"]
    assert session.methods() == ["GET", "POST"]


# ------------------------------------------------------------------ search listings


async def test_search_rows_cap_and_ranking_notes():
    session = _Session(page(), gql("search_doritos"))
    result = await run(f"{STORE}/search/doritos", session)
    out = result["content"]
    body = session.request.call_args_list[1]
    assert body.args[1] == f"{SHOP}/graphql/convenienceSearchQuery?operation=convenienceSearchQuery"
    assert body.kwargs["json"]["variables"]["input"]["query"] == "doritos"
    assert '# Search: "doritos"' in out
    assert "at least 500 (the site caps its count)" in out
    assert "Search ranks rather than filters" in out
    assert "060410054406" in out  # Doritos Nacho Cheese, UPC padded to 12 digits
    assert "search/doritos?product_id=1000002009688813" in out
    assert "none of the query words in the name or brand" not in out


async def test_a_spell_corrected_search_says_which_word_the_site_searched():
    """Store 43129820, 2026-12-10, /search/doritoes: convenienceSearchQuery answered suggestedSearchKeyword "doritos"
    and Doritos rows (cut to three cards; the search page cut to its <title>)."""
    title = (FIXTURES / "dollarama_page_search_doritoes.html").read_text()
    session = _Session(_resp(200, title), gql("search_doritoes_corrected"))
    out = (await run(f"{STORE}/search/doritoes", session))["content"]
    assert 'The site searched for "doritos" instead of "doritoes".' in out
    assert "most likely matches nothing" not in out and "| 1 | Doritos Nacho Cheese" in out


async def test_search_with_no_match_says_the_rows_are_filler():
    out = (await run(f"{STORE}/search/zzqxjvkw", _Session(page(), gql("search_nomatch"))))["content"]
    assert out.count("none of the query words in the name or brand") >= 3
    assert "most likely matches nothing" in out


# ------------------------------------------------------------------ product pages


def pdp(name="oreo"):
    return _resp(200, data=fx(f"pdp_{name}"))


OREO = f"{SNACKS}?product_id=1000002009688723"


async def test_a_product_page_without_nutrition_shows_no_label():
    """Store 43129820, 2026-12-10, POST unified-gateway/retail/v1/pdp for item 1000002009689809 (Halls cough drops):
    Details, Specifications and Certification sections, no Ingredients or Nutrition. The live read was made on a
    session the store's page had warmed (its title named the store), so it sent no page GET."""
    dollarama._warm_until[None] = time.monotonic() + 100
    dollarama._store_names["43129820"] = "Dollarama (9000 Boul Perras)"
    session = _Session(_resp(200, data=fx("pdp_halls")))
    out = (await run(f"{STORE}/search/halls?product_id=1000002009689809", session))["content"]
    assert session.methods() == ["POST"]
    assert "Dollarama gives no ingredients or Nutrition Facts for this item." in out
    assert "## Label" not in out and "**Calories:**" not in out
    assert "- **UPC:** 057700016176" in out and "- **Price:** $2.00 (CAD)" in out


async def test_the_root_is_a_store_chooser_asked_once_and_never_followed():
    # status only: the root answers a 307 to a store picked from the caller's location, and no such store is kept here
    session = _Session(_resp(307, ""))
    result = await run(f"{SHOP}/", session)
    assert "is a store chooser, not a product list" in result["error"] and "category/snacks-758" in result["error"]
    assert session.methods() == ["GET"]


async def test_product_full_label():
    session = _Session(page(), pdp())
    result = await run(OREO, session)
    out = result["content"]
    post = session.request.call_args_list[1]
    assert post.args[1] == f"{SHOP}/unified-gateway/retail/v1/pdp"
    assert post.kwargs["json"]["request_fields"] == {
        "_type": "store_request_fields", "store_id": "43129820", "item_id": "1000002009688723",
        "aggregate_store_ids": [], "should_enable_navigate_to_store": False,
    }
    assert json.loads(post.kwargs["headers"]["dd-ids"]) == {"dd_device_id": "dx_scrubbed", "dd_session_id": "sx_scrubbed"}
    assert out.startswith("# Mr. Christie's 270g Oreo Cookies (270 g)")
    for expected in ("- **Brand:** Oreo", "- **Size:** 270 g", "- **UPC:** 066721005694", "- **Price:** $3.25 (CAD)",
                     "**Store:** Dollarama (9000 Boul Perras) (store 43129820)", "Many in stock",
                     "Per 3 cookies (34g)", "| Fat | 7 g | 9% |", "| Added sugars | 12 g | 24% |",
                     "Label complete:** yes", "unsweetened chocolate, artificial flavour", "own disclaimer"):
        assert expected in out


async def test_product_dietary_tags_fill_allergens():
    out = (await run(OREO, _Session(page(), pdp())))["content"]
    assert "**Allergens:** Contains Wheat, Contains Soy" in out
    assert "## Dietary Tags" in out


async def test_product_dd_ids_are_left_off_when_the_cookies_are_missing():
    session = _Session(page(), pdp(), cookies={})
    await run(OREO, session)
    assert "dd-ids" not in session.request.call_args_list[1].kwargs["headers"]


async def test_a_403_on_the_pdp_after_a_fresh_rewarm_goes_to_the_solver():
    solver = object()
    _install(None, _Session(page(), gql("category_p1")))
    await dollarama.handle(SNACKS, timeout=60, browser_solver=solver)  # warm: cookies now trusted
    plain = _Session(_resp(403, ""), page(), _resp(403, ""))
    solved = _Session(pdp())
    _install(None, plain)
    _install(solver, solved)
    result = await dollarama.handle(OREO, timeout=60, browser_solver=solver)
    assert plain.methods() == ["POST", "GET", "POST"]
    assert solved.methods() == ["POST"] and "content" in result


async def test_product_miss_is_an_error():
    # status only: the reader never reads a 404's body
    result = await run(OREO, _Session(page(), _resp(404, "")))
    assert "has no item 1000002009688723" in result["error"]


async def test_product_warms_on_its_own_page():
    session = _Session(page(), pdp())
    result = await run(f"{STORE}/search/oreo?product_id=1000002009688723", session)
    assert session.request.call_args_list[0].args[1] == f"{STORE}/search/oreo"
    assert "Oreo" in result["content"]


# ------------------------------------------------------------------ helpers


def test_offset_decodes_the_cursor_or_none():
    assert dollarama._offset(fx("category_p1")["data"]["retailStoreCategoryFeed"]["pageInfo"]["cursor"]) == 50
    assert dollarama._offset("###") is None
    assert dollarama._offset("") is None


# ------------------------------------------------------------------ www (retired shop pages)


WWW = "https://www.dollarama.com/en-ca/search/?keywords=cheerios"


async def test_www_404_is_an_error():
    result = await run("https://www.dollarama.com/en-CA/category/food", _Session(_resp(404, "")))
    assert "answers HTTP 404" in result["error"]
    assert "shop.dollarama.com" in result["error"]


async def test_www_200_that_is_not_a_redirect_goes_to_fetch_as_it_was_read():
    page = _resp(200, "")
    assert await run(WWW, _Session(page)) == {"page": page}


async def test_www_5xx_is_an_error():
    assert "HTTP 503" in (await run(WWW, _Session(_resp(503, ""))))["error"]


# ------------------------------------------------------------------ transport


@pytest.mark.parametrize(
    "exc,needle",
    [
        (wafer.WaferTimeout("https://www.dollarama.com/", 20), "no answer within 20s"),
        (wafer.WaferError("x"), "failed: WaferError"),
    ],
)
async def test_wafer_errors_are_reported(exc, needle):
    result = await run(WWW, _Session(exc))
    assert needle in result["error"]


async def test_raised_rate_limit_holds_the_host():
    session = _Session(wafer.RateLimited("https://www.dollarama.com/", 30))
    result = await run(WWW, session)
    assert "rate limited (HTTP 429); not asking again for 30s" in result["error"]
    again = await run(WWW, _Session())
    assert "on hold after HTTP 429" in again["error"]


async def test_returned_429_holds_the_host():
    result = await run(SNACKS, _Session(_resp(429, "")))
    assert "not asking again for 60s" in result["error"]
    again = await run(SNACKS, _Session())
    assert "on hold" in again["error"]


async def test_challenge_without_a_solver_is_an_error():
    session = _Session(wafer.ChallengeDetected("cloudflare", "https://shop.dollarama.com/", 403))
    result = await run(SNACKS, session)
    assert "answered with cloudflare challenge" in result["error"]
    assert "solver did not clear" not in result["error"]


async def test_challenge_retries_once_through_the_solver_session():
    solver = object()
    plain = _Session(wafer.ChallengeDetected("cloudflare", "https://shop.dollarama.com/", 403))
    solved = _Session(page(), gql("category_p1"))
    _install(None, plain)
    _install(solver, solved)
    result = await dollarama.handle(SNACKS, timeout=60, browser_solver=solver)
    assert "content" in result
    assert plain.request.await_count == 1 and solved.request.await_count == 2


async def test_challenge_that_survives_the_solver_is_an_error():
    solver = object()
    err = wafer.ChallengeDetected("cloudflare", "https://shop.dollarama.com/", 403)
    _install(None, _Session(err))
    _install(solver, _Session(err))
    result = await dollarama.handle(SNACKS, timeout=60, browser_solver=solver)
    assert "that the browser solver did not clear" in result["error"]


async def test_a_returned_403_counts_as_a_refusal():
    result = await run(SNACKS, _Session(_resp(403, "")))
    assert "answered with an HTTP 403 challenge" in result["error"]


async def test_limiter_wait_that_cannot_fit_the_timeout_fails_at_once(virtual_clock):
    shipped = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
    dollarama.transport.reset(shipped)
    shipped._last_time = time.monotonic()
    session = _Session()
    started = time.monotonic()
    result = await run(SNACKS, session, timeout=2.5)
    assert time.monotonic() - started < 1.0
    assert "allows one request every 2s" in result["error"]
    session.request.assert_not_called()


def test_the_shipped_spacing_is_two_seconds_and_a_cold_read_fits_the_default_timeout():
    # captured at import, before the autouse fixture swaps in zero-spacing limiters
    assert _SHIPPED_LIMITERS == (2.0, 2.0)
    # a cold category read is a page GET then a POST, two paced slots: the worst wait, and the request budget after
    # it, must fit what fetch's default 10 s hands the handler
    shipped = shipped_limiter(dollarama.limiter)  # its jitter fixed at the most it adds
    assert 2 * (shipped.min_interval + shipped._jitter_max) + MIN_REQUEST_BUDGET <= HANDLER_TIMEOUT


async def test_close_all_closes_and_forgets():
    session = _Session()
    _install(None, session)
    dollarama._warm_until[None] = time.monotonic() + 100
    await close_all()
    assert not session.closed and not dollarama.transport.sessions and not dollarama._warm_until


# ------------------------------------------------------------------ review fixes (2026-12-07 live captures)


CHIPS = f"{SNACKS}/sub-category/chips-765"


async def test_last_cursor_page_total_is_the_rows_walked_not_the_sites_page_count():
    # live 2026-12-09: the last Chips page (offset 50) said totalItemCount 21 (21 rows), no next page
    out = (await run(f"{CHIPS}?cursor={P1_CURSOR}", _Session(page(), gql("category_chips_last"))))["content"]
    assert "Showing rows 51-71 of 71." in out
    assert "of 21" not in out
    assert "covers only its own rows" in out
    assert "**Last page:**" in out


async def test_middle_cursor_page_keeps_the_sites_total():
    out = (await run(f"{SNACKS}?cursor={P1_CURSOR}", _Session(page(), gql("category_p2"))))["content"]
    assert "Showing rows 51-53 of 496" in out
    assert "covers only" not in out


async def test_unknown_sub_category_names_it_and_lists_the_real_ones():
    result = await run(f"{SNACKS}/sub-category/bogus-999", _Session(page(), gql("category_subunknown")))
    assert "no sub-category bogus-999" in result["error"]
    assert "chips-765" in result["error"] and "lists no products" not in result["error"]


async def test_real_sub_category_is_not_rejected():
    out = await run(f"{CHIPS}?cursor={P1_CURSOR}", _Session(page(), gql("category_chips_last")))
    assert "content" in out


async def test_search_with_few_matches_reports_the_real_count_without_the_cap_claim():
    out = (await run(f"{STORE}/search/peanut%20butter", _Session(page(), gql("search_peanut_butter"))))["content"]
    assert "Showing rows 1-16 of 16." in out
    assert "cap" not in out and "every query reports" not in out
    assert "Search ranks rather than filters" in out


async def test_a_later_search_page_of_filler_does_not_claim_the_query_matches_nothing():
    # live 2026-12-09/10: "doritos" page 1 lists twelve Doritos; page 2 (offset 30) names none of the words
    url = f"{STORE}/search/doritos?cursor={SEARCH_CURSOR}"
    out = (await run(url, _Session(page(), gql("search_doritos_page2"))))["content"]
    assert out.count("none of the query words in the name or brand") >= 3
    assert "most likely matches nothing" not in out
    assert "past the matches" in out
    assert "Showing rows 31-60" in out


async def test_walking_the_whole_search_flags_only_the_first_page_as_matching_nothing():
    first = (await run(f"{STORE}/search/zzqxjvkw", _Session(page(), gql("search_nomatch"))))["content"]
    assert "most likely matches nothing" in first


async def test_french_url_sends_french_and_says_what_the_answer_lacks():
    session = _Session(page(), _resp(200, data=fx("pdp_doritos_fr")))
    url = f"{SHOP}/fr-CA/convenience/store/43129820/search/doritos?product_id=1000002009688813"
    result = await run(url, session)
    out = result["content"]
    assert session.request.call_args_list[1].kwargs["headers"]["accept-language"] == "fr-CA"
    assert "## Description" in out and "nacho cheese seasoning" in out
    assert "fr-CA answer, which carries no Ingredients or Nutrition sections" in out
    assert f"{SHOP}/convenience/store/43129820/search/doritos?product_id=1000002009688813" in out


async def test_english_url_still_sends_english():
    session = _Session(page(), pdp())
    await run(OREO, session)
    assert session.request.call_args_list[1].kwargs["headers"]["accept-language"] == "en-CA"


async def test_listing_post_carries_the_urls_language():
    # the fr-CA page's title is the store's (2026-12-10); the POST is answered by status only, never English rows
    session = _Session(page(), _resp(500, ""))
    await run(f"{SHOP}/fr-CA/convenience/store/43129820/search/doritos", session)
    assert session.request.call_args_list[1].kwargs["headers"]["accept-language"] == "fr-CA"


@pytest.mark.parametrize("status", [401, 403, 500])
async def test_stale_cookies_on_a_product_warm_again_and_retry_once(status):
    await run(OREO, _Session(page(), pdp()))  # warm
    session = _Session(_resp(status, ""), page(), pdp())
    result = await run(OREO, session)
    assert session.methods() == ["POST", "GET", "POST"]
    assert "content" in result


async def test_a_403_on_a_listing_post_with_stale_cookies_warms_again():
    await run(SNACKS, _Session(page(), gql("category_p1")))
    session = _Session(_resp(403, ""), page(), gql("category_p2"))
    result = await run(f"{SNACKS}?cursor={P1_CURSOR}", session)
    assert session.methods() == ["POST", "GET", "POST"]
    assert "content" in result


async def test_a_403_right_after_a_fresh_warm_is_still_a_refusal():
    session = _Session(page(), _resp(403, ""))
    result = await run(SNACKS, session)
    assert "answered with an HTTP 403 challenge" in result["error"]


async def test_a_403_that_names_a_challenge_is_never_taken_as_stale():
    await run(SNACKS, _Session(page(), gql("category_p1")))
    session = _Session(_resp(403, "", challenge_type="akamai"))
    result = await run(SNACKS + "?cursor=abc", session)
    assert session.methods() == ["POST"]
    assert "answered with akamai challenge" in result["error"]


async def test_solver_stays_in_use_after_it_cleared_a_challenge():
    solver = object()
    plain = _Session(wafer.ChallengeDetected("cloudflare", "https://shop.dollarama.com/", 403))
    solved = _Session(page(), gql("category_p1"), gql("category_p2"))
    _install(None, plain)
    _install(solver, solved)
    assert "content" in await dollarama.handle(SNACKS, timeout=60, browser_solver=solver)
    assert "content" in await dollarama.handle(f"{SNACKS}?cursor={P1_CURSOR}", timeout=60, browser_solver=solver)
    assert plain.request.await_count == 1  # the second read never went back to the plain session
    assert solved.request.await_count == 3
