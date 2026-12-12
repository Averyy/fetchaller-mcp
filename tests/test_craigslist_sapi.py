"""Craigslist search: URL parsing, area ID resolution, and the SAPI answer read into a listing.

Fixtures recorded 2026-12-10 21:40:48 UTC:
- ``search_ottawa_bicycle.html``: GET https://www.craigslist.org/search/area/ottawa?cat=sss&query=bicycle,
  where https://ottawa.craigslist.org/search/sss?query=bicycle now redirects (301). The results JSON-LD,
  which carries every posting's map position, is trimmed.
- ``sapi_ottawa_bicycle.json``: GET https://sapi.craigslist.org/web/v8/postings/search?area_id=76&lang=en&
  searchPath=sss&query=bicycle, each posting's map position trimmed.
- ``listing_bike_battery.html``: a listing page; it names no area.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchaller.content.craigslist import is_craigslist_search_url
from fetchaller.craigslist import sapi
from fetchaller.craigslist.sapi import (
    _format_relative_time,
    cache_area_id,
    extract_area_id,
    get_area_name,
    get_cached_area_id,
    get_total_count,
    parse_sapi_items,
)
from fetchaller.craigslist.search import extract_search_params, format_search_results, search_craigslist

_FIXTURES = Path(__file__).parent / "fixtures" / "craigslist"
SEARCH_PAGE = (_FIXTURES / "search_ottawa_bicycle.html").read_text()
SAPI_BODY = (_FIXTURES / "sapi_ottawa_bicycle.json").read_text()
SAPI = json.loads(SAPI_BODY)
LISTING_PAGE = (_FIXTURES / "listing_bike_battery.html").read_text()
SAPI_URL = "https://sapi.craigslist.org/web/v8/postings/search?area_id=76&lang=en&searchPath=sss&query=bicycle"
# The moment SAPI answered (its own ``updated`` field and the response's Date header).
RECORDED_AT = 1796938848


@pytest.fixture
def recorded_now(monkeypatch):
    """Relative times are measured from the moment the answer was recorded, not from the wall clock."""
    monkeypatch.setattr(sapi, "time", SimpleNamespace(time=lambda: RECORDED_AT))


# ---------------------------------------------------------------------------
# URL detection and parsing
# ---------------------------------------------------------------------------


class TestIsCraigslistSearchUrl:
    def test_standard_search(self):
        assert is_craigslist_search_url("https://chicago.craigslist.org/search/sss?query=bicycle")

    def test_category_search(self):
        assert is_craigslist_search_url("https://sfbay.craigslist.org/search/cta?query=honda")

    def test_no_query(self):
        assert is_craigslist_search_url("https://vancouver.craigslist.org/search/sss")

    def test_listing_page_not_search(self):
        assert not is_craigslist_search_url("https://chicago.craigslist.org/chc/sss/d/some-item/12345.html")

    def test_non_craigslist(self):
        assert not is_craigslist_search_url("https://example.com/search/sss?query=bicycle")


class TestExtractSearchParams:
    def test_with_query(self):
        params = extract_search_params("https://chicago.craigslist.org/search/sss?query=bicycle")
        assert params["query"] == "bicycle"
        assert params["category"] == "sss"
        assert params["hostname"] == "chicago.craigslist.org"

    def test_without_query(self):
        params = extract_search_params("https://sfbay.craigslist.org/search/cta")
        assert params["query"] == ""
        assert params["category"] == "cta"

    def test_extra_params_forwarded(self):
        params = extract_search_params(
            "https://chicago.craigslist.org/search/sss?query=bike&min_price=100&max_price=500&sort=date"
        )
        assert params["extra_params"]["min_price"] == "100"
        assert params["extra_params"]["max_price"] == "500"
        assert params["extra_params"]["sort"] == "date"

    def test_not_search_url(self):
        assert extract_search_params("https://chicago.craigslist.org/chc/sss/d/item/123.html") is None

    def test_non_craigslist(self):
        assert extract_search_params("https://example.com/search/sss") is None


# ---------------------------------------------------------------------------
# Area ID extraction + caching
# ---------------------------------------------------------------------------


class TestExtractAreaId:
    def test_search_page_names_its_area(self):
        assert extract_area_id(SEARCH_PAGE) == 76

    def test_a_page_that_names_no_area(self):
        assert extract_area_id(LISTING_PAGE) is None


class TestAreaIdCache:
    def test_cache_miss(self):
        assert get_cached_area_id("unknown.craigslist.org") is None

    def test_cache_hit(self):
        cache_area_id("test-city.craigslist.org", 999)
        assert get_cached_area_id("test-city.craigslist.org") == 999


# ---------------------------------------------------------------------------
# The SAPI answer
# ---------------------------------------------------------------------------


class TestParseSapiItems:
    def test_postings_are_read_with_their_urls_prices_and_ages(self, recorded_now):
        items = parse_sapi_items(SAPI)

        assert len(items) == 12
        assert items[0] == {
            "title": "Giro Child Bike Helmet 46-50cm NEW",
            "url": "https://ottawa.craigslist.org/bop/d/ottawa-giro-child-bike-helmet-46-50cm/8014130307.html",
            "price_str": "",
            "location": "",
            "posted_str": "1h ago",
        }
        battery = items[5]
        assert battery["title"] == "e bike battery for ninebot Segway G30LP 40Volts"
        assert (battery["price_str"], battery["location"], battery["posted_str"]) == (
            "$240", "downtown on Cooper st", "20d ago",
        )
        # Past 30 days the date is printed instead.
        assert items[-1]["posted_str"] == "Oct 28"


class TestCountAndArea:
    def test_total_count(self):
        assert get_total_count(SAPI) == 12

    def test_area_name_capitalized_across_hyphens(self):
        assert get_area_name(SAPI) == "Ottawa-Hull-Gatineau"

    def test_malformed_answer_has_no_count_or_area(self):
        assert get_total_count({"data": {}}) is None
        assert get_area_name({"data": {}}) == ""


class TestFormatRelativeTime:
    @pytest.mark.parametrize(
        ("age", "expected"),
        [(300, "5m ago"), (7200, "2h ago"), (86400 * 3, "3d ago"), (-1000, "")],
    )
    def test_age(self, recorded_now, age, expected):
        assert _format_relative_time(RECORDED_AT - age) == expected

    def test_older_than_a_month_shows_the_date(self, recorded_now):
        assert _format_relative_time(RECORDED_AT - 86400 * 45) == "Oct 26"


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestFormatSearchResults:
    def test_recorded_search(self, recorded_now):
        result = format_search_results(parse_sapi_items(SAPI), "bicycle", get_area_name(SAPI), get_total_count(SAPI))

        assert result.startswith(
            'Craigslist: "bicycle" | Ottawa-Hull-Gatineau | 12 results\n\n'
            "1. Giro Child Bike Helmet 46-50cm NEW\n"
            "   1h ago\n"
            "   https://ottawa.craigslist.org/bop/d/ottawa-giro-child-bike-helmet-46-50cm/8014130307.html\n\n"
        )
        assert (
            "6. e bike battery for ninebot Segway G30LP 40Volts\n"
            "   $240 | downtown on Cooper st | 20d ago\n"
        ) in result

    def test_showing_x_of_y(self):
        """When total > items returned, show 'showing X of Y'."""
        items = [{"title": f"Item {i}", "price_str": "$100", "location": "", "posted_str": "", "url": ""}
                 for i in range(120)]
        result = format_search_results(items, "bicycle", "Ottawa-Hull-Gatineau", total=1787)
        assert "showing 120 of 1,787" in result

    def test_empty_results(self):
        result = format_search_results([], "bicycle", "Ottawa-Hull-Gatineau")
        assert result == 'Craigslist: "bicycle" | Ottawa-Hull-Gatineau | 0 results\n\nNo listings found.'
        # A search with no query names only the area.
        assert format_search_results([], "", "Ottawa-Hull-Gatineau").startswith("Craigslist: Ottawa-Hull-Gatineau |")

    def test_no_location_info(self):
        items = [{"title": "Bare Item", "price_str": "$50", "location": "",
                  "posted_str": "", "url": ""}]
        result = format_search_results(items, "test")
        assert "1. Bare Item" in result
        assert "$50" in result


# ---------------------------------------------------------------------------
# The search end to end (page and SAPI answers replayed)
# ---------------------------------------------------------------------------


class _Answer:
    def __init__(self, body: str):
        self.status_code = 200
        self.text = body

    def json(self):
        return json.loads(self.text)


class _SapiSession:
    def __init__(self):
        self.urls: list[str] = []

    async def get(self, url, **kwargs):
        self.urls.append(url)
        assert url == SAPI_URL, url  # only the recorded request has a recorded answer
        return _Answer(SAPI_BODY)


class TestSearchCraigslist:
    @pytest.mark.parametrize(
        "url",
        [
            "https://ottawa.craigslist.org/search/sss?query=bicycle",
            # The address bar's URL since Craigslist moved its searches (the 301 target above): the area is a
            # path segment and the category a ``cat`` parameter. It was read as category "area", and its area ID
            # cached under www.craigslist.org, where every other area's search would have reused it.
            "https://www.craigslist.org/search/area/ottawa?cat=sss&query=bicycle",
        ],
    )
    async def test_search_url_reads_the_area_then_sapi(self, monkeypatch, recorded_now, url):
        import fetchaller.tools.fetch as fetch_module

        pages: list[str] = []

        async def fake_fetch_url(url, **kwargs):
            pages.append(url)
            return {"content": SEARCH_PAGE}

        session = _SapiSession()

        async def fake_session():
            return session

        monkeypatch.setattr(sapi, "_area_id_cache", {})
        monkeypatch.setattr(fetch_module, "fetch_url", fake_fetch_url)
        monkeypatch.setattr(sapi, "_get_session", fake_session)

        result = await search_craigslist(url)

        assert pages == [url]
        assert session.urls == [SAPI_URL]
        assert result["content"].startswith('Craigslist: "bicycle" | Ottawa-Hull-Gatineau | 12 results\n\n1. Giro')
        assert get_cached_area_id("ottawa.craigslist.org") == 76
        assert get_cached_area_id("www.craigslist.org") is None
