"""Cutting user-visible text to a budget without hiding that it was cut."""

from __future__ import annotations

import re

# The trailing partial word of a cut, with the whitespace before it.
_PARTIAL_WORD_RE = re.compile(r"\s\S*$")


def bounded(text: str, limit: int | None) -> tuple[str, str]:
    """``(kept, marker)``: ``text`` cut on a word to ``limit``, and what says so.

    For any rendered field, body or review. A bare slice once ended them
    mid-word with nothing to show they went on. Escape ``kept`` and append
    ``marker`` after, or the marker reads as escaped text.
    """
    if limit is None or len(text) <= limit:
        return text, ""
    kept = text[: max(limit, 0)]
    partial = _PARTIAL_WORD_RE.search(kept)
    if partial and not text[len(kept)].isspace():
        # Back off to the last whole word; a single unbroken run is cut as is.
        kept = kept[: partial.start()]
    kept = kept.rstrip()
    return kept, f" … (cut: {len(text) - len(kept):,} more characters)"
