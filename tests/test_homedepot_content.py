"""homedepot.com pages on the HTML path: article cleanup and landing pages.

An article renders with the site's chrome around it -- a category menu at the
top, the footer's legal links at the bottom -- and with every control as text:
"1. 1" in the table of contents, "See More" as a paragraph. A landing page
(customer service, the DIY hub) draws its sections from __APOLLO_STATE__, and
the server's HTML holds only some of them: the customer service page came back
as a banner under its title. These tests pin both, on real pages captured
2026-12-10 (tests/fixtures/homedepot/, see its README).
"""

from pathlib import Path

from bs4 import BeautifulSoup

from fetchaller.content.homedepot import _apollo_state, _component, _rich_text, is_homedepot_com
from fetchaller.content.html import _detect_site, _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures" / "homedepot"
ARTICLE_URL = "https://www.homedepot.com/c/ab/drill-bit-buying-guide/9ba683603be9fa5395fab9026af9044"
LANDING_URL = "https://www.homedepot.com/c/customer-service"

HEADER_AND_FOOTER = ("Select store", "Log In", "Cart", "Home Depot on Facebook", "Shop All")


def _render(name: str, url: str) -> str:
    markdown, _title = _html_to_markdown_sync((FIXTURES / name).read_text(), url=url)
    return markdown


def test_homedepot_com_is_its_own_site_and_ca_is_not():
    assert is_homedepot_com(ARTICLE_URL)
    assert not is_homedepot_com("https://www.homedepot.ca/en/home/ideas-how-to/tools/types-of-drill-bits.html")
    assert _detect_site(ARTICLE_URL, False, None) == "homedepot"


class TestArticle:
    def _render(self) -> str:
        return _render("com_article_drill_bit_buying_guide.html", ARTICLE_URL)

    def test_header_and_footer_are_gone(self):
        out = self._render()
        for chrome in HEADER_AND_FOOTER:
            assert chrome not in out, chrome

    def test_breadcrumb_is_one_line_without_the_repeated_current_page(self):
        out = self._render()
        assert "\n[Home](/) / [DIY Projects & Ideas](/c/diy_projects_and_ideas) / [DIY Workshops](/c/alp/diy-workshops/sdki)\n" in out
        assert out.count("DIY Workshops") == 2  # the crumb and the tag, never a third

    def test_tags_are_one_deduplicated_line(self):
        assert "Tags: Buying Guide · DIY Workshops · Homeowner 101 Indoor Projects · Power Tools · Video · Drills" in self._render()

    def test_controls_are_not_page_text(self):
        out = self._render()
        assert "1. What Are Drill Bits Used For?\n2. Drill Bit Construction and Performance\n3. Twist Drill Bit" in out
        assert "1. 1" not in out
        # A slideshow's unhydrated counter reads "0<!-- -->/<!-- -->0" in the page: "0/0" on its own line.
        assert "\n0/0\n" not in out
        assert "See More" not in out and "Show More" not in out

    def test_slides_survive(self):
        assert "![A drill bit being used to make a hole in metal.](https://dam.thdstatic.com/" in self._render()


class TestLanding:
    def _render(self) -> str:
        return _render("com_customer_service.html", LANDING_URL)

    def test_sections_render_from_the_layout_in_slot_order(self):
        out = self._render()
        assert out.startswith("# Customer Service Center\n\n[Home](https://www.homedepot.com/) / Customer Service Center")
        assert out.index("## WHAT WOULD YOU LIKE TO DO?") < out.index("## Explore Help Topics") < out.index("## CONTACT US")
        assert "- [Track An Order](https://www.homedepot.com/order/view/tracking)" in out

    def test_rich_text_cards_and_spotlights_keep_their_words_and_links(self):
        out = self._render()
        assert "### Orders & Purchases\n\nTrack an Order, Return Policies, Get a Copy of Your Receipt\n\n**Fix Your Issue Now**" in out
        assert "[Return Policy](https://www.homedepot.com/c/Return_Policy)" in out
        assert "### Text Us\n\nText SUPPORT to [38698](sms:38698) to talk to an associate." in out
        assert "### CONSUMER CREDIT CARD\n\n1-800-677-0232 or TTY:711" in out

    def test_paid_placements_and_chrome_stay_out(self):
        out = self._render()
        assert "sponsored banner" not in out
        assert "App Store" not in out and "Google Play" not in out
        for chrome in HEADER_AND_FOOTER:
            assert chrome not in out, chrome


def test_rich_text_renders_paragraphs_and_links():
    state = _apollo_state(BeautifulSoup((FIXTURES / "com_customer_service.html").read_text(), "html.parser"))
    card = state["CapabilityCard:3z35kwHndfttHrDF5VUQvd"]

    assert _rich_text(card["richTextContent"]).startswith(
        "Text SUPPORT to [38698](sms:38698) to talk to an associate. We're available 24 hours a day"
    )
    assert _rich_text("not json at all") == "not json at all"
    assert _rich_text("") == ""


def test_hostile_navigation_links_and_labels_cannot_escape_or_run():
    state = {
        "VisualNavigation:1": {
            "__typename": "VisualNavigation",
            "visualNavigationList": [{"__ref": "VisualNavigationItem:1"}, {"__ref": "VisualNavigationItem:2"}],
        },
        "VisualNavigationItem:1": {"__typename": "VisualNavigationItem", "altText": "Odd Link", "link": "javascript:alert(1)"},
        "VisualNavigationItem:2": {
            "__typename": "VisualNavigationItem",
            "altText": "Odd [label]",
            "link": "https://www.homedepot.com/c/a(b)",
        },
    }

    (lines,) = _component(state, state["VisualNavigation:1"])

    assert lines.splitlines() == ["- Odd Link", "- [Odd \\[label\\]](https://www.homedepot.com/c/a%28b%29)"]
