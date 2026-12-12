"""Medium pages, from real captures (tests/fixtures/medium/README.md).

Publication domains are detected by host (test_site_detection.py), unknown custom domains by Medium's markup.
"""

from pathlib import Path

import pytest

from fetchaller.content.html import _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures" / "medium"
ARTICLE = ("karpathy_software-2-0.html", "https://karpathy.medium.com/software-2-0-a64152b37c35")
PUBLICATION_ARTICLE = (
    "data-science-collective_3d-scan.html",
    "https://medium.com/data-science-collective/how-to-inject-intelligence-into-a-3d-scan-the-5-steps-guide-8436371c2533",
)
TAG = ("tag_python.html", "https://medium.com/tag/python")

# Header and footer chrome on every Medium page.
PAGE_CHROME = ("Sitemap", "Open in app", "Sign up", "Sign in", "Write", "source=")


def _render(page: tuple[str, str]) -> str:
    name, url = page
    return _html_to_markdown_sync((FIXTURES / name).read_text(encoding="utf-8"), url=url)[0]


@pytest.mark.parametrize(
    ("page", "title"),
    [(ARTICLE, "# Software 2.0"), (PUBLICATION_ARTICLE, "# How to Inject Intelligence into a 3D Scan: The 5-Step Guide")],
    ids=["profile", "publication"],
)
def test_article_keeps_its_text_and_drops_the_reading_chrome(page, title):
    md = _render(page)

    assert title in md
    for chrome in PAGE_CHROME + (
        "Member-only story",
        "Listen",
        "Share",
        "Press enter or click to view image in full size",
        "Published in",
        "Written by",
        "followers",
        "Text to speech",
    ):
        assert chrome not in md, chrome


def test_article_body_survives():
    md = _render(ARTICLE)

    assert "The “classical stack” of **Software 1.0** is what we’re all familiar with" in md
    assert "## The limitations of Software 2.0" in md


def test_tag_page_keeps_story_titles_and_publications():
    md = _render(TAG)

    assert "[## How I’d Learn Python FAST in 2027\n\nDec 1](/data-science-collective/how-id-learn-python-fast-in-2027-1ade0044ad0a)" in md
    assert "[Data Science Collective](/data-science-collective)" in md
    for chrome in PAGE_CHROME:
        assert chrome not in md, chrome
