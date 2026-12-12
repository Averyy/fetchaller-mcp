"""Kijiji GraphQL client (kijiji/api.py): URL detection, and Kijiji's answers rendered.

The answers are Kijiji's own, recorded 2026-12-10 from https://www.kijiji.ca/anvil/api (amounts in cents):
- ``search_cars_ottawa.json``: GetSearchResultsPageByUrl for https://www.kijiji.ca/b-cars-trucks/ottawa/c174l1700185
- ``search_apartments_ottawa.json``: for https://www.kijiji.ca/b-apartments-condos/ottawa/c37l1700185
- ``search_buysell_bike_ottawa.json``: for https://www.kijiji.ca/b-buy-sell/ottawa/bike/k0c10l1700185
- ``search_no_results.json``: for https://www.kijiji.ca/b-buy-sell/ottawa/qzxvjkwplmq/k0c10l1700185
- ``listing_1744313882.json``: GetListing for 1744313882
- ``listing_not_found.json``: GetListing for 1000000001, an id that names no listing
The three searches keep a few of their 40 listings each.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from wafer import WaferError, WaferTimeout

from fetchaller.kijiji.api import (
    _format_listing_detail,
    _format_listing_summary,
    _format_price,
    _format_search_results,
    extract_listing_id,
    get_listing,
    is_kijiji_listing,
    is_kijiji_search,
)

_FIXTURES = Path(__file__).parent / "fixtures" / "kijiji"


def _answer(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text())


CARS_URL = "https://www.kijiji.ca/b-cars-trucks/ottawa/c174l1700185"
LISTING_URL = "https://www.kijiji.ca/v-cars-trucks/ottawa/2025-chevrolet-silverado-1500-lt-crew-cab-4x45-3l-v8/1744313882"

LISTING = _answer("listing_1744313882.json")["data"]["listing"]
CARS = _answer("search_cars_ottawa.json")["data"]
APARTMENTS = {item["id"]: item for item in
              _answer("search_apartments_ottawa.json")["data"]["searchResultsPageByUrl"]["results"]["mainListings"]}
BUYSELL = {item["id"]: item for item in
           _answer("search_buysell_bike_ottawa.json")["data"]["searchResultsPageByUrl"]["results"]["mainListings"]}


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestURLDetection:
    def test_is_kijiji_search_category_page(self):
        assert is_kijiji_search("https://www.kijiji.ca/b-cars-trucks/ottawa/2017-golf-r/k0c174l1700185")

    def test_is_kijiji_search_bare_domain(self):
        assert is_kijiji_search("https://kijiji.ca/b-buy-sell/ottawa/c10l1700185")

    def test_is_kijiji_search_not_listing(self):
        assert not is_kijiji_search("https://www.kijiji.ca/v-cars-trucks/city/slug/1234567890")

    def test_is_kijiji_search_not_other_site(self):
        assert not is_kijiji_search("https://example.com/b-cars/page")

    def test_is_kijiji_listing_v_path(self):
        assert is_kijiji_listing("https://www.kijiji.ca/v-cars-trucks/ottawa/golf-r/1701831111")

    def test_is_kijiji_listing_bare_domain(self):
        assert is_kijiji_listing("https://kijiji.ca/v-cell-phone/ottawa/iphone/1701831111")

    def test_is_kijiji_listing_not_search(self):
        assert not is_kijiji_listing("https://www.kijiji.ca/b-cars-trucks/page/k0c174")

    def test_is_kijiji_listing_not_other_site(self):
        assert not is_kijiji_listing("https://example.com/v-cars/page/123")

    def test_extract_listing_id(self):
        url = "https://www.kijiji.ca/v-cars-trucks/ottawa/golf-r/1701831111"
        assert extract_listing_id(url) == "1701831111"

    def test_extract_listing_id_with_query(self):
        url = "https://www.kijiji.ca/v-cars-trucks/city/slug/1234567890?utm_source=foo"
        assert extract_listing_id(url) == "1234567890"

    def test_extract_listing_id_returns_none_for_search(self):
        url = "https://www.kijiji.ca/b-cars-trucks/city/k0c174"
        assert extract_listing_id(url) is None

    def test_extract_listing_id_returns_none_for_short_id(self):
        url = "https://www.kijiji.ca/v-cars/city/slug/1234"
        assert extract_listing_id(url) is None

    def test_extract_listing_id_trailing_slash(self):
        url = "https://www.kijiji.ca/v-cars-trucks/city/slug/1234567890/"
        assert extract_listing_id(url) == "1234567890"

    def test_extract_listing_id_hash_fragment(self):
        url = "https://www.kijiji.ca/v-cars-trucks/city/slug/1234567890#details"
        assert extract_listing_id(url) == "1234567890"


# ---------------------------------------------------------------------------
# Prices (amounts in cents)
# ---------------------------------------------------------------------------


class TestFormatPrice:
    def test_amount_in_cents_and_cad_needs_no_suffix(self):
        assert _format_price(LISTING["price"]) == "$39,899.00"

    def test_small_amount(self):
        assert _format_price(BUYSELL["1744084898"]["price"]) == "$3.00"

    def test_contact(self):
        """CONTACT is the API's type for a price the seller wants asked for."""
        assert _format_price(APARTMENTS["1741198299"]["price"]) == "Please Contact"


# ---------------------------------------------------------------------------
# A listing
# ---------------------------------------------------------------------------


class TestFormatListingDetail:
    def test_header_lines(self):
        md = _format_listing_detail(LISTING)
        assert md.startswith(
            "# 2025 CHEVROLET SILVERADO 1500 LT – CREW CAB 4X45.3L V8\n\n"
            "**Price:** $39,899.00\n"
            "**Location:** 1490 Dunning Road, Cumberland, ON\n"
            "**Posted:** Oct 03, 2026\n"
            "**Views:** 935\n"
        )

    def test_owner_listing_is_said_as_owner(self):
        # Kijiji types a private seller "FSBO" (for sale by owner); title-casing it printed "Fsbo". The listing's
        # own "For Sale By" attribute says Owner.
        md = _format_listing_detail(LISTING)
        assert "**Seller:** Owner\n" in md
        assert "Fsbo" not in md

    def test_description_details_images_and_link(self):
        md = _format_listing_detail(LISTING)
        assert "## Description\n\n2025 CHEVROLET SILVERADO 1500 LT – CREW CAB 4X4" in md
        assert "5.3L V8 | 10-SPEED AUTOMATIC | 48,376 KM" in md
        assert "## Details\n\n- **Condition:** Used\n- **Bluetooth:** Yes\n- **For Sale By:** Owner\n" in md
        assert "- **Drivetrain:** 4 x 4\n" in md
        assert md.endswith(
            "**Images:** 10\n\n"
            "https://www.kijiji.ca/v-cars-trucks/ottawa/2025-chevrolet-silverado-1500-lt-crew-cab-4x45-3l-v8/1744313882"
        )


# ---------------------------------------------------------------------------
# Search results
# ---------------------------------------------------------------------------


class TestFormatSearchResults:
    def test_vehicle_results(self):
        md = _format_search_results(CARS)
        assert md.startswith("**7,399 results** (showing 3)")
        assert (
            "1. **2025 CHEVROLET SILVERADO 1500 LT – CREW CAB 4X45.3L V8**\n"
            "   $39,899.00 -- Cumberland -- 48,376 km | 4x4 | 2025 -- Oct 03, 2026\n"
            "   https://www.kijiji.ca/v-cars-trucks/ottawa/2025-chevrolet-silverado-1500-lt-crew-cab-4x45-3l-v8/1744313882"
        ) in md
        # No drivetrain on this one: nothing is invented for it.
        assert "   $3,000.00 -- Moose Creek -- 292,071 km | 2009 -- Dec 10, 2026\n" in md

    def test_no_results(self):
        assert _format_search_results(_answer("search_no_results.json")["data"]) == "No results found."

    def test_missing_data(self):
        assert _format_search_results({}) == "No results found."


class TestFormatListingSummary:
    def test_studio_is_a_bachelor(self):
        md = _format_listing_summary(1, APARTMENTS["1742972080"])
        assert "   $1,755.00 -- Ottawa -- 1 ba | Bachelor | Apartment -- Sep 03, 2026\n" in md

    def test_bathroom_tenths_unit_type_and_area(self):
        """Bathrooms come in tenths: 15 is 1.5."""
        md = _format_listing_summary(2, APARTMENTS["1747332124"])
        assert "   $2,300.00 -- Ottawa -- 1.5 ba | 2 bd | Condo | 1,000 sqft -- Dec 10, 2026\n" in md

    def test_contact_price(self):
        md = _format_listing_summary(3, APARTMENTS["1741198299"])
        assert "   Please Contact -- Ottawa -- 1 ba | 1 bd | Apartment | 650 sqft -- Jul 27, 2026\n" in md

    @pytest.mark.parametrize(
        ("listing_id", "condition"),
        [("1739703830", "Used - Good"), ("1742298431", "Used - Fair"), ("1747327191", "New"),
         ("1744706886", "Like New")],
    )
    def test_condition_display_names(self, listing_id, condition):
        md = _format_listing_summary(1, BUYSELL[listing_id])
        assert f" -- Ottawa -- {condition} -- " in md


# ---------------------------------------------------------------------------
# get_listing entry point (Kijiji's recorded answers replayed)
# ---------------------------------------------------------------------------


class _Answer:
    def __init__(self, data: dict):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class _Replay:
    """A session that answers the one recorded request with its recorded answer."""

    def __init__(self, fixture: str, **expected_variables):
        self._data = _answer(fixture)
        self._expected = expected_variables
        self.sent: list[dict] = []

    async def post(self, url, *, headers, json, timeout):
        assert url == "https://www.kijiji.ca/anvil/api"
        self.sent.append(json)
        variables = json["variables"]
        for key, value in self._expected.items():
            actual = variables["searchResultsByUrlInput"]["url"] if key == "url" else variables[key]
            assert actual == value, (key, actual)
        return _Answer(self._data)


def _replaying(session):
    async def get_session():
        return session

    return patch("fetchaller.kijiji.api._get_session", get_session)


def _mock_session_error(error: Exception):
    """Patch _get_session to return a mock session whose post() raises an error."""
    mock_sess = AsyncMock()
    mock_sess.post.side_effect = error
    return patch("fetchaller.kijiji.api._get_session", return_value=mock_sess)


class TestGetListing:
    @pytest.mark.asyncio
    async def test_listing_url_returns_content(self):
        with _replaying(_Replay("listing_1744313882.json", listingId="1744313882")):
            result = await get_listing(LISTING_URL)
        assert result["content"].startswith("# 2025 CHEVROLET SILVERADO 1500 LT – CREW CAB 4X45.3L V8\n\n**Price:** $39,899.00")

    @pytest.mark.asyncio
    async def test_search_url_returns_content_and_pages_in_both_places(self):
        """Pagination must be nested in searchResultsByUrlInput AND passed as a separate variable."""
        session = _Replay("search_cars_ottawa.json", url=CARS_URL)
        with _replaying(session):
            result = await get_listing(CARS_URL)

        assert result["content"].startswith("**7,399 results** (showing 3)")
        variables = session.sent[0]["variables"]
        assert variables["searchResultsByUrlInput"]["pagination"] == {"offset": 0, "limit": 40}
        assert variables["pagination"] == {"offset": 0, "limit": 40}

    @pytest.mark.asyncio
    async def test_search_with_no_results_is_not_an_error(self):
        url = "https://www.kijiji.ca/b-buy-sell/ottawa/qzxvjkwplmq/k0c10l1700185"
        with _replaying(_Replay("search_no_results.json", url=url)):
            result = await get_listing(url)
        assert result == {"content": "No results found."}

    @pytest.mark.asyncio
    async def test_listing_not_found_reports_kijijis_error(self):
        url = "https://www.kijiji.ca/v-cars-trucks/ottawa/no-such-listing/1000000001"
        with _replaying(_Replay("listing_not_found.json", listingId="1000000001")):
            result = await get_listing(url)
        assert result == {
            "error": "Kijiji GraphQL error: Listing id is invalid or listing not found (ListingId=1000000001)"
        }

    @pytest.mark.asyncio
    async def test_unrecognized_url_returns_error(self):
        result = await get_listing("https://www.kijiji.ca/")
        assert "error" in result
        assert "Could not extract" in result["error"]

    @pytest.mark.asyncio
    async def test_listing_missing_id_returns_error(self):
        result = await get_listing("https://www.kijiji.ca/v-cars-trucks/city/slug/abc")
        assert "error" in result
        assert "Could not extract listing ID" in result["error"]

    @pytest.mark.asyncio
    async def test_http_error_returns_error(self):
        with _mock_session_error(WaferError("Server returned HTTP 500")):
            result = await get_listing("https://www.kijiji.ca/v-cars-trucks/city/slug/1234567890")
        assert "error" in result
        assert "500" in result["error"]

    @pytest.mark.asyncio
    async def test_timeout_returns_error(self):
        with _mock_session_error(WaferTimeout("https://www.kijiji.ca/", 15)):
            result = await get_listing("https://www.kijiji.ca/v-cars-trucks/city/slug/1234567890")
        assert "error" in result
        assert "timed out" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_raised_rate_limit_is_named_not_generic(self):
        from wafer import RateLimited

        with _mock_session_error(RateLimited("https://www.kijiji.ca/", retry_after=40.0)):
            result = await get_listing("https://www.kijiji.ca/v-cars-trucks/city/slug/1234567890")
        assert "rate limited" in result["error"].lower() and "40" in result["error"]
