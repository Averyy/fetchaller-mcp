"""Costco's catalogue search (gdx-api.costco.com, Google Retail Search).

The site moved every keyword search and category page to this service; the
Fusion endpoint this package was built on answered a redirected keyword ("tv")
with zero documents, and category pages were sent to it as keywords. Both
rendered "No products found". These tests pin the replacement's behaviour,
including the fallbacks that keep a failure from reading as an empty shelf.

Every answer of Costco's here is a real capture (tests/fixtures/costco/, see its
README): the televisions page's published config, the location services'
answers for the site's default location, the catalogue's televisions page and
its answer to the keyword "tv", and costco.com's answer to the keyword
"laptop". Fakes carry a status alone or raise.
"""

import asyncio
import json
import time
from pathlib import Path

import pytest

from fetchaller.costco import grs
from fetchaller.costco import search as costco_search
from fetchaller.costco.grs import (
    Location,
    nearest_warehouse,
    parse_items,
    parse_site_config,
    refine_filters,
)
from fetchaller.costco.search import _page_params, format_grs_results

FIXTURES = Path(__file__).parent / "fixtures" / "costco"
PAGE = (FIXTURES / "ca_televisions_page_config.html").read_text()


def _json(name: str):
    return json.loads((FIXTURES / name).read_text())


TELEVISIONS = _json("grs_ca_televisions.json")
TELEVISIONS_AFTER_REDIRECT = _json("grs_ca_televisions_after_tv_redirect.json")
KEYWORD_TV = _json("grs_ca_keyword_tv.json")
LAPTOP = _json("grs_com_laptop.json")

# What default_location resolves from the recorded location answers (asserted below).
LOCATION = Location("1316-wh", "Thorncliffe Park", "Toronto", "M4V 2H7", "ON", ["1316-wh"])


class _Recorded:
    """A recorded answer: its status and its JSON body."""

    def __init__(self, payload, status: int = 200):
        self.status_code = status
        self.headers = {}
        self._payload = payload

    def json(self):
        return self._payload


class _StatusOnly:
    """A status with an empty body."""

    def __init__(self, status: int):
        self.status_code = status
        self.headers = {}

    def json(self):
        raise ValueError("empty body")


class TestSiteConfig:
    def test_reads_every_published_value_for_the_site(self):
        config = parse_site_config(PAGE, "ca")
        assert config is not None and config.from_page
        assert config.search_endpoint == "https://gdx-api.costco.com/catalog/search/api/v1/search"
        assert config.search_headers == {
            "client-identifier": "168287ea-1201-45f6-9b45-5bbea49f8ee7",
            "client_id": "CABC",
            "locale": "en-CA",
            "searchResultProvider": "GRS",
            "Content-Type": "application/json",
        }
        assert config.search_template["pageSize"] == 20
        assert config.locator_headers == {"client-identifier": "7c71124c-7bf1-44db-bc9d-498584cd66e5"}
        assert config.dc_endpoint == "https://ecom-api.costco.com/ebusiness/inventory/v1/location/distributioncenters"
        assert (config.latitude, config.longitude, config.postal, config.state) == (43.681, -79.399, "M4V 2H7", "ON")

    def test_us_site_picks_its_own_codes(self):
        config = parse_site_config(PAGE, "com")
        assert config.search_headers["client_id"] == "USBC"
        assert config.search_headers["locale"] == "en-US"


async def test_the_default_location_is_the_nearest_warehouse_and_its_delivery_centres(monkeypatch):
    answers = {
        "salesLocations.json": _Recorded(_json("ecom_sales_locations_default.json")),
        "distributioncenters": _Recorded(_json("ecom_distribution_centers_m4v2h7.json")),
    }
    asked = []

    class Session:
        async def get(self, url, headers=None, timeout=None):
            asked.append(url)
            return next(answer for key, answer in answers.items() if key in url)

    monkeypatch.setattr(grs, "_get_service_session", lambda: _resolve(Session()))
    monkeypatch.setattr(grs, "_locations", {})
    location = await grs.default_location(parse_site_config(PAGE, "ca"), timeout=5)

    assert asked == [
        "https://ecom-api.costco.com/core/warehouse-locator/v1/salesLocations.json"
        "?latitude=43.681&longitude=-79.399&limit=50",
        "https://ecom-api.costco.com/ebusiness/inventory/v1/location/distributioncenters"
        "?destinationPostalCode=M4V%202H7&stateCode=ON",
    ]
    assert (location.warehouse_id, location.warehouse_name, location.warehouse_city) == (
        "1316-wh", "Thorncliffe Park", "Toronto",
    )
    assert location.delivery_locations[:3] == ["1316-wh", "1668-bd", "559-dz"]
    assert nearest_warehouse(_json("ecom_sales_locations_default.json"))["salesLocationId"] == "1316"


def test_refine_maps_brand_and_reports_the_rest():
    applied, skipped = refine_filters("||Brand_attr-Samsung||Screen_Size_attr-65")
    assert applied == ['attributes.brand: ANY("Samsung")']
    assert skipped == ["Screen_Size_attr-65"]
    assert refine_filters(None) == ([], [])


def test_sort_plus_survives_query_parsing():
    _, sort_by, _ = _page_params("https://www.costco.ca/televisions.html?sortBy=item_location_pricing_salePrice+asc")
    assert sort_by == "item_location_pricing_salePrice+asc"
    assert grs.SORT_MAP[sort_by] == "price"


def test_items_join_their_inventory_rows():
    first = parse_items(TELEVISIONS)[0]
    assert first["item_number"] == "8785575" and first["model"] == "75M75SR"
    assert first["delivery_price"]["minPrice"] == "794.99"
    assert first["original_price"]["minPrice"] == "1094.99"
    assert first["promotions"] == ["$300 OFF"]
    assert first["statements"][0] == "Valid for orders placed 11/23/26 to 12/20/26."


class TestRender:
    def _render(self, **kwargs):
        defaults = dict(
            domain="ca",
            url="https://www.costco.ca/televisions.html",
            query="",
            category="televisions",
            page=1,
            location=LOCATION,
            sort_label="relevance",
        )
        defaults.update(kwargs)
        return format_grs_results(TELEVISIONS, **defaults)

    @staticmethod
    def _laptops():
        return format_grs_results(
            LAPTOP, domain="com", url="https://www.costco.com/s?keyword=laptop", query="laptop", category="",
            page=1, location=Location("1-wh", "", "", "98101", "WA", ["1-wh"]), sort_label="relevance",
        )

    def test_header_location_and_rows(self):
        out = self._render()
        assert out.startswith("# Costco.ca: Electronics > TVs")
        assert "**155 products** · showing 1–4" in out
        assert "warehouse #1316 Thorncliffe Park, Toronto and delivery to M4V 2H7 ON" in out
        assert (
            '3. **Hisense 43" Class - QD4SR Series - 1080P FHD QLED TV** — $297.99 · ★4.5 (217) · Item 8884043 '
            "· Model 43QD4SR · Price valid until 12/10/26" in out
        )
        assert "delivery: in stock · warehouse: out of stock · https://www.costco.ca/p/-/hisense-43-class" in out

    def test_sale_shows_the_was_price_and_cart_prices_are_not_invented(self):
        out = self._render()
        assert '1. **Hisense 75" Class - M75SR Series - 4K QLED Mini LED TV** — $794.99 (was $1,094.99)' in out
        assert "$300 OFF" in out
        # costco.com, "laptop": the HP's inventory row carries $599.99 (was $799.99), a price the site shows
        # only in the cart.
        laptops = self._laptops()
        assert (
            '2. **HP OmniBook 3 14" 2K OLED Copilot+ PC Laptop - Snapdragon X - 16GB RAM - 512GB SSD - '
            "Windows 11 Home** — price shown in cart · ★4.2 (5)" in laptops
        )
        assert "599.99" not in laptops and "799.99" not in laptops

    def test_a_promotion_statement_is_text_not_html(self):
        # costco.com, "laptop": each statement ends in <a href='/promo-terms-conditions.html'>Terms &
        # Conditions</a>, which went into the Markdown row as raw HTML with a relative link.
        laptops = self._laptops()
        assert "Limit 2 per member. Terms & Conditions" in laptops
        assert "<a " not in laptops and "href=" not in laptops

    def test_next_page_and_facets(self):
        out = self._render()
        assert "Next page: https://www.costco.ca/televisions.html?currentPage=2" in out
        assert "- **brands:** Hisense (38); JMGO (2); LG (28); Samsung (52); Sony (17); TCL (18)" in out
        assert "category_uri" not in out

    def test_redirect_is_disclosed(self):
        out = self._render(query="tv", redirected_to="https://www.costco.ca/televisions.html")
        assert 'Costco sends the search "tv" to https://www.costco.ca/televisions.html' in out


async def _resolve(value):
    return value


class TestSearchCostcoFlow:
    @pytest.fixture(autouse=True)
    def _stub_location(self, monkeypatch):
        config = parse_site_config(PAGE, "ca")
        monkeypatch.setattr(grs, "site_config", lambda *a, **k: _resolve(config))
        monkeypatch.setattr(grs, "default_location", lambda *a, **k: _resolve(LOCATION))

    @staticmethod
    def _recorded_search(calls=None):
        """The catalogue's recorded answers: the keyword "tv", then its televisions page."""

        async def search(config, location, **kwargs):
            if calls is not None:
                calls.append((kwargs["query"], kwargs["category"], kwargs["page"]))
            if kwargs["query"] == "tv" and kwargs["category"] is None:
                return KEYWORD_TV
            assert (kwargs["query"], kwargs["category"], kwargs["page"]) == ("", "televisions", 1)
            return TELEVISIONS_AFTER_REDIRECT

        return search

    async def test_a_redirected_keyword_reads_the_category(self, monkeypatch):
        calls = []
        monkeypatch.setattr(grs, "search", self._recorded_search(calls))
        result = await costco_search.search_costco("https://www.costco.ca/s?keyword=tv")
        assert calls == [("tv", None, 1), ("", "televisions", 1)]
        assert 'Costco sends the search "tv" to https://www.costco.ca/televisions.html' in result["content"]
        assert "**155 products**" in result["content"]

    async def test_every_call_shares_the_callers_timeout(self, monkeypatch):
        # Each call used to get the whole timeout, so together they overran
        # fetch's own deadline, which cancelled wafer mid-solve (2026-11-04).
        clock = [500.0]
        config = parse_site_config(PAGE, "ca")
        budgets = []
        recorded = self._recorded_search()

        async def site_config(*args, timeout, **kwargs):
            budgets.append(("config", timeout))
            clock[0] += 1.0
            return config

        async def default_location(*args, timeout, **kwargs):
            budgets.append(("location", timeout))
            clock[0] += 0.5
            return LOCATION

        async def fake_search(config, location, **kwargs):
            budgets.append(("search", kwargs["timeout"], kwargs["requested_timeout"]))
            clock[0] += 3.0
            return await recorded(config, location, **kwargs)

        monkeypatch.setattr(costco_search.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(grs, "site_config", site_config)
        monkeypatch.setattr(grs, "default_location", default_location)
        monkeypatch.setattr(grs, "search", fake_search)
        result = await costco_search.search_costco("https://www.costco.ca/s?keyword=tv", timeout=10)

        assert "content" in result
        assert budgets == [
            ("config", 10.0), ("location", 9.0), ("search", 8.5, 10), ("search", 5.5, 10),
        ]

    async def test_a_spent_budget_says_so_instead_of_starting_a_call(self, monkeypatch):
        clock = [500.0]
        config = parse_site_config(PAGE, "ca")
        searched = []

        async def slow_config(*args, timeout, **kwargs):
            clock[0] += 11.0
            return config

        async def fake_search(*args, **kwargs):
            searched.append(kwargs)

        fusion_calls = []

        async def fusion(**kwargs):
            fusion_calls.append(kwargs)
            return None

        monkeypatch.setattr(costco_search.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(grs, "site_config", slow_config)
        monkeypatch.setattr(grs, "search", fake_search)
        monkeypatch.setattr(costco_search.api, "search", fusion)
        result = await costco_search.search_costco("https://www.costco.com/s?keyword=laptop", timeout=10)

        assert searched == []
        assert fusion_calls == []
        assert "used up the 10s timeout" in result["error"]

    async def test_a_late_refusal_keeps_its_reason_instead_of_trying_the_older_service(self, monkeypatch):
        # The catalogue gave up at 9.4 s of 10; the older service then queued
        # behind Costco's request spacing, fetch's own timeout cut it off, and
        # its bare "timed out" replaced the catalogue's reason (2026-11-04).
        clock = [500.0]
        fusion_calls = []

        async def late_refusal(*args, **kwargs):
            clock[0] += 9.4
            raise grs.GrsError(grs._kasada_refusal(429, True, timeout=10))

        async def fusion(**kwargs):
            fusion_calls.append(kwargs)
            return None

        monkeypatch.setattr(costco_search.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(grs, "search", late_refusal)
        monkeypatch.setattr(costco_search.api, "search", fusion)
        result = await costco_search.search_costco("https://www.costco.com/s?keyword=laptop", timeout=10)

        assert fusion_calls == []
        assert "no time was left to try its older search service" in result["error"]
        assert "did not finish within the 10s timeout" in result["error"]
        assert "timeout=60" in result["error"]

    async def test_the_older_service_ends_before_the_callers_deadline(self, monkeypatch, virtual_clock):
        async def failing(*args, **kwargs):
            raise grs.GrsError("HTTP 503")

        async def hanging_fusion(**kwargs):
            await asyncio.sleep(3600)

        monkeypatch.setattr(grs, "search", failing)
        monkeypatch.setattr(costco_search.api, "search", hanging_fusion)
        started = time.monotonic()
        result = await costco_search.search_costco("https://www.costco.ca/s?keyword=laptop", timeout=10)

        assert time.monotonic() - started == pytest.approx(10 - costco_search._DEADLINE_RESERVE_SECONDS)
        assert "older search service did not answer either" in result["error"]
        assert "HTTP 503" in result["error"]

    async def test_both_services_failing_names_the_catalogue_refusal(self, monkeypatch):
        async def refused(*args, **kwargs):
            raise grs.GrsError(grs._kasada_refusal(429, had_browser=False))

        async def fusion(**kwargs):
            # What the older service gives back for its empty 403 (search.costco.ca, 2026-12-10).
            return None

        monkeypatch.setattr(grs, "search", refused)
        monkeypatch.setattr(costco_search.api, "search", fusion)
        result = await costco_search.search_costco("https://www.costco.ca/s?keyword=laptop")

        assert "content" not in result
        assert "Kasada bot protection (HTTP 429)" in result["error"]
        assert "older search service did not answer either" in result["error"]

    async def test_both_catalogue_reads_get_the_browser_solver(self, monkeypatch):
        # costco.com's Kasada-gated search is signed by the site's own script in
        # wafer's browser, which needs the server's solver on the search session.
        solver = object()
        seen = []
        recorded = self._recorded_search()

        async def fake_search(config, location, **kwargs):
            seen.append(kwargs.get("browser_solver"))
            return await recorded(config, location, **kwargs)

        monkeypatch.setattr(grs, "search", fake_search)
        await costco_search.search_costco("https://www.costco.ca/s?keyword=tv", browser_solver=solver)
        assert seen == [solver, solver]

    async def test_a_category_has_no_silent_fallback(self, monkeypatch):
        async def failing(*args, **kwargs):
            raise grs.GrsError("HTTP 503")

        monkeypatch.setattr(grs, "search", failing)
        result = await costco_search.search_costco("https://www.costco.ca/televisions.html")
        assert "did not answer for this category" in result["error"]


def test_offset_links_page_by_row_index():
    page, _, _ = _page_params("https://www.costco.ca/televisions.html?offset=48")
    assert page == 48 // grs.PAGE_SIZE + 1
    page, _, _ = _page_params("https://www.costco.ca/televisions.html?currentPage=3&offset=0")
    assert page == 3


async def test_a_category_slug_cannot_break_out_of_its_filter(monkeypatch):
    config = parse_site_config(PAGE, "ca")
    seen = {}

    class Session:
        async def post(self, url, *, json=None, headers=None, timeout=None):
            seen["body"] = json
            return _StatusOnly(503)

    monkeypatch.setattr(grs, "_get_search_session", lambda *a: _resolve(Session()))
    with pytest.raises(grs.GrsError):
        await grs.search(config, LOCATION, query="", category='tv") OR ("x', timeout=5)
    assert seen["body"]["filterBy"][0] == 'attributes.category_uri: ANY("tv\\") OR (\\"x")'


async def test_a_failed_config_read_is_not_cached(monkeypatch):
    calls = []

    class Session:
        async def get(self, url, timeout=None):
            calls.append(url)
            raise OSError("down")

    monkeypatch.setattr(grs, "_get_session", lambda: _resolve(Session()))
    monkeypatch.setattr(grs, "_configs", {})

    class NoWait:
        async def wait(self, *a, **k):
            return None

    monkeypatch.setattr(grs, "costco_limiter", NoWait())
    first = await grs.site_config("ca", "https://www.costco.ca/", timeout=5)
    second = await grs.site_config("ca", "https://www.costco.ca/", timeout=5)
    assert not first.from_page and not second.from_page
    assert len(calls) == 2  # the page is tried again, not pinned to the dated fallback


class TestCatalogueAnswers:
    async def _search(self, monkeypatch, response, *, timeout=5, wait=0.0, posts=None):
        """One catalogue read whose POST gets *response* after the limiter holds it *wait* seconds."""
        clock = [1000.0]
        posts = [] if posts is None else posts

        class Session:
            async def post(self, *args, **kwargs):
                posts.append(kwargs["timeout"])
                return response

        async def limiter_wait(*args, **kwargs):
            clock[0] += wait

        monkeypatch.setattr(grs.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(grs, "_get_search_session", lambda *a: _resolve(Session()))
        monkeypatch.setattr(grs.costco_limiter, "wait", limiter_wait)
        return await grs.search(
            parse_site_config(PAGE, "ca"), LOCATION, query="", category="televisions", timeout=timeout,
            browser_solver=object(),
        )

    async def test_a_recorded_page_is_returned_whole(self, monkeypatch):
        data = await self._search(monkeypatch, _Recorded(TELEVISIONS))
        assert data["searchResult"]["totalSize"] == 155

    async def test_the_limiters_wait_comes_out_of_the_budget(self, monkeypatch):
        posts = []
        with pytest.raises(grs.GrsError, match="returned HTTP 503"):
            await self._search(monkeypatch, _StatusOnly(503), timeout=10, wait=2.5, posts=posts)
        assert posts == [7.5]

    async def test_a_budget_spent_waiting_sends_nothing(self, monkeypatch):
        posts = []
        with pytest.raises(grs.GrsError) as caught:
            await self._search(monkeypatch, _StatusOnly(503), timeout=2, wait=2.5, posts=posts)
        assert posts == []
        assert "used up the 2s timeout" in str(caught.value)
        assert "timeout=60" in str(caught.value)

    async def test_plain_rate_limit_is_not_called_kasada(self, monkeypatch):
        with pytest.raises(grs.GrsError) as caught:
            await self._search(monkeypatch, _StatusOnly(429))
        assert str(caught.value) == "Costco's catalogue search returned HTTP 429"

    @pytest.mark.parametrize(
        ("tz", "named"),
        [
            ("UTC", True),
            ("Etc/UTC", True),
            (":UTC", True),
            ("", True),
            ("America/Toronto", False),
            ("Europe/London", False),
            (None, False),
        ],
    )
    def test_a_refused_signed_call_names_utc_only_when_tz_does(self, monkeypatch, tz, named):
        # From the Linux image Kasada refused even the page's own signed call
        # with the browser on UTC, and accepted it on a named zone (2026-11-03).
        # With no TZ, wafer runs a browser that would inherit a UTC system clock
        # on Europe/London, so only a TZ naming UTC leaves it there.
        if tz is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", tz)
        message = grs._kasada_refusal(429, had_browser=True)
        assert "did not get it through" in message
        assert ("set TZ" in message) is named


class TestServiceRequestsCarryNoCookies:
    """The site's page calls ecom-api and gdx-api cross-origin with fetch()'s
    default credentials, so neither carries a cookie (captured 2026-11-03).
    Once a browser had signed a costco.com search, the shared session and
    cache_dir held the page's consent cookie ``tcm`` (Domain=.costco.com, JSON
    value, expiring 2027), and ecom-api refused every location read with 403."""

    async def test_location_reads_use_the_cookie_free_session(self, monkeypatch):
        used = []

        class Session:
            def __init__(self, name):
                self.name = name

            async def get(self, url, headers=None, timeout=None):
                used.append(self.name)
                return _Recorded(_json("ecom_sales_locations_default.json"))

        monkeypatch.setattr(grs, "_get_session", lambda: _resolve(Session("page")))
        monkeypatch.setattr(grs, "_get_search_session", lambda *a: _resolve(Session("search")))
        monkeypatch.setattr(grs, "_get_service_session", lambda: _resolve(Session("service")))
        await grs._get_json(
            "https://ecom-api.costco.com/core/warehouse-locator/v1/salesLocations.json"
            "?latitude=43.681&longitude=-79.399&limit=50",
            {},
            timeout=5,
        )
        assert used == ["service"]

    async def test_the_search_post_uses_the_search_session_with_the_solver(self, monkeypatch):
        config = parse_site_config(PAGE, "ca")
        solver = object()
        offered = []

        class Session:
            async def post(self, *args, **kwargs):
                return _Recorded(TELEVISIONS)

        async def search_session(browser_solver=None):
            offered.append(browser_solver)
            return Session()

        async def no_wait(*args, **kwargs):
            return None

        monkeypatch.setattr(grs, "_get_search_session", search_session)
        monkeypatch.setattr(grs.costco_limiter, "wait", no_wait)
        await grs.search(config, LOCATION, query="", category="televisions", timeout=5, browser_solver=solver)
        assert offered == [solver]

    async def test_neither_service_session_shares_the_cache(self, monkeypatch):
        from fetchaller.costco import api

        built = []

        class FakeSession:
            def __init__(self, **kwargs):
                built.append(kwargs)

        monkeypatch.setattr(api.wafer, "AsyncSession", FakeSession)
        await api.close_session()
        solver = object()
        try:
            await api._get_service_session()
            await api._get_search_session()
            await api._get_search_session(solver)  # rebuilt once a solver is offered
            await api._get_search_session(solver)  # and then kept
            await api._get_session()
        finally:
            await api.close_session()

        service, search_cold, search_solver, page = built
        assert "cache_dir" not in service and "browser_solver" not in service
        assert "cache_dir" not in search_cold and search_cold["browser_solver"] is None
        assert "cache_dir" not in search_solver and search_solver["browser_solver"] is solver
        assert "cache_dir" in page  # pages keep the shared cache
