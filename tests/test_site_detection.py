"""Tests for _detect_site() — the single dispatch point for all site-specific behavior.

If _detect_site() returns the wrong key (or None) for a URL, the entire
selector + postprocessor pipeline silently falls back to generic cleanup.
These tests ensure every site is correctly detected by URL and by HTML fallback.
"""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from fetchaller.content.html import _detect_site

FIXTURES = Path(__file__).parent / "fixtures"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _page(path: str) -> BeautifulSoup:
    """A real captured page (see the README beside it)."""
    return BeautifulSoup((FIXTURES / path).read_text(encoding="utf-8"), "lxml")


# ---------------------------------------------------------------------------
# URL-based detection
# ---------------------------------------------------------------------------


class TestDetectSiteByUrl:
    """Every site must be detected by its URL alone (no soup needed)."""

    def test_amazon_ca(self):
        assert _detect_site("https://www.amazon.ca/dp/B0D1XD1ZV3", False) == "amazon"

    def test_amazon_com(self):
        assert _detect_site("https://www.amazon.com/dp/B0D1XD1ZV3", False) == "amazon"

    def test_amazon_co_uk(self):
        assert _detect_site("https://www.amazon.co.uk/dp/B0D1XD1ZV3", False) == "amazon"

    def test_amazon_de(self):
        assert _detect_site("https://www.amazon.de/dp/B0D1XD1ZV3", False) == "amazon"

    def test_amazon_gp_product(self):
        assert _detect_site("https://www.amazon.ca/gp/product/B08KTM4SNY", False) == "amazon"

    def test_hackernews(self):
        assert _detect_site("https://news.ycombinator.com/", False) == "hackernews"

    def test_hackernews_item(self):
        assert _detect_site("https://news.ycombinator.com/item?id=123", False) == "hackernews"

    def test_github(self):
        assert _detect_site("https://github.com/owner/repo", False) == "github"

    def test_github_www(self):
        assert _detect_site("https://www.github.com/owner/repo", False) == "github"

    def test_github_issues(self):
        assert _detect_site("https://github.com/owner/repo/issues/1", False) == "github"

    def test_huggingface(self):
        assert _detect_site("https://huggingface.co/org/model", False) == "huggingface"

    def test_huggingface_www(self):
        assert _detect_site("https://www.huggingface.co/org/model", False) == "huggingface"

    def test_redflagdeals(self):
        assert _detect_site("https://forums.redflagdeals.com/hot-deals-f9/", False) == "redflagdeals"

    def test_redflagdeals_thread(self):
        assert _detect_site("https://forums.redflagdeals.com/some-deal-12345/", False) == "redflagdeals"

    def test_stackoverflow(self):
        assert _detect_site("https://stackoverflow.com/questions/1", False) == "stackoverflow"

    def test_superuser(self):
        assert _detect_site("https://superuser.com/questions/1", False) == "stackoverflow"

    def test_askubuntu(self):
        assert _detect_site("https://askubuntu.com/questions/1", False) == "stackoverflow"

    def test_serverfault(self):
        assert _detect_site("https://serverfault.com/questions/1", False) == "stackoverflow"

    def test_mathoverflow(self):
        assert _detect_site("https://mathoverflow.net/questions/1", False) == "stackoverflow"

    def test_stackexchange_subdomain(self):
        assert _detect_site("https://gaming.stackexchange.com/questions/1", False) == "stackoverflow"

    def test_craigslist_city(self):
        assert _detect_site("https://vancouver.craigslist.org/van/ele/d/post/123.html", False) == "craigslist"

    def test_craigslist_search(self):
        assert _detect_site("https://newyork.craigslist.org/search/sss", False) == "craigslist"

    def test_digikey_com(self):
        assert _detect_site("https://www.digikey.com/en/products/detail/part/12345", False) == "digikey"

    def test_digikey_ca(self):
        assert _detect_site("https://www.digikey.ca/en/products/detail/part/12345", False) == "digikey"

    def test_ebay_com(self):
        assert _detect_site("https://www.ebay.com/itm/123456789", False) == "ebay"

    def test_ebay_ca(self):
        assert _detect_site("https://www.ebay.ca/itm/123456789", False) == "ebay"

    def test_ebay_co_uk(self):
        assert _detect_site("https://www.ebay.co.uk/itm/123456789", False) == "ebay"

    def test_molex_com(self):
        assert _detect_site("https://www.molex.com/en-us/products/part-detail/430250408", False) == "molex"

    def test_molex_no_www(self):
        assert _detect_site("https://molex.com/en-us/products/part-detail/430250408", False) == "molex"

    def test_mouser_com(self):
        assert _detect_site("https://www.mouser.com/ProductDetail/12345", False) == "mouser"

    def test_mouser_ca(self):
        assert _detect_site("https://www.mouser.ca/ProductDetail/12345", False) == "mouser"

    def test_soylent_ca(self):
        assert _detect_site("https://www.soylent.ca/products/soylent-drink", False) == "soylent"

    def test_soylent_com(self):
        assert _detect_site("https://www.soylent.com/products/soylent-drink", False) == "soylent"

    def test_soylent_ca_no_www(self):
        assert _detect_site("https://soylent.ca/collections/all", False) == "soylent"

    def test_soylent_com_no_www(self):
        assert _detect_site("https://soylent.com/collections/all", False) == "soylent"

    def test_medium(self):
        assert _detect_site("https://medium.com/@user/article-slug", False) == "medium"

    def test_medium_subdomain(self):
        assert _detect_site("https://engineering.medium.com/article", False) == "medium"

    @pytest.mark.parametrize(
        "url",
        ["https://python.plainenglish.io/article", "https://levelup.gitconnected.com/article", "https://uxdesign.cc/article"],
    )
    def test_medium_publication_domains(self, url):
        assert _detect_site(url, False) == "medium"

    def test_a_publication_that_left_medium_is_not_medium(self):
        assert _detect_site("https://towardsdatascience.com/article", False) is None

    def test_wikipedia(self):
        assert _detect_site("https://en.wikipedia.org/wiki/Python", False) == "wikipedia"

    def test_wikipedia_other_lang(self):
        assert _detect_site("https://fr.wikipedia.org/wiki/Article", False) == "wikipedia"

    def test_generic_returns_none(self):
        assert _detect_site("https://example.com/page", False) is None

    def test_none_url_returns_none(self):
        assert _detect_site(None, False) is None


# ---------------------------------------------------------------------------
# HTML-based fallback detection (real pages; with no URL, only the markup can decide)
# ---------------------------------------------------------------------------


class TestDetectSiteByHtml:
    """Sites detected by their own markup when the URL names no known site."""

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("medium/karpathy_software-2-0.html", "medium"),  # Medium's data-testid markers
            ("forums/discourse_meta_latest.html", "discourse"),  # <meta name="generator" content="Discourse ...">
            ("forums/vwvortex_thread_9588719.html", "forum"),  # XenForo 2: <html id="XF">
            ("forums/phpbb_community_index.html", "forum"),  # phpBB: <body id="phpbb">
        ],
    )
    def test_platform_markup_is_recognised(self, path, expected):
        assert _detect_site(None, False, _page(path)) == expected

    def test_an_ordinary_page_is_generic(self):
        soup = _page("js_render/greypoint_home.html")
        assert _detect_site("https://www.greypointindustries.com/", False, soup) is None

    def test_no_soup_returns_none(self):
        """Without soup, HTML-based fallbacks can't fire."""
        assert _detect_site("https://example.com/", False, None) is None


# ---------------------------------------------------------------------------
# Priority / override rules
# ---------------------------------------------------------------------------


class TestDetectSitePriority:
    """Verify detection priority: is_reddit > URL match > HTML fallback."""

    def test_is_reddit_overrides_url(self):
        """is_reddit=True must return 'reddit' even if URL matches another site."""
        assert _detect_site("https://github.com/owner/repo", True) == "reddit"

    def test_url_match_overrides_html_fallback(self):
        """RedFlagDeals runs phpBB, so its markup alone reads as a generic forum; its URL picks its own module."""
        soup = _page("redflagdeals/thread_2836304.html")
        assert _detect_site(None, False, soup) == "forum"
        url = "https://forums.redflagdeals.com/amazon-ca-tp-link-archer-tbe400uh-be6500-wifi-7-tri-band-usb-adapter-2836304/"
        assert _detect_site(url, False, soup) == "redflagdeals"
