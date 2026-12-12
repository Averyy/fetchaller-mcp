"""Tests for aartech.ca URL detection, page dispatch, and rendering.

aartech ships no prices in its HTML — listings mount a React app over an empty
container and product pages fill empty <template> elements from a script. Every
assertion about a price below is therefore an assertion that we read the site's
data rather than its markup.

Every page and API answer here is a real capture (2026-12-10 and 2026-12-11): pages are cut down to their
<title> and the inline scripts that carry the search ids and the product blob, and API answers lose their facet
aggregations and images. None of the 160 distinct catalogue rows captured carried a sale, volume breaks, a quote-only
or a hidden price, so those renderings have no test here.
"""

import json
from pathlib import Path

import pytest

from fetchaller.aartech import api
from fetchaller.aartech.api import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    _normalize_query,
    extract_listing_ids,
    extract_product,
    is_aartech,
    is_aartech_catalogue_url,
    resolve_window,
)
from fetchaller.aartech.search import render_listing, render_product, search_aartech

FIXTURES = Path(__file__).parent / "fixtures" / "aartech"
PRODUCT_URL = "https://www.aartech.ca/gen-50881102/genesis-24-4pr-cat-5e-utp-wire-1000ft-304-8m-box-ft6-cmp-yellow.html"


def _page(name: str) -> str:
    return (FIXTURES / name).read_text()


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class _Answer:
    def __init__(self, url: str, text: str, status: int = 200):
        self.url = url
        self.text = text
        self.status_code = status


class _Session:
    """Replays the recorded answer for each URL it is asked for, and remembers what was asked."""

    def __init__(self, answers: dict[str, tuple[int, str]]):
        self._answers = answers
        self.calls: list[tuple[str, dict]] = []

    async def get(self, url, **kwargs):
        self.calls.append((url, kwargs.get("headers") or {}))
        status, text = self._answers[url]
        return _Answer(url, text, status)


@pytest.fixture
def session(monkeypatch):
    def install(answers: dict[str, tuple[int, str]]) -> _Session:
        fake = _Session(answers)

        async def _get_session():
            return fake

        monkeypatch.setattr(api, "_get_session", _get_session)
        return fake

    return install


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------


class TestIsAartech:
    def test_www(self):
        assert is_aartech("https://www.aartech.ca/network-cable")

    def test_bare_domain(self):
        assert is_aartech("https://aartech.ca/network-cable")

    def test_other_site(self):
        assert not is_aartech("https://www.infinitecables.com/products/cat6")

    def test_lookalike_domain_is_not_matched(self):
        assert not is_aartech("https://aartech.ca.evil.example/network-cable")


class TestIsAartechCatalogueUrl:
    def test_category(self):
        assert is_aartech_catalogue_url("https://www.aartech.ca/network-cable?limit=24")

    def test_search(self):
        assert is_aartech_catalogue_url("https://www.aartech.ca/search?q=cat6")

    def test_product_with_html_suffix(self):
        assert is_aartech_catalogue_url("https://www.aartech.ca/gen-50881102/genesis-cat5e.html")

    def test_bare_slug_product_is_still_a_candidate(self):
        """A product and a category are the same URL shape here.

        ``/intermatic-dt200lt`` is a product and ``/network-cable`` a category,
        so neither may be excluded by shape — reading the page decides.
        """
        assert is_aartech_catalogue_url("https://www.aartech.ca/intermatic-dt200lt")

    def test_home_page_excluded(self):
        assert not is_aartech_catalogue_url("https://www.aartech.ca/")

    def test_content_page_excluded(self):
        assert not is_aartech_catalogue_url("https://www.aartech.ca/page/shipping")

    def test_cart_excluded(self):
        assert not is_aartech_catalogue_url("https://www.aartech.ca/cart")

    def test_exclusions_match_whole_segments_not_bare_prefixes(self):
        """`/cart` must not swallow a real category whose slug starts with it.

        A wrongly excluded category falls to the HTML path, which has no prices
        — silently, which is the whole failure this module exists to prevent.
        """
        assert is_aartech_catalogue_url("https://www.aartech.ca/cartridge-heaters")
        assert is_aartech_catalogue_url("https://www.aartech.ca/accountancy-supplies")

    def test_trailing_slash_does_not_defeat_an_exclusion(self):
        assert not is_aartech_catalogue_url("https://www.aartech.ca/page/")


# ---------------------------------------------------------------------------
# Page dispatch
# ---------------------------------------------------------------------------


class TestExtractListingIds:
    def test_category_page_ids(self):
        assert extract_listing_ids(_page("network_cable.html")) == ("3", "198")

    def test_keyword_search_has_no_filter(self):
        assert extract_listing_ids(_page("search.html")) == ("2", None)

    def test_product_page_has_no_search_app(self):
        assert extract_listing_ids(_page("product_gen_50881102.html")) is None


class TestExtractProduct:
    def test_reads_the_embedded_blob(self):
        blob = extract_product(_page("product_gen_50881102.html"))
        assert blob["part_number"] == "GEN-50881102"
        assert blob["price"] == "572.59"
        assert blob["uoms"][0]["text"] == "$572.59 CAD"

    def test_listing_page_has_no_product_blob(self):
        assert extract_product(_page("network_cable.html")) is None


class TestNormalizeQuery:
    def test_absent_limit_is_supplied(self):
        assert _normalize_query("", "1") == f"limit={DEFAULT_LIMIT}"

    def test_callers_limit_is_honoured(self):
        assert _normalize_query("limit=5", "1") == "limit=5"

    def test_non_term_params_pass_through_untouched(self):
        # The search app pushes its own parameters onto the address bar, so the
        # rest of the query string is already in the API's vocabulary.
        assert _normalize_query("page=2", "1") == "page=2&limit=24"

    def test_oversized_limit_is_capped(self):
        assert _normalize_query(f"limit={MAX_LIMIT * 10}", "1") == f"limit={MAX_LIMIT}"

    def test_junk_limit_falls_back_to_the_default(self):
        assert _normalize_query("limit=all", "1") == f"limit={DEFAULT_LIMIT}"


class TestSearchTermIsActuallyApplied:
    """`?q=` is ignored by the API and must never be forwarded as-is.

    Every spelling of a plain keyword param returns the full 3,432-product
    catalogue, which renders as a perfectly plausible "Search Results" page for
    a term nobody searched. The site's own autocomplete navigates to
    `search?controls[{searchControlId}]=term`, which really does filter.
    """

    def test_plain_term_is_rewritten_to_the_control(self):
        assert _normalize_query("q=cat6", "1") == "controls[1]=cat6&limit=24"

    def test_every_natural_spelling_is_rewritten(self):
        for key in ("q", "query", "search", "keyword", "keywords", "term"):
            assert _normalize_query(f"{key}=cat6", "1") == "controls[1]=cat6&limit=24"

    def test_control_id_from_the_page_is_used(self):
        assert _normalize_query("q=cat6", "7") == "controls[7]=cat6&limit=24"

    def test_an_explicit_control_param_is_left_alone(self):
        assert _normalize_query("controls[1]=cat6", "1") == "controls[1]=cat6&limit=24"

    def test_a_term_that_cannot_be_applied_raises_rather_than_lying(self):
        with pytest.raises(LookupError):
            _normalize_query("q=cat6", None)

    def test_a_termless_listing_needs_no_control(self):
        # `/search` with no term is a legitimate browse-everything page.
        assert _normalize_query("page=2", None) == "page=2&limit=24"


class TestResolveWindow:
    def test_defaults(self):
        assert resolve_window("") == (1, DEFAULT_LIMIT)

    def test_page_and_limit(self):
        assert resolve_window("page=3&limit=5") == (3, 5)

    def test_limit_is_clamped_like_the_request(self):
        assert resolve_window(f"limit={MAX_LIMIT * 10}") == (1, MAX_LIMIT)

    def test_junk_values_fall_back(self):
        assert resolve_window("page=abc&limit=xyz") == (1, DEFAULT_LIMIT)


class TestFetchCataloguePage:
    @pytest.mark.asyncio
    async def test_category_page_reads_its_listing_from_the_search_api(self, session):
        fake = session({
            "https://www.aartech.ca/network-cable": (200, _page("network_cable.html")),
            "https://www.aartech.ca/api/search/3/198?limit=24": (200, (FIXTURES / "network_cable_api.json").read_text()),
        })
        result = await search_aartech("https://www.aartech.ca/network-cable")

        assert result["content"].startswith("Aartech Canada | Network Cable | 13 products")
        assert fake.calls[1] == ("https://www.aartech.ca/api/search/3/198?limit=24", {"api-key": "zs-search"})

    @pytest.mark.asyncio
    async def test_keyword_search_goes_through_the_pages_search_control(self, session):
        url = "https://www.aartech.ca/search?q=cat6&limit=5&page=23"
        endpoint = "https://www.aartech.ca/api/search/2?page=23&controls[1]=cat6&limit=5"
        fake = session({
            url: (200, _page("search.html")),
            endpoint: (200, (FIXTURES / "search_cat6_last_page_api.json").read_text()),
        })
        result = await search_aartech(url)

        assert [call[0] for call in fake.calls] == [url, endpoint]
        assert result["content"].startswith("Aartech Canada | Search Results | showing 111-111 of 111")

    @pytest.mark.asyncio
    async def test_a_missing_page_is_reported_from_the_one_read(self, session):
        """aartech answers an unknown part with a 404 page; reading it again on the HTML path doubles the load."""
        url = "https://www.aartech.ca/zzzz-no-such-part-0000"
        fake = session({url: (404, _page("not_found_404.html"))})
        result = await search_aartech(url)

        assert result == {"error": "Aartech page could not be read: aartech.ca answered HTTP 404"}
        assert len(fake.calls) == 1


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestRenderListing:
    def test_price_and_stock_are_shown(self):
        out = render_listing(_payload("network_cable_api.json"), "https://www.aartech.ca/network-cable")
        assert (
            "1. **Genesis 24/4pr Cat5e UTP Wire 1000FT/304.8m Box, FT6 CMP, Yellow**\n"
            "   GEN-50881102 | Genesis | $572.59 CAD | In Stock\n"
            f"   {PRODUCT_URL}"
        ) in out
        assert "GEN-51105008 | Genesis | $379.97 CAD | Normally ships in 5-7 days" in out

    def test_complete_listing_claims_no_missing_rows(self):
        out = render_listing(_payload("network_cable_api.json"), "https://www.aartech.ca/network-cable")
        assert out.startswith("Aartech Canada | Network Cable | 13 products\n")
        assert "not shown" not in out

    def test_bounded_window_states_what_it_could_not_reach(self):
        """A page of 24 out of 111 must never read as the whole result."""
        out = render_listing(_payload("search_cat6_api.json"), "https://www.aartech.ca/search?q=cat6")
        assert out.startswith("Aartech Canada | Search Results | showing 24 of 111\n")
        assert "87 further products not shown; add &page=2 to this URL to reach them." in out

    def test_pagination_hint_is_a_usable_url(self):
        """A query-less URL needs `?page=2`, not `&page=2`."""
        out = render_listing(_payload("search_all_api.json"), "https://www.aartech.ca/search")
        assert "showing 24 of 3,470" in out
        assert "3,446 further products not shown; add ?page=2 to this URL" in out
        assert "&page=" not in out

    def test_middle_page_counts_only_what_is_ahead(self):
        out = render_listing(
            _payload("network_cable_page2_limit5_api.json"),
            "https://www.aartech.ca/network-cable?page=2&limit=5",
        )
        assert "showing 6-10 of 13" in out
        assert "3 further products not shown; add &page=3 to this URL" in out

    def test_remaining_count_accounts_for_the_page_offset(self):
        """The last page must not report the rows behind it as still to come."""
        out = render_listing(
            _payload("search_cat6_last_page_api.json"),
            "https://www.aartech.ca/search?q=cat6&limit=5&page=23",
        )
        assert "showing 111-111 of 111" in out
        assert "Sold Out" in out
        assert "not shown" not in out

    def test_empty_listing_says_so(self):
        out = render_listing(_payload("search_zzzznope_api.json"), "https://www.aartech.ca/search?q=zzzznope")
        assert out == (
            "Aartech Canada | Search Results | 0 products\n\nNo products found.\n\n"
            "Source: https://www.aartech.ca/search?q=zzzznope"
        )

    def test_a_scalar_where_a_field_should_be_does_not_crash(self):
        """Hostile input: every nested field arrives as the wrong type."""
        out = render_listing(
            {
                "items": [{"partNumber": "GEN-50881102", "manufacturer": "Genesis", "price": "oops", "stock": None}],
                "totalHits": 1,
            },
            "https://www.aartech.ca/x",
        )
        assert "GEN-50881102 | Price unavailable" in out


class TestRenderProduct:
    def _out(self) -> str:
        return render_product(extract_product(_page("product_gen_50881102.html")), "https://www.aartech.ca/gen-50881102")

    def test_price_is_rendered_from_the_blob(self):
        out = self._out()
        assert out.startswith(
            "# Genesis 24/4pr Cat5e UTP Wire 1000FT/304.8m Box, FT6 CMP, Yellow\n\n**$572.59 CAD**\nAvailability: In Stock"
        )
        assert "Part #: GEN-50881102\nBrand: Genesis\nUPC: 619172054928\nCategory: Network Cable" in out
        assert out.endswith(f"Source: {PRODUCT_URL}")

    def test_description_html_is_flattened(self):
        out = self._out()
        # `&nbsp;` in the site's HTML would otherwise survive as U+00A0.
        assert "When quality counts, choose Genesis wire. Genesis delivers wire" in out
        assert "<p>" not in out

    def test_noise_specs_are_dropped(self):
        """Every custom field on this product is a zero counter or a copy of a rendered field."""
        out = self._out()
        assert "## Specifications" not in out
        assert "Case Qty" not in out
        assert "Product Short Description" not in out
