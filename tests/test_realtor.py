"""realtor.ca: URL detection, filter mapping, and rendering of recorded answers.

Every site answer here is a real capture: api2 searches and two Riverview Park listings in Ottawa (2026-12-10, one
of them also read through the French ``/immobilier/`` route) and one Vancouver listing (2026-12-11), trimmed, with
agents' names, profile ids and slugs, review-site keys, telephone numbers, photos and websites scrubbed.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bs4 import BeautifulSoup

from fetchaller.realtor import api, render

FIXTURES = Path(__file__).parent / "fixtures" / "realtor"

SALE_URL = "https://www.realtor.ca/real-estate/30587687/1490-chomley-crescent-ottawa-3602-riverview-park"
SALE_FR_URL = "https://www.realtor.ca/immobilier/30587687/1490-chomley-crescent-ottawa"
RENT_URL = "https://www.realtor.ca/real-estate/30587689/1487-caverley-street-ottawa-3602-riverview-park"
VANCOUVER_URL = "https://www.realtor.ca/real-estate/30588330/714-221-union-street-vancouver"


def _json(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def _html(name: str) -> str:
    return (FIXTURES / name).read_text()


def _sale() -> dict:
    return api.parse_listing_html(_html("listing_30587687_sale_en.html"), SALE_URL)


def _sale_fr() -> dict:
    return api.parse_listing_html(_html("listing_30587687_sale_fr.html"), SALE_FR_URL)


def _rent() -> dict:
    return api.parse_listing_html(_html("listing_30587689_rent_en.html"), RENT_URL)


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestUrlDetection:
    def test_listing(self):
        u = "https://www.realtor.ca/real-estate/29867248/2110-ricardo-street-ottawa"
        assert api.is_realtor(u)
        assert api.is_realtor_listing(u)
        assert not api.is_realtor_search(u)
        assert api.extract_listing_id(u) == "29867248"

    def test_listing_french(self):
        u = "https://www.realtor.ca/immobilier/29867248/2110-ricardo-street-ottawa"
        assert api.is_realtor_listing(u)
        assert api.extract_listing_id(u) == "29867248"

    def test_seo_search(self):
        for u in [
            "https://www.realtor.ca/on/ottawa/real-estate",
            "https://www.realtor.ca/on/ottawa/orleans/real-estate",
            "https://www.realtor.ca/map",
        ]:
            assert api.is_realtor_search(u)
            assert not api.is_realtor_listing(u)

    def test_rejects_non_realtor(self):
        for u in ["https://example.com/real-estate/123/x", "https://realtor.com/foo"]:
            assert not api.is_realtor(u)

    def test_extract_id_none(self):
        assert api.extract_listing_id("https://www.realtor.ca/map") is None


# ---------------------------------------------------------------------------
# Filter encodings
# ---------------------------------------------------------------------------


class TestFilters:
    def test_range(self):
        assert api._range(3) == "3-0"
        assert api._range(0) is None
        assert api._range(None) is None

    def test_range_min(self):
        assert api._range_min("3-0") == 3
        assert api._range_min("0-0") is None
        assert api._range_min(None) is None
        assert api._range_min("garbage") is None

    def test_invert(self):
        assert api._invert(api.SORT, "6-D", "newest") == "newest"
        assert api._invert(api.PROPERTY_TYPE, "3", "any") == "condo"
        assert api._invert(api.BUILDING_TYPE, "999", None) is None

    def test_vocab_present(self):
        assert api.TRANSACTION["rent"] == "3"
        assert api.PROPERTY_TYPE["vacant-land"] == "6"
        assert api.BUILDING_TYPE["townhouse"] == "16"
        assert api.OWNERSHIP["freehold"] == "1"

    def test_place_from_slug(self):
        assert api._place_from_slug("/on/ottawa/orleans/real-estate") == "orleans, ottawa"
        assert api._place_from_slug("/on/ottawa/real-estate") == "ottawa"


class TestMapKwargs:
    def test_parses_hash_and_query(self):
        url = (
            "https://www.realtor.ca/map#LatitudeMax=45.5&LongitudeMax=-75.2"
            "&LatitudeMin=44.9&LongitudeMin=-76.3&TransactionTypeId=2"
            "&PropertySearchTypeId=3&PriceMin=500000&PriceMax=800000"
            "&BedRange=3-0&Sort=1-A&GeoIds=g30_abc&CurrentPage=2"
        )
        out = api._map_kwargs(url)
        kw = out["kwargs"]
        assert kw["bbox"] == {
            "LatitudeMax": "45.5", "LongitudeMax": "-75.2",
            "LatitudeMin": "44.9", "LongitudeMin": "-76.3",
        }
        assert kw["transaction"] == "sale"
        assert kw["property_type"] == "condo"
        assert kw["min_price"] == 500000
        assert kw["max_price"] == 800000
        assert kw["min_beds"] == 3
        assert kw["sort"] == "price-asc"
        assert kw["geoids"] == "g30_abc"
        assert kw["page"] == 2

    def test_rent_uses_rent_params(self):
        url = "https://www.realtor.ca/map#TransactionTypeId=3&RentMin=1500&RentMax=2500"
        kw = api._map_kwargs(url)["kwargs"]
        assert kw["transaction"] == "rent"
        assert kw["min_price"] == 1500
        assert kw["max_price"] == 2500


# ---------------------------------------------------------------------------
# Search results (api2 AsyncPropertySearch_Post)
# ---------------------------------------------------------------------------


class TestRenderSearch:
    def test_sale_search(self):
        out = render.render_search_results(
            _json("search_ottawa_sale_3bed.json"), location="Ottawa, ON, Canada", transaction="sale",
            filters_desc="3+ bed", page=1,
        )
        assert out.startswith("**2,170 listings for sale** in Ottawa, ON, Canada · 3+ bed")
        assert "1. **$924,900** — 1490 CHOMLEY CRESCENT, Ottawa, Ontario K1G0V7" in out
        assert "3 bed · 2 bath" in out
        assert "MLS X14250338" in out
        assert "Agent 46 / AVENUE NORTH REALTY INC." in out
        assert f"   {SALE_URL}" in out
        # api2 serves 600 of the 2,170, and the reader is told so.
        assert "realtor.ca returns at most 600 of these" in out

    def test_rent_search_shows_the_rent(self):
        """api2 puts a rental's price in ``LeaseRent``; ``Price`` is absent on every rental row."""
        out = render.render_search_results(
            _json("search_ottawa_rent.json"), location="Ottawa, ON, Canada", transaction="rent",
        )
        assert out.startswith("**1,560 listings for rent**")
        assert "1. **$3,500/Monthly** — 1487 CAVERLEY STREET, Ottawa, Ontario K1G0X9" in out

    def test_empty(self):
        out = render.render_search_results(
            _json("search_ottawa_rent_from_90000.json"), location="Ottawa, ON, Canada", transaction="rent",
            filters_desc="from $90,000/mo",
        )
        assert out == (
            "**0 listings for rent** in Ottawa, ON, Canada · from $90,000/mo\n\nNo listings matched these criteria."
        )


# ---------------------------------------------------------------------------
# Listing pages (SSR HTML)
# ---------------------------------------------------------------------------


class TestParseListing:
    def test_sale_listing(self):
        p = _sale()
        assert p["transaction"] == "sale"
        assert p["price"] == "$924,900"
        assert p["price_value"] == 924900
        assert p["address"] == "1490 CHOMLEY CRESCENT Ottawa, Ontario K1G0V7"
        assert (p["beds"], p["baths"]) == ("3 Beds", "2 Baths")
        assert p["description"].startswith("Welcome to the highly desirable neighbourhood of Riverview Park!")
        assert ("Annual Property Taxes", "$6,373.44 (CAD)") in p["details"]
        assert p["location_description"] == "Cross Streets: Coronation & Chomley. ** Directions: Coronation to Chomley."
        assert p["mls"] == "X14250338"
        assert p["coords"] == (45.4094091, -75.6462661)

    def test_rental_listing_and_its_rooms(self):
        p = _rent()
        assert p["transaction"] == "rent"
        assert p["price"] == "$3,500/Monthly"
        assert p["price_value"] == 3500
        assert p["rooms"][:2] == [
            ("Main level Bedroom", "3.523 m x 3.381 m"),
            ("Bedroom 2", "3.321 m x 2.586 m"),
        ]
        assert p["location_description"] == "Coronation Avenue and Weyburn Street"

    def test_french_price_keeps_its_thousands(self):
        """The French page writes the price as ``924 900 $``, grouped with a no-break space."""
        p = _sale_fr()
        assert p["price"] == "924\xa0900 $"
        assert p["price_value"] == 924900

    def test_french_mls_number_is_read(self):
        """The French page labels it ``Numéro MLS® :``, which an English-only pattern never matches."""
        assert _sale_fr()["mls"] == "X14250338"

    @pytest.mark.asyncio
    async def test_rental_similar_listings_use_rent_price_filters(self):
        similar = _json("similar_30587689_rent.json")
        with patch(
            "fetchaller.realtor.api.property_search", new_callable=AsyncMock, return_value=similar,
        ) as search:
            found = await api.get_similar_listings(_rent())

        kwargs = search.await_args.kwargs
        assert kwargs["transaction"] == "rent"
        assert (kwargs["min_price"], kwargs["max_price"]) == (2100, 5250)
        # api2 returns the listing itself among its neighbours; it is never its own "similar listing".
        assert similar["Results"][0]["Id"] == "30587689"
        assert [r["Id"] for r in found] == [r["Id"] for r in similar["Results"][1:7]]


class TestExtractAgent:
    """The office card is ``<name> <Brokerage|Bureau de courtage> <address> <phone>``, or no keyword at all."""

    def _agent(self, name: str):
        return api._extract_agent(BeautifulSoup(_html(name), "lxml"))

    def test_english_brokerage(self):
        assert self._agent("listing_30587687_sale_en.html") == ("Agent 46", "AVENUE NORTH REALTY INC. Brokerage")

    def test_french_brokerage(self):
        # Splitting only on EN 'Brokerage' left FR brokerages full of address junk.
        _, brokerage = self._agent("listing_30587687_sale_fr.html")
        assert brokerage == "AVENUE NORTH REALTY INC. Bureau de courtage"

    def test_fallback_trims_address_when_no_keyword(self):
        """British Columbia cards name no designation: the street address starts at ``#310 - 638``."""
        _, brokerage = self._agent("listing_30588330_sale_vancouver.html")
        assert brokerage == "Coldwell Banker Prestige Realty"


class TestRenderListing:
    @pytest.mark.asyncio
    async def test_detail(self):
        parsed = _rent()
        with patch(
            "fetchaller.realtor.api.property_search", new_callable=AsyncMock,
            return_value=_json("similar_30587689_rent.json"),
        ):
            similar = await api.get_similar_listings(parsed)
        out = render.render_listing_detail(parsed, similar=similar)

        assert out.startswith("# 1487 CAVERLEY STREET Ottawa, Ontario K1G0X9\n\n**$3,500/Monthly** · 3 Beds · 1 Bath")
        assert "_MLS X14250394 · Listed by Agent 60 / SUTTON GROUP - OTTAWA REALTY Brokerage_" in out
        assert "## Description\n\nBeautifully Updated Single-Family Home for Rent" in out
        # The key facts lead the details, in their fixed order.
        assert "## Property Details\n\n- **Property Type:** Single Family\n- **Building Type:** House\n- **Title:**" in out
        assert "## Rooms\n\n- **Main level Bedroom** — 3.523 m x 3.381 m" in out
        assert "## Location\n\nCoronation Avenue and Weyburn Street" in out
        assert (
            "## Similar Listings Nearby\n\n"
            "1. **$2,100/Monthly** — 206 - 316 SAVARD AVENUE, Ottawa, Ontario K1L7S2\n"
            "   2 bed · 1 bath · Apartment · 74.3218 m2\n"
        ) in out
        assert "   Agent 67 / EXP REALTY\n" in out
        assert out.endswith(RENT_URL)


class TestWaferErrorTyped:
    """_wafer_error dispatches on exception type, not a str(e) substring scan."""

    def test_challenge_uses_challenge_type(self):
        import wafer

        from fetchaller.realtor.search import _wafer_error
        out = _wafer_error(wafer.ChallengeDetected("imperva", "https://www.realtor.ca/", 403))
        assert "imperva" in out["error"].lower()

    def test_timeout_message(self):
        import wafer

        from fetchaller.realtor.search import _wafer_error
        out = _wafer_error(wafer.WaferTimeout("https://www.realtor.ca/", 60))
        assert "timed out" in out["error"].lower()

    def test_raised_rate_limit_is_named_not_a_timeout(self):
        import wafer

        from fetchaller.realtor.search import _wafer_error
        out = _wafer_error(wafer.RateLimited("https://www.realtor.ca/", retry_after=30.0))
        assert "rate limited" in out["error"].lower() and "30" in out["error"]
        assert "timed out" not in out["error"].lower()


class TestOriginClearance:
    """api2 is only reachable after www.realtor.ca has been loaded on the jar.

    Cloudflare answers a cold api2 request with a WAF block page (a 403 wafer
    reports as ``generic_js``) that nothing solves in place; the front page
    mints the ``.realtor.ca`` clearance. ``_api`` therefore loads the front
    page before the first api2 call, and re-clears once on a mid-session
    block. Measured live 2026-09-07.
    """

    def setup_method(self):
        api._origin_cleared = False

    def teardown_method(self):
        api._origin_cleared = False

    @pytest.mark.asyncio
    async def test_front_page_loads_before_first_api2_call(self):
        calls: list[str] = []
        s = AsyncMock()
        s.get.side_effect = lambda url, **kw: calls.append(url) or AsyncMock()
        s.post.side_effect = lambda url, **kw: calls.append(url) or AsyncMock()

        await api._api(s, "post", f"{api.API}/Listing.svc/AsyncPropertySearch_Post", form={})

        assert calls == [api.SITE + "/", f"{api.API}/Listing.svc/AsyncPropertySearch_Post"]
        assert api._origin_cleared is True

    @pytest.mark.asyncio
    async def test_front_page_loads_once_per_session(self):
        calls: list[str] = []
        s = AsyncMock()
        s.get.side_effect = lambda url, **kw: calls.append(url) or AsyncMock()

        await api._api(s, "get", f"{api.API}/Location.svc/SubAreaSearch")
        await api._api(s, "get", f"{api.API}/Location.svc/SubAreaSearch")

        assert calls.count(api.SITE + "/") == 1
        assert calls.count(f"{api.API}/Location.svc/SubAreaSearch") == 2

    @pytest.mark.asyncio
    async def test_block_mid_session_reclears_once_and_replays(self):
        import wafer

        api._origin_cleared = True  # clearance from earlier in the session, now expired
        calls: list[str] = []
        blocked = wafer.ChallengeDetected("generic_js", f"{api.API}/x", 403)
        ok = AsyncMock()

        async def get(url, **kw):
            calls.append(url)
            if url.startswith(api.API) and calls.count(url) == 1:
                raise blocked
            return ok

        s = AsyncMock()
        s.get.side_effect = get

        r = await api._api(s, "get", f"{api.API}/x")

        assert r is ok
        assert calls == [f"{api.API}/x", api.SITE + "/", f"{api.API}/x"]

    @pytest.mark.asyncio
    async def test_plain_403_mid_session_reclears_once_and_replays(self):
        """api2 can refuse with a 403 wafer returns rather than raises (failed
        the v3.9.0 and v3.9.1 tag builds' smoke gate). It means the same
        expired clearance, so it gets the same one re-clear and replay."""
        api._origin_cleared = True
        calls: list[str] = []
        refused = MagicMock(status_code=403, text="")  # status-only: no refusal page was recorded
        ok = MagicMock(status_code=200)

        async def post(url, **kw):
            calls.append(url)
            return refused if calls.count(url) == 1 else ok

        s = AsyncMock()
        s.post.side_effect = post
        s.get.side_effect = lambda url, **kw: calls.append(url) or AsyncMock()

        r = await api._api(s, "post", f"{api.API}/x", form={})

        assert r is ok
        assert calls == [f"{api.API}/x", api.SITE + "/", f"{api.API}/x"]

    @pytest.mark.parametrize("shown", [
        "Your IP:192.0.2.1.", "192.0.2.1:443", "Source:192.0.2.1", "IPv4:192.0.2.1", "Your IP...192.0.2.1",
        "IP.192.0.2.1", "192.0.2.\t1", "192.0.2.1\n2026", "192.0.\t2.1", "192.0.2\n.1", "192.0.2.1. Next",
        "192.0.\u00a02.1", "192.0.\u20282.1", "192.0.\u00852.1", "2001:\tdb8:\t:1", "198.5\u200b1.100.27",
        "19\u200b8.5\u200b1.10\u200b0.27", "2001:d\u200bb8::1",
        "2001:db8::1.", "2001:db8:1::", "::ffff:192.0.2.1", "Your IP: 2001:db8::1",
    ])
    def test_the_refusal_log_masks_an_ip_address_wherever_it_stands(self, shown):
        """A block page can name the visitor's address (Cloudflare's "Your IP"); documentation ranges here."""
        masked = api.mask_ips(f"Ray ID: 8f1 {shown} at 12:30:45, v1.2")
        rest = masked
        for kept in ("8f1", "12:30:45", "v1.2", "443", "IPv4", "2026"):  # what the line holds besides the address
            rest = rest.replace(kept, "")
        assert "<ip>" in masked and not any(c.isdigit() for c in rest) and "db" not in rest and "ff" not in rest

    @pytest.mark.parametrize("split", ["\t", "\u00a0", "\u2028", "\x00", "\u034f", "\ufe0f"])
    def test_the_logged_excerpt_keeps_no_digit_of_an_address_split_inside_its_octets(self, split):
        s = split
        excerpt = api.scrub_excerpt(f"Sorry, you have been blocked. Your IP: 19{s}8.5{s}1.10{s}0.27 / 2001:d{s}b8::1")
        assert excerpt.startswith("Sorry, you have been blocked.") and not any(c.isdigit() for c in excerpt)

    @pytest.mark.asyncio
    async def test_a_second_plain_403_is_returned_not_replayed_again(self):
        api._origin_cleared = True
        calls: list[str] = []
        refused = MagicMock(status_code=403, text="")  # status-only

        async def post(url, **kw):
            calls.append(url)
            return refused

        s = AsyncMock()
        s.post.side_effect = post
        s.get.side_effect = lambda url, **kw: calls.append(url) or AsyncMock()

        assert await api._api(s, "post", f"{api.API}/x", form={}) is refused
        assert calls == [f"{api.API}/x", api.SITE + "/", f"{api.API}/x"]

    @pytest.mark.asyncio
    async def test_second_block_is_reported_not_looped(self):
        import wafer

        api._origin_cleared = True
        s = AsyncMock()
        blocked = wafer.ChallengeDetected("generic_js", f"{api.API}/x", 403)

        async def get(url, **kw):
            if url.startswith(api.API):
                raise blocked
            return AsyncMock()

        s.get.side_effect = get

        with pytest.raises(wafer.ChallengeDetected):
            await api._api(s, "get", f"{api.API}/x")
        assert sum(1 for c in s.get.await_args_list if c.args[0].startswith(api.API)) == 2

    @pytest.mark.asyncio
    async def test_front_page_challenge_propagates_unsolved(self):
        """No browser solver: the front page's own challenge is the error, so the
        caller reports "cloudflare" rather than the api2 block it never reached."""
        import wafer

        s = AsyncMock()
        s.get.side_effect = wafer.ChallengeDetected("cloudflare", api.SITE + "/", 403)

        with pytest.raises(wafer.ChallengeDetected) as exc:
            await api._api(s, "get", f"{api.API}/x")
        assert exc.value.challenge_type == "cloudflare"
        assert api._origin_cleared is False
        s.get.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_close_session_forgets_clearance(self):
        api._origin_cleared = True
        await api.close_session()
        assert api._origin_cleared is False


@pytest.mark.asyncio
async def test_two_map_searches_do_not_share_a_cached_answer():
    """A /map URL carries its whole search in the fragment."""
    from fetchaller.cache.response_cache import ResponseCache
    from fetchaller.security.ssrf import HostVerdict
    from fetchaller.tools.fetch import fetch_url

    async def public(host):
        return HostVerdict(host, False, ["93.184.216.34"])

    async def read(url, **kwargs):
        return {"content": f"results for {url}"}

    cache = ResponseCache()
    first = "https://www.realtor.ca/map#ZoomLevel=10&GeoIds=g30_dpz89rm7&Sort=6-D"
    second = "https://www.realtor.ca/map#ZoomLevel=10&GeoIds=g30_c2b2nq00&Sort=6-D"
    with (
        patch("fetchaller.tools.fetch.check_host", public),
        patch("fetchaller.realtor.search.get_realtor", read),
    ):
        answers = [(await fetch_url(u, cache=cache))["content"] for u in (first, second, first)]

    assert answers == [f"results for {u}" for u in (first, second, first)]
