"""Craigslist listing pages: URL detection and the cleanup, through the pipeline on a real listing.

Fixture: https://www.craigslist.org/view/d/ottawa-bike-battery-for-ninebot-segway/jioMq7X3F28JRrHyzQk9xm,
the 301 target of https://ottawa.craigslist.org/bop/d/ottawa-bike-battery-for-ninebot-segway/8003550024.html,
recorded 2026-12-10. The seller's map position and postal code are scrubbed.
"""

from pathlib import Path

from fetchaller.content.craigslist import is_craigslist
from fetchaller.content.html import _html_to_markdown_sync

LISTING_URL = "https://www.craigslist.org/view/d/ottawa-bike-battery-for-ninebot-segway/jioMq7X3F28JRrHyzQk9xm"
LISTING_HTML = (Path(__file__).parent / "fixtures" / "craigslist" / "listing_bike_battery.html").read_text()


class TestIsCraigslist:
    """URL detection for Craigslist domains."""

    def test_city_subdomain(self):
        assert is_craigslist("https://vancouver.craigslist.org/van/ele/d/post/7908238463.html")

    def test_another_city(self):
        assert is_craigslist("https://newyork.craigslist.org/search/sss")

    def test_bare_domain(self):
        assert is_craigslist("https://craigslist.org/about/sites")

    def test_www(self):
        assert is_craigslist("https://www.craigslist.org/about/help")

    def test_not_craigslist(self):
        assert not is_craigslist("https://example.com/craigslist")

    def test_not_fake_craigslist(self):
        assert not is_craigslist("https://notcraigslist.org/page")


class TestListingPage:
    def test_listing_is_kept_and_the_page_chrome_removed(self):
        markdown, _ = _html_to_markdown_sync(LISTING_HTML, url=LISTING_URL)

        assert markdown.startswith(
            "# e bike battery for ninebot Segway G30LP 40Volts - $240 (downtown on Cooper st)\n\n"
            "![e bike battery for ninebot Segway G30LP 40Volts 1]"
        )
        assert "condition:\n [like new](" in markdown
        assert "make / manufacturer:\nSegway" in markdown
        assert "model name / number:\nG30LP E SCOOTER" in markdown
        assert markdown.endswith("Pick up only downtown, cash only. txt only please.")

        lines = [line.strip() for line in markdown.splitlines()]
        for chrome in (
            "...", "reply", "favorite", "hide", "unhide", "flag", "print", "Posted", "‹", "›", "image 1 of 5",
            "loading", "reading", "writing", "saving", "searching", "refresh the page.", "- favorites", "- hidden",
            "◀ prev", "▲", "next ▶",  # the listing's prev/back/next bar (&#9664; &#9650; &#9654; in the page)
        ):
            assert chrome not in lines, chrome
        for chrome in (
            "[CL](", "[post](", "[account](", "⚐", "⚑", "[flagged]", "2026-11-19 21:47", "Avoid scams",
            "Beware wiring", "QR Code", "post id:", "best of", "Contact Information", "- bicycle parts - by owner",
        ):
            assert chrome not in markdown, chrome
