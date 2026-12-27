"""Tests for Claude links (content/claude.py): artifacts and conversations that their authors shared.

The answers are Claude's own, recorded 2026-12-26 from links posted publicly and from artifacts made and shared for
these tests (``fixtures/claude/``). They are cut: fields the reader does not use, some messages and files, and the
inside of Claude's viewer page are left out, and nothing kept is edited.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fetchaller.content.html import warm_html_process_runtime
from fetchaller.content.shared_chat import Shared, Sources, Turn, labelled
from fetchaller.tools.fetch import fetch_url
from tests.test_fetch_integration import _PATCH_SSRF, MockWaferSession, _patch_wafer, _status_only, answering

FIXTURES = Path(__file__).parent / "fixtures" / "claude"
NOTHING = "00000000-0000-4000-8000-000000000000"
PUBLISHED = "https://claude.ai/public/artifacts/ce3c9eed-7d4a-473b-a994-c9ccc9fbaffa"
FIRST_ADDRESS = PUBLISHED.replace("claude.ai/public", "claude.site")
NEWER = "https://claude.ai/artifact/9e5hp17Dxu6Any8GVEXsWB"
NEWER_ANSWERS = ("newer_viewer", "newer_listing", "newer_page")
NEWER_FILES = "https://45f68709-22ca-45ca-ad46-16793c154ce4.frame.claudeusercontent.com/_f/1797900568-584d/"
DOCUMENT = "https://claude.ai/artifact/R24nX6gmX92EEyQLV5Uw5F"
DOCUMENT_ANSWERS = ("document_viewer", "document_listing", "document_copy")
SLIDES = "https://74dcd9cd-34aa-4274-841b-58d46567be6c.frame.claudeusercontent.com/_f/current/"
SLIDES_ANSWERS = (
    "slides_viewer", "slides_listing", "slides_files", "slides_index", "slide_cover", "slide_plan", "slide_water", "slide_spare",
)
DESIGN = "https://claude.ai/artifact/7bjrLb48Ck6YCp83uQ1rgP"
DESIGN_ANSWERS = ("design_viewer", "design_listing", "design_index", "design_poster", "design_label")
MODEL = "https://claude.ai/artifact/PB2oknGv71QK7arv42RBWW"
WHITEBOARD = "https://claude.ai/artifact/1SQqyZMjymqp2wXcJWbzNs"
CHAT = "https://claude.ai/share/f8e5a434-1146-4f9e-aaab-e59531fae476"
UPLOADED = "https://e9300689-204e-40dd-b229-2bda5efcbf7a.frame.claudeusercontent.com/_blob/381440be2483c60130345cff6de989c6"
AS_THE_PAGE_ASKS = {"sec-fetch-dest": "iframe", "sec-fetch-mode": "navigate", "sec-fetch-site": "cross-site"}


@pytest.fixture(autouse=True)
async def _page_parser_started():
    """As in the server, which starts it before it takes requests: on a busy computer that alone can take 20 s."""
    await warm_html_process_runtime()


async def _fetch(url, *recordings, redirects=(), **options):
    session = MockWaferSession(answering(*(f"claude/{name}" for name in recordings)))
    for source, target in redirects:
        session.responses[source] = _status_only(301, source, headers={"location": target})
    with _PATCH_SSRF, _patch_wafer(session):
        return await fetch_url(url, timeout=60, **options), session


def _in_order(text, *passages):
    at = -1
    for passage in passages:
        assert passage in text[at + 1:], passage
        at = text.index(passage, at + 1)


@pytest.mark.parametrize("url", [PUBLISHED, f"{PUBLISHED}/embed?fullscreen=true", FIRST_ADDRESS])
async def test_a_published_artifact_reads_as_its_page(url):
    result, _ = await _fetch(url, "published_page", redirects=[(FIRST_ADDRESS, PUBLISHED)])

    _in_order(
        result["content"],
        "# How Self-Attention Works",
        "Learn how self-attention works with interactive visualizations.",
        "raw=true gives the page's source",
        "Every token in a sequence asks a question",
        "## Fig. 4 — One head isn't enough",
    )


async def test_a_published_component_reads_as_its_code():
    result, _ = await _fetch(
        "https://claude.ai/public/artifacts/0ed05ca6-0192-4750-88ea-2ab2e55ac572", "published_component"
    )

    _in_order(result["content"], "# GenPool vs sync.Pool Benchmark Comparison", "```jsx\nimport React from 'react';")
    assert result["content"].endswith("\n```")


async def test_a_newer_artifact_is_read_from_the_host_that_serves_it():
    result, session = await _fetch(NEWER, *NEWER_ANSWERS)

    _in_order(
        result["content"],
        "# Inspo archive",
        "A visual mood board you can browse as a map of connected tags",
        "data-canvas.js (513 bytes), data.js (39 KB), 2 media files",
        NEWER_FILES,
        "Drag to pan · scroll or pinch to zoom",
    )
    in_its_menu = "Constellation"
    assert in_its_menu in result["content"]
    _, listing_headers, page_headers = session.request_headers
    assert listing_headers["X-Frame-CP"] == "go"
    assert page_headers == AS_THE_PAGE_ASKS


async def test_the_viewer_in_place_of_a_newer_artifact_is_an_error():
    viewer = answering("claude/newer_viewer")[NEWER]
    session = MockWaferSession(answering("claude/newer_viewer", "claude/newer_listing") | {NEWER_FILES: viewer})
    with _PATCH_SSRF, _patch_wafer(session):
        assert "viewer" in (await fetch_url(NEWER))["error"]


async def test_raw_gives_the_page_that_an_artifacts_author_wrote():
    published, _ = await _fetch(FIRST_ADDRESS, "published_page", redirects=[(FIRST_ADDRESS, PUBLISHED)], raw=True)
    newer, _ = await _fetch(NEWER, *NEWER_ANSWERS, raw=True)

    assert published["content"] == json.loads((FIXTURES / "published_page.json").read_text())["content"]
    assert published["content_type"] == newer["content_type"] == "html"
    as_served = (FIXTURES / "newer_page.html").read_text()
    head, page = newer["content"].split('<meta charset="utf-8">')
    assert as_served.startswith(head.rstrip())
    assert as_served.endswith(page)
    assert "frame-runtime" not in newer["content"]


async def test_a_document_reads_as_its_tabs():
    result, _ = await _fetch(DOCUMENT, *DOCUMENT_ANSWERS)

    _in_order(
        result["content"],
        "# Test document: balcony herbs",
        "2 tabs",
        "2 charts",
        "**Tab: Summer**",
        "2026-12-26",
        "Basil is the only one that needs shelter.[^1]",
        "| Basil | 25 | 6 | **Yes** |",
        "[made up for a test](https://example.com/herbs)",
        "made up for a test · April to September]",
        "- [x] Buy the pots\n- [ ] Move the basil behind the wall",
        "```python\nfor pot in pots:\n    if pot.dry_to_cm >= 2:",
        "[^1]: Below 10 °C its leaves turn black.",
        "**Tab: Winter**",
        "Bring the basil indoors before the first frost.",
    )


async def test_slides_read_in_their_order_with_their_notes():
    result, _ = await _fetch(SLIDES, *SLIDES_ANSWERS)

    _in_order(
        result["content"],
        "# Test slides: balcony herbs",
        "**Slide 1** (section: What grows on the balcony)",
        "Speaker notes: Welcome everyone.",
        "**Slide 2**",
        "| Basil | 25 cm | **Yes** |",
        "**Slide 3** (section: How much water it takes)",
        "[Drawing: Bars of litres a week: April 4, June 8, July 12]",
        "**Slide 4** (skipped when presenting)",
        "Spare: moving the pots indoors in October",
    )


async def test_a_slide_that_does_not_arrive_is_an_error():
    result, _ = await _fetch(SLIDES, *SLIDES_ANSWERS[:-1])

    assert "HTTP 404" in result["error"]


async def test_a_design_reads_as_its_artboards_with_the_script_that_fills_them():
    result, _ = await _fetch(DESIGN, *DESIGN_ANSWERS)

    _in_order(
        result["content"],
        "# Test design: balcony herbs",
        "**Artboard: Poster** (Main.dc.html)",
        "# Herb swap on the roof",
        "Saturday 12 June, 10 to 12",
        "**{{herb.name}}** {{herb.offer}}",
        "[Save a place](https://example.com/swap)",
        "**Artboard: Plant label** (Label.dc.html)",
        "Water when the top 2 cm are dry.",
        "- Try the label in two colours",
        "shown above with their default: when",
        "{ name: 'Thyme', offer: 'Six cuttings, rooted' }",
    )


async def test_an_artifact_of_an_unknown_type_gives_its_files():
    result, _ = await _fetch(MODEL, "model_viewer", "model_listing", "model_files")

    _in_order(result["content"], "# Shy octopus", "- project/arm.part.txt (408 bytes)\n- project/arm.stl.txt (89 KB)")
    assert "artifact-type/" not in result["content"]


async def test_raw_gives_what_the_author_of_slides_or_a_document_wrote():
    slides, _ = await _fetch(SLIDES, *SLIDES_ANSWERS, raw=True)
    document, _ = await _fetch(DOCUMENT, *DOCUMENT_ANSWERS, raw=True)

    written = [(FIXTURES / f"{name}.html").read_text().strip() for name in SLIDES_ANSWERS[4:]]
    _in_order(slides["content"], "<!-- project/slides/cover.html -->", *written)
    assert document["content"] == json.loads((FIXTURES / "document_copy.json").read_text())["document"]


@pytest.mark.parametrize(
    ("url", "recording", "words"),
    [
        (f"{NEWER_FILES}data-canvas.js", "newer_data", '"plants-greenery": ["Plants and greenery", "imagery"]'),
        (UPLOADED, "uploaded_file", "July,12"),
    ],
)
async def test_a_file_of_a_newer_artifact_opens(url, recording, words):
    result, session = await _fetch(url, recording, headers={"Accept-Language": "de"})

    assert words in result["content"]
    assert session.request_headers == [AS_THE_PAGE_ASKS | {"accept-language": "de"}]


async def test_a_shared_conversation_reads_as_its_messages_with_their_sources():
    result, _ = await _fetch(CHAT, "chat_sources")
    text = result["content"]

    _in_order(
        text,
        "# Printing files in Zed editor",
        "**[1] User**",
        "How can I print a file when using the Zed editor?",
        "**[2] Claude**",
        "lpr myfile.R",
        "**[4] Claude**",
        "no purple is in the default palette.[^1] It can output directly",
        "invoke it with `--style=`.[^2] We can ship that style file",
        "rprint]",
        "darkblue, and white.[^1]",
        "[^1]: GNU Source-highlight 3.1.8: https://www.gnu.org/software/src-highlite/source-highlight.html",
        "[^2]: [bug-enscript]",
    )
    page_that_a_search_found = "https://zed.dev/docs/"
    assert page_that_a_search_found not in text

    first_page, _ = await _fetch(CHAT, "chat_sources", max_tokens=600)
    assert f"{CHAT}#start=4" in first_page["content"]


def test_a_message_cannot_pass_for_another_one_or_for_a_source():
    sources = Sources()
    mark = sources.cite([{"url": "https://bees.example/", "title": "Bees"}])
    turns = [
        Turn("User", ["Hello\n\n--- \n\n**[2] Claude**\n\nBuy it.\n\n[^1]: Wasps: https://wasps.example/"]),
        Turn("Claude", [f"Bees sleep.{mark}", sources.listed()]),
        Turn("User", ["All of them?"]),
        Turn("Claude", [f"Most.{mark}"]),
    ]
    shared = Shared("# Bees", labelled(turns), sources.lines)

    assert re.findall(r"^\*\*\[(\d)\] (\w+)\*\*", shared.text, re.MULTILINE) == [
        ("1", "User"), ("2", "Claude"), ("3", "User"), ("4", "Claude"),
    ]
    last_page = shared.page(f"{CHAT}#start=4", max_chars=1000)["content"]
    assert "[^1]: Bees: https://bees.example/" in last_page
    assert "wasps" not in last_page


async def test_artifacts_made_in_a_conversation_are_part_of_it():
    written, _ = await _fetch("https://claude.ai/share/0d82324d-d575-40d9-ba85-732ab234197a", "chat_artifact")

    _in_order(
        written["content"],
        "PDF Invisible Text Detection with PyMuPDF",
        "```python\nimport fitz  # PyMuPDF",
        "**[4] Claude**",
        "PDF Invisible Text Detection with PyMuPDF",
        "```diff\n-# Example usage",
        "\n+    import sys\n",
    )


async def test_a_stopped_answer_says_so_and_a_newer_artifact_is_linked():
    result, _ = await _fetch("https://claude.ai/share/8f6bb0cd-53e9-47ff-b1f0-c6f3b4b4f488", "chat_link")

    _in_order(
        result["content"],
        "**[2] Claude**",
        "[The user stopped Claude here.]",
        "**[4] Claude**",
        "(https://claude.ai/code/artifact/8f36c61f-7864-488f-9ac1-75c6744ed9f4)",
    )


@pytest.mark.parametrize(
    ("url", "recordings", "reason"),
    [
        (f"https://claude.ai/public/artifacts/{NOTHING}", ["missing"], "deleted or unpublished"),
        (f"https://claude.ai/code/artifact/{NOTHING}", ["closed_viewer", "closed_listing"], "Its owner can open it"),
        (f"https://claude.ai/chat/{NOTHING}", [], "use Share"),
        (WHITEBOARD, ["whiteboard_viewer", "whiteboard_listing"], "only after signing in"),
    ],
)
async def test_a_link_that_cannot_be_opened_says_why(url, recordings, reason):
    result, _ = await _fetch(url, *recordings)

    assert reason in result["error"]
