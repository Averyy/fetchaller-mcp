"""The small layouts ChatGPT writes into its answers (``<card>``, ``<row>``, ``{#each ...}``) as plain lines.

A layout that only arranges text becomes one line per row, its boxes set apart. One that computes something, takes
input, or has a tag, or an attribute besides styling, that is not known here stays exactly as ChatGPT wrote it, so no
value is lost.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from textwrap import dedent

_STACKED = frozenset({"card", "box", "grid"})
_SIDE_BY_SIDE = frozenset({"row", "grid-item"})
_WORDS_ONLY = frozenset({"text", "caption", "badge", "title", "icon", "spacer", "divider"})
_STYLING = frozenset({
    "align", "aspectRatio", "background", "block", "border", "clip", "color", "columns", "direction", "flex", "gap",
    "height", "id", "italic", "justify", "key", "margin", "maxHeight", "maxLines", "maxSize", "maxWidth", "minHeight",
    "minLines", "minSize", "minWidth", "padding", "pill", "radius", "rows", "size", "tabularNums", "textAlign",
    "truncate", "variant", "weight", "width", "wrap",
})
_OPENING = re.compile(r" {0,3}<(card|box|grid|row|text|caption|badge)(?=[\s/>])")
_FENCE = re.compile(r"[ \t]*(`{3,}(?=[^`\n]*$)|~{3,})(.*)", re.MULTILINE)
_TAG_NAME = re.compile(r"</?([a-z][\w-]*)")
_ATTRIBUTE = re.compile(
    r"""\s+([A-Za-z][\w-]*)(?:=(?:"([^"]*)"|'([^']*)'|([^\s"'{}<>]+)|\{((?:[^{}]|\{[^{}]*\})*)\}))?"""
)
_TAG_END = re.compile(r"\s*/?>")
_LIST_OR_TABLE = re.compile(r"\s*(?:[-*+]\s|#{1,6}\s|\d+[.)]\s|[>|])")
_NAME = re.compile(r"[A-Za-z_$][\w$]*")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_WORDS = {"true": "true", "false": "false", "null": ""}
_LOOP = "{#each"
_MAX_CHARACTERS_READ = 1_000_000
_MAX_JOINED = 8


class _UnreadableError(Exception):
    pass


class LayoutReader:
    """Reads the layouts in the answers of one conversation, with one limit on the work of them all."""

    def __init__(self) -> None:
        self._left = _MAX_CHARACTERS_READ

    def plain(self, text: str) -> str:
        """``text`` with every layout outside a code block that only arranges text turned into lines."""
        written, at, line_end, fence = [], 0, 0, ""
        unclosed: set[str] = set()
        while at < len(text):
            if at >= line_end:
                line_end = text.find("\n", at) + 1 or len(text)
            begins_line = text[at - 1:at] in ("", "\n")
            if begins_line and (mark := _FENCE.match(text, at)):
                if not fence:
                    fence = mark[1]
                elif mark[1].startswith(fence) and not mark[2].strip():
                    fence = ""
            elif not fence and (opening := _OPENING.match(text, at)) and opening[1] not in unclosed:
                start = opening.start(1) - 1
                end = _block_end(text, start, opening[1])
                if end:
                    try:
                        plain = _Layout(text[start:end], self._spend).text()
                        gap = "\n" if opening[1] in _STACKED | _SIDE_BY_SIDE else " "
                        written.append(plain if begins_line else gap + plain)
                    except (_UnreadableError, RecursionError):
                        written.append(text[at:end])
                    at = end
                    continue
                unclosed.add(opening[1])
            written.append(text[at:line_end])
            at = line_end
        return "".join(written)

    def _spend(self, characters: int) -> None:
        self._left -= characters
        if self._left < 0:
            raise _UnreadableError


def _closing(text: str, at: int, closer: str) -> int:
    """The index just after ``closer`` for the tag or expression that begins at ``at``, or 0."""
    depth, quote, i = 0, "", at + 1
    while i < len(text):
        sign = text[i]
        if quote:
            if sign == "\\":
                i += 1
            elif sign == quote:
                quote = ""
        elif sign == closer and not depth:
            return i + 1
        elif sign in "\"'`":
            quote = sign
        elif sign in "{[(":
            depth += 1
        elif sign in "}])":
            depth -= 1
        i += 1
    return 0


def _block_end(text: str, start: int, name: str) -> int:
    tags = re.compile(rf"<(/?){name}(?=[\s/>])")
    depth, at = 0, start
    while tag := tags.search(text, at):
        at = _closing(text, tag.start(), ">")
        if not at:
            return 0
        if tag[1]:
            depth -= 1
        elif text[at - 2] != "/":
            depth += 1
        if depth <= 0:
            return at
    return 0


class _Layout:
    def __init__(self, source: str, spend: Callable[[int], None]):
        self._source = source
        self._spend = spend

    def text(self) -> str:
        if "```" in self._source or "~~~" in self._source:
            raise _UnreadableError
        lines, _ = self._read(0, "", {})
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")

    def _end(self, at: int, closer: str) -> int:
        end = _closing(self._source, at, closer)
        if not end:
            raise _UnreadableError
        self._spend(end - at)
        return end

    def _read(self, at: int, closing: str, scope: dict) -> tuple[list[str], int]:
        """The lines from ``at`` to the tag or loop end named by ``closing``, and the index after it."""
        found: list[str] = []
        text = ""
        source = self._source
        while at < len(source):
            sign = source[at]
            if sign == "{":
                end = self._end(at, "}")
                expression = source[at:end]
                if expression.startswith(_LOOP):
                    found += _own_lines(text)
                    text = ""
                    lines, at = self._loop(expression, end, scope)
                    found += lines
                    continue
                if expression == "{/each}" == closing:
                    return found + _own_lines(text), end
                value = _value(expression[1:-1].strip(), scope)
                self._spend(len(value))
                text += value
                at = end
            elif sign == "<" and (name := _TAG_NAME.match(source, at)):
                end = self._end(at, ">")
                if source[at + 1] == "/":
                    if name[1] != closing:
                        raise _UnreadableError
                    return found + _own_lines(text), end
                if name[1] not in _STACKED | _SIDE_BY_SIDE | _WORDS_ONLY:
                    raise _UnreadableError
                found += _own_lines(text)
                text = ""
                inner = _shown_by_tag(source[at:end], name[1], scope)
                if source[end - 2] == "/":
                    found += inner
                    at = end
                    continue
                lines, at = self._read(end, name[1], scope)
                inner += lines
                said = [line for line in inner if line]
                if name[1] in _STACKED or len(said) > _MAX_JOINED or any(map(_LIST_OR_TABLE.match, said[1:])):
                    found += ["", *inner, ""]
                elif said:
                    line = (" · " if name[1] in _SIDE_BY_SIDE else " ").join(said)
                    found.append(f"**{line}**" if name[1] == "title" and "**" not in line else line)
            else:
                stop = min((i for i in (source.find("<", at + 1), source.find("{", at + 1)) if i > 0), default=len(source))
                self._spend(stop - at)
                text += source[at:stop]
                at = stop
        if closing:
            raise _UnreadableError
        return found + _own_lines(text), at

    def _loop(self, expression: str, at: int, scope: dict) -> tuple[list[str], int]:
        over, _, names = expression[len(_LOOP):-1].rpartition(" as ")
        name = names.split(",")[0].strip()
        items = _Literal(over).value() if _NAME.fullmatch(name) else None
        if not isinstance(items, list) or not items:
            raise _UnreadableError
        found: list[str] = []
        end = at
        for item in items:
            lines, end = self._read(at, "{/each}", scope | {name: item})
            found += lines
        return found, end


def _own_lines(text: str) -> list[str]:
    return [line.rstrip() for line in dedent(text).strip().split("\n")] if text.strip() else []


def _shown_by_tag(tag: str, name: str, scope: dict) -> list[str]:
    """What a tag shows by itself: an icon's name. One that holds anything else besides styling cannot be read."""
    at, shown = len(name) + 1, []
    while attribute := _ATTRIBUTE.match(tag, at):
        at = attribute.end()
        said, *written, computed = attribute.groups("")
        if name == "icon" and said == "name":
            shown = [f"[{''.join(written) or _value(computed.strip(), scope)}]"]
        elif said not in _STYLING:
            raise _UnreadableError
    if not _TAG_END.fullmatch(tag, at):
        raise _UnreadableError
    return shown


def _value(expression: str, scope: dict) -> str:
    name, *keys = expression.split(".")
    value = scope.get(name)
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    if not isinstance(value, str):
        raise _UnreadableError
    return value


class _Literal:
    """The list a loop goes over, when it is written out: strings, numbers, lists and objects, nothing computed."""

    def __init__(self, source: str):
        self._tokens = _literal_tokens(source)
        self._next = next(self._tokens, "")

    def _take(self) -> str:
        token, self._next = self._next, next(self._tokens, "")
        return token

    def value(self) -> object:
        value = self._read(0)
        if self._next:
            raise _UnreadableError
        return value

    def _read(self, depth: int) -> object:
        token = self._take()
        if depth > 20:
            raise _UnreadableError
        if token == "[":
            items = []
            while self._next != "]":
                items.append(self._read(depth + 1))
                self._comma("]")
            self._take()
            return items
        if token == "{":
            pairs = {}
            while self._next != "}":
                key = self._take()
                if self._take() != ":":
                    raise _UnreadableError
                pairs[key[1:] if key[:1] == '"' else key] = self._read(depth + 1)
                self._comma("}")
            self._take()
            return pairs
        if token[:1] == '"':
            return token[1:]
        if _NUMBER.fullmatch(token):
            return token
        if token in _WORDS:
            return _WORDS[token]
        raise _UnreadableError

    def _comma(self, closer: str) -> None:
        if self._next == ",":
            self._take()
        elif self._next != closer:
            raise _UnreadableError


def _literal_tokens(source: str) -> Iterator[str]:
    """Signs, names and numbers as written, and each string with one leading quote and its escapes resolved."""
    at = 0
    while at < len(source):
        sign = source[at]
        if sign.isspace():
            at += 1
        elif sign in "[]{}:,":
            yield sign
            at += 1
        elif sign in "\"'`":
            end = _string_end(source, at)
            body = source[at + 1:end - 1]
            if sign == "`" and "${" in body:
                raise _UnreadableError
            yield '"' + re.sub(r"\\(.)", lambda escape: {"n": "\n", "t": "\t"}.get(escape[1], escape[1]), body)
            at = end
        elif token := _NUMBER.match(source, at) or _NAME.match(source, at):
            yield token[0]
            at = token.end()
        else:
            raise _UnreadableError


def _string_end(source: str, at: int) -> int:
    i = at + 1
    while i < len(source):
        if source[i] == "\\":
            i += 1
        elif source[i] == source[at]:
            return i + 1
        i += 1
    raise _UnreadableError
