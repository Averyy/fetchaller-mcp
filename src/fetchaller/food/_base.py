"""What every grocery reader and site module shares: the error a source answers with, deadline-aware pacing,
the one log line, store-local dates, and the wafer sessions they hold.

Sessions: ``Transport`` (``sites/_http.py``) registers itself when it is built, and a module that keeps wafer
sessions of its own registers the async function that drops them (``@close_at_shutdown``). The server's
shutdown cleanup calls ``close_all()`` once, so a new site cannot forget to close what it opened. A wafer
session has no ``close()``: closing one is dropping every reference to it.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
import traceback
import weakref
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..ratelimit import DomainRateLimiter
from ..security.xss import safe_log_text

MIN_REQUEST_BUDGET = 2.0  # Skip starting a new request when under 2s remain.
# A browser solve given less than this of the caller's time and failing with no verdict ran out of time: a cold
# read through the solver took up to about 25 s where measured (docs/food-sources.md, "Timeouts").
COLD_SOLVE_SECONDS = 30.0


class SourceError(Exception):
    """The source did not answer the question; the message says what it did instead."""


def raise_timeout(solving: bool = False) -> str:
    """The advice for a read the caller's timeout, not the site, cut short."""
    if solving:
        return ("a cold read of this site through the browser solver can take up to about 25 s; retry with a "
                "timeout of 60")
    return "retry with a longer timeout (60)"


def _deadline_bound(given: float, cap: float) -> bool:
    """Whether the caller's deadline, not the request's own ``cap``, set its timeout ``given`` (by more than a
    second: a longer timeout would then give the request more time)."""
    return given < cap - 1.0


def timed_out(where: str, exc, given: float, cap: float, *, solving: bool = False) -> SourceError:
    """For wafer's ``exc`` (WaferTimeout) on a request given ``given`` s. When the caller's deadline set ``given``
    (below the request's own ``cap``), the error says to raise the timeout; otherwise the site was slow and it says
    only that."""
    if _deadline_bound(given, cap):
        return SourceError(f"{where} got no answer in the {given:.1f}s left of the timeout; {raise_timeout(solving)}")
    return SourceError(f"{where} got no answer within {getattr(exc, 'timeout_secs', given):g}s")


def solve_ran_out(given: float, cap: float, outcome: str | None) -> bool:
    """Whether a browser solve failed for want of the caller's time: its deadline set the request's timeout
    ``given``, below the request's own ``cap`` and below what a cold solve takes, and the solve reached no verdict
    (wafer's ``browser_outcome`` "failed": busy, out of time, or crashed). wafer >= 0.8.0 sets the outcome on a
    challenge it returns (``max_rotations=0``) as on one it raises."""
    return _deadline_bound(given, cap) and given < COLD_SOLVE_SECONDS and outcome == "failed"


def log(msg: str, *, max_length: int = 500) -> None:
    print(f"[{datetime.now(UTC).isoformat()}] food: {safe_log_text(msg, max_length)}", file=sys.stderr)


def without_query(message: str, query: str | None) -> str:
    """``message`` with the caller's search words taken out, for the log: the answer names them to the caller who
    typed them, but a log is kept, and a pharmacy or grocery search can name a medication or a condition."""
    if not query:
        return message
    for form in (repr(query), f'"{query}"', query):
        message = message.replace(form, "<the search>")
    return message


def compact_traceback(exc: BaseException, frames: int = 8) -> str:
    """``exc`` and its innermost ``frames`` frames on one line ("file.py:12 in fn > ..."), for ``log``."""
    tb = traceback.extract_tb(exc.__traceback__)[-frames:]
    where = " > ".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in tb)
    return f"{type(exc).__name__}: {exc} at {where or '?'}"


def request_timeout(per_request: float, deadline: float | None, where: str, *, solving: bool = False) -> float:
    """Cap ``per_request`` to the remaining lookup deadline, or fail when under 2s remain."""
    if deadline is None:
        return per_request
    remaining = deadline - time.monotonic()
    if remaining < MIN_REQUEST_BUDGET:
        raise SourceError(f"{where} ran out of time before sending the request; {raise_timeout(solving)}")
    return min(per_request, max(1.0, remaining))


async def wait_for_slot(limiter: DomainRateLimiter, deadline: float | None, where: str) -> None:
    """Wait for ``limiter`` without outliving ``deadline``: SourceError when the wait would
    leave under MIN_REQUEST_BUDGET, rather than sleeping into the caller's bare timeout.
    BackoffActive (a 429 hold) propagates."""
    if deadline is None:
        await limiter.wait(fail_on_backoff=True)
        return
    budget = deadline - time.monotonic() - MIN_REQUEST_BUDGET
    ahead = limiter.seconds_until_slot()
    if budget <= 0:
        message = f"{where} ran out of time before its turn to send the request. Raise the timeout or retry"
    else:
        message = (
            f"{where} allows one request every {limiter.min_interval:g}s; the next slot is in "
            f"{max(ahead, 0.0):.0f}s and the timeout leaves less than that. Raise the timeout or retry"
        )
    if ahead > budget:
        raise SourceError(message)
    try:
        await asyncio.wait_for(limiter.wait(fail_on_backoff=True), timeout=max(budget, 0.0))
    except TimeoutError:
        raise SourceError(message) from None


PROVINCE_ZONES = {"NL": "America/St_Johns", "NS": "America/Halifax", "PE": "America/Halifax", "NB": "America/Moncton",
                  "QC": "America/Toronto", "ON": "America/Toronto", "MB": "America/Winnipeg", "SK": "America/Regina",
                  "AB": "America/Edmonton", "BC": "America/Vancouver", "YT": "America/Whitehorse"}


def province_zone(province: str | None, default: str = "America/Toronto") -> str:
    """The time zone of a Canadian province or territory code ("ON"); ``default`` for one not known."""
    return PROVINCE_ZONES.get((province or "").strip().upper(), default)


def store_date(value, tz: str) -> str | None:
    """The store's local calendar date (YYYY-MM-DD) of an instant a site gives: ISO 8601 with ``Z`` or an offset,
    or epoch seconds or milliseconds. A plain calendar date is returned as it is; an ISO time with no offset is
    read as the store's own clock. Anything else (relative text, another date format, an unknown zone) is None:
    the caller says what the site wrote rather than guess."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):  # a zone name a page gave that is not one
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d{9,13}", value.strip())):
        seconds = float(value)
        if seconds > 1e11:
            seconds /= 1000.0
        return datetime.fromtimestamp(seconds, UTC).astimezone(zone).date().isoformat()
    text = value.strip() if isinstance(value, str) else ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    if not re.match(r"\d{4}-\d{2}-\d{2}[T ]\d", text):
        return None
    try:
        instant = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (instant.astimezone(zone) if instant.tzinfo else instant).date().isoformat()


# ---------------------------------------------------------------- sessions

# Every holder of wafer sessions: a ``Transport`` (anything with an async ``close()``) or a module's own async
# function that drops its sessions. Held weakly, so a throwaway Transport leaves no trace once it is dropped.
_HOLDERS: weakref.WeakSet = weakref.WeakSet()


def close_at_shutdown(holder):
    """Register ``holder`` for ``close_all``: an object whose async ``close()`` drops the wafer sessions it keeps,
    or a module-level async function that does (usable as a decorator). Returns ``holder``."""
    _HOLDERS.add(holder)
    return holder


def holders() -> list:
    """Every registered holder still alive (for tests)."""
    return list(_HOLDERS)


async def close_all() -> None:
    """Drop every wafer session any grocery module holds. The server's shutdown cleanup calls this once."""
    for holder in list(_HOLDERS):
        close = getattr(holder, "close", holder)
        try:
            await close()
        except Exception as exc:  # noqa: BLE001 - one holder that fails to close must not keep the rest open
            log(f"closing {getattr(holder, 'label', None) or getattr(holder, '__qualname__', holder)!r} failed: "
                f"{type(exc).__name__}")
