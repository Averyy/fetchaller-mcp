"""Ahold Delhaize banners read by `fetch`: product, search and category pages (offline, recorded API answers).

Every fixture is a banner's own answer to the request the test makes, served for that banner: home page
(``ahold_<banner>_home.html``, cut to the page's own DataDome tag block and its guest config statement with that
script's own tags) and profile (each banner's own default service location for the shared guest, the same for every
visitor), then the API calls. Stop & Shop's site_* answers were captured 2026-12-07 (product, "chereos", category
cut to five rows), 2026-12-09 ("cheerios", whole) and 2026-12-10; Food Lion's search and products 2026-12-10 (garlic
2026-12-06, every value it keeps the same in Food Lion's answer of 2026-12-10); Giant Food's 2026-12-09 and
2026-12-10 (whole answers). site_product_illy and site_search_illy are Stop & Shop's whole answers of 2026-12-10 for
product 401442 and the search "illy"; giantfood_product_01179 is Giant Food's whole answer of 2026-12-10 for
products/info/.../01179.
"""

import dataclasses
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
import wafer

from fetchaller.food import ahold as core
from fetchaller.food import page as food_page
from fetchaller.food.sites import ahold as site
from fetchaller.ratelimit import DomainRateLimiter
from tests.conftest import HANDLER_TIMEOUT, shipped_limiter

FIXTURES = Path(__file__).parent / "fixtures" / "food"
SOLVER = object()
SS = "https://stopandshop.com"
FL = "https://foodlion.com"
GF = "https://giantfood.com"


def fx(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def reply(text: str = "", status: int = 200):
    return wafer.WaferResponse(status_code=status, headers={}, url=f"{SS}/", text=text)


def jreply(data: dict):
    return reply(json.dumps(data))


def answer(name: str):
    return lambda url: jreply(fx(name))


BANNER_OF = {"stopandshop.com": "stopandshop", "foodlion.com": "foodlion", "giantfood.com": "giantfood"}


class Net:
    """A fake wafer session: each banner's own recorded home page and profile; API calls are routed by a callable."""

    def __init__(self, api):
        self.api = api
        self.calls: list[str] = []
        self.referers: dict[str, str | None] = {}

    async def get(self, url, **kwargs):
        self.calls.append(url)
        self.referers[url] = (kwargs.get("headers") or {}).get("Referer")
        banner = BANNER_OF[urlsplit(url).hostname.removeprefix("www.")]
        if urlsplit(url).path == "/":
            return reply((FIXTURES / f"ahold_{banner}_home.html").read_text())
        if "/profile" in url:
            return jreply(fx(f"ahold_{banner}_profile"))
        return self.api(url)

    @property
    def api_calls(self) -> list[str]:
        return [c for c in self.calls if "/api/v5.0/" in c]


def clear():
    core._sessions.clear()
    core._session_solvers.clear()
    core._session_cache_dirs.clear()
    core._session_ready.clear()
    core._ready_gen.clear()
    core._ready_locks.clear()
    core._service_locations.clear()
    core._service_info.clear()
    core._user_ids.clear()


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    clear()
    for banner in core.BANNERS.values():
        monkeypatch.setattr(banner.limiter, "_backoff_until", 0.0)
    yield
    clear()


def install(monkeypatch, api) -> Net:
    net = Net(api)
    monkeypatch.setattr(wafer, "AsyncSession", MagicMock(return_value=SimpleNamespace(get=net.get)))
    return net


async def fetch(url: str, **kwargs):
    kwargs.setdefault("timeout", 30)
    kwargs.setdefault("browser_solver", SOLVER)
    return await food_page.get_grocery(url, **kwargs)


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


def rows(md: str) -> list[str]:
    return [line for line in md.splitlines() if line.startswith("| ") and line[2:3].isdigit()]


# ---------------------------------------------------------------- matching


@pytest.mark.parametrize(
    "url,kind",
    [
        ("https://stopandshop.com/product/cheerios-gluten-free/1179", "product"),
        ("https://www.stopandshop.com/product/1179", "product"),
        ("https://giantfood.com/product-search/oat%20milk", "search"),
        ("https://foodlion.com/browse-aisles/categories/1/categories/531-cereal", "category"),
        ("https://hannaford.com/browse-aisles/categories/1/categories/530-breakfast/531-cereal", "category"),
        ("https://giantfoodstores.com/product/1179", "product"),
        ("https://giantfoodstores.com/savings/weekly-ad", "unserved"),
        ("https://hannaford.com/browse-aisles/categories/1", "unserved"),
        ("https://foodlion.com/browse-aisles/categories/1/some-cms-page", "unserved"),
        ("https://giantfood.com/product-groups/123", "unserved"),
    ],
)
def test_matches_the_served_page_types(url, kind):
    assert food_page.is_grocery(url)
    assert site.parse_url(url).kind == kind


@pytest.mark.parametrize(
    "url",
    [
        "https://stopandshop.com/",
        "https://stopandshop.com/sitemap.xml",
        "https://stopandshop.com/store-locator",
        "https://stopandshop.com/help/topic/contact-us",
        "https://example.com/product/1179",
        "ftp://stopandshop.com/product/1179",
    ],
)
def test_other_urls_fall_through(url):
    assert site.parse_url(url) is None


def test_every_banner_host_is_served():
    assert set(site._HOSTS.values()) == {"stopandshop", "giantfood", "foodlion", "hannaford", "giantco"}
    assert core.BANNERS["giantco"].default_service_location == "50000262"


async def test_fall_through_returns_none():
    assert await fetch("https://stopandshop.com/store-locator") is None


def test_url_fields():
    t = site.parse_url("https://foodlion.com/product-search/oat%20milk?start=40&sort=price+asc&filter=brands:5")
    assert (t.keywords, t.start, t.sort, t.filter) == ("oat milk", "40", "price asc", "brands:5")
    cat = site.parse_url("https://foodlion.com/browse-aisles/categories/1/categories/530-breakfast/531-cereal")
    assert cat.cat_id == "531"


# ---------------------------------------------------------------- errors before any read


async def test_no_solver_names_datadome_and_the_solver(monkeypatch):
    net = install(monkeypatch, lambda url: pytest.fail("no request without a solver"))
    out = await fetch(f"{SS}/product/1179", browser_solver=None)
    assert "DataDome" in out["error"] and "solver" in out["error"]
    assert net.calls == []


@pytest.mark.parametrize(
    "url",
    ["https://giantfood.com/savings/weekly-ad", "https://giantfood.com/article-search/yogurt",
     "https://giantfood.com/browse-aisles/categories/1"],
)
async def test_unserved_pages_are_errors_not_app_shells(monkeypatch, url):
    net = install(monkeypatch, lambda u: pytest.fail("nothing is read"))
    out = await fetch(url)
    assert "is not read" in out["error"] and "app shell" in out["error"]
    assert net.calls == []


async def test_bad_product_url_is_an_error(monkeypatch):
    install(monkeypatch, lambda u: pytest.fail("nothing is read"))
    out = await fetch(f"{GF}/product/abc")
    assert "numeric product id" in out["error"]


@pytest.mark.parametrize(
    "tail,message",
    [
        ("?sort=bogus+asc", "ignores a sort it does not know"),
        ("?filter=categories:5", "is not read"),
        ("?start=abc", "not an offset"),
        ("?start=-1", "not an offset"),
    ],
)
async def test_unverified_parameters_are_errors_not_silently_ignored(monkeypatch, tail, message):
    net = install(monkeypatch, lambda u: pytest.fail("no listing read"))
    out = await fetch(f"{SS}/product-search/yogurt" + tail)
    assert message in out["error"]
    assert net.api_calls == []


async def test_search_without_keywords(monkeypatch):
    install(monkeypatch, lambda u: pytest.fail("no listing read"))
    out = await fetch(f"{SS}/product-search/")
    assert "carry the query in the path" in out["error"]


# ---------------------------------------------------------------- product


async def test_product_page_has_price_store_upc_and_the_label(monkeypatch):
    net = install(monkeypatch, answer("ahold_site_product_cheerios"))
    out = await fetch(f"{SS}/product/cheerios-gluten-free-honey-nut-whole-grain-oat-cereal/1179")
    md = out["content"]
    assert out["site"] == "ahold"
    assert md.startswith("# Cheerios Gluten Free Honey Nut Whole Grain Oat Cereal")
    assert "- **UPC:** 016000124790" in md
    assert "- **Brand:** Cheerios" in md and "- **Size:** 10.8 OZ BOX" in md
    assert "- **Price:** $1.99 (USD)" in md and "- **Was:** $4.99" in md
    assert "- **Unit price:** $0.18 / OZ" in md
    # the store the price is for is named, from the profile: Stop & Shop's own default for every visitor
    assert "Stop & Shop service location 50000014 (store 2515, Mahopac, NY 10541)" in md
    assert "On sale" in md and "Coupon: Save $1.00" in md and "until 2027-01-14 (America/New_York)" in md
    assert "Whole Grain Oats, Sugar, Corn Starch" in md
    assert "**Allergens:** Contains almond ingredients." in md
    assert "| Sodium | 210 mg | 9% |" in md and "| Protein | 3 g | - |" in md
    assert "Breakfast (https://stopandshop.com/browse-aisles/categories/1/categories/530-breakfast)" in md
    assert "Family Favorites Cereal" in md
    assert "Manufacturer:** General Mills Sales, Inc." in md
    assert "## Description" in md and "Sweetened whole grain oat cereal" in md
    assert "gives 1600012479 without its check digit; completed as UPC-A 016000124790" in md
    assert "left out" not in md
    # the info call asked for the label
    info = [c for c in net.api_calls if "/products/info/" in c]
    assert len(info) == 1 and "/50000014/1179?" in info[0]
    assert query(info[0])["nutrition"] == "true" and query(info[0])["extendedInfo"] == "true"


async def test_the_store_brand_placeholder_is_shown_as_no_brand_named(monkeypatch):
    # giantfood.com, 2026-12-09: a private-label item's brand field is "Our Brand"; the site names no brand, so none
    # is made up (its name opening with "Giant" is not a brand field)
    install(monkeypatch, answer("ahold_site_product_giant_yogurt"))
    md = (await fetch(f"{GF}/product/392625"))["content"]
    assert "- **Brand:** - (Giant Food's own store brand; the site names no brand)\n" in md
    assert "Brand on the label" not in md


def test_a_store_brand_placeholder_is_no_brand_in_the_record():
    # giantfood.com, 2026-12-09 (recorded): a product database stores the record's brand, so the placeholder is
    # no brand there and the reason is a note, never the sentence the page prints in its Brand line.
    product = fx("ahold_site_product_giant_yogurt")["response"]["products"][0]
    record = core.record_from_product(product, None, "giantfood", require_upc=False)
    assert record.brand is None
    assert any('"Our Brand"' in note and "Giant Food's own store brand" in note for note in record.notes)


async def test_product_without_a_label_says_so(monkeypatch):
    install(monkeypatch, answer("ahold_foodlion_garlic_no_label"))
    md = (await fetch(f"{FL}/product/308912"))["content"]
    assert "Spice World Fresh Garlic Bulbs" in md
    assert "**Price:** $1.89 (USD)" in md and "Was:" not in md  # equal prices are not a sale
    assert "Food Lion service location 50002071 (store 2246, South Boston, VA 24592)" in md
    assert "gives no Nutrition Facts for this item" in md


async def test_a_produce_plu_keeps_the_page_and_is_said_once(monkeypatch):
    install(monkeypatch, answer("ahold_foodlion_product_plantains"))
    md = (await fetch(f"{FL}/product/217697"))["content"]
    assert md.startswith("# Green Plantains") and "- **UPC:**" not in md
    assert "The site's code 4235 is a produce PLU, not a UPC." in md and md.count("PLU") == 1


async def test_a_store_assigned_code_is_not_a_upc_and_a_weighed_item_says_so(monkeypatch):
    install(monkeypatch, answer("ahold_foodlion_product_bananas"))
    md = (await fetch(f"{FL}/product/340212"))["content"]
    assert md.startswith("# Yellow Bananas") and "- **UPC:**" not in md
    assert "The site's code 20401100000 is assigned by the store" in md
    assert "Sold by weight: the final cost depends on the weight" in md


async def test_a_sale_and_a_coupon_that_is_not_in_the_price(monkeypatch):
    install(monkeypatch, answer("ahold_foodlion_product_peppers"))
    md = (await fetch(f"{FL}/product/160542"))["content"]
    assert "- **Price:** $2.49 (USD)" in md and "- **Was:** $3.18" in md and "On sale" in md
    assert ("Coupon: Buy 2 Get 1 Free - Choose from qualifying items, until 2026-12-22 (America/New_York) "
            "(not in the price)") in md


async def test_a_12_digit_stem_is_completed_on_the_page_and_in_the_rows(monkeypatch):
    # Stop & Shop, 2026-12-10 (stopandshop.com/product/401442 and /product-search/illy): illy's capsules carry upc
    # 800375315855, an imported EAN-13 without its leading zeros and check digit, never a 12-digit UPC-A
    install(monkeypatch, answer("ahold_site_product_illy"))
    md = (await fetch(f"{SS}/product/401442"))["content"]
    assert "- **UPC:** 8003753158556" in md and "completed as EAN-13 8003753158556" in md
    clear()
    install(monkeypatch, answer("ahold_site_search_illy"))
    md = (await fetch(f"{SS}/product-search/illy"))["content"]
    assert "| 8003753158556 |" in md and "| 800375315855 |" not in md


async def test_a_product_id_with_leading_zeros_is_the_same_product(monkeypatch):
    # giantfood.com/product/01179, 2026-12-10: products/info/.../01179 answered with prodId 1179, the product the URL
    # names, and the page was refused as an answer for another product
    install(monkeypatch, answer("ahold_giantfood_product_01179"))
    md = (await fetch(f"{GF}/product/01179"))["content"]
    assert md.startswith("# Cheerios Gluten Free Honey Nut Whole Grain Oat Cereal") and "- **UPC:** 016000124790" in md


async def test_unknown_product_is_a_miss(monkeypatch):
    install(monkeypatch, answer("ahold_site_product_missing"))
    out = await fetch(f"{SS}/product/99999999")
    assert "has no product 99999999" in out["error"] and "service location 50000014" in out["error"]


# ---------------------------------------------------------------- search


async def test_search_lists_every_row_with_store_price_and_upc(monkeypatch):
    # Stop & Shop's whole answer to this request (2026-12-09): 31 rows, one 40-row page
    net = install(monkeypatch, answer("ahold_site_search_cheerios"))
    md = (await fetch(f"{SS}/product-search/cheerios"))["content"]
    assert md.startswith('# Stop & Shop search: "cheerios"')
    assert "service location 50000014 (store 2515, Mahopac, NY 10541)" in md
    assert "Showing rows 1-31 of 31." in md and len(rows(md)) == 31
    assert "| 016000124790 |" in md and "https://stopandshop.com/product/1179" in md
    assert "| $1.99 | $4.99 | $0.18 / OZ |" in md
    # rows without the query word are flagged: the search ranks, it does not filter
    flagged = [r for r in rows(md) if "none of the query words" in r]
    assert len(flagged) == 4 and all("| Nature's Promise " in r or "| Stop & Shop " in r for r in flagged)
    assert "ranks rather than filters" in md
    assert "**Last page:**" in md and "**Next page:**" not in md
    call = query(net.api_calls[0])
    assert call["keywords"] == "cheerios" and call["start"] == "0" and call["sort"] == "bestMatch asc"
    assert net.api_calls[0].startswith("https://stopandshop.com/api/v5.0/products/2/50000014?")


async def test_listing_rows_say_what_the_sites_codes_are(monkeypatch):
    install(monkeypatch, answer("ahold_foodlion_search_bananas"))
    md = (await fetch(f"{FL}/product-search/bananas"))["content"]
    bananas = next(r for r in rows(md) if "| Yellow Bananas |" in r)
    plantains = next(r for r in rows(md) if "| Green Plantains |" in r)
    assert "| - | Available |" in bananas and "20401100000 is assigned by the store" in bananas
    assert "Sold by weight" in bananas
    assert "| - | Available |" in plantains and "The site's code 4235 is a produce PLU" in plantains


async def test_search_next_page_keeps_the_sort(monkeypatch):
    install(monkeypatch, answer("ahold_site_search_cereal_price_desc"))
    md = (await fetch(f"{SS}/product-search/cereal?sort=price+desc"))["content"]
    assert "Sorted by 'price desc'." in md and "Showing rows 1-40 of 518." in md
    nxt = [line for line in md.splitlines() if line.startswith("**Next page:**")][0]
    assert query(nxt.removeprefix("**Next page:** ")) == {"sort": "price desc", "start": "40"}


async def test_a_filtered_search_says_so(monkeypatch):
    # Giant Food's whole answer to this request (2026-12-10): 28 Cheerios rows, dearest first
    net = install(monkeypatch, answer("ahold_giantfood_search_cheerios_filtered"))
    md = (await fetch(f"{GF}/product-search/cheerios?sort=price+desc&filter=brands:3951"))["content"]
    assert "Sorted by 'price desc'." in md and "Filtered to 'brands:3951'." in md
    assert query(net.api_calls[0])["filter"] == "brands:3951" and query(net.api_calls[0])["sort"] == "price desc"


async def test_search_with_no_match_is_an_empty_result_not_an_error(monkeypatch):
    install(monkeypatch, answer("ahold_site_search_empty"))
    md = (await fetch(f"{SS}/product-search/zzqxjv"))["content"]
    assert "0 rows on this page of 0 total" in md
    assert "holds no product matching this query" in md


async def test_empty_search_reads_the_sites_own_suggestion(monkeypatch):
    def api(url):
        return jreply(fx("ahold_site_search_suggest") if query(url)["keywords"] == "chereos" else fx("ahold_site_search_cheerios"))

    net = install(monkeypatch, api)
    md = (await fetch(f"{SS}/product-search/chereos"))["content"]
    assert [query(c)["keywords"] for c in net.api_calls] == ["chereos", "cheerios"]
    assert md.startswith('# Stop & Shop search: "cheerios"')
    assert "found nothing for 'chereos' and suggested 'cheerios'" in md


def test_the_next_page_of_a_suggested_search_is_the_suggestion_s():
    # the site corrects only an empty first page: a misspelling asked at an offset is never corrected, so the
    # next-page link carries the suggestion (the recorded suggestion fits one page, so this is the link alone)
    nxt = site._paging_url(f"{SS}/product-search/chereos?sort=price%20asc", 40, keywords="cheerios")
    assert nxt == f"{SS}/product-search/cheerios?sort=price%20asc&start=40"


async def test_search_204_past_the_end_is_an_error(monkeypatch):
    # Stop & Shop answered start=10000 of "cereal" with HTTP 204 and no body (2026-12-10)
    install(monkeypatch, lambda url: reply("", 204))
    out = await fetch(f"{SS}/product-search/cereal?start=10000")
    assert "no rows at offset 10000" in out["error"] and "204" in out["error"]


async def test_search_offset_past_the_end_with_200_is_an_error(monkeypatch):
    install(monkeypatch, answer("ahold_site_search_past_end"))
    out = await fetch(f"{SS}/product-search/cheerios?start=40")
    assert "no rows at offset 40" in out["error"] and "a count of 31" in out["error"]


# ---------------------------------------------------------------- category


async def test_category_lists_rows_and_pages(monkeypatch):
    net = install(monkeypatch, answer("ahold_site_category_cereal"))
    md = (await fetch(f"{SS}/browse-aisles/categories/1/categories/530-breakfast/531-cereal"))["content"]
    assert md.startswith("# Stop & Shop: Cereal")
    assert "Showing rows 1-5 of 263." in md
    assert "**Next page:** https://stopandshop.com/browse-aisles/categories/1/categories/530-breakfast/531-cereal?start=40" in md
    assert "include the category's subcategories" in md
    call = query(net.api_calls[0])
    assert call["catTreeId"] == "531" and "keywords" not in call  # the last id in the path
    assert net.api_calls[0].startswith("https://stopandshop.com/api/v5.0/products/2/50000014?")


async def test_category_offset_page(monkeypatch):
    # Giant Food's whole answer to this request (2026-12-10)
    net = install(monkeypatch, answer("ahold_giantfood_category_cereal_start100"))
    md = (await fetch(f"{GF}/browse-aisles/categories/1/categories/531-cereal?start=100"))["content"]
    assert query(net.api_calls[0])["start"] == "100"
    assert "Showing rows 101-140 of 300" in md
    assert "no page number" in md  # offset 100 is not a multiple of the 40-row page


async def test_unknown_category_is_an_error_not_an_empty_shelf(monkeypatch):
    install(monkeypatch, answer("ahold_site_category_unknown"))
    out = await fetch(f"{SS}/browse-aisles/categories/1/categories/99999999-nothing")
    assert "no category with tree id 99999999" in out["error"]


async def test_offset_past_the_end_with_200_is_an_error(monkeypatch):
    install(monkeypatch, answer("ahold_site_category_past_end"))
    out = await fetch(f"{SS}/browse-aisles/categories/1/categories/531-cereal?start=400")
    assert "no rows at offset 400" in out["error"] and "past the end" in out["error"]


async def test_a_filter_that_empties_a_category_is_an_error_naming_the_filter(monkeypatch):
    install(monkeypatch, answer("ahold_site_category_filter_empty"))
    out = await fetch(f"{SS}/browse-aisles/categories/1/categories/530-breakfast/531-cereal?filter=brands:999")
    assert "filter matched nothing" in out["error"] and "brands:999" in out["error"]
    assert "no category with tree id" not in out["error"]


# ---------------------------------------------------------------- DataDome, limits and deadlines


async def test_unsolved_datadome_is_reported_with_its_name(monkeypatch):
    class RefusingNet(Net):
        async def get(self, url, **kwargs):
            raise wafer.ChallengeDetected("datadome", url, 403, browser_outcome="refused")

    net = RefusingNet(lambda url: None)
    monkeypatch.setattr(wafer, "AsyncSession", MagicMock(return_value=SimpleNamespace(get=net.get)))
    out = await fetch(f"{SS}/product/1179")
    assert "datadome" in out["error"].lower() and "refused" in out["error"]


async def test_session_rejection_rewarms_once(monkeypatch):
    seen = {"n": 0}

    def api(url):
        seen["n"] += 1
        return reply("", 403) if seen["n"] == 1 else jreply(fx("ahold_site_product_cheerios"))

    net = install(monkeypatch, api)
    out = await fetch("https://stopandshop.com/product/1179")
    assert "content" in out
    assert sum(1 for c in net.calls if c == "https://stopandshop.com/") == 2  # warmed, rejected, warmed again


async def test_rate_limit_is_reported(monkeypatch):
    install(monkeypatch, lambda url: reply("", 429))
    out = await fetch("https://stopandshop.com/product-search/cheerios")
    assert "rate limited" in out["error"]


async def test_rate_limit_is_reported_and_holds_the_banner(monkeypatch):
    def limited(url):
        raise wafer.RateLimited(url, retry_after=30)

    install(monkeypatch, limited)
    out = await fetch(f"{SS}/product-search/cheerios")
    assert "rate limited" in out["error"]
    again = await fetch(f"{SS}/product-search/cheerios")
    assert "on hold after HTTP 429" in again["error"]


async def test_consecutive_fetches_fit_the_default_timeout(monkeypatch, virtual_clock):
    limiter = shipped_limiter(core.BANNERS["stopandshop"].limiter)
    monkeypatch.setitem(core.BANNERS, "stopandshop", dataclasses.replace(core.BANNERS["stopandshop"], limiter=limiter))
    install(monkeypatch, answer("ahold_site_search_cheerios"))
    for _ in range(3):
        start = time.monotonic()
        out = await fetch(f"{SS}/product-search/cheerios", timeout=HANDLER_TIMEOUT)
        assert "content" in out and time.monotonic() - start < HANDLER_TIMEOUT  # cold: 3 paced calls, 5.2 s


async def test_a_wait_longer_than_the_deadline_fails_at_once(monkeypatch, virtual_clock):
    limiter = DomainRateLimiter(min_interval=30.0, jitter=(0.0, 0.0))
    monkeypatch.setitem(core.BANNERS, "stopandshop", dataclasses.replace(core.BANNERS["stopandshop"], limiter=limiter))
    install(monkeypatch, answer("ahold_site_search_cheerios"))
    limiter._last_time = time.monotonic()
    start = time.monotonic()
    out = await fetch(f"{SS}/product-search/cheerios", timeout=10)
    assert "allows one request every 30s" in out["error"]
    assert time.monotonic() - start < 1


async def test_a_replaced_banner_session_is_dropped(monkeypatch):
    made = []

    class Session:
        def __init__(self, **kwargs):
            self.closed = False
            made.append(self)

        async def close(self):
            self.closed = True

    monkeypatch.setattr(wafer, "AsyncSession", Session)
    await core._get_solver_session("foodlion", object())
    await core._get_solver_session("foodlion", object())
    assert len(made) == 2 and core._sessions["foodlion"] is made[1] and not made[0].closed


async def test_api_calls_name_the_page_they_are_made_for(monkeypatch):
    # Live 2026-12-09: Stop & Shop's products/info answered byte for byte the same with the product page as Referer
    # as with the bare origin; a browser on that page sends the page.
    page = f"{SS}/product/cheerios-gluten-free-honey-nut-whole-grain-oat-cereal/1179"
    net = install(monkeypatch, answer("ahold_site_product_cheerios"))
    await fetch(page)
    info = next(c for c in net.api_calls if "/products/info/" in c)
    assert net.referers[info] == page
    assert net.referers[core.profile_url("stopandshop")] == f"{SS}/"  # read on the home page
    clear()
    net = install(monkeypatch, answer("ahold_site_search_past_end"))
    await fetch("https://www.stopandshop.com/product-search/cheerios?start=40#top")
    assert net.referers[net.api_calls[0]] == f"{SS}/product-search/cheerios"  # start is ours
