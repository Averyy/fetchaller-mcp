"""Facebook Marketplace: the request form, the withheld-results guard, and reading a Marketplace page's own
search.

Recorded 2026-12-10, logged out. Pages are trimmed to the bytes the reader reads (the ``expectedPreloaders``
value and the stream scripts of the queries it reads, exactly as served); sellers' names and ids are
scrubbed, and the image host's edge label (``scontent-<pop>.xx``, chosen from the capturing IP) reads
``scontent.xx``.
- ``search_page_ottawa_kayak.trimmed.html``: https://www.facebook.com/marketplace/ottawa/search?query=kayak&minPrice=100&maxPrice=800
- ``search_page_ottawa_nomatch.trimmed.html``: https://www.facebook.com/marketplace/ottawa/search?query=qzxvjkwplmq
- ``browse_page_ottawa.trimmed.html``: https://www.facebook.com/marketplace/ottawa/
- ``search_replay_ottawa_kayak.json``: the kayak page's own query (doc_id and variables) sent over
  /api/graphql/ with ``__a=1`` and ``__comet_req=15``
- ``search_withheld_ottawa_kayak.json``: the same query sent without those two fields
"""

import dataclasses
import json
from pathlib import Path

import pytest
import wafer

from fetchaller.facebook_marketplace import graphql as g
from fetchaller.facebook_marketplace import page as fb_page
from fetchaller.facebook_marketplace import search as fb_search

_FIXTURES = Path(__file__).parent / "fixtures" / "facebook_marketplace"
KAYAK_URL = "https://www.facebook.com/marketplace/ottawa/search?query=kayak&minPrice=100&maxPrice=800"
KAYAK_PAGE = (_FIXTURES / "search_page_ottawa_kayak.trimmed.html").read_text()
NOMATCH_PAGE = (_FIXTURES / "search_page_ottawa_nomatch.trimmed.html").read_text()
BROWSE_PAGE = (_FIXTURES / "browse_page_ottawa.trimmed.html").read_text()
REPLAY_BODY = (_FIXTURES / "search_replay_ottawa_kayak.json").read_text()
WITHHELD_BODY = (_FIXTURES / "search_withheld_ottawa_kayak.json").read_text()


# ---------------------------------------------------------------------------
# GraphQL request form and body decoding
# ---------------------------------------------------------------------------


class _Resp:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status

    def raise_for_status(self):
        return None


class TestRequestForm:
    async def test_every_request_carries_the_comet_fields(self, monkeypatch):
        """Without __a and __comet_req the search answers 200 with its matches
        counted in the cursor and none of them served."""
        sent = {}

        class _Session:
            async def post(self, url, **kwargs):
                sent.update(kwargs["form"])
                return _Resp("")  # status only: the form is what is under test

        async def _session(seed=True):
            return _Session()

        monkeypatch.setattr(g, "_get_session", _session)
        with pytest.raises(wafer.WaferError):
            await g.graphql_request(g.DOC_ID_SEARCH, {"count": 24})

        assert sent["__a"] == "1"
        assert sent["__comet_req"] == "15"
        assert sent["doc_id"] == g.DOC_ID_SEARCH
        assert json.loads(sent["variables"]) == {"count": 24}


class TestDecodeBody:
    def test_single_document(self):
        data = g.decode_graphql_body(WITHHELD_BODY)
        assert data["extensions"]["is_final"] is True
        assert data["data"]["marketplace_search"]["feed_units"]["edges"] == []

    def test_not_an_object(self):
        with pytest.raises(ValueError):
            g.decode_graphql_body("[1, 2]")
        with pytest.raises(ValueError):
            g.decode_graphql_body("<html>")


class TestWithheld:
    def test_matched_but_not_served_is_an_error(self):
        # Re-checked 2026-12-10: without the Comet form fields the search still answers 200 with no edges and
        # a cursor counting 15 matches; with them, the same query served all 15.
        data = g.decode_graphql_body(WITHHELD_BODY)
        message = g.withheld_listings_error(data, g.parse_search_response(data))
        assert message.startswith("Facebook Marketplace matched 15 listings for this search but returned none")

    def test_genuine_empty_search_is_not(self):
        result = fb_page.parse_search_page(NOMATCH_PAGE).result
        assert g.parse_search_response(result) == []
        assert g.withheld_listings_error(result, []) is None

    def test_served_listings_are_not(self):
        data = g.decode_graphql_body(REPLAY_BODY)
        assert g.withheld_listings_error(data, g.parse_search_response(data)) is None

    def test_unreadable_cursor_raises_no_false_alarm(self):
        data = {"data": {"marketplace_search": {"feed_units": {"edges": [], "page_info": {"end_cursor": "opaque"}}}}}
        assert g.withheld_listings_error(data, []) is None
        assert g.matched_count({}) == 0


# ---------------------------------------------------------------------------
# Reading the page
# ---------------------------------------------------------------------------


class TestParseSearchPage:
    def test_search_page_carries_the_resolved_search_and_its_result(self):
        got = fb_page.parse_search_page(KAYAK_PAGE)

        # The slug as Facebook resolved it, not a free-text geocode.
        assert (got.latitude, got.longitude, got.location_id) == (45.4167, -75.7, "ottawa")
        assert got.city == "Ottawa"
        assert got.radius_km == 65
        assert got.doc_id == "29067770479589887"
        bounds = got.variables["params"]["browse_request_params"]
        # minPrice=100&maxPrice=800 in the URL: whole dollars, sent as cents.
        assert (bounds["filter_price_lower_bound"], bounds["filter_price_upper_bound"]) == (10000, 80000)
        titles = [item["title"] for item in g.parse_search_response(got.result)]
        assert titles[:3] == ["Kayak", "Pelican Magna Kayak", "2023 TUCKTEC 8' FOLDING KAYAK"]
        assert len(titles) == 15
        assert got.browse is None

    def test_browse_page_reads_its_streamed_feed(self):
        got = fb_page.parse_search_page(BROWSE_PAGE)

        assert got.result is None and got.doc_id == ""
        assert (got.latitude, got.longitude, got.radius_km) == (45.4167, -75.7, 65)
        assert got.city == "Ottawa, Ontario"
        assert len(got.browse) == 26  # a top-picks unit of 20, then six single listings
        rows = [(i["title"], i.get("price"), i.get("location")) for i in got.browse]
        assert rows[0] == ("Échelle", "CA$75", "Gatineau, Quebec")
        assert rows[5] == ("Pc Parts", "FREE", "Ottawa, Ontario")
        # Single listings carry only amount_with_offset; CAD is scaled by 100.
        assert rows[21] == ("Nails", "CAD 55", "Ottawa, Ontario")
        assert got.browse[0]["url"] == "https://www.facebook.com/marketplace/item/1950952249208396/"

    def test_single_listing_keeps_the_price_it_was(self):
        # A single listing's strikethrough_price carries no currency of its own ({"amount_with_offset": "6000"});
        # it is the listing's. Requiring one dropped every reduction in the feed.
        churus = next(i for i in fb_page.parse_search_page(BROWSE_PAGE).browse if i["title"] == "Churus Cat Treats")
        assert (churus["price"], churus.get("original_price")) == ("CAD 50", "CAD 60")

    def test_page_url_is_the_desktop_page(self):
        assert fb_page._page_url("https://m.facebook.com/marketplace/ottawa/search?query=desk") == \
            "https://www.facebook.com/marketplace/ottawa/search?query=desk"


# ---------------------------------------------------------------------------
# The fetch path end to end (network faked at the page and GraphQL seams)
# ---------------------------------------------------------------------------


class TestSearchMarketplaceUrl:
    @staticmethod
    def _install(monkeypatch, page, graphql=None, geocode=None):
        calls = {"graphql": [], "geocode": []}

        async def _page(url):
            return page

        async def _graphql(doc_id, variables):
            calls["graphql"].append((doc_id, variables))
            return await graphql(doc_id, variables)

        async def _geocode(text):
            calls["geocode"].append(text)
            return geocode

        monkeypatch.setattr(fb_search, "fetch_search_page", _page)
        monkeypatch.setattr(fb_search, "graphql_request", _graphql)
        monkeypatch.setattr(fb_search, "geocode_location", _geocode)
        return calls

    async def test_streamed_result_is_rendered_without_another_request(self, monkeypatch):
        calls = self._install(monkeypatch, fb_page.parse_search_page(KAYAK_PAGE))

        out = await fb_search.search_marketplace(KAYAK_URL)

        assert out["content"].startswith(
            'Facebook Marketplace: "kayak" | Ottawa | 65km radius (Facebook also lists items from farther away)\n\n'
            "1. **Kayak**\n"
            "   CA$225 (was CA$275) | Gatineau, Quebec\n"
        )
        assert calls == {"graphql": [], "geocode": []}

    async def test_a_search_that_matches_nothing_says_so(self, monkeypatch):
        self._install(monkeypatch, fb_page.parse_search_page(NOMATCH_PAGE))
        out = await fb_search.search_marketplace("https://www.facebook.com/marketplace/ottawa/search?query=qzxvjkwplmq")
        assert out == {"content": 'Facebook Marketplace: "qzxvjkwplmq" | Ottawa | 65km\n\nNo listings found.'}

    async def test_search_the_page_ran_but_did_not_stream_is_replayed(self, monkeypatch):
        streamed = fb_page.parse_search_page(KAYAK_PAGE)
        page = dataclasses.replace(streamed, result=None)

        async def replay(doc_id, variables):
            assert (doc_id, variables) == (streamed.doc_id, streamed.variables)  # the recorded request
            return g.decode_graphql_body(REPLAY_BODY)

        calls = self._install(monkeypatch, page, graphql=replay)

        out = await fb_search.search_marketplace(KAYAK_URL)

        assert len(calls["graphql"]) == 1
        assert "1. **Kayak**\n   CA$225 (was CA$275) | Gatineau, Quebec\n" in out["content"]

    async def test_browse_page_renders_its_feed(self, monkeypatch):
        calls = self._install(monkeypatch, fb_page.parse_search_page(BROWSE_PAGE))
        out = await fb_search.search_marketplace("https://www.facebook.com/marketplace/ottawa/")

        assert out["content"].startswith(
            "Facebook Marketplace: Ottawa, Ontario | 65km | browse feed, first screen (26 listings, no search term)\n\n"
            "1. **Échelle**\n   CA$75 | Gatineau, Quebec\n"
        )
        assert calls == {"graphql": [], "geocode": []}

    async def test_empty_browse_feed_is_said_not_rendered_as_an_empty_market(self, monkeypatch):
        self._install(monkeypatch, fb_page.SearchPage(latitude=1.0, longitude=2.0, city="Ottawa", browse=[]))
        out = await fb_search.search_marketplace("https://www.facebook.com/marketplace/ottawa/")
        assert "carried no listings" in out["error"]

    async def test_without_the_page_prices_are_whole_units_sent_as_cents(self, monkeypatch):
        async def refused(doc_id, variables):
            raise wafer.WaferError("Server returned HTTP 500")

        calls = self._install(monkeypatch, None, graphql=refused,
                              geocode={"latitude": 45.4167, "longitude": -75.7, "name": "Ottawa, ON"})

        out = await fb_search.search_marketplace(KAYAK_URL)

        (doc_id, variables), = calls["graphql"]
        bounds = variables["params"]["browse_request_params"]
        assert (bounds["filter_price_lower_bound"], bounds["filter_price_upper_bound"]) == (10000, 80000)
        assert (bounds["filter_location_latitude"], bounds["filter_location_longitude"]) == (45.4167, -75.7)
        assert calls["geocode"] == ["ottawa"]
        assert out["error"].startswith("Facebook Marketplace search failed")
