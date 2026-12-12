"""Forum URL transforms (pure URL logic), and feed parsing, feed discovery and forum detection on real captures
(tests/fixtures/forums/README.md, tests/fixtures/redflagdeals/README.md)."""

from pathlib import Path

from bs4 import BeautifulSoup

from fetchaller.content.forums import (
    discover_feed_url,
    format_feed_as_markdown,
    is_discourse_html,
    is_forum_html,
    is_thread_url,
    parse_feed,
    transform_forum_url,
)
from fetchaller.content.html import _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(path: str) -> str:
    return (FIXTURES / path).read_text(encoding="utf-8")


def _soup(path: str) -> BeautifulSoup:
    return BeautifulSoup(_fixture(path), "lxml")


# ---------------------------------------------------------------------------
# URL Transform Tests
# ---------------------------------------------------------------------------


class TestTransformForumUrl:
    """Tests for transform_forum_url."""

    def test_bimmerpost_urls_pass_through(self):
        """BimmerPost left vBulletin ("BIMMERPOST Web 2.0"): ``forumdisplay.php?f=944`` now 301s to
        ``/forums/showforum/944/...``, and the ``external.php`` RSS it was rewritten to answers 404, so reading a
        forum listing returned "HTTP 404" (2026-12-10). Its URLs are fetched as the pages they name."""
        for url in (
            "https://u11.bimmerpost.com/forums/forumdisplay.php?f=944",
            "https://f30.bimmerpost.com/forums/forumdisplay.php?f=101",
            "https://u11.bimmerpost.com/forums/showthread.php?t=2228481",
        ):
            result = transform_forum_url(url)
            assert not result.is_forum_feed, url
            assert result.url == url
            assert result.forum_software is None

    # --- XenForo listings ---

    def test_vwvortex_listing(self):
        result = transform_forum_url(
            "https://www.vwvortex.com/forums/golf-vii-r.5357/"
        )
        assert result.is_forum_feed
        assert result.forum_software == "xenforo"
        assert result.url == "https://www.vwvortex.com/forums/golf-vii-r.5357/index.rss"

    def test_golfmk7_listing_index_php(self):
        result = transform_forum_url(
            "https://www.golfmk7.com/forums/index.php?forums/golf-r-discussions.134/"
        )
        assert result.is_forum_feed
        assert result.forum_software == "xenforo"
        assert "golf-r-discussions.134/index.rss" in result.url

    def test_rdforum_listing(self):
        result = transform_forum_url(
            "https://www.rdforum.org/forums/radar-detectors-tech.rates.5/"
        )
        assert result.is_forum_feed
        assert result.forum_software == "xenforo"
        assert result.url == "https://www.rdforum.org/forums/radar-detectors-tech.rates.5/index.rss"

    # --- XenForo threads (NOT transformed — thread RSS disabled on most installs) ---

    def test_vwvortex_thread_not_transformed(self):
        url = "https://www.vwvortex.com/threads/what-did-you-do-to-your-golf-r-today.6926800/"
        result = transform_forum_url(url)
        assert not result.is_forum_feed
        assert result.is_thread
        assert result.forum_software == "xenforo"
        assert result.url == url

    def test_golfmk7_thread_index_php_not_transformed(self):
        url = "https://www.golfmk7.com/forums/index.php?threads/my-thread.12345/"
        result = transform_forum_url(url)
        assert not result.is_forum_feed
        assert result.is_thread
        assert result.forum_software == "xenforo"

    def test_xenforo_index_php_thread_is_a_thread_on_any_host(self):
        """``is_thread_url`` guards Tier 2 feed discovery on unlisted hosts, where no transform runs. It read only
        the path, so XenForo's ``index.php?threads/<slug>.<id>/`` form was not a thread."""
        assert is_thread_url("https://www.golfmk7.com/forums/index.php?threads/my-thread.12345/")

    def test_xenforo_thread_with_page_not_transformed(self):
        url = "https://www.vwvortex.com/threads/some-thread.123/page-5"
        result = transform_forum_url(url)
        assert not result.is_forum_feed
        assert result.is_thread
        assert result.forum_software == "xenforo"

    # --- phpBB (RFD) ---

    def test_rfd_listing(self):
        result = transform_forum_url(
            "https://forums.redflagdeals.com/ongoing-deal-discussion-f129/"
        )
        assert result.is_forum_feed
        assert not result.is_thread
        assert result.forum_software == "phpbb"
        assert result.url == "https://forums.redflagdeals.com/feed/forum/129"

    def test_rfd_hot_deals_listing(self):
        result = transform_forum_url(
            "https://forums.redflagdeals.com/hot-deals-f9/"
        )
        assert result.is_forum_feed
        assert not result.is_thread
        assert result.forum_software == "phpbb"
        assert result.url == "https://forums.redflagdeals.com/feed/forum/9"

    def test_rfd_thread_passthrough(self):
        """RFD thread URLs should NOT be transformed (handled by redflagdeals.py)."""
        url = "https://forums.redflagdeals.com/some-deal-t2660019.html"
        result = transform_forum_url(url)
        assert not result.is_forum_feed
        assert result.is_thread
        assert result.forum_software == "phpbb"

    def test_rfd_thread_slug_url_passthrough(self):
        """Real RFD thread URL (slug-based) should NOT be transformed."""
        url = "https://forums.redflagdeals.com/amazon-ca-ugreen-ethernet-5-port-gigabit-ethernet-switch-fanless-11-99-20-off-2801530/"
        result = transform_forum_url(url)
        assert not result.is_forum_feed
        assert result.is_thread
        assert result.forum_software == "phpbb"
        assert result.url == url

    def test_rfd_viewtopic_is_the_same_thread(self):
        """RFD's own feeds and permalinks link the stock phpBB form. Missing it
        made the thread a "listing", and autodiscovery swapped the thread for the
        site-wide feed. Seen live 2026-09-07 once the proof-of-work was solved."""
        url = "https://forums.redflagdeals.com/viewtopic.php?t=2825380&p=41248900#p41248900"
        result = transform_forum_url(url)
        assert not result.is_forum_feed
        assert result.is_thread
        assert result.forum_software == "phpbb"
        assert result.url == url
        assert is_thread_url(url)

    def test_phpbb_viewforum_is_a_listing(self):
        result = transform_forum_url("https://forums.redflagdeals.com/viewforum.php?f=9&start=50")
        assert result.is_forum_feed
        assert not result.is_thread
        assert result.url == "https://forums.redflagdeals.com/feed/forum/9"

    def test_phpbb_viewforum_without_id_is_not_a_listing(self):
        result = transform_forum_url("https://forums.redflagdeals.com/viewforum.php")
        assert not result.is_forum_feed
        assert not result.autodiscover

    def test_phpbb_search_is_never_swapped_for_the_site_feed(self):
        for path in ("/search.php?keywords=roborock", "/memberlist.php?mode=viewprofile&u=1", "/ucp.php"):
            result = transform_forum_url("https://forums.redflagdeals.com" + path)
            assert not result.is_forum_feed, path
            assert not result.is_thread, path
            assert result.forum_software == "phpbb", path
            assert not result.autodiscover, path

    def test_listings_and_threads_keep_autodiscovery_default(self):
        assert transform_forum_url("https://forums.redflagdeals.com/hot-deals-f9/").autodiscover
        assert transform_forum_url("https://forums.redflagdeals.com/x-2825380/").autodiscover

    def test_rfd_homepage_not_thread(self):
        """RFD homepage should NOT be marked as thread — allows Tier 2 autodiscovery."""
        url = "https://forums.redflagdeals.com/"
        result = transform_forum_url(url)
        assert not result.is_forum_feed
        assert not result.is_thread
        assert result.forum_software == "phpbb"

    # --- Already-feed URLs ---

    def test_already_rss_passthrough(self):
        url = "https://www.vwvortex.com/forums/golf-vii-r.5357/index.rss"
        result = transform_forum_url(url)
        assert result.is_forum_feed
        assert result.url == url

    def test_already_feed_url_passthrough(self):
        url = "https://forums.redflagdeals.com/feed/forum/129"
        result = transform_forum_url(url)
        assert result.is_forum_feed
        assert result.url == url

    # --- Unknown URLs ---

    def test_unknown_url_passthrough(self):
        result = transform_forum_url("https://example.com/some-page")
        assert not result.is_forum_feed
        assert result.forum_software is None
        assert result.url == "https://example.com/some-page"

    def test_invalid_url_passthrough(self):
        result = transform_forum_url("not a url")
        assert not result.is_forum_feed


# ---------------------------------------------------------------------------
# Feeds (real feeds: VWVortex and Ten Forums RSS from XenForo, RedFlagDeals Atom from phpBB)
# ---------------------------------------------------------------------------


class TestParseFeed:
    def test_rss2_items(self):
        feed = parse_feed(_fixture("forums/vwvortex_5357.rss"))

        assert feed is not None
        assert feed.feed_type == "rss2"
        assert feed.title == "Mk7 Golf R Forum: Owners, Mods & Tech"
        assert len(feed.items) == 35
        item = feed.items[0]
        assert item.title == "Smoke on Start Up"
        assert item.link == "https://www.vwvortex.com/threads/smoke-on-start-up.9588719/"
        assert item.author == "Blue Egg N Ham"
        assert item.published == "2026-12-10 16:47"
        assert item.comment_count == "29"
        # The post's HTML (content:encoded) is reduced to text, entities decoded.
        assert item.description.startswith("So recently I've been greeted with a small cloud of smoke")
        assert "<div" not in item.description

    def test_rss2_categories(self):
        feed = parse_feed(_fixture("forums/tenforums_index.rss"))

        assert feed.items[0].categories == ["General Support"]

    def test_atom_items_keep_the_feed_offset_time(self):
        feed = parse_feed(_fixture("redflagdeals/feed_forum_9.atom"))

        assert feed is not None
        assert feed.feed_type == "atom"
        assert feed.title == "redflagdeals.com Forums - Hot Deals"
        assert len(feed.items) == 15
        item = feed.items[0]
        assert item.title == "[Amazon.ca] TP-Link Archer TBE400UH, BE6500 WiFi 7 Tri-Band USB Adapter"
        assert item.link == "https://forums.redflagdeals.com/viewtopic.php?t=2836304&p=41427834#p41427834"
        assert item.author == "Mbsp76"
        assert item.published == "2026-12-10 16:59"  # 2026-12-10T16:59:58-05:00
        assert item.categories == ["Hot Deals"]
        assert item.description.startswith("WIFI 7 ADAPTER WITH EXTENDED CABLE")
        assert "<br>" not in item.description

    def test_invalid_xml_returns_none(self):
        assert parse_feed("not xml at all") is None

    def test_non_feed_xml_returns_none(self):
        assert parse_feed("<root><child>text</child></root>") is None


class TestFormatFeedAsMarkdown:
    def test_numbered_items_with_their_metadata_line(self):
        md = format_feed_as_markdown(parse_feed(_fixture("forums/vwvortex_5357.rss")))

        assert md.startswith("# Mk7 Golf R Forum: Owners, Mods & Tech\n")
        assert (
            "1. Smoke on Start Up\n"
            "   Blue Egg N Ham | 2026-12-10 16:47 | 29 comments\n"
            "   https://www.vwvortex.com/threads/smoke-on-start-up.9588719/\n"
        ) in md
        assert "\n2. What exhaust are you running on your Golf R?\n" in md

    def test_an_item_without_a_comment_count_has_none_in_its_line(self):
        md = format_feed_as_markdown(parse_feed(_fixture("redflagdeals/feed_forum_9.atom")))

        assert "   Mbsp76 | 2026-12-10 16:59\n" in md


# ---------------------------------------------------------------------------
# Forum and Discourse detection from the page itself
# ---------------------------------------------------------------------------


class TestForumDetection:
    def test_xenforo_is_a_forum(self):
        assert is_forum_html(_soup("forums/vwvortex_thread_9588719.html")) is True
        assert is_forum_html(_soup("forums/rdforum_index.html")) is True

    def test_phpbb_is_a_forum(self):
        # phpBB's own board (body id="phpbb"), and RedFlagDeals' (#phpbb_alert, no body id).
        assert is_forum_html(_soup("forums/phpbb_community_index.html")) is True
        assert is_forum_html(_soup("redflagdeals/thread_2836304.html")) is True

    def test_discourse_is_its_own_kind(self):
        soup = _soup("forums/discourse_meta_latest.html")
        assert is_discourse_html(soup) is True
        assert is_forum_html(soup) is False

    def test_pages_that_are_not_forums(self):
        # MediaWiki's generator tag is not Discourse's; a client-rendered company page has none.
        for path in ("wikipedia/python_programming_language.html", "js_render/greypoint_home.html"):
            soup = _soup(path)
            assert is_forum_html(soup) is False, path
            assert is_discourse_html(soup) is False, path


class TestForumCleanup:
    def test_xenforo_thread_keeps_posts_and_drops_the_board_chrome(self):
        md, _ = _html_to_markdown_sync(
            _fixture("forums/vwvortex_thread_9588719.html"),
            url="https://www.vwvortex.com/threads/smoke-on-start-up.9588719/",
        )

        assert "**#1** · Jul 1, 2026\n\nSo recently I've been greeted with a small cloud of smoke" in md
        assert "[Blue Egg N Ham](/members/blue-egg-n-ham.4084535/)" in md
        for chrome in ("Log in", "Sign up", "Menu", "Members", "Search"):
            assert chrome not in md, chrome


# ---------------------------------------------------------------------------
# Autodiscovery
# ---------------------------------------------------------------------------


class TestDiscoverFeedUrl:
    def test_relative_rss_link_is_made_absolute(self):
        assert (
            discover_feed_url(_fixture("forums/rdforum_index.html"), "https://www.rdforum.org/")
            == "https://www.rdforum.org/forums/-/index.rss"
        )

    def test_atom_link_is_found(self):
        assert (
            discover_feed_url(_fixture("redflagdeals/hot_deals_f9.html"), "https://forums.redflagdeals.com/hot-deals-f9/")
            == "https://forums.redflagdeals.com/feed"
        )

    def test_absolute_same_host_link_is_kept(self):
        assert (
            discover_feed_url(_fixture("forums/discourse_meta_latest.html"), "https://meta.discourse.org/latest")
            == "https://meta.discourse.org/posts.rss"
        )

    def test_page_without_a_feed_link(self):
        assert discover_feed_url(_fixture("js_render/greypoint_home.html"), "https://www.greypointindustries.com/") is None

    def test_cross_domain_rejected(self):
        # A page naming another host's feed is never followed there (the fetch would leave the validated host).
        html = """<html><head>
            <link rel="alternate" type="application/rss+xml" href="https://evil.com/feed.rss">
        </head><body></body></html>"""
        assert discover_feed_url(html, "https://example.com/") is None


def test_feed_description_and_item_cap_say_what_was_dropped():
    from fetchaller.content.forums import (
        _MAX_FEED_DESCRIPTION_CHARS,
        FeedItem,
        ParsedFeed,
        _bounded_description,
    )

    text = "word " * 400  # 2,000 characters, over the description budget
    cut = _bounded_description(text)
    kept = cut.split(" … (cut: ")[0]
    assert len(text) > _MAX_FEED_DESCRIPTION_CHARS >= len(kept)
    assert text.startswith(kept) and text[len(kept)] == " "  # cut between words
    assert cut == f"{kept} … (cut: {len(text) - len(kept):,} more characters)"

    feed = ParsedFeed(
        title="T",
        link=None,
        description=None,
        items=[
            FeedItem(
                title="a", link=None, author=None, published=None, comment_count=None, categories=[], description=None
            )
        ],
        feed_type="rss2",
        omitted_items=3,
    )
    assert format_feed_as_markdown(feed).endswith("+3 more items not shown")
