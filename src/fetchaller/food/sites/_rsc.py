"""The React Server Components flight data a Next.js (app router) page inlines as ``self.__next_f.push``.

The stream is rows ``<hex id>:<payload>``: a text row ``<id>:T<hex byte length>,<text>`` carries a long string
the tree refers to as ``"$<id>"``; any other row is one line of JSON. ``resolve`` replaces those references
with the rows they name. A reference to a row the page does not carry, and RSC's ``"$undefined"``, are
dropped (None, or left out of a list), never shown as text; ``"$$..."`` is RSC's escape for a string that
starts with ``$``.
"""

from __future__ import annotations

import json
import re

from .._base import SourceError

_PUSH = re.compile(r'self\.__next_f\.push\(\[1,(".*?")\]\)</script>', re.S)
_REF = re.compile(r"\$([0-9a-f]{1,16})")  # RSC row ids are short; a longer "$..." is a plain string
_DROP = object()


def rsc_text(page_html: str) -> str:
    """The page's RSC stream: its ``self.__next_f.push([1,"..."])`` strings joined."""
    out = []
    for part in _PUSH.findall(page_html):
        try:
            out.append(json.loads(part))
        except ValueError:
            continue
    return "".join(out)


def rsc_rows(text: str) -> dict[str, tuple[str, str]]:
    """RSC rows by id: ("J", json text) or ("T", text row). Text row lengths are in UTF-8 bytes."""
    data = text.encode()
    rows: dict[str, tuple[str, str]] = {}
    pos = 0
    while pos < len(data):
        colon = data.find(b":", pos)
        if colon < 0:
            break
        rid = data[pos:colon].decode("ascii", "replace")
        if not re.fullmatch(r"[0-9a-f]+", rid):
            nl = data.find(b"\n", pos)
            pos = nl + 1 if nl >= 0 else len(data)
            continue
        if data[colon + 1:colon + 2] == b"T":
            header = re.match(rb"T([0-9a-f]+),", data[colon + 1:colon + 24])
            if not header:
                break
            start = colon + 1 + header.end()
            size = int(header.group(1), 16)
            if len(rid) <= 16:  # as long as a reference can name; a longer one is framed, then dropped
                rows[rid] = ("T", data[start:start + size].decode("utf-8", "replace"))
            pos = start + size
        else:
            nl = data.find(b"\n", colon)
            nl = len(data) if nl < 0 else nl
            if len(rid) <= 16:
                rows[rid] = ("J", data[colon + 1:nl].decode("utf-8", "replace"))
            pos = nl + 1
    return rows


# The cost a resolved value may reach: a value is one, and a string one more per 64 characters, with every
# reference counted at the cost of what it stands for. The largest recorded page (a Costco.ca product) resolves
# to a few thousand; rows that refer to one another many times over would otherwise expand into millions on the
# server's event loop.
MAX_NODES = 200_000


def _text_cost(text: str) -> int:
    return 1 + len(text) // 64


class _Resolver:
    """Resolves each row once per depth (rows are shared, never copied), drops a row met again inside its own
    expansion (a cycle), and counts the cost of everything resolved, each reference at the cost of what it
    stands for, against ``MAX_NODES``. A row whose expansion met a cycle is not kept: what it holds depends on
    the path it was reached by, so it is worked out again on each path (still counted)."""

    def __init__(self, rows: dict):
        self.rows = rows
        # (row, depth) -> (value, cost, the rows expanded inside it): reused only on a path that holds none of them
        self.done: dict[tuple[str, int], tuple[object, int, frozenset[str]]] = {}
        self.inside: list[set[str]] = []  # rows expanded inside each row being worked out, innermost last
        self.open: set[str] = set()
        self.cost = 0
        self.cycles = 0
        self.parsed: dict[str, object] = {}  # a row's decoded JSON (or _DROP), whatever path reached it

    def _charge(self, n: int) -> None:
        self.cost += n
        if self.cost > MAX_NODES:
            raise SourceError(f"the page's data is too large to read (over {MAX_NODES} values once its "
                              "references are followed)")

    def value(self, value, depth: int) -> tuple[object, int]:
        """(resolved value, its cost)."""
        if isinstance(value, str):
            if value == "$undefined":
                self._charge(1)
                return _DROP, 1
            found = _REF.fullmatch(value) if not value.startswith("$$") else None
            if not found:
                text = value[1:] if value.startswith("$$") else value
                cost = _text_cost(text)
                self._charge(cost)
                return text, cost
            rid = found.group(1)
            if rid in self.open:
                self.cycles += 1
            if rid not in self.rows or depth > 12 or rid in self.open:  # depth counts references followed
                self._charge(1)
                return _DROP, 1
            kept = self.done.get((rid, depth))
            if kept is not None and not (kept[2] & self.open):
                found_value, cost, inside = kept
                self._charge(cost)
                if self.inside:
                    self.inside[-1].update(inside, {rid})
                return found_value, cost
            kind, body = self.rows[rid]
            if kind == "T":
                result = (body, _text_cost(body))
                self._charge(result[1])
                inside: set[str] = set()
            else:
                if rid not in self.parsed:
                    try:
                        self.parsed[rid] = json.loads(body)
                    except ValueError:
                        self.parsed[rid] = _DROP
                parsed = self.parsed[rid]
                if parsed is _DROP:
                    self._charge(1)
                    return _DROP, 1
                cycles = self.cycles
                self.open.add(rid)
                self.inside.append(set())
                try:
                    result = self.value(parsed, depth + 1)  # charges as it goes
                finally:
                    self.open.discard(rid)
                    inside = self.inside.pop()
                if self.cycles != cycles:
                    if self.inside:
                        self.inside[-1].update(inside, {rid})
                    return result
            if self.inside:
                self.inside[-1].update(inside, {rid})
            self._charge(len(inside))  # what is kept costs too: many short chains are many kept sets
            self.done[(rid, depth)] = (*result, frozenset(inside))
            return result
        if isinstance(value, list):
            self._charge(1)
            out, cost = [], 1
            for item in value:
                v, n = self.value(item, depth)
                cost += n
                if v is not _DROP:
                    out.append(v)
            return out, cost
        if isinstance(value, dict):
            self._charge(1)
            out, cost = {}, 1
            for k, item in value.items():
                key_cost = _text_cost(k) - 1  # a long key costs what a long string does
                self._charge(key_cost)
                v, n = self.value(item, depth)
                cost += n + key_cost
                out[k] = None if v is _DROP else v
            return out, cost
        # a long integer costs what its digits would as text (about 60 digits a unit); other scalars are fixed
        cost = 1 + value.bit_length() // 200 if isinstance(value, int) and not isinstance(value, bool) else 1
        self._charge(cost)
        return value, cost


class Resolver:
    """Resolves values of one page against its rows under one ``MAX_NODES`` budget, however many values are
    asked for (``resolve`` gives each call its own)."""

    def __init__(self, rows: dict):
        self._resolver = _Resolver(rows)

    def resolve(self, value):
        found, _ = self._resolver.value(value, 0)
        return None if found is _DROP else found


def resolve(rows: dict, value):
    """``value`` with every ``"$<id>"`` reference replaced by the row it names (bounded depth); an
    unresolvable reference, a row met again inside its own expansion, or ``"$undefined"`` becomes None (left
    out of a list). Rows are resolved once and shared, so treat the result as read-only. A cost over
    ``MAX_NODES`` once references are followed is a SourceError."""
    found, _ = _Resolver(rows).value(value, 0)
    return None if found is _DROP else found
