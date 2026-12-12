"""Reading label values out of site data, the same way for every reader: numbers, serving grams, ingredient text
and the allergen statement. A value the site does not give is None (unknown), never 0."""

from __future__ import annotations

import math
import re

_GRAMS_IN_PARENS = re.compile(r"\(\s*(\d+(?:\.\d+)?)\s*g\s*\)", re.I)
_GRAMS = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*g(?:rams?)?\b", re.I)  # "50 g serving", "per 30 grams"; not mg/kg
_ALLERGEN_WORDS = re.compile(r"[^\W_]+")


def number(value) -> float | None:
    """A source value as a number; None (unknown) for null, blank or junk, never 0."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        try:
            result = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return result if math.isfinite(result) else None


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def serving_grams(serving: str | None) -> float | None:
    """Grams from "3/4 cup (175 g)", else from a gram figure standing on its own ("68 g", "50 g serving (21 chips)").
    A serving in other units ("1 cup (250 mL)", "2 slices") has none."""
    if not serving:
        return None
    match = _GRAMS_IN_PARENS.search(serving) or _GRAMS.search(serving)
    return float(match.group(1)) if match else None


def clean_ingredients(value) -> str | None:
    parts = value if isinstance(value, list) else [value]
    return _text(" ".join(part for part in parts if isinstance(part, str)))


def allergen_statement(ingredients: str | None, may_contain: str | None) -> str | None:
    """The label's "Contains" and "May contain" statements, from the text alone."""
    parts = []
    if ingredients:
        # "Contains: X" anywhere; "Contains X." only as its own sentence and never the
        # "Contains 2% or less of ..." / "Contains one or more of ..." ingredient phrases.
        if match := re.search(r"\bcontains\s*:\s*([^.]+)", ingredients, re.I) or re.search(
            r"(?:^|[.;!])\s*contains\b(?!\s*(?:\d|%|less\b|one or more\b|of\b))\s*([^.]+)", ingredients, re.I
        ):
            parts.append(f"Contains: {match.group(1).strip()}")
        if match := re.search(r"\bmay contain\s*:?\s*([^.]+)", ingredients, re.I):
            parts.append(f"May contain: {match.group(1).strip()}")
    if may_contain:
        statement = "May contain: " + re.sub(r"^may contain\s*:?\s*", "", may_contain, flags=re.I)
        words = _ALLERGEN_WORDS.findall(statement.casefold())
        if all(_ALLERGEN_WORDS.findall(part.casefold()) != words for part in parts):
            parts.append(statement)
    return ". ".join(part.rstrip(". ") for part in parts) + "." if parts else None
