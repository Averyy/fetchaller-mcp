"""Artifacts made from one of Claude's own types, as Markdown: a document, slides or a design.

``claude.py`` asks for their files. Anyone can write those, so these parsers run in a process of their own
(``run_isolated``). Each answers ``(facts, text)``.
"""

from __future__ import annotations

import html
import json
import re

from bs4 import BeautifulSoup, Tag

from .html import _MAX_HTML_OUTPUT_CHARS, _bounded_text, _html_to_markdown_sync
from .shared_chat import counted, fenced, linked, one_line, web_address

_LEFT_OUT = {"tabs_left_out": "tab", "charts_left_out": "chart", "image_blocks_left_out": "picture"}
_CHECKED = frozenset({"", "1", "true", "checked"})
_DEEPEST_TAB = 10
_PLACEHOLDER = re.compile(r"\{\{\s*([\w$.]{1,200})\s*\}\}")
_ROW = re.compile(r"display\s*:\s*(?:inline-)?(?:flex|grid)\b")
_CUT = "\n\n[Text truncated at the safe processing limit]"
_NOT_ITS_CONTENT = frozenset({"class", "hint-size", "name", "style"})


def document_text(answer: dict, address: str) -> tuple[list[str], str]:
    """``answer`` is the copy of a document that Claude gives to people who are not signed in."""
    records: dict[str, dict] = {}
    for envelope in json.loads(answer["document"])["envelopes"]:
        records |= envelope.get("values") or {}
    tabs = next(record["tabs"] for name, record in records.items() if name.startswith("project/"))
    document = _Document(tabs, records)
    parts = []
    for number, tab in enumerate(sorted(tabs, key=lambda tab: _place(tab, tabs)), 1):
        text, name = _markdown(document.page(tab), address), one_line(tabs[tab].get("name"))
        parts.append(_part(f"Tab: {name}" if name else f"Tab {number}", [], text) if len(tabs) > 1 else text)
    left_out = [counted(answer[key], what) for key, what in _LEFT_OUT.items() if answer.get(key)]
    facts = ["document", counted(len(tabs), "tab") if len(tabs) > 1 else ""]
    if left_out:
        facts.append(f"not part of the shared link: {', '.join(left_out)}")
    return facts, _joined(parts)


def slides_text(deck: dict, slides: list[tuple[str, str]], address: str) -> tuple[list[str], str]:
    """``slides`` are ``(name, HTML)``, in the order in which they are shown."""
    begins = {part.get("start"): one_line(part.get("description")) for part in (deck.get("sections") or {}).values()}
    parts = []
    for number, (name, source) in enumerate(slides, 1):
        page = BeautifulSoup(source, "lxml")
        about = [f"section: {begins[name]}"] if begins.get(name) else []
        if page.select_one("section[hidden]"):
            about.append("skipped when presenting")
        for title in page.find_all("title"):
            if not title.find_parent("svg"):
                title.decompose()
        for notes in page.find_all("aside"):
            notes.name = "div"
            notes.insert(0, "Speaker notes: ")
        _set_apart(page)
        parts.append(_part(f"Slide {number}", about, _markdown(page, address) or "[No words]"))
    return [counted(len(slides), "slide")], _joined(parts)


def design_text(canvas: dict, artboards: list[tuple[str, str]], address: str) -> tuple[list[str], str]:
    """``artboards`` are ``(path, source)``. The script that fills their placeholders is not run: it follows them."""
    placed, pages = canvas.get("boards") or {}, {page.get("id"): one_line(page.get("name")) for page in canvas.get("pages") or []}
    parts, scripts = [], []
    for path, source in artboards:
        place = placed.get(path) or {}
        name = one_line(place.get("title")) or path
        about = [path] if name != path else []
        if page := pages.get(place.get("page")):
            about.append(f"on page {page}")
        text, script, known = _artboard(source, address)
        parts.append(_part(f"Artboard: {name}", about, text or "[No words]"))
        if script:
            scripts.append(_part(f"Script of {name}", ["; ".join(["it fills the {{placeholders}}", *known])], fenced(script, "js")))
    if notes := [note for note in map(_note, (canvas.get("notes") or {}).values()) if note]:
        parts.append(_part("Notes on the canvas", [], "\n".join(f"- {note}" for note in notes)))
    return ["design", counted(len(artboards), "artboard")], _joined([*parts, *scripts])


def _part(name: str, about: list[str], text: str) -> str:
    return f"---\n\n**{name}**" + (f" ({', '.join(about)})" if about else "") + f"\n\n{text}"


def _joined(parts: list[str]) -> str:
    return _bounded_text("\n\n".join(parts), _MAX_HTML_OUTPUT_CHARS, _CUT)


def _markdown(page: Tag | str, address: str) -> str:
    return _html_to_markdown_sync(str(page), url=address)[0]


def _place(tab: str, tabs: dict[str, dict]) -> list[tuple[str, str]]:
    """Where a tab stands: its own order below that of each tab that holds it."""
    place = []
    while tab in tabs and len(place) < _DEEPEST_TAB:
        place.insert(0, (tabs[tab].get("order") or "", tab))
        tab = tabs[tab].get("subtabOf")
    return place


class _Document:
    """Writes the tabs of one document as web pages. Its footnotes are numbered across all of them."""

    def __init__(self, tabs: dict[str, dict], records: dict[str, dict]) -> None:
        self._records = records
        self._names = {f"file/{tab}": one_line(about.get("name")) for tab, about in tabs.items()}
        self._footnotes: dict[tuple[str, str], int] = {}

    def page(self, tab: str) -> str:
        body = (self._records.get(f"file/{tab}") or {}).get("content") or {}
        view = (self._records.get(f"node/{body.get('id')}") or {}).get("view") or {}
        if "doc" not in view:
            return "<p>[Not part of the shared link]</p>"
        page = BeautifulSoup(view["doc"], "html.parser")
        for element in page.find_all(True):
            words = self._words(element, tab)
            if words is None:
                self._reshape(element, tab)
            else:
                element.name = "p" if element.name in ("embed", "pending") else "span"
                element.string = words
        return str(page) + ("" if view.get("complete", True) else "<p>[The shared copy of this tab ends here]</p>")

    def _words(self, element: Tag, tab: str) -> str | None:
        """What to write for an element that has no text of its own, or None for any other."""
        match element.name:
            case "date":
                return element.get("value") or element.get("ts") or ""
            case "dropdown":
                return self._choice(element)
            case "embed":
                return _bracketed("Chart or diagram, not part of the shared link", element.get("caption"))
            case "footnote":
                return f"[^{self._footnote(element, tab)}]"
            case "media":
                return _bracketed("Picture", element.get("alt") or element.get("name"))
            case "mention":
                return one_line(element.get("label")) or self._names.get(element.get("ref")) or "[someone]"
            case "pending":
                return _bracketed("Still to be written", element.get("intent"))
        return None

    def _reshape(self, element: Tag, tab: str) -> None:
        if element.name == "p" and element.get("heading"):
            element.name = f"h{element['heading']}"
        elif element.name == "p" and element.get("footnote"):
            element.insert(0, f"[^{self._footnote(element, tab)}]: ")
        elif element.name == "li" and element.parent.get("kind") == "check":
            box = "[x] " if element.get("checked") in _CHECKED else "[ ] "
            (element.find("p", recursive=False) or element).insert(0, box)
        elif element.name == "ul" and element.get("kind") == "ordered":
            element.name = "ol"
        elif element.name == "pre" and element.get("language"):
            element["class"] = f"language-{element['language']}"

    def _footnote(self, element: Tag, tab: str) -> int:
        return self._footnotes.setdefault((tab, element.get("footnote")), len(self._footnotes) + 1)

    def _choice(self, element: Tag) -> str:
        words, picked = one_line(element.get_text()), element.get("index") or ""
        if words or not picked.isdecimal():
            return words
        options = (self._records.get(f"enum/{(element.get('enum') or '').removeprefix('enum/')}") or {}).get("options") or []
        return one_line(options[int(picked)].get("name")) if int(picked) < len(options) else f"[choice {int(picked) + 1}]"


def _bracketed(what: str, about: str | None) -> str:
    return f"[{what}: {one_line(about)}]" if one_line(about) else f"[{what}]"


def _artboard(source: str, address: str) -> tuple[str, str, list[str]]:
    """The words of an artboard, the script that fills its placeholders, and what is known of those without running it."""
    page = BeautifulSoup(source, "lxml")
    script = page.find("script", attrs={"data-dc-script": True})
    values = _defaults(script)
    shown = {name: str(value) for name, value in values.items() if type(value) in (str, int, float)}
    drawn = page.find("x-dc") or page.find("body") or page
    for head in drawn.find_all("helmet"):
        head.decompose()
    for element in drawn.find_all(["dc-import", "sc-for", "sc-if"]):
        element.insert(0, _paragraph(page, _said_of(element)))

    def filled(placeholder: re.Match) -> str:
        value = shown.get(placeholder[1])
        return placeholder[0] if value is None else html.escape(value).replace("\n", "<br>")

    _set_apart(drawn)
    placeholders = dict.fromkeys(_PLACEHOLDER.findall(drawn.get_text()))
    text = _markdown(_PLACEHOLDER.sub(filled, str(drawn)), address)
    if not script or not (placeholders or _PLACEHOLDER.search(text)):
        return text, "", []
    known = []
    if defaults := [name for name in placeholders if name in shown]:
        known.append(f"shown above with their default: {', '.join(defaults)}")
    if others := [f"{name}: {json.dumps(value, ensure_ascii=False)}" for name, value in values.items() if name not in shown]:
        known.append(f"it starts with {', '.join(others)}")
    return text, (script.string or "").strip(), known


def _set_apart(page: Tag) -> None:
    """What stands side by side in a row or grid has no space between its parts in the source."""
    for row in page.find_all(style=_ROW):
        for part in row.find_all(True, recursive=False):
            part.insert_after(" ")


def _defaults(script: Tag | None) -> dict:
    """The script can make something else of them."""
    try:
        given = json.loads(script["data-props"]) if script else {}
    except (KeyError, ValueError, RecursionError):
        return {}
    if not isinstance(given, dict):
        return {}
    return {name: about["default"] for name, about in given.items() if isinstance(about, dict) and "default" in about}


def _paragraph(page: BeautifulSoup, words: str) -> Tag:
    paragraph = page.new_tag("p")
    paragraph.string = words
    return paragraph


def _said_of(element: Tag) -> str:
    if element.name == "sc-for":
        return f"[Once for each {element.get('as')} in {element.get('list')}:]"
    if element.name == "sc-if":
        return f"[Only when {element.get('value')}:]"
    given = [f"{name}: {value}" for name, value in element.attrs.items() if name not in _NOT_ITS_CONTENT]
    return f"[Artboard {element.get('name')}" + (f", with {', '.join(given)}" if given else "") + "]"


def _note(note: dict) -> str:
    address = web_address(note.get("href") or "")
    return linked(note["text"], address) if one_line(note.get("text")) else address
