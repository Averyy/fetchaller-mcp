"""One answer of ChatGPT's as its author saw it.

Its text holds a marker wherever the page draws a source, a link, a picture or a name, and the message's metadata says
what each one stands for. They become numbered sources, links, pictures and words.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from functools import partial
from urllib.parse import parse_qs, urlsplit

from .chatgpt_layout import LayoutReader
from .shared_chat import Sources, fenced, linked, one_line, trimmed, untracked

_MARKER = re.compile("\ue200[^\ue200\ue201]*\ue201")
_MARKER_SIGNS = re.compile("[\ue200-\ue2ff]")
_ATTRIBUTE = re.compile(r"""\b(title|url|value)=(?:"([^"]*)"|'([^']*)')""")
_LINK_TO_NOTHING = re.compile(r"\[((?:[^\[\]]|\[[^\[\]]*\])+)\]\(\)")
_PARTLY_READ = "[Some sources, links or pictures of this answer could not be read.]"
_IMAGE_ADDRESSES = ("original_content_url", "content_url", "thumbnail_url", "url")
_NEVER_SHOWN = frozenset({
    "attribution_footer", "conversation_context_citation", "hidden", "invalid", "optimistic_image_citation",
    "optimistic_image_inline", "sports", "status", "suggest_automation",
})


def words_of(message: dict) -> str:
    """A message's text, typed or spoken, joined as the page joins it. An answer without any can carry a plain copy."""
    text = "".join(map(_part_text, message["content"].get("parts") or []))
    if not text and message["author"]["role"] == "assistant":
        text = ((message.get("metadata") or {}).get("model_dil_v2") or {}).get("fallbackMarkdown") or ""
    return text


def _part_text(part: object) -> str:
    if isinstance(part, str):
        return part
    if not isinstance(part, dict):
        return ""
    text = part.get("untrusted_text") or part.get("text") or part.get("link_text") or ""
    return linked(text, part["url"]) if text and part.get("url") else text


class AnswerReader:
    """Reads the answers of one conversation and numbers its sources once each across all of them."""

    def __init__(self) -> None:
        self._layouts = LayoutReader()
        self.sources = Sources()

    def read(self, message: dict) -> list[str]:
        """The answer, then a list of the sources that it is the first to name."""
        try:
            text = self._text(message)
        except (ValueError, LookupError, TypeError, AttributeError):
            text = f"{_without_markers(words_of(message))}\n\n{_PARTLY_READ}"
        return [block for block in (text, self.sources.listed()) if block]

    def _text(self, message: dict) -> str:
        meta = message.get("metadata") or {}
        text = words_of(message)
        layout = meta.get("model_dil_v2") or {}
        states = ((layout.get("appData") or {}).get("opGenui") or {}).get("componentResults") or {}
        references = meta.get("content_references") or []
        edits: list[tuple[int, int, Callable[[], str]]] = []
        if offers := _offers(text, references):
            edits.append((*offers, str))
        for tag in meta.get("genui_components") or []:
            first, last = tag.get("start_index") or 0, tag.get("end_index") or 0
            if text[first:first + 1] == "<" and text[last - 1:last] == ">":
                state = (states.get(tag.get("component_resolution_id")) or {}).get("state") or {}
                edits.append((first, last, partial(self._component, tag, state, text[first:last])))
        for reference in references:
            if place := _place(text, reference):
                edits.append((*place, partial(self._reference, reference)))
        pieces, at = [], 0
        for first, last, replacement in sorted(edits, key=lambda edit: edit[:2]):
            if first >= at:
                shown = replacement()
                runs_on = shown.startswith("![") and text[first - 1:first] in ("", "\n") and text[last:last + 1].strip()
                pieces += [text[at:first], shown, "\n\n" if runs_on else ""]
                at = last
        text = "".join([*pieces, text[at:]])
        if layout:
            text = self._layouts.plain(text)
        return _without_markers(text)

    def _component(self, tag: dict, state: dict, written: str) -> str:
        given = {name: double or single for name, double, single in _ATTRIBUTE.findall(written)}
        kind, safe = tag.get("type"), tag.get("safe_urls") or []
        if kind == "cite":
            return self.sources.cite(state.get("items") or safe)
        if kind == "link":
            addresses = [state.get("url"), given.get("url"), *(page.get("url") for page in safe)]
            return linked(state.get("title") or given.get("title"), next(filter(None, addresses), ""))
        if kind == "entity":
            return state.get("value") or given.get("value") or ""
        if kind in ("async_image", "async_image_group"):
            return _pictures(state.get("images") or [])
        return written

    def _reference(self, reference: dict) -> str:
        written, said = reference["matched_text"], untracked(reference.get("alt") or "")
        cites_pages = "webpage" in (reference.get("type") or "")
        if pictures := _pictures(reference.get("images") or []):
            return pictures
        named = [page for page in reference.get("items") or [reference] if page.get("url")]
        if named and (cites_pages or not said):
            return self.sources.cite(page for item in named for page in [item, *(item.get("supporting_websites") or [])])
        for pointer in reference.get("asset_pointer_links") or []:
            if original := parse_qs(urlsplit(pointer).query).get("url"):
                return linked(reference.get("clicked_from_title") or "image", original[0], "!")
        if not _MARKER_SIGNS.search(written):
            return written
        held = (reference.get("data") or {}).get("content")
        return (
            _LINK_TO_NOTHING.sub(r"\1", said) or (held if isinstance(held, str) else "")
            or _own_words(written) or ("" if cites_pages else _drawn_only(reference))
        )


def _place(text: str, reference: dict) -> tuple[int, int] | None:
    """Where ``reference`` stands in ``text``: where it says, or else at the nearest place that reads the same."""
    written = reference.get("matched_text") or ""
    if not written.strip():
        return None
    said = max(reference.get("start_idx") or 0, 0)
    if text.startswith(written, said):
        return said, said + len(written)
    found = [at for at in (text.rfind(written, 0, said + len(written)), text.find(written, said)) if at >= 0]
    nearest = min(found, key=lambda at: abs(at - said), default=None)
    return None if nearest is None else (nearest, nearest + len(written))


def _offers(text: str, references: list[dict]) -> tuple[int, int] | None:
    """Where ``text`` holds the suggestions that ChatGPT adds for whoever opens the link, their lead-in included."""
    offers = [reference for reference in references if reference.get("type") == "followup_a"]
    lead = next(filter(None, (offer.get("receiver_followup_section_prefix") for offer in offers)), "")
    first = text.rfind(lead) if lead else -1
    if first < 0:
        return None
    written = [lead, *(offer.get("matched_text") or lead for offer in offers)]
    return first, max(text.rfind(words) + len(words) for words in written)


def _pictures(images: list[dict]) -> str:
    shown = []
    for image in images:
        held = image.get("image_result") or image
        if address := next(filter(None, map(held.get, _IMAGE_ADDRESSES)), ""):
            shown.append(linked(held.get("title") or "image", address, "!"))
    return "\n".join(shown)


def _without_markers(text: str) -> str:
    return trimmed(_MARKER_SIGNS.sub("", _MARKER.sub(lambda marker: _own_words(marker[0]), text)))


def _own_words(marker: str) -> str:
    """What a marker itself holds, for one that nothing else explains: a link's words, a name or a chart's data."""
    kind, _, held = marker.strip("\ue200\ue201").partition("\ue202")
    if kind in ("url", "link_title"):
        return held.partition("\ue202")[0]
    try:
        value = json.loads(held)
        if kind == "entity":
            return str(value[1])
        if kind == "genui":
            return f"\n\n{fenced(json.dumps(value['charts_widget_v2'], ensure_ascii=False), 'json')}\n\n"
    except (ValueError, LookupError, TypeError, RecursionError):
        pass
    return ""


def _drawn_only(reference: dict) -> str:
    """A note for what the page draws from data of its own, such as products, a map or a forecast."""
    kind, name = reference.get("type"), one_line(reference.get("title") or reference.get("name"))
    if _NEVER_SHOWN & {kind, name} or not (kind or name):
        return ""
    return f"[{name}]" if kind == "file" and name else f"[{name or kind}, drawn only on the page]"
