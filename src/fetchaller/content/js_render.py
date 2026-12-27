"""Detect pages whose content is assembled by JavaScript in the browser.

fetchaller does not execute JavaScript, so a client-rendered page comes back as
whatever the server actually sent — often a near-empty shell, sometimes a real
page with one region still showing a spinner. Both extract "successfully", which
is the problem: the caller cannot tell "this site has no jobs listed" from "the
jobs arrive after hydration" and records the wrong conclusion.

This module does not fix that; it names it, and salvages what the shell does
carry. A page whose body never rendered still ships its metadata — a Framer site
that extracts to nothing but its title still declares a description, a canonical
URL, and its company profiles. That is real signal for anyone cataloguing sites,
and discarding it turns a recoverable page into a blank.

The markers and metadata are collected from the DOM inside the disposable parser
process, and the verdict is reached by :func:`describe` once the extracted text
is in hand — how much survived extraction is the strongest signal available, and
it is not known until then.
"""

from __future__ import annotations

import json
import re
from typing import NamedTuple

from bs4 import BeautifulSoup, NavigableString, Tag

# Containers a framework mounts into. Empty in the served HTML, filled on
# hydration — the single clearest signal that the real page never shipped.
_MOUNT_POINT_IDS = frozenset({"root", "app", "__next", "__nuxt", "__svelte", "main-app"})
_MOUNT_POINT_TAGS = frozenset({"app-root", "ember-view"})

# Substrings that mark an element as a loading placeholder. Matched against
# class names only — never raw markup, where a site's stylesheet or a hidden
# template would match text that is not on the page.
_LOADING_CLASS_HINTS = ("spinner", "loader", "loading", "skeleton", "placeholder-shimmer")

# A real placeholder is an empty container waiting to be filled. Utility-class
# frameworks put these same words in the class list of ordinary links and
# buttons (Tailwind's `group/trigger ... spinner` variants, for one), so an
# element that already has its own text is a false match, and so is anything
# interactive or inline. Both conditions are required.
_LOADING_PLACEHOLDER_TAGS = frozenset(
    {"div", "section", "main", "aside", "article", "ul", "ol", "table", "tbody"}
)

# A server-rendered page also ships spinners for its own interactions, parked
# out of view until used, and the hiding usually lives in a stylesheet this
# module never reads. So the hiding utilities are read by their conventional
# names: `hidden`, `hide`, `d-none`, `invisible`, and a short namespace before
# `-hidden` (`is-hidden`, `u-hidden`, Amazon's `a-hidden`/`aok-hidden`; never
# `overflow-hidden`). A breakpoint display class beside one (`hidden lg:block`,
# `sui-hidden lg:sui-block`, `invisible @lg:visible`, `d-none d-md-flex`) shows
# the element at some width, so that pair is visible.
_HIDING_CLASSES = frozenset({"hidden", "hide", "d-none", "invisible"})
_NAMESPACED_HIDING_CLASS = re.compile(r"[a-z]{1,4}-hidden")
_BREAKPOINT_DISPLAY_CLASS = re.compile(
    r"(?:@?(?:sm|md|lg|xl|2xl):(?:[a-z]{1,4}-)?|d-(?:sm|md|lg|xl|xxl)-)"
    r"(?:block|flex|grid|inline|inline-block|inline-flex|inline-grid|table|contents|flow-root|visible)"
)

# Not every visible empty spinner stands where content goes. One inside a
# control or inline content (a link, a button, a form label: an upload's
# progress, a badge still counting) shows that control's state; one inside an
# overlay that opens on demand (a modal, popover, popup, dialog or lightbox)
# shows that overlay's; a page-load preloader covers the page until it loads.
# None is a section the server left for JavaScript to fill. Overlays are named
# by role, by `aria-modal`, or by these words in a tag, id or class.
_INLINE_OR_CONTROL_TAGS = frozenset({"a", "button", "label", "summary", "select", "option", "span"})
_OVERLAY_ROLES = frozenset({"dialog", "alertdialog"})
_OVERLAY_WORDS = frozenset({"modal", "popover", "popup", "dialog", "lightbox", "preloader"})
# Words in an identifier: `modalLoadingImg`, `userinfo_popup`, `a-popover-preload`.
_IDENTIFIER_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")

# Frameworks whose presence hints at client rendering. Presence alone is NOT a
# verdict — plenty of Next.js pages are fully server-rendered — it only
# corroborates a page that also extracted to nothing.
_FRAMEWORK_MARKERS = (
    ("framer", ("framerusercontent.com", "data-framer-")),
    ("next.js", ("/_next/static/",)),
    ("nuxt", ("/_nuxt/",)),
    ("gatsby", ("/page-data/app-data.json",)),
    # Two recruiting platforms whose search pages ship no results at all.
    # Their signatures are structural evidence for the ratio rule: unlike a
    # bare byte ratio, they distinguish a client-rendered board from a complete
    # server-rendered page with lots of inline data and a short article.
    ("phenom", ("phenompeople.com", "phapp")),
    ("ukg", ("recruiting.tenantfeaturetoggle", "/jobboard/")),
)
_FRAMEWORK_NAMES = frozenset(name for name, _ in _FRAMEWORK_MARKERS)

# Markers that mean the served document was never meant to be read as-is: an
# empty mount point, or a publisher (Framer, Nuxt, Gatsby) whose output is
# client-rendered by default. Next.js is deliberately absent — it is the common
# case for server-rendered pages too, so on its own it proves nothing.
_STRONG_MARKERS = frozenset(
    {"mount-point", "framer", "nuxt", "gatsby", "phenom", "ukg"}
)

# A shell is short. This is deliberately near "nothing but the title" rather
# than merely "a short page": a stub page with a paragraph of real prose is a
# correct extraction and must not be labelled a rendering failure.
SHELL_TEXT_CHARS = 200
# Below this, the document is too small for its emptiness to mean anything.
MIN_HTML_BYTES = 500

# The other shape a shell takes: a large document that is nearly all script and
# style. Framer ships 140KB of markup that renders to a few hundred characters —
# too much text for the absolute threshold above, and still not a real page.
# Requires a strong marker, so a genuinely script-heavy but readable page (a
# Next.js docs site sits around 5%) is never caught by the ratio alone.
SHELL_TEXT_RATIO = 0.01
RATIO_MIN_HTML_BYTES = 20_000

_MAX_ELEMENTS_SCANNED = 4000

_CHROME_TAGS = frozenset({"header", "footer", "nav", "aside"})
_SECTIONING_TAGS = frozenset({"article", "section"})
_PROSE_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "p"})
_CELL_TAGS = frozenset({"td", "th", "dd"})
_CHROME_ROLES = frozenset({"navigation", "banner", "contentinfo"})
_UNREAD_TAGS = frozenset({"script", "style", "template", "noscript", "svg"})
_MEDIA_TAGS = frozenset(
    {"img", "video", "audio", "canvas", "iframe", "object", "embed", "input", "textarea", "select"}
)
_LAZY_SOURCE_ATTRIBUTES = ("data-src", "data-srcset", "data-lazy", "data-lazy-src", "data-original")
_LOADING_PHRASE = re.compile(
    r"(?:loading(?: (?:content|results|products|page|data))?(?: please (?:wait|hold on|stand by))?"
    r"|please wait(?: while (?:we |the |this )?(?:\w+ ){0,3}(?:loads?|loading))?)"
)
_LOADER_ALT = re.compile(r"(?:loading )?(?:loader|loading|spinner)(?: (?:icon|image|animation|gif))?")
_LOADER_FILE_WORDS = frozenset({"loader", "loading", "spinner"})
_LOADER_FILE_TYPES = (".gif", ".svg")
_NOT_LETTERS = re.compile(r"[^a-z]+")
_MARKDOWN_IMAGE = re.compile(r"!\[[^\[\]\n]*\]\([^()\n]*\)")
_MARKDOWN_TARGET = re.compile(r"\]\([^()\n]*\)")

MISSING_CONTENT_CHARS = 200
MISSING_CONTENT_EXTRACTED_CHARS = 1000
_MISSING_MARKERS = ("empty-main", "loading-message")

UNCHECKED = (
    "[Not checked for content that had not loaded: the check did not finish. "
    "If something seems to be missing, fetch this page again with a larger timeout.]"
)


def _length_without_addresses(extracted_text: str) -> int:
    """Length of the extracted text with images and link addresses left out."""
    text = _MARKDOWN_TARGET.sub("]", _MARKDOWN_IMAGE.sub("", extracted_text))
    return len(text.strip())


def needs_dom_scan(html: str, extracted_text: str) -> bool:
    """Whether :func:`collect_markers` could possibly change the outcome.

    The DOM scan costs a second full parse, so it is not run on every page. Only
    two shapes can produce a verdict, and both are cheap to rule out first: a
    document that extracted to almost nothing, or one whose markup even mentions
    a loading placeholder. A page with plenty of text and no such word — most
    pages — can be skipped without looking at its DOM.
    """
    html_bytes = len(html)
    if html_bytes < MIN_HTML_BYTES:
        return False
    text_length = len(extracted_text.strip())
    if text_length < max(SHELL_TEXT_CHARS, html_bytes * SHELL_TEXT_RATIO):
        return True
    lowered = html.lower()
    if any(hint in lowered for hint in _LOADING_CLASS_HINTS):
        return True
    return _length_without_addresses(extracted_text) < MISSING_CONTENT_EXTRACTED_CHARS and (
        "<main" in lowered or "role=\"main\"" in lowered or "please wait" in lowered
    )


def _hidden_by_class(classes: str) -> bool:
    tokens = classes.split()
    if not any(token in _HIDING_CLASSES or _NAMESPACED_HIDING_CLASS.fullmatch(token) for token in tokens):
        return False
    return not any(_BREAKPOINT_DISPLAY_CLASS.fullmatch(token) for token in tokens)


def _hides(node: Tag) -> bool:
    """Whether this one element is out of view, a closed ``<details>`` aside."""
    if node.get("hidden") is not None or node.get("aria-hidden") == "true":
        return True
    style = str(node.get("style") or "").replace(" ", "").lower()
    if "display:none" in style or "visibility:hidden" in style:
        return True
    if node.name == "template" or node.get("popover") is not None:
        return True
    if node.name == "dialog" and node.get("open") is None:
        return True
    return _hidden_by_class(_classes(node))


def _is_hidden(element: Tag) -> bool:
    """Whether the placeholder is out of view in the page as served.

    Walks up to the body, because hiding is inherited: a spinner inside a
    closed dialog is not on the page, and the dialog is where the hiding lives.
    Reads the ``hidden`` and ``aria-hidden`` attributes, an inline style, HTML's
    own hidden content (``<template>``, a closed ``<details>`` past its
    ``<summary>``, a closed ``<dialog>``, a ``popover``) and the conventional
    hiding classes. Checking only the spinner itself flagged every RedFlagDeals
    thread (an empty preloader inside an ``aria-hidden`` image viewer); reading
    only attributes and inline style flagged Amazon's product pages.
    """
    node: Tag | None = element
    child: Tag | None = None
    while node is not None and node.name not in ("body", "html", "[document]"):
        if _hides(node):
            return True
        if node.name == "details" and node.get("open") is None and (child is None or child.name != "summary"):
            return True
        child, node = node, node.parent
    return False


def _in_control_or_overlay_here(node: Tag) -> bool:
    if node.name in _INLINE_OR_CONTROL_TAGS:
        return True
    if node.get("role") in _OVERLAY_ROLES or node.get("aria-modal") == "true":
        return True
    identifiers = f"{node.name} {node.get('id') or ''} {_class_text(node)}"
    return any(word.lower() in _OVERLAY_WORDS for word in _IDENTIFIER_WORD.findall(identifiers))


def _in_control_or_overlay(element: Tag) -> bool:
    """Whether the placeholder shows a control's or an overlay's state rather than a section's."""
    node: Tag | None = element
    while node is not None and node.name not in ("body", "html", "[document]"):
        if _in_control_or_overlay_here(node):
            return True
        node = node.parent
    return False


def _phrase(text: str) -> str:
    return " ".join(_NOT_LETTERS.sub(" ", text.lower()).split())


def _is_loader_image(element: Tag) -> bool:
    """A picture that stands for waiting, by its alt text or its file name.

    A lazy image carries a loader as ``src`` and the real address beside it, so
    it is a picture still to be shown, not a section still to be filled.
    """
    if element.name != "img" or any(element.get(name) for name in _LAZY_SOURCE_ATTRIBUTES):
        return False
    alt = _phrase(str(element.get("alt") or ""))
    if _LOADER_ALT.fullmatch(alt) or _LOADING_PHRASE.fullmatch(alt):
        return True
    name = str(element.get("src") or "").partition("?")[0].rpartition("/")[2]
    if not name.lower().endswith(_LOADER_FILE_TYPES):
        return False
    words = _IDENTIFIER_WORD.findall(name.rpartition(".")[0])
    return any(word.lower() in _LOADER_FILE_WORDS for word in words)


def _is_chrome(element: Tag, in_section: bool) -> bool:
    if element.get("role") in _CHROME_ROLES:
        return True
    if in_section and element.name in ("header", "footer"):
        return False
    return element.name in _CHROME_TAGS


def _is_main(element: Tag) -> bool:
    return element.name == "main" or element.get("role") == "main"


def _is_breadcrumbs(element: Tag) -> bool:
    """A trail back to the page, which a main region holds before its content arrives."""
    label = f"{element.get('id') or ''} {element.get('aria-label') or ''} {_class_text(element)}"
    return "breadcrumb" in label.lower()


def _is_media(element: Tag) -> bool:
    if element.name in _MEDIA_TAGS:
        return element.get("type") != "hidden"
    if element.name == "svg":
        return element.get("role") == "img"
    return "background-image" in str(element.get("style") or "")


def _is_empty(element: Tag) -> bool:
    return not any(
        isinstance(child, Tag) or (type(child) is NavigableString and child.strip()) for child in element.children
    )


class _Place(NamedTuple):
    """What a node inherits from the elements around it."""

    main: bool = False
    section: bool = False
    control: bool = False
    cell: bool = False
    trail: bool = False
    unseen: bool = False


def _content_evidence(body: Tag) -> tuple[int, bool, bool, bool]:
    """What a visitor would see outside navigation, in one pass over the page.

    The pass stops once there is enough text for the page to have content.

    Returns the characters of text (loading messages left out), whether the
    page has a main region with nothing in it, whether a loading message stands
    in the content, and whether any media does. A main region is not empty if
    it holds media, a drawing, or text that is only out of view. An element with
    nothing at all inside is a link target, not a main region. A short
    breadcrumb trail is not text, its headings and paragraphs aside.
    """
    text = trail_text = 0
    has_main = main_filled = False
    loading_in_main = loading_outside = media = False
    stack: list[tuple[object, _Place]] = [(child, _Place()) for child in body.children]
    while stack and max(text, trail_text) < MISSING_CONTENT_CHARS:
        node, place = stack.pop()
        if isinstance(node, Tag):
            main, section, control, cell, trail, unseen = place
            if _is_breadcrumbs(node):
                trail = True
            elif node.name in _PROSE_TAGS:
                trail = False
            if _hides(node):
                if not main:
                    continue
                unseen = True
            if not main and _is_chrome(node, section):
                continue
            if _is_main(node) and not unseen and not _is_empty(node):
                has_main = main = True
                trail = False
            control = control or (node.name != "span" and _in_control_or_overlay_here(node))
            if not (trail or unseen):
                if main and node.name == "svg":
                    main_filled = True
                if _is_media(node):
                    if _is_loader_image(node):
                        if not control:
                            loading_in_main |= main
                            loading_outside = True
                        continue
                    media = True
                    main_filled |= main
            if node.name in _UNREAD_TAGS:
                continue
            inner = _Place(
                main,
                section or node.name in _SECTIONING_TAGS,
                control,
                cell or node.name in _CELL_TAGS,
                trail,
                unseen,
            )
            if node.name == "details" and node.get("open") is None:
                for child in node.children:
                    if getattr(child, "name", None) == "summary":
                        stack.append((child, inner))
                    elif main:
                        stack.append((child, inner._replace(unseen=True)))
            else:
                stack.extend((child, inner) for child in node.children)
        elif type(node) is NavigableString:
            words = " ".join(node.split())
            if not words:
                continue
            message = (
                not place.cell
                and not any(character.isdigit() for character in words)
                and _LOADING_PHRASE.fullmatch(_phrase(words))
            )
            if place.trail:
                if not place.unseen:
                    trail_text += len(words)
            elif place.unseen:
                main_filled |= not message and any(character.isalnum() for character in words)
            elif message and not place.control:
                loading_in_main |= place.main
                loading_outside = True
            else:
                text += len(words)
                main_filled |= place.main
    loading = loading_in_main if has_main else loading_outside
    return max(text, trail_text), has_main and not main_filled, loading, media


def _missing_content_markers(body: Tag) -> list[str]:
    text, empty_main, loading, media = _content_evidence(body)
    if text >= MISSING_CONTENT_CHARS:
        return []
    markers = []
    if empty_main:
        markers.append("empty-main")
    if loading and not media:
        markers.append("loading-message")
    return markers


def _class_text(element: Tag) -> str:
    value = element.get("class")
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value or "")


def _classes(element: Tag) -> str:
    return _class_text(element).lower()


# Where a shell's description lives, best source first. `og:description` is
# written for humans reading a link preview; `description` is often the same
# text or a longer variant. Either beats returning only the page title.
_DESCRIPTION_META = (
    ("property", "og:description"),
    ("name", "description"),
    ("name", "twitter:description"),
)
_MAX_METADATA_CHARS = 500
_MAX_PROFILE_LINKS = 6
# JSON-LD types that describe the site's owner rather than a product or article.
_ORGANIZATION_TYPES = frozenset({"organization", "corporation", "localbusiness", "website"})
_MAX_JSONLD_BYTES = 100_000


def _clean_metadata_text(value: str | None) -> str | None:
    """Collapse whitespace and bound length; drop control characters."""
    if not value:
        return None
    text = " ".join(value.split())
    text = "".join(character for character in text if character >= " " and character != "\x7f")
    if not text:
        return None
    if len(text) > _MAX_METADATA_CHARS:
        text = text[: _MAX_METADATA_CHARS - 1].rstrip() + "…"
    return text


def _organization_profiles(soup: BeautifulSoup) -> list[str]:
    """`sameAs` URLs from an Organization JSON-LD block.

    These are the company's own LinkedIn/X/GitHub profiles — on a page that
    rendered to nothing, they are often the only route to the real entity.
    """
    found: list[str] = []
    for tag in soup.find_all("script", type=lambda value: value and "ld+json" in value.lower()):
        body = tag.get_text()
        if not body or len(body) > _MAX_JSONLD_BYTES:
            continue
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            continue
        for node in payload if isinstance(payload, list) else [payload]:
            if not isinstance(node, dict):
                continue
            node_type = node.get("@type")
            types = node_type if isinstance(node_type, list) else [node_type]
            if not any(isinstance(t, str) and t.lower() in _ORGANIZATION_TYPES for t in types):
                continue
            same_as = node.get("sameAs")
            for url in same_as if isinstance(same_as, list) else [same_as]:
                if isinstance(url, str) and url.startswith(("http://", "https://")):
                    cleaned = _clean_metadata_text(url)
                    if cleaned and cleaned not in found:
                        found.append(cleaned)
                        if len(found) >= _MAX_PROFILE_LINKS:
                            return found
    return found


def extract_shell_metadata(soup: BeautifulSoup) -> dict[str, object]:
    """Salvage the descriptive metadata a non-rendering page still ships."""
    metadata: dict[str, object] = {}

    for attribute, key in _DESCRIPTION_META:
        tag = soup.find("meta", attrs={attribute: key})
        description = _clean_metadata_text(tag.get("content") if tag else None)
        if description:
            metadata["description"] = description
            break

    canonical = soup.find("link", rel=lambda value: value and "canonical" in str(value).lower())
    href = _clean_metadata_text(canonical.get("href") if canonical else None)
    if href:
        metadata["canonical"] = href

    profiles = _organization_profiles(soup)
    if profiles:
        metadata["profiles"] = tuple(profiles)

    return metadata


def collect_shell_evidence(html: str, skip: str | None = None) -> tuple[tuple[str, ...], dict[str, object]]:
    """Markers plus salvaged metadata, from a single parse.

    ``skip`` selects parts the output leaves out, so one that is still loading
    is not read as content the page lacks. Runs inside the isolated parser process (see ``html_preflight``); the result
    must stay small and picklable.
    """
    markers: list[str] = []
    lowered = html.lower()
    for name, needles in _FRAMEWORK_MARKERS:
        if any(needle in lowered for needle in needles):
            markers.append(name)

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        return tuple(markers), {}

    if skip:
        for part in soup.select(skip):
            part.decompose()

    # A truncated scan is safe: the markers found are still valid, and the
    # absence of one is not evidence — describe() only ever acts on markers that
    # ARE present, never on their absence.
    body = soup.body or soup
    for element in body.find_all(True, limit=_MAX_ELEMENTS_SCANNED):
        if "mount-point" not in markers:
            element_id = str(element.get("id") or "").lower()
            is_mount = element_id in _MOUNT_POINT_IDS or element.name in _MOUNT_POINT_TAGS
            # find(True) stops at the first child; get_text walks the whole
            # subtree. Cheapest discriminator first, so a document full of
            # non-empty mount-point lookalikes cannot make this quadratic.
            if is_mount and not element.find(True) and not element.get_text(strip=True):
                markers.append("mount-point")
        if "loading-placeholder" not in markers and element.name in _LOADING_PLACEHOLDER_TAGS:
            classes = _classes(element)
            if (
                any(hint in classes for hint in _LOADING_CLASS_HINTS)
                and not element.get_text(strip=True)
                and not _is_hidden(element)
                and not _in_control_or_overlay(element)
            ):
                markers.append("loading-placeholder")
        if "mount-point" in markers and "loading-placeholder" in markers:
            break

    markers.extend(_missing_content_markers(body))
    return tuple(markers), extract_shell_metadata(soup)


def collect_markers(html: str) -> tuple[str, ...]:
    """Markers only. Kept for callers and tests that do not need the metadata."""
    return collect_shell_evidence(html)[0]


def _salvaged_section(metadata: dict[str, object] | None) -> str:
    """Render the metadata a shell shipped, as content rather than a footnote.

    On a page that rendered to nothing this is the entire useful answer: what
    the site says it does, where its canonical home is, and how to reach the
    entity behind it.
    """
    if not metadata:
        return ""
    lines: list[str] = []
    description = metadata.get("description")
    if isinstance(description, str):
        lines.append(f"\n\n{description}")
    canonical = metadata.get("canonical")
    if isinstance(canonical, str):
        lines.append(f"\n\nCanonical URL: {canonical}")
    profiles = metadata.get("profiles")
    if isinstance(profiles, (list, tuple)) and profiles:
        lines.append("\n\nProfiles: " + " · ".join(str(link) for link in profiles))
    if not lines:
        return ""
    return "\n\n**Recovered from page metadata** (the shell still declares these):" + "".join(lines)


def describe(
    markers: tuple[str, ...],
    html_bytes: int,
    extracted_text: str,
    metadata: dict[str, object] | None = None,
) -> str | None:
    """Return a caller-facing warning, or ``None`` if the page looks complete.

    ``markers`` and ``metadata`` come from :func:`collect_shell_evidence`, and
    ``extracted_text`` is the markdown the page rendered down to.
    """
    text_length = len(extracted_text.strip())
    framework = next((marker for marker in markers if marker in _FRAMEWORK_NAMES), None)
    has_strong_marker = any(marker in _STRONG_MARKERS for marker in markers)

    # Byte ratio alone is not page identity. A complete server-rendered page
    # can carry a large inline data payload around a short real article. The
    # two motivating vendors now have explicit Phenom/UKG signatures, so a
    # marker-free document remains unknown rather than being called a shell.
    if not markers:
        return None

    barely_any_text = (
        bool(markers) and html_bytes >= MIN_HTML_BYTES and text_length < SHELL_TEXT_CHARS
    )
    # A strong marker (empty mount point, Framer/Nuxt/Gatsby) is its own
    # evidence, so it qualifies on the ratio without the absolute cap.
    nearly_all_scripting = (
        has_strong_marker
        and html_bytes >= RATIO_MIN_HTML_BYTES
        and text_length < html_bytes * SHELL_TEXT_RATIO
    )

    if barely_any_text or nearly_all_scripting:
        detail = f" ({framework})" if framework else ""
        return (
            f"[possibly_js_rendered: this page returned {html_bytes} bytes of HTML but only "
            f"{text_length} characters of readable text{detail}. Its content is assembled by "
            f"JavaScript in the browser, which fetchaller does not execute, so what follows is "
            f"the un-hydrated shell rather than the page a visitor sees. Treat 'no content' as "
            f"unknown, not as absent — look for the underlying API or feed the page calls.]"
        ) + _salvaged_section(metadata)

    missing = [marker for marker in markers if marker in _MISSING_MARKERS]
    if missing and html_bytes >= MIN_HTML_BYTES and _length_without_addresses(extracted_text) < MISSING_CONTENT_EXTRACTED_CHARS:
        what = (
            "it showed only a loading message where the main content belongs"
            if "loading-message" in missing
            else "its main content region was empty"
        )
        return (
            f"[possibly_js_rendered: this page came back without its main content: {what} when the "
            "server sent it. The text below is real, but it is not the main content a visitor sees, "
            "which JavaScript fills in after load and fetchaller does not run. Treat 'no results' or "
            "a missing product, listing or article as unknown, not as absent.]"
        ) + _salvaged_section(metadata)

    if "loading-placeholder" in markers and text_length >= SHELL_TEXT_CHARS:
        return (
            "[possibly_js_rendered: part of this page was still a loading placeholder when the "
            "server sent it. The text below is real, but at least one section is filled in by "
            "JavaScript after load and is missing here — a job list, results grid, or similar. "
            "If an expected section looks empty, it is client-rendered, not absent.]"
        )

    return None
