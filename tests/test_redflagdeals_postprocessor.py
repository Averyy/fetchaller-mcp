"""RedFlagDeals forum pages through the HTML path, from real captures (tests/fixtures/redflagdeals/README.md).

A listing URL is normally read as its Atom feed (test_forums.py); a thread is always read as HTML.
"""

from pathlib import Path

import pytest

from fetchaller.content.html import _html_to_markdown_sync
from fetchaller.content.redflagdeals import is_redflagdeals

FIXTURES = Path(__file__).parent / "fixtures" / "redflagdeals"
LISTING_URL = "https://forums.redflagdeals.com/hot-deals-f9/"
THREAD_URL = (
    "https://forums.redflagdeals.com/amazon-ca-tp-link-archer-tbe400uh-be6500-wifi-7-tri-band-usb-adapter-2836304/"
)

# The site header, menu, sidebar and footer that open and close every forum page.
SITE_CHROME = (
    "Sign Up / Log In",
    "Back to Menu",
    "Post Deal",
    "Follow Deals",
    "Freebies",
    "Breaking news",
    "Forum Rules",
    "pto_banners",
    "rfdcontent.com/graphics",
)


def _render(name: str, url: str) -> str:
    return _html_to_markdown_sync((FIXTURES / name).read_text(encoding="utf-8"), url=url)[0]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (LISTING_URL, True),
        (THREAD_URL, True),
        ("https://www.redflagdeals.com/deals/", False),
        ("https://redflagdeals.com/", False),
        ("https://example.com/redflagdeals", False),
    ],
)
def test_only_the_forums_host_is_redflagdeals(url, expected):
    assert is_redflagdeals(url) is expected


class TestThread:
    def test_deal_and_post_are_kept_and_the_site_chrome_removed(self):
        md = _render("thread_2836304.html", THREAD_URL)

        assert "# TP-Link Archer TBE400UH, BE6500 WiFi 7 Tri-Band USB Adapter" in md
        assert "- Price:\n  $69.99" in md
        assert "Posted: Dec 10th, 2026 4:59 pm" in md
        assert "Upgrade your PC to the latest Wi-Fi 7 technology" in md
        for chrome in SITE_CHROME + (
            "SCORE",
            # The vote reasons and the score breakdown behind the vote buttons.
            "Not a good price",
            "Score breakdown",
            "Get This Deal",
            "Reply to Thread",
            "Trending Hot Deals",
            "users viewing this thread",
            # The pencil ad.
            "Want more deals?",
        ):
            assert chrome not in md, chrome

    def test_join_date_is_shown_once(self):
        """The poster card carries the join date twice, in full and as a year for narrow screens; both were kept
        and ran together as "Joined Mar 25, 20212021" (2026-12-10)."""
        md = _render("thread_2836304.html", THREAD_URL)

        assert "Joined Mar 25, 2021 · 314 posts" in md

    def test_retailer_and_category_are_shown_once(self):
        """The deal header carries its retailer, deal-alert link and category twice, the second copy in
        ``.thread_header_dealer_mobile`` for narrow screens; both were kept, so every thread listed them twice
        (2026-12-11)."""
        md = _render("thread_2836304.html", THREAD_URL)

        assert md.count('[Amazon.ca](/hot-deals-f9/?dealer_id=775 "Amazon.ca")') == 1
        assert md.count("- [Computers & Electronics](/hot-deals-f9/?c=9)") == 1


class TestListing:
    def test_threads_are_kept_and_the_site_chrome_removed(self):
        md = _render("hot_deals_f9.html", LISTING_URL)

        assert "### Bioshock Legacy Collection (Switch + new Switch 2 upgrade) - $8.99 (ATL)" in md
        for chrome in SITE_CHROME + ("RSS Feed", "New Posts"):
            assert chrome not in md, chrome

    def test_filter_panel_is_removed(self):
        """The listing's filter panel moved from ``.filter_bar`` to ``.forum-filters`` (and a mobile copy), and its
        sort and date options rendered above the threads (2026-12-10)."""
        md = _render("hot_deals_f9.html", LISTING_URL)

        for control in ("Customize Your Results", "Refine Results", "Last 7 Days", "Replies: Most"):
            assert control not in md, control
