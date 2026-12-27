"""Verify that each site's cleanup is dispatched for that site's pages, and only for them.

Every page here is a real capture, most of them shared with the site's own tests (each fixture directory's README
or test module names the source). Each case runs one page through clean_html() with its own URL, then with no
URL: the site-specific element must go in the first and survive the second. If _detect_site() broke for a site,
its per-module tests could still pass while every real fetch fell back to generic cleanup; these fail instead.
"""

from pathlib import Path

import pytest

from fetchaller.content.html import _html_to_markdown_sync, clean_html

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(path: str) -> str:
    return (FIXTURES / path).read_text(encoding="utf-8")


# (fixture, the URL it was read from, site key, an element only that site's selectors remove, text the page keeps)
SITE_PAGES = [
    ("amazon/amazon_ca_dp_B0D1XD1ZV3.html", "https://www.amazon.ca/dp/B0D1XD1ZV3", "amazon", "#sp_detail",
     "AirPods Pro"),
    ("ebay/item_800995339798.html", "https://www.ebay.com/itm/800995339798", "ebay", "#gh", "Raspberry Pi 5 1GB"),
    ("mouser/lm358p.html", "https://www.mouser.com/en/ProductDetail/595-LM358P", "mouser",
     "[class*='breadcrumb']", "LM358P"),
    ("digikey/lm358p.html", "https://www.digikey.com/en/products/detail/texas-instruments/LM358P/277042", "digikey",
     "#header", "LM358P"),
    ("molex/430250408.html", "https://www.molex.com/en-us/products/part-detail/430250408", "molex", ".cmp-header",
     "430250408"),
    ("craigslist/listing_bike_battery.html",
     "https://www.craigslist.org/view/d/ottawa-bike-battery-for-ninebot-segway/jioMq7X3F28JRrHyzQk9xm", "craigslist",
     ".postinginfos", "the battery is 1 year old"),
    ("content/hackernews_front.html", "https://news.ycombinator.com/", "hackernews", ".yclinks",
     "Worst. Car Rental. Ever."),
    ("github/repo_psf_requests.html", "https://github.com/psf/requests", "github", "#js-flash-container",
     "A simple, yet elegant, HTTP library."),
    ("huggingface/model_microsoft_phi-2.html", "https://huggingface.co/microsoft/phi-2", "huggingface",
     '[data-target="MainHeader"]', "Phi-2 is a Transformer with"),
    ("redflagdeals/thread_2836304.html",
     "https://forums.redflagdeals.com/amazon-ca-tp-link-archer-tbe400uh-be6500-wifi-7-tri-band-usb-adapter-2836304/",
     "redflagdeals", ".main_nav_bar", "TP-Link Archer TBE400UH"),
    ("stackoverflow/question_231767.html",
     "https://stackoverflow.com/questions/231767/what-does-the-yield-keyword-do-in-python", "stackoverflow",
     ".js-voting-container", "What functionality does the"),
    ("soylent/ca_product_soylent-drink-creamy-chocolate.html",
     "https://www.soylent.ca/products/soylent-drink-creamy-chocolate", "soylent",
     "#shopify-section-announcement-banner", "20g plant protein"),
    ("wikipedia/python_programming_language.html", "https://en.wikipedia.org/wiki/Python_(programming_language)",
     "wikipedia", ".catlinks", "Guido van Rossum"),
]


@pytest.mark.parametrize(
    ("path", "url", "site", "selector", "kept"), SITE_PAGES, ids=[page[2] for page in SITE_PAGES]
)
def test_site_selectors_apply_to_their_own_site_only(path, url, site, selector, kept):
    html = _fixture(path)

    soup, detected = clean_html(html, url=url)
    assert detected == site
    assert soup.select(selector) == []
    assert kept in soup.get_text()

    # Nothing names the site: generic cleanup (or, for a forum's markup, the forum's) leaves it alone.
    generic, other = clean_html(html)
    assert other != site
    assert generic.select(selector)


def test_reddit_selectors_apply_in_reddit_mode_only():
    html = _fixture("reddit/wiki_python_index_page.html")

    soup, site = clean_html(html, is_reddit=True)
    assert site == "reddit"
    assert soup.find("reddit-header-large") is None
    assert "Subreddit dedicated to news about the dynamic, interpreted" in soup.get_text()

    generic, site = clean_html(html)
    assert site is None
    assert generic.find("reddit-header-large") is not None


class TestStructuredDataDispatch:
    """JSON-LD Product data: a site with a module reads its own; a site without one gets the generic reader."""

    def test_generic_reader_on_a_site_without_a_module(self):
        # mccain.ca is read by the grocery readers in fetch; html.py has no module for it.
        md, _ = _html_to_markdown_sync(
            _fixture("food/mccain_product_crinkle_15kg.html"),
            url="https://mccain.ca/products/superfries/crinkle-cut-fries-15kg/",
        )

        assert "**Product:** Crinkle Cut Fries\n" in md
        assert "**SKU:** 1000001328\n" in md
        assert "__GENERIC_JSONLD__" not in md

    def test_generic_reader_ignores_other_types(self):
        # Greypoint's only JSON-LD is an Organization.
        md, _ = _html_to_markdown_sync(
            _fixture("js_render/greypoint_home.html"), url="https://www.greypointindustries.com/"
        )

        assert "**Product:**" not in md

    def test_a_site_with_a_module_reads_its_own(self):
        html = _fixture("ebay/item_800995339798.html")

        md, _ = _html_to_markdown_sync(html, url="https://www.ebay.com/itm/800995339798")
        assert md.startswith(
            "# Raspberry Pi 5 1GB Cortex A76 Quad Core Processor 1GB LPDDR4X RAM Brand New\n\n"
            "**Brand:** Raspberry Pi\n**Price:** USD 85.00\n**Condition:** New\n"
        )
        assert "**Product:**" not in md

        # With no URL the page is just a page, and the generic reader takes its JSON-LD.
        generic, _ = _html_to_markdown_sync(html)
        assert "**Product:** Raspberry Pi 5 1GB Cortex A76 Quad Core Processor 1GB LPDDR4X RAM Brand New" in generic

    def test_molex_reads_its_specifications(self):
        md, _ = _html_to_markdown_sync(
            _fixture("molex/430250408.html"), url="https://www.molex.com/en-us/products/part-detail/430250408"
        )

        assert "**SKU:** 430250408\n**Brand:** Molex\n" in md
        assert "- **Product Name:** Micro-Fit 3.0\n" in md
        assert "Limited Information Available" not in md
