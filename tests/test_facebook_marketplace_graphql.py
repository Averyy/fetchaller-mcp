"""Facebook Marketplace: URL detection, the GraphQL request variables, and Facebook's answers read.

Answers recorded 2026-12-10 from https://www.facebook.com/api/graphql/ (logged out). Sellers' names and ids
are scrubbed, and the image host's edge label (``scontent-<pop>.xx``, chosen from the capturing IP) reads
``scontent.xx``; the listing detail keeps the fields the reader reads and drops the seller and the listing's
map position.
- ``search_replay_ottawa_kayak.json``: the search the page
  https://www.facebook.com/marketplace/ottawa/search?query=kayak&minPrice=100&maxPrice=800 runs
  (doc_id 29067770479589887, its own variables), sent as the page sends it.
- ``listing_28591161730557064.json`` / ``..._images.json``: the listing detail and photo queries for
  https://www.facebook.com/marketplace/item/28591161730557064/.
- ``search_replay_toronto_desk_radius5.json`` (2026-12-24): "desk", newest first, radius 5 km around
  43.6532,-79.3832 (central Toronto); three listings, without sellers, photos and tracking.
"""

import json
from pathlib import Path

from fetchaller.content.facebook_marketplace import (
    extract_listing_id,
    extract_location_from_url,
    extract_price_filters,
    extract_search_query,
    is_facebook_marketplace,
    is_facebook_marketplace_listing,
    is_facebook_marketplace_search,
)
from fetchaller.facebook_marketplace import graphql as g
from fetchaller.facebook_marketplace import listing as fb_listing
from fetchaller.facebook_marketplace.graphql import (
    build_listing_variables,
    build_search_variables,
    parse_listing_images,
    parse_listing_response,
    parse_search_response,
)
from fetchaller.facebook_marketplace.search import format_search_results
from fetchaller.marketplace.search import search_marketplace as unified_search

_FIXTURES = Path(__file__).parent / "fixtures" / "facebook_marketplace"
SEARCH_ANSWER = g.decode_graphql_body((_FIXTURES / "search_replay_ottawa_kayak.json").read_text())
LISTING_ID = "28591161730557064"
DETAIL_ANSWER = json.loads((_FIXTURES / f"listing_{LISTING_ID}.json").read_text())
IMAGES_ANSWER = json.loads((_FIXTURES / f"listing_{LISTING_ID}_images.json").read_text())

# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestIsFacebookMarketplace:
    def test_marketplace_root(self):
        assert is_facebook_marketplace("https://www.facebook.com/marketplace/")

    def test_marketplace_search(self):
        assert is_facebook_marketplace("https://www.facebook.com/marketplace/search/?query=bicycle")

    def test_marketplace_city(self):
        assert is_facebook_marketplace("https://www.facebook.com/marketplace/vancouver/")

    def test_marketplace_item(self):
        assert is_facebook_marketplace("https://www.facebook.com/marketplace/item/1234567890/")

    def test_mobile(self):
        assert is_facebook_marketplace("https://m.facebook.com/marketplace/search/?query=bike")

    def test_web_subdomain(self):
        assert is_facebook_marketplace("https://web.facebook.com/marketplace/search/?query=bike")

    def test_non_marketplace(self):
        assert not is_facebook_marketplace("https://www.facebook.com/groups/123/")

    def test_non_facebook(self):
        assert not is_facebook_marketplace("https://example.com/marketplace/")


class TestIsFacebookMarketplaceSearch:
    def test_search_with_query(self):
        assert is_facebook_marketplace_search("https://www.facebook.com/marketplace/search/?query=bicycle")

    def test_city_search(self):
        assert is_facebook_marketplace_search("https://www.facebook.com/marketplace/vancouver/search/?query=bicycle")

    def test_city_browse(self):
        assert is_facebook_marketplace_search("https://www.facebook.com/marketplace/vancouver/")

    def test_root_browse(self):
        assert is_facebook_marketplace_search("https://www.facebook.com/marketplace/")

    def test_root_browse_no_trailing_slash(self):
        assert is_facebook_marketplace_search("https://www.facebook.com/marketplace")

    def test_numeric_location_search(self):
        assert is_facebook_marketplace_search("https://www.facebook.com/marketplace/108565719168398/search/?query=bike")

    def test_numeric_location_browse(self):
        assert is_facebook_marketplace_search("https://www.facebook.com/marketplace/108565719168398/")

    def test_item_not_search(self):
        assert not is_facebook_marketplace_search("https://www.facebook.com/marketplace/item/123/")

    def test_create_not_search(self):
        assert not is_facebook_marketplace_search("https://www.facebook.com/marketplace/create/")

    def test_you_not_search(self):
        assert not is_facebook_marketplace_search("https://www.facebook.com/marketplace/you/selling/")

    def test_categories_not_search(self):
        assert not is_facebook_marketplace_search("https://www.facebook.com/marketplace/categories/")

    def test_category_not_search(self):
        assert not is_facebook_marketplace_search("https://www.facebook.com/marketplace/category/vehicles")

    def test_search_with_price_filters(self):
        assert is_facebook_marketplace_search(
            "https://www.facebook.com/marketplace/search/?query=bike&minPrice=100&maxPrice=500"
        )


class TestIsFacebookMarketplaceListing:
    def test_listing(self):
        assert is_facebook_marketplace_listing("https://www.facebook.com/marketplace/item/1234567890/")

    def test_search_not_listing(self):
        assert not is_facebook_marketplace_listing("https://www.facebook.com/marketplace/search/?query=x")


class TestExtractListingId:
    def test_extracts_id(self):
        assert extract_listing_id("https://www.facebook.com/marketplace/item/1234567890/") == "1234567890"

    def test_no_id(self):
        assert extract_listing_id("https://www.facebook.com/marketplace/search/") is None


class TestExtractSearchQuery:
    def test_with_query(self):
        assert extract_search_query("https://www.facebook.com/marketplace/search/?query=bicycle") == "bicycle"

    def test_no_query(self):
        assert extract_search_query("https://www.facebook.com/marketplace/vancouver/") == ""

    def test_query_with_spaces(self):
        assert extract_search_query("https://www.facebook.com/marketplace/search/?query=road+bike") == "road bike"


class TestExtractLocationFromUrl:
    def test_city_search(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/vancouver/search/") == "vancouver"

    def test_city_browse(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/vancouver/") == "vancouver"

    def test_no_city(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/search/?query=x") == ""

    def test_item_not_city(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/item/123/") == ""

    def test_numeric_location(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/108565719168398/search/") == "108565719168398"

    def test_category_not_location(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/category/vehicles") == ""

    def test_create_not_location(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/create/") == ""

    def test_hyphenated_city(self):
        assert extract_location_from_url("https://www.facebook.com/marketplace/new-york/") == "new-york"


class TestExtractPriceFilters:
    def test_both_prices(self):
        min_p, max_p = extract_price_filters("https://www.facebook.com/marketplace/search/?query=bike&minPrice=100&maxPrice=500")
        assert min_p == 100
        assert max_p == 500

    def test_min_only(self):
        min_p, max_p = extract_price_filters("https://www.facebook.com/marketplace/search/?query=bike&minPrice=100")
        assert min_p == 100
        assert max_p is None

    def test_no_prices(self):
        min_p, max_p = extract_price_filters("https://www.facebook.com/marketplace/search/?query=bike")
        assert min_p is None
        assert max_p is None

    def test_invalid_price(self):
        min_p, max_p = extract_price_filters("https://www.facebook.com/marketplace/search/?minPrice=abc")
        assert min_p is None
        assert max_p is None


# ---------------------------------------------------------------------------
# GraphQL variable building
# ---------------------------------------------------------------------------


class TestBuildSearchVariables:
    def test_basic(self):
        result = build_search_variables("bicycle", latitude=45.4167, longitude=-75.7)
        assert result["count"] == 24
        params = result["params"]
        assert params["bqf"]["query"] == "bicycle"
        browse = params["browse_request_params"]
        assert browse["filter_location_latitude"] == 45.4167
        assert browse["filter_location_longitude"] == -75.7
        assert browse["filter_radius_km"] == 50
        # custom_request_params required by GraphQL schema
        assert params["custom_request_params"]["surface"] == "SEARCH"

    def test_price_filters(self):
        result = build_search_variables("bike", min_price=1000, max_price=5000)
        browse = result["params"]["browse_request_params"]
        assert browse["filter_price_lower_bound"] == 1000
        assert browse["filter_price_upper_bound"] == 5000

    def test_no_price_filters_uses_defaults(self):
        result = build_search_variables("bike")
        browse = result["params"]["browse_request_params"]
        assert browse["filter_price_lower_bound"] == 0
        assert browse["filter_price_upper_bound"] == 214748364700

    def test_min_price_zero_not_replaced(self):
        """min_price=0 should stay 0, not become the default."""
        result = build_search_variables("bike", min_price=0)
        browse = result["params"]["browse_request_params"]
        assert browse["filter_price_lower_bound"] == 0


class TestBuildListingVariables:
    def test_contains_target_id(self):
        result = build_listing_variables("1234567890")
        assert result["targetId"] == "1234567890"
        assert result["feedbackSource"] == 56
        assert result["feedLocation"] == "MARKETPLACE_MEGAMALL"
        assert result["scale"] == 2

    def test_relay_providers_present(self):
        result = build_listing_variables("123")
        relay_keys = [k for k in result if k.startswith("__relay_internal__pv__")]
        assert len(relay_keys) >= 8


# ---------------------------------------------------------------------------
# Search answer
# ---------------------------------------------------------------------------


class TestParseSearchResponse:
    def test_parses_listings_with_their_original_price(self):
        listings = parse_search_response(SEARCH_ANSWER)

        assert len(listings) == 15
        first = listings[0]
        assert (first["id"], first["title"], first["price"], first["original_price"], first["location"]) == (
            LISTING_ID, "Kayak", "CA$225", "CA$275", "Gatineau, Quebec",
        )
        assert first["url"] == f"https://www.facebook.com/marketplace/item/{LISTING_ID}/"
        assert "original_price" not in listings[1]
        assert [item.get("status") for item in listings] == [None] * 15

    def test_missing_data(self):
        assert parse_search_response({}) == []


class TestFormatSearchResults:
    def test_recorded_search(self):
        result = format_search_results(parse_search_response(SEARCH_ANSWER), "kayak", "Ottawa", 65)
        assert result.startswith(
            'Facebook Marketplace: "kayak" | Ottawa | 65km radius (Facebook also lists items from farther away)\n\n'
            "1. **Kayak**\n"
            "   CA$225 (was CA$275) | Gatineau, Quebec\n"
            f"   https://www.facebook.com/marketplace/item/{LISTING_ID}/\n\n"
            "2. **Pelican Magna Kayak**\n"
            "   CA$300 | Ottawa, Ontario\n"
        )

    def test_empty_results(self):
        result = format_search_results([], "kayak", "Ottawa")
        assert result == 'Facebook Marketplace: "kayak" | Ottawa | 50km\n\nNo listings found.'

    def test_no_query_header(self):
        result = format_search_results([], "", "Ottawa")
        assert result.startswith("Facebook Marketplace: Ottawa | 50km")


# ---------------------------------------------------------------------------
# Listing detail
# ---------------------------------------------------------------------------


class TestParseListingResponse:
    def test_parses_basic_fields(self):
        listing = parse_listing_response(DETAIL_ANSWER)
        assert listing["id"] == LISTING_ID
        assert listing["title"] == "Kayak"
        assert (listing["price"], listing["price_amount"], listing["price_currency"]) == ("CA$225", "225.00", "CAD")
        assert listing["description"] == "Kayak usage pratiquement jamais servi en bonne état"
        assert listing["location"] == "Gatineau, QC"
        assert listing["condition"] == "Used - Good"
        assert listing["category"] == "Sports & Outdoors"
        assert listing["taxonomy"] == "sports > outdoor-recreation-gear > water-sports-boating-gear > kayaks"
        assert listing["delivery"] == ["IN_PERSON"]
        assert listing["status"] == "Available"
        assert listing["url"] == f"https://www.facebook.com/marketplace/item/{LISTING_ID}/"

    def test_reduced_price_keeps_the_price_it_was(self):
        # The detail query names the old price formattedAmountWithoutDecimals, not the search's field name, so
        # the listing page dropped the reduction its search result showed.
        assert parse_listing_response(DETAIL_ANSWER)["original_price"] == "CA$275"

    def test_empty_response(self):
        assert parse_listing_response({}) is None


class TestParseListingImages:
    def test_parses_images(self):
        images = parse_listing_images(IMAGES_ANSWER)
        assert len(images) == 2
        assert images[0]["uri"] == (
            "https://scontent.xx.fbcdn.net/v/t39.84726-6/932943730_2571349106689220_1845034233471735775_n.jpg"
            "?stp=dst-jpg_p720x720_tt6&_nc_cat=110&_nc_map=urlgen_bucketless&ccb=1-7&_nc_sid=92e707"
            "&_nc_ohc=M21_Twk4iTMQ7kNvwGDdhB_&_nc_oc=AdrQYCLETHue8412cG-y159fJX2n6sMipv7NFDD5HCvDV16dwdC2CNxdVrzpker3HFU"
            "&_nc_zt=14&_nc_ht=scontent.xx&_nc_gid=4aBONurPoT4-B8EvWtkXiw&_nc_ss=7a389"
            "&oh=00_AQWGpYum-U7Iy8rJsS7-p8osxJp5oGCaCfRWE3YZVvh0uw&oe=6B20F149"
        )
        assert (images[0]["width"], images[0]["height"]) == (720, 960)
        assert images[1]["alt"] == "No photo description available."

    def test_missing_data(self):
        assert parse_listing_images({}) == []


class TestGetListing:
    async def test_detail_and_photos_are_rendered(self, monkeypatch):
        """The two recorded queries, answered with their recorded answers."""
        answers = {
            (g.DOC_ID_LISTING, json.dumps(build_listing_variables(LISTING_ID))): DETAIL_ANSWER,
            (g.DOC_ID_LISTING_IMAGES, json.dumps({"targetId": LISTING_ID})): IMAGES_ANSWER,
        }

        async def replay(doc_id, variables):
            return answers[(doc_id, json.dumps(variables))]

        monkeypatch.setattr(fb_listing, "graphql_request", replay)
        content = (await fb_listing.get_listing(LISTING_ID))["content"]

        assert content.startswith(
            "# Kayak\n\n"
            "**Price:** CA$225 ~~CA$275~~\n"
            "**Condition:** Used - Good\n"
            "**Category:** Sports & Outdoors\n"
            "**Location:** Gatineau, QC\n"
            "**Delivery:** In Person\n"
            "**Listed:** November 29, 2026\n\n"
            "## Description\n\nKayak usage pratiquement jamais servi en bonne état\n\n"
            "## Photos (2)\n\n- [Photo 1](https://scontent.xx.fbcdn.net/"
        )
        assert content.endswith(f"**Link:** https://www.facebook.com/marketplace/item/{LISTING_ID}/")


class TestRadiusHeader:
    async def test_the_header_says_listings_from_outside_the_radius_are_included(self, monkeypatch):
        answer = json.loads((_FIXTURES / "search_replay_toronto_desk_radius5.json").read_text())

        async def geocode(location):
            return {"latitude": 43.6532, "longitude": -79.3832, "name": "Toronto, Ontario"}

        async def request(doc_id, variables):
            return answer

        monkeypatch.setattr(g, "geocode_location", geocode)
        monkeypatch.setattr(g, "graphql_request", request)

        out = await unified_search("desk", "toronto", platforms=["facebook"])

        assert "Toronto, Ontario | 50km radius (Facebook also lists items from farther away)" in out["content"]
        assert "Kitchener, Ontario" in out["content"]
