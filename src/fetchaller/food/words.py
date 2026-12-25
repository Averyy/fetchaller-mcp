"""Whole-word query matching for search rows that a ranking search returns, and visible text."""

from __future__ import annotations

import re
import unicodedata


def visible(text: str | None) -> str:
    """``text`` without invisible format characters (Unicode category Cf: zero-width space and joiners, BOM, soft
    hyphen, direction marks) and with its whitespace collapsed. Sites leave U+200B in product names."""
    return " ".join("".join(c for c in (text or "") if unicodedata.category(c) != "Cf").split())


def _forms(word: str) -> set[str]:
    article, elided, rest = word.partition("'")
    if elided:
        return _forms(article + rest) | _forms(rest)
    forms = {word}
    if len(word) > 3 and word.endswith("s"):
        forms.add(word[:-1])
    if len(word) > 4 and word.endswith("es"):
        forms.add(word[:-2])
    if len(word) > 4 and word.endswith("ies"):  # batteries/battery
        forms.add(word[:-3] + "y")
    return forms


def _plain(text: str) -> str:
    """``text`` in lower case without accents or ligatures: "Téléviseur" is "televiseur", "œufs" is "oeufs"."""
    text = text.casefold().replace("œ", "oe").replace("æ", "ae")
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


_APOSTROPHE = re.compile(r"\b([cdjlmnst]|qu)['’](?=\w{2})|['’]")


def _tokens(text: str) -> list[str]:
    """Plain words. An apostrophe joins rather than splits ("Reese's" is "reeses", singular "reese"), except that one
    after a French article stays ("d'ecran"), so that the word counts with the article and without it."""
    joined = _APOSTROPHE.sub(lambda found: f"{found[1]}'" if found[1] else "", _plain(text or ""))
    return re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)?", joined)


def query_words(query: str) -> list[str]:
    """A search query's words, as ``has_query_word`` compares them."""
    return _tokens(query)


def has_query_word(words: list[str], text: str, *, every: bool = False) -> bool:
    """True when any (``every``: each) query word is a whole word of ``text``, singular and plural alike
    (cookie/cookies); "oats" does not match inside "groats"."""
    present: set[str] = set()
    for token in _tokens(text):
        present |= _forms(token)
    hits = [bool(_forms(w) & present) for w in words]
    return all(hits) if every else any(hits)
