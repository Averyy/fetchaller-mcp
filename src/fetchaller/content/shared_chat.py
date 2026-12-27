"""What someone shared by link: a text, or a conversation as numbered messages that cite numbered sources.

The readers of ChatGPT's links (``chatgpt.py``) and of Claude's (``claude.py``) both write it.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import accumulate

import wafer

USER = "User"

_LABEL = re.compile(r"^([^\S\n]*)(\*\*\[\d{1,6}\] (?:User|ChatGPT|Claude)\*\*)", re.MULTILINE)
_START = re.compile(r"start=(\d{1,9})")
_CITED = re.compile(r"\[\^(\d{1,6})\]")
_TRACKING = re.compile(r"\?utm_source=chatgpt\.com&|[?&]utm_source=chatgpt\.com(?![\w.-])")
_BACKTICKS = re.compile(r"`{3,}")
_BEFORE_WORDS = re.compile(r"(?:[^\S\n]*\n)*(?: (?=\S))?")
_WEB = ("http://", "https://")
_LINK_ENDINGS = str.maketrans({"(": "%28", ")": "%29", "<": "%3C", ">": "%3E"})


@dataclass
class Turn:
    role: str
    blocks: list[str] = field(default_factory=list)
    model: str = ""
    day: str = ""


@dataclass(frozen=True)
class Shared:
    """What a link holds. ``top`` is all of it, unless it is a conversation: then its messages follow. ``sources`` are
    the lines that list what they cite, by number."""

    top: str
    messages: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join([self.top, *self.messages])

    def page(self, address: str, max_chars: int) -> dict:
        """The messages that fit ``max_chars``, from the one ``address`` names with ``#start=N``.

        A page ends between two messages and says at its top where the next one starts. Sources that it cites and an
        earlier page lists are listed again. Everything comes back when it fits and no later start is named.
        """
        link, _, fragment = address.partition("#")
        named = _START.fullmatch(fragment)
        first, total = max(1, int(named[1])) if named else 1, len(self.messages)
        if not total or (first == 1 and len(self.text) <= max_chars):
            return {"content": self.text}
        if first > total:
            return {"error": f"This conversation has {total} messages, so none is numbered {first}."}

        def page(last: int, part: str = "") -> str:
            shown = f"Messages {first} to {last} of {total} are here" if last > first else f"Message {first} of {total} is here"
            following = f" Next page: {link}#start={last + 1}" if last < total else ""
            messages = "\n\n".join(self.messages[first - 1:last]).rstrip()
            return "\n\n".join([self.top, f"{shown}{part}.{following}", messages, *self._cited_earlier(messages)])

        room = bisect_right(list(accumulate(map(len, self.messages[first - 1:]))), max_chars)
        fitting = bisect_right(range(first, first + room), max_chars, key=lambda last: len(page(last)))
        if fitting:
            return {"content": page(first + fitting - 1)}
        return {"content": page(first, " in part: raise maxTokens to read all of it")}

    def _cited_earlier(self, messages: str) -> list[str]:
        here = set(messages.split("\n"))
        cited = sorted({int(number) for number in _CITED.findall(messages)})
        lines = [self.sources[number - 1] for number in cited if 0 < number <= len(self.sources)]
        earlier = "\n".join(line for line in lines if line not in here)
        return ["---", "Sources from earlier messages:", earlier] if earlier else []


class Sources:
    """The web pages that the answers of one conversation cite, numbered once each across all of them."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._numbers: dict[str, int] = {}
        self._listed = 0

    def cite(self, pages: Iterable[dict]) -> str:
        return "".join(dict.fromkeys(map(self._cite_one, pages)))

    def _cite_one(self, page: dict) -> str:
        address = web_address(page.get("url") or "").split("#:~:", 1)[0]
        if not address:
            return ""
        if address not in self._numbers:
            self._numbers[address] = len(self._numbers) + 1
            title = one_line(page.get("title"))
            named = f"{title}: " if title and not title.lower().startswith(_WEB) else ""
            self.lines.append(f"[^{self._numbers[address]}]: {named}{address}")
        return f"[^{self._numbers[address]}]"

    def listed(self) -> str:
        """The sources that were cited for the first time since the last list."""
        new, self._listed = self.lines[self._listed:], len(self.lines)
        return "\n".join(new)


def one_line(text: object) -> str:
    return " ".join(text.split()) if isinstance(text, str) else ""


def trimmed(text: str) -> str:
    """``text`` without the blank lines around it, or the space that an answer begins with. Code keeps its indent."""
    return text[_BEFORE_WORDS.match(text).end():].rstrip()


def fenced(text: str, language: str = "") -> str:
    text = text.replace("\r\n", "\n").strip("\n")
    fence = "`" * max([3, *(len(run) + 1 for run in _BACKTICKS.findall(text))])
    return f"{fence}{one_line(language).replace('`', '')}\n{text}\n{fence}"


def linked(words: object, address: str, sign: str = "") -> str:
    """``[words](address)``, or only the words when ``address`` is not that of a web page."""
    words, address = one_line(words), web_address(address)
    if not address:
        return words
    words = (words or address).replace("[", "\\[").replace("]", "\\]")
    return f"{sign}[{words}]({address.translate(_LINK_ENDINGS)})"


def web_address(text: str) -> str:
    """``text`` as the address of a web page, or nothing when it is that of anything else."""
    address = "%20".join(untracked(text).split())
    return address if address.lower().startswith(_WEB) else ""


def untracked(text: str) -> str:
    return _TRACKING.sub(lambda match: "?" if match[0].endswith("&") else "", text)


def counted(number: int, what: str) -> str:
    return f"{number} {what}{'s' if number != 1 else ''}"


def titled(heading: str, facts: list[str], *blocks: str) -> str:
    return "\n\n".join(filter(None, [f"# {heading}", " · ".join(filter(None, facts)), *blocks]))


def period(turns: list[Turn], created: str = "") -> str:
    days = [turn.day for turn in turns if turn.day] or [created]
    return days[0] if days[0] == days[-1] else f"{days[0]} to {days[-1]}"


def labelled(turns: list[Turn]) -> list[str]:
    """Each turn as a message below its number. A line of its own words that looks like such a label is marked."""
    several = len({turn.model for turn in turns if turn.model}) > 1
    day = turns[0].day if turns else ""
    written = []
    for number, turn in enumerate(turns, 1):
        notes = [turn.model] if several and turn.model else []
        if turn.day not in ("", day):
            day = turn.day
            notes.append(day)
        label = f"**[{number}] {turn.role}**" + (f" ({', '.join(notes)})" if notes else "")
        said = _LABEL.sub(r"\1\\\2", "\n\n".join(turn.blocks))
        written.append(f"---\n\n{label}\n\n{said}")
    return written


def no_answer(exc: wafer.WaferError, site: str, timeout: float) -> str:
    """What to tell the caller when ``site`` could not be asked."""
    if isinstance(exc, wafer.WaferTimeout):
        return f"{site} did not answer within {timeout:.0f}s. Try a longer timeout."
    if isinstance(exc, wafer.RateLimited):
        wait = f"{exc.retry_after:g}s" if exc.retry_after else "a few minutes"
        return f"{site} is taking no more requests for now (HTTP 429). Try again in {wait}."
    if isinstance(exc, wafer.ChallengeDetected):
        return f"{site} asked for a bot check that could not be passed. Trying again sometimes works."
    return f"{site}'s answer did not arrive ({type(exc).__name__})."
