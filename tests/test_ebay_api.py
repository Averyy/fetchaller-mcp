"""Tests for the eBay Browse API client (ebay/api.py).

The answers are eBay's own, recorded 2026-12-26 with a real key (``fixtures/ebay/api_*.json``). They are cut: most of the
results, fields the client does not read (pictures, taxes, payment methods) and most of the countries named for
shipping are left out, and nothing kept is edited. The two refusals are from 2026-12-25: of a key that does not exist, and of a token
eBay did not issue.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fetchaller.cache.response_cache import ResponseCache
from fetchaller.ebay.api import _token_managers, api_request
from fetchaller.ratelimit import all_limiters
from fetchaller.tools.fetch import fetch_url
from tests.conftest import SHIPPED_INTERVALS
from tests.test_fetch_integration import (
    _PARSER_BUDGET,
    _PATCH_SSRF,
    MockResponse,
    MockWaferSession,
    _patch_wafer,
    _status_only,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ebay"
SEARCH_URL = "https://www.ebay.com/sch/i.html?_nkw=rasbery+pie+5+8gb+bord"
VERSIONS_URL = "https://www.ebay.com/itm/197428162874"
PAGE = b"<html><head><title>eBay's page</title></head><body><main><p>Read from the page.</p></main></body></html>"
KEY_REFUSED = {"error": "invalid_client", "error_description": "client authentication failed"}
TOKEN_REFUSED = {
    "errors": [
        {
            "errorId": 1001,
            "domain": "OAuth",
            "category": "REQUEST",
            "message": "Invalid access token",
            "longMessage": "Invalid access token. Check the value of the Authorization HTTP request header.",
        }
    ]
}


@pytest.fixture(autouse=True)
def _fresh_token_managers():
    _token_managers.clear()
    yield
    _token_managers.clear()


def _client(*tokens, reads=()):
    """A stand-in for httpx.AsyncClient that answers token requests with ``tokens`` and reads with ``reads``."""
    client = AsyncMock()
    client.post.side_effect = list(tokens)
    client.get.side_effect = list(reads)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.mark.parametrize(
    ("url", "marketplace", "params"),
    [
        (
            "https://www.ebay.ca/sch/Laptops/175672/i.html?_from=R40&_nkw=thinkpad+x1&_udlo=100&_udhi=450.50"
            "&LH_BIN=1&LH_ItemCondition=1000%7C3000&LH_FS=1&_sop=15&_ipg=120&_pgn=3&_sacat=175672&LH_Auction=0",
            "EBAY_CA",
            {
                "q": "thinkpad x1",
                "category_ids": "175672",
                "filter": "price:[100..450.50],priceCurrency:CAD,buyingOptions:{FIXED_PRICE},"
                "conditionIds:{1000|3000},maxDeliveryCost:0",
                "sort": "price",
                "limit": "120",
                "offset": "240",
                "auto_correct": "KEYWORD",
            },
        ),
        (
            "https://www.ebay.nl/sch/i.html?_nkw=lego&_sacat=0&_udhi=20&_sop=12&_udlo=",
            "EBAY_NL",
            {
                "q": "lego",
                "filter": "price:[..20],priceCurrency:EUR,buyingOptions:{FIXED_PRICE|AUCTION|BEST_OFFER|CLASSIFIED_AD}",
                "limit": "60",
                "offset": "0",
                "fieldgroups": "MATCHING_ITEMS,ASPECT_REFINEMENTS",
            },
        ),
        (
            f"{SEARCH_URL}&_blrs=spell_auto_correct&_oac=1",
            "EBAY_US",
            {
                "q": "rasbery pie 5 8gb bord",
                "filter": "buyingOptions:{FIXED_PRICE|AUCTION|BEST_OFFER|CLASSIFIED_AD}",
                "limit": "60",
                "offset": "0",
            },
        ),
        (
            "https://www.ebay.co.uk/sch/i.html?_from=R40&_trksid=p2334524.m570.l1313&_nkw=%22pi+5%22+-case&_sacat=0"
            "&LH_TitleDesc=0&_odkw=pi&_osacat=0&LH_PrefLoc=1&LH_RPA=1&LH_ItemCondition=4&mkcid=1&campid=5338000000",
            "EBAY_GB",
            {
                "q": '"pi 5" -case',
                "filter": "buyingOptions:{FIXED_PRICE|AUCTION|BEST_OFFER|CLASSIFIED_AD},conditions:{USED},"
                "returnsAccepted:true,itemLocationCountry:GB",
                "limit": "60",
                "offset": "0",
                "auto_correct": "KEYWORD",
                "fieldgroups": "MATCHING_ITEMS,ASPECT_REFINEMENTS",
            },
        ),
    ],
)
def test_a_search_url_becomes_the_same_search(url, marketplace, params):
    request = api_request(url)
    assert request.marketplace == marketplace
    assert dict(request.params) == params


@pytest.mark.parametrize(
    "url",
    [
        f"{SEARCH_URL}&LH_Sold=1",
        f"{SEARCH_URL}&Brand=Sony",
        f"{SEARCH_URL}&_nkw=4gb",
        f"{SEARCH_URL}&_sop=7",
        f"{SEARCH_URL}&LH_ItemCondition=3%7C1000",
        f"{SEARCH_URL}&LH_PrefLoc=3",
        f"{SEARCH_URL}&LH_All=1&LH_BIN=1",
        f"{SEARCH_URL}&LH_BO=1&LH_BIN=1",
        "https://www.ebay.com/sch/i.html?_ssn=someseller",
        f"{SEARCH_URL}&_ipg=200&_pgn=51",
        "https://www.ebay.com/sch/i.html?_nkw=pi+%2Bzero",
        "https://www.ebay.com/sch/175672/i.html?_nkw=pi&_sacat=177",
        "https://www.ebay.com/sch/someseller/m.html?_nkw=pi",
        "https://www.ebay.com/sch/i.html?_sacat=0",
        "https://www.ebay.ph/sch/i.html?_nkw=pi",
        "https://www.ebay.com.my/itm/168913521389",
        "https://www.ebay.com/str/somestore",
        "https://www.cafr.ebay.ca/itm/168913521389",
    ],
)
def test_what_the_api_cannot_express_goes_to_the_page(url):
    assert api_request(url) is None


@pytest.mark.parametrize(
    ("url", "variation"),
    [
        ("https://www.ebay.com/itm/168913521389", ""),
        ("https://m.ebay.ca/itm/168913521389?mkcid=16&var=&widget_ver=artemis&media=COPY", ""),
        ("https://www.ebay.com/itm/Raspberry-Pi-5/168913521389?_trksid=p2047675&var=468012345678", "468012345678"),
    ],
)
def test_a_listing_url_names_its_listing_and_variation(url, variation):
    request = api_request(url)
    assert (request.item_id, request.variation_id) == ("168913521389", variation)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"EBAY_CLIENT_ID": "", "EBAY_CLIENT_SECRET": ""},
        {"EBAY_CLIENT_ID": " ", "EBAY_CLIENT_SECRET": " "},
        {"EBAY_CLIENT_ID": "fetchaller-test-invalid-id"},
    ],
    ids=["not set", "blank, as Compose passes them", "spaces", "only one set"],
)
async def test_without_a_key_the_page_is_read(monkeypatch, settings):
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    session = MockWaferSession({SEARCH_URL: MockResponse(PAGE, "text/html", 200, SEARCH_URL)})
    with _PATCH_SSRF, _patch_wafer(session), patch("fetchaller.ebay.api.httpx.AsyncClient") as api:
        result = await fetch_url(SEARCH_URL, timeout=_PARSER_BUDGET)
    assert result["content"].startswith("# eBay's page")
    api.assert_not_called()


async def _fetch_with_a_key(monkeypatch, client, url=SEARCH_URL, times=1, cache=None, redirect_to=""):
    monkeypatch.setenv("EBAY_CLIENT_ID", "fetchaller-test-invalid-id")
    monkeypatch.setenv("EBAY_CLIENT_SECRET", "fetchaller-test-invalid-secret")
    session = MockWaferSession({SEARCH_URL: MockResponse(PAGE, "text/html", 200, SEARCH_URL)})
    if redirect_to:
        session.responses[url] = _status_only(301, url, headers={"location": redirect_to})
    with _PATCH_SSRF, _patch_wafer(session), patch("fetchaller.ebay.api.httpx.AsyncClient", return_value=client):
        for _ in range(times):
            result = await fetch_url(url, timeout=_PARSER_BUDGET, cache=cache)
    return result["content"]


async def _fetch_together_with_a_key(monkeypatch, client, urls):
    monkeypatch.setenv("EBAY_CLIENT_ID", "fetchaller-test-invalid-id")
    monkeypatch.setenv("EBAY_CLIENT_SECRET", "fetchaller-test-invalid-secret")
    with (
        _PATCH_SSRF,
        _patch_wafer(MockWaferSession({})),
        patch("fetchaller.ebay.api.httpx.AsyncClient", return_value=client),
    ):
        return await asyncio.gather(*(fetch_url(url, timeout=_PARSER_BUDGET) for url in urls))


async def _search_with_a_key(monkeypatch, client, times=1):
    content = await _fetch_with_a_key(monkeypatch, client, times=times)
    assert "Read from the page." in content
    return content


def _token(value):
    return httpx.Response(200, json={"access_token": value, "expires_in": 7200})


def _recorded(name, status=200):
    return httpx.Response(status, content=(FIXTURES / name).read_bytes())


@pytest.fixture
def recorded_now(monkeypatch):
    """Whether an auction has ended is judged at the moment the answers were recorded, not by the wall clock."""

    class Then(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 26, 13, 31, tzinfo=tz)

    monkeypatch.setattr("fetchaller.ebay.api.datetime", Then)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("client", "note"),
    [
        (
            _client(httpx.Response(401, json=KEY_REFUSED)),
            "[eBay API refused the key (HTTP 401, invalid_client). Check EBAY_CLIENT_ID and EBAY_CLIENT_SECRET. "
            "Read from eBay's page instead.]\n\n",
        ),
        (
            _client(
                _token("fetchaller-test-invalid-1"),
                _token("fetchaller-test-invalid-2"),
                reads=[httpx.Response(401, json=TOKEN_REFUSED), httpx.Response(401, json=TOKEN_REFUSED)],
            ),
            "[eBay accepted the key but refused it the Browse API (HTTP 401, 1001). It may need eBay's approval for "
            "the Buy APIs. Read from eBay's page instead.]\n\n",
        ),
    ],
    ids=["the key", "the API"],
)
async def test_a_refused_key_reads_the_page_and_says_so_without_naming_the_key(monkeypatch, capsys, client, note):
    content = await _search_with_a_key(monkeypatch, client)
    assert content.startswith(note)
    assert "fetchaller-test-invalid" not in content + capsys.readouterr().err


@pytest.mark.asyncio
async def test_a_refused_key_is_not_tried_again_at_once(monkeypatch):
    client = _client(httpx.Response(401, json=KEY_REFUSED))
    content = await _search_with_a_key(monkeypatch, client, times=2)
    assert content.startswith("[eBay API refused the key (HTTP 401, invalid_client).")
    assert client.post.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{"total": 0}, {"total": 1, "itemSummaries": [{}], "warnings": [{}]}])
async def test_no_listings_or_a_filter_ebay_ignored_reads_the_page(monkeypatch, answer):
    client = _client(_token("token"), reads=[httpx.Response(200, json=answer)])
    assert (await _search_with_a_key(monkeypatch, client)).startswith("# eBay's page")


@pytest.mark.asyncio
async def test_a_token_is_kept_until_ebay_refuses_it(monkeypatch):
    empty = httpx.Response(200, json={"total": 0})
    client = _client(_token("first"), _token("second"), reads=[httpx.Response(401, json=TOKEN_REFUSED), empty, empty])
    await _search_with_a_key(monkeypatch, client, times=2)
    sent = [call.kwargs["headers"]["Authorization"] for call in client.get.await_args_list]
    assert sent == ["Bearer first", "Bearer second", "Bearer second"]


@pytest.mark.asyncio
async def test_a_search_gives_what_each_listing_says(monkeypatch, recorded_now):
    url = "https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5&_sop=10&_ipg=50"
    client = _client(_token("token"), reads=[_recorded("api_search_newest.json")])
    assert await _fetch_with_a_key(monkeypatch, client, url) == (
        "# raspberry pi 5 on eBay (ebay.com)\n\n"
        "eBay Search Results | about 9629 results in all categories\n\n"
        "1. Automatic 5V 8-Channel Relay Interface Board for Raspberry Pi & Arduino Projects\n"
        "   USD 14.99 (was USD 19.99) | New | Buy It Now | or Best Offer | Free delivery | Located in US | "
        "seller clicknmarket 99.4% positive (523) | listed 2026-12-26\n"
        "   https://www.ebay.com/itm/147744524783\n\n"
        "2. 7 Inch Touchscreen Monitor IPS, 5-Point Capacitive, Raspberry Pi PC, Mini Display\n"
        "   USD 91.04 (converted from EUR 84.99) | Neu | Buy It Now | delivery cost not given | Located in DE | "
        "seller traumpreisde 100.0% positive (16) | listed 2026-12-26\n"
        "   https://www.ebay.com/itm/900198459624\n\n"
        "3. raspberry pi 5 8gb with 128 gb micro sd with 10.1- screen- complete set\n"
        "   USD 82.00 | 13 bids · ends 2026-12-29 02:00 UTC | Used | delivery cost depends on the address | "
        "Located in US | seller luburk84 100.0% positive (12) | listed 2026-12-26\n"
        "   https://www.ebay.com/itm/206791449218\n\n"
        "4. Waveshare CSI FPC Flexible Cable For Raspberry Pi 5 22PIN To 15PIN 200m\n"
        "   USD 5.00 | 0 bids · ends 2026-12-31 01:44 UTC | New | +USD 8.00 delivery | Located in CN | "
        "seller core-craft-hub (0) | listed 2026-12-26\n"
        "   https://www.ebay.com/itm/287817312432\n\n"
        '5. Raspberry Pi 3, 4, 5 19" 1U Rack Mount (Modular)\n'
        "   USD 29.99 for one of several versions | New | Buy It Now | Local pickup | delivery cost not given | "
        "Located in US | seller techmix6425 100.0% positive (1105) | listed 2026-12-26\n"
        "   https://www.ebay.com/itm/147744250242\n\n"
        f"[Next page: {url}&_pgn=2]"
    )


@pytest.mark.asyncio
async def test_ebays_spelling_correction_is_named_above_the_results(monkeypatch):
    client = _client(_token("token"), reads=[_recorded("api_search_misspelled.json")])
    content = await _fetch_with_a_key(monkeypatch, client)
    notice = "Including results for raspberry pi 5 8gb board. Search instead for rasbery pie 5 8gb bord"
    assert f"\n\n## {notice}\n\n1. " in content


@pytest.mark.asyncio
async def test_a_search_in_all_categories_links_to_the_one_ebays_page_may_show(monkeypatch):
    client = _client(_token("token"), reads=[_recorded("api_search_misspelled.json")])
    assert (
        "| about 34 results in all categories\n\neBay's own page often shows only one category, here probably "
        f"PC Desktops & All-In-Ones (179): {SEARCH_URL}&_sacat=179\n\n"
    ) in await _fetch_with_a_key(monkeypatch, client)


@pytest.mark.asyncio
async def test_a_list_price_is_not_called_an_earlier_price(monkeypatch):
    client = _client(_token("token"), reads=[_recorded("api_search_240_first.json")])
    content = await _fetch_with_a_key(monkeypatch, client, "https://www.ebay.com/sch/i.html?_nkw=thinkpad+t480&_ipg=120")
    assert "\n   USD 236.99 (list price USD 1745.99) | " in content


@pytest.mark.asyncio
async def test_a_page_of_240_is_asked_for_in_two_calls_and_lists_nothing_twice(monkeypatch):
    client = _client(
        _token("token"), reads=[_recorded("api_search_240_first.json"), _recorded("api_search_240_second.json")]
    )
    url = "https://www.ebay.com/sch/i.html?_nkw=thinkpad+t480&_ipg=240"
    content = await _fetch_with_a_key(monkeypatch, client, url)
    asked = [call.kwargs["params"] for call in client.get.await_args_list]
    assert [(params["limit"], params["offset"]) for params in asked] == [("120", "0"), ("120", "120")]
    titles = [line[:46] for line in content.splitlines() if line[:1].isdigit()]
    assert titles == [
        "1. Lenovo Thinkpad T480s i5 (8th Gen) 8Gb 256G",
        "2. Lenovo ThinkPad T480s i7-8650U 8GB RAM 256G",
        "3. AS IS! Lenovo ThinkPad T480 i5-7300 NO RAM!",
        "4. Lenovo ThinkPad T480s i5-8350U 16GB No HD N",
    ]
    assert content.endswith(f"[Next page: {url}&_pgn=2]")


@pytest.mark.asyncio
async def test_ten_listings_opened_together_are_all_read_from_the_api(monkeypatch):
    monkeypatch.setattr("fetchaller.ebay.api._API_SECONDS", 2)
    for limiter in all_limiters():
        monkeypatch.setattr(limiter, "_min_interval", SHIPPED_INTERVALS.get(id(limiter), 0))
    client, together = _client(_token("token")), asyncio.Barrier(10)

    async def answer_once_all_ten_have_asked(*args, **kwargs):
        await together.wait()
        return _recorded("api_listing.json")

    client.get.side_effect = answer_once_all_ten_have_asked
    urls = [f"https://www.ebay.com/itm/25791469197{digit}" for digit in range(10)]
    answers = await _fetch_together_with_a_key(monkeypatch, client, urls)
    assert all(answer["content"].startswith("# Raspberry Pi 5 8GB RAM Board") for answer in answers)


@pytest.mark.asyncio
async def test_a_listing_gives_its_facts_specifics_and_description(monkeypatch):
    client = _client(_token("token"), reads=[_recorded("api_listing.json")])
    assert await _fetch_with_a_key(monkeypatch, client, "https://www.ebay.com/itm/257914691975") == (
        "# Raspberry Pi 5 8GB RAM Board - Brand New Sealed In Box\n\n"
        "**Price:** USD 169.99\n"
        "**Buying options:** Buy It Now, Best Offer\n"
        "**Condition:** New\n"
        "**Available:** 8\n"
        "**Sold:** 12\n"
        "**Seller:** payne317 100.0% positive (455)\n"
        "**Location:** Marietta, Georgia, US\n"
        "**Ships to:** United States\n"
        "**Delivery:** cost depends on the address\n"
        "**Returns:** not accepted\n"
        "**Category:** Computers/Tablets & Networking > Desktops & All-In-Ones > PC Desktops & All-In-Ones\n"
        "**Link:** https://www.ebay.com/itm/257914691975\n\n"
        "## Item specifics\n\n"
        "- **Brand:** Raspberry Pi\n"
        "- **Type:** Desktop\n"
        "- **RAM Size:** 8 GB\n"
        "- **FCC ID:** 2ABCB-RPI5\n"
        "- **Hard Drive Capacity:** 8 GB\n"
        "- **Country of Origin:** United Kingdom\n\n"
        "## Item description from the seller\n\n"
        "> Like the description says.  Brand new, sealed boxes."
    )


@pytest.mark.asyncio
async def test_a_listing_with_several_versions_gives_each_one(monkeypatch):
    client = _client(
        _token("token"),
        reads=[_recorded("api_versions_refused_as_listing.json", 400), _recorded("api_versions.json")],
    )
    content = await _fetch_with_a_key(monkeypatch, client, VERSIONS_URL)
    assert client.get.await_args.kwargs["params"] == {"item_group_id": "197428162874"}
    assert content.startswith("# Raspberry pie 5 NAS enclosure case.\n\n**Buying options:** Buy It Now\n")
    assert (
        "## Versions\n\n"
        "| Color | Price | Available | Sold | Link |\n"
        "| --- | --- | --- | --- | --- |\n"
        f"| Black | USD 40.00 | 7 | 35 | {VERSIONS_URL}?var=496790404998 |\n"
        f"| Blue | USD 40.00 | 11 | 11 | {VERSIONS_URL}?var=496790404999 |\n"
        f"| Gray + Lime Green | USD 55.00 | 13 | 3 | {VERSIONS_URL}?var=497323521893 |\n\n"
        "## Item description from the seller\n\n> **This is just the case"
    ) in content


@pytest.mark.asyncio
async def test_an_auction_that_ended_without_a_bid_is_neither_sold_nor_available(monkeypatch, recorded_now):
    client = _client(_token("token"), reads=[_recorded("api_listing_ended.json")])
    content = await _fetch_with_a_key(monkeypatch, client, "https://www.ebay.com/itm/307343482095")
    assert (
        "**Starting bid:** USD 1.26 (converted from GBP 0.99) · 0 bids · ended 2026-12-26 13:29 UTC\n"
        "**Buying options:** Auction\n"
        "**Condition:** Good\n"
        "**Sold:** 0\n"
    ) in content


@pytest.mark.asyncio
async def test_the_postal_code_is_sent_only_when_set_and_gives_the_delivery_cost(monkeypatch):
    url = "https://www.ebay.com/itm/327502178745"
    client = _client(_token("token"), reads=[_recorded("api_listing_with_address.json")] * 2)
    await _fetch_with_a_key(monkeypatch, client, url)
    monkeypatch.setenv("SHOPPING_POSTAL_CODE", "10001")
    content = await _fetch_with_a_key(monkeypatch, client, url)
    sent = [call.kwargs["headers"].get("X-EBAY-C-ENDUSERCTX") for call in client.get.await_args_list]
    assert sent == [None, "contextualLocation=country%3DUS%2Czip%3D10001"]
    assert (
        "**Delivery:** +USD 10.42 delivery, USPS Ground Advantage, arrives 2026-12-30 to 2027-01-05; local pickup\n"
    ) in content


@pytest.mark.asyncio
async def test_a_link_shared_from_ebays_app_is_answered_by_the_api(monkeypatch):
    client = _client(_token("token"), reads=[_recorded("api_listing.json")])
    listing = "https://www.ebay.com/itm/257914691975"
    target = f"{listing}?mkcid=16&widget_ver=artemis&media=COPY"
    content = await _fetch_with_a_key(monkeypatch, client, "https://ebay.io/m/AbCdEf", redirect_to=target)
    assert content.startswith(f"[Redirected to: {target}]\n\n# ")
    assert f"**Link:** {listing}\n" in content


@pytest.mark.asyncio
async def test_a_shared_link_says_each_time_that_the_key_was_refused(monkeypatch):
    client = _client(httpx.Response(401, json=KEY_REFUSED))
    content = await _fetch_with_a_key(
        monkeypatch, client, "https://ebay.io/m/AbCdEf", times=2, cache=ResponseCache(), redirect_to=SEARCH_URL
    )
    assert content.startswith("[eBay API refused the key (HTTP 401, invalid_client).")
    assert f"Read from eBay's page instead.]\n\n[Redirected to: {SEARCH_URL}]\n\n# eBay's page" in content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("item_id", "recording", "delivery"),
    [
        ("860130165783", "api_listing_excludes_canada.json", "does not ship to CA"),
        ("257914691975", "api_listing.json", "may not ship to CA; ask the seller"),
    ],
    ids=["excluded by the seller", "not among the countries named"],
)
async def test_a_listing_that_may_not_reach_the_buyer_says_so(monkeypatch, item_id, recording, delivery):
    monkeypatch.setenv("SHOPPING_COUNTRY", "CA")
    monkeypatch.setenv("SHOPPING_POSTAL_CODE", "K1A 0B1")
    client = _client(_token("token"), reads=[_recorded(recording)])
    content = await _fetch_with_a_key(monkeypatch, client, f"https://www.ebay.com/itm/{item_id}")
    assert f"**Ships to:** United States\n**Delivery:** {delivery}\n" in content
    sent = client.get.await_args.kwargs["headers"]["X-EBAY-C-ENDUSERCTX"]
    assert sent == "contextualLocation=country%3DCA%2Czip%3DK1A%200B1"


@pytest.mark.asyncio
async def test_a_listing_whose_description_did_not_convert_is_not_kept(monkeypatch):
    monkeypatch.setattr("fetchaller.ebay.api._DESCRIPTION_SECONDS", 0)
    refused, versions = _recorded("api_versions_refused_as_listing.json", 400), _recorded("api_versions.json")
    client = _client(_token("token"), reads=[refused, versions] * 2)
    content = await _fetch_with_a_key(monkeypatch, client, VERSIONS_URL, times=2, cache=ResponseCache())
    assert content.endswith("The seller's description could not be converted.")
    assert client.get.await_count == 4
