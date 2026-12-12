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

_PUSH = re.compile(r'self\.__next_f\.push\(\[1,(".*?")\]\)</script>', re.S)
_REF = re.compile(r"\$([0-9a-f]+)")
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
            rows[rid] = ("T", data[start:start + size].decode("utf-8", "replace"))
            pos = start + size
        else:
            nl = data.find(b"\n", colon)
            nl = len(data) if nl < 0 else nl
            rows[rid] = ("J", data[colon + 1:nl].decode("utf-8", "replace"))
            pos = nl + 1
    return rows


def _resolve(rows: dict, value, depth: int):
    if isinstance(value, str):
        if value == "$undefined":
            return _DROP
        if value.startswith("$$"):
            return value[1:]
        found = _REF.fullmatch(value)
        if not found:
            return value
        if found.group(1) not in rows or depth > 12:  # depth counts references followed, not nesting
            return _DROP
        kind, body = rows[found.group(1)]
        if kind == "T":
            return body
        try:
            return _resolve(rows, json.loads(body), depth + 1)
        except ValueError:
            return _DROP
    if isinstance(value, list):
        return [v for v in (_resolve(rows, v, depth) for v in value) if v is not _DROP]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            v = _resolve(rows, v, depth)
            out[k] = None if v is _DROP else v
        return out
    return value


def resolve(rows: dict, value):
    """``value`` with every ``"$<id>"`` reference replaced by the row it names (bounded depth); an
    unresolvable reference or ``"$undefined"`` becomes None (left out of a list)."""
    found = _resolve(rows, value, 0)
    return None if found is _DROP else found
