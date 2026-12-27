"""Pytest fixtures for fetchaller tests."""

import asyncio
import time

import pytest

from fetchaller import ratelimit
from fetchaller.food import page as _food_page

# Every DomainRateLimiter registers itself (ratelimit.all_limiters), wherever it is built, so a new limiter can
# never be left out: an unzeroed one made tests sleep real intervals or fail on state another test left
# behind. The grocery site modules keep limiters of their own, so they are imported first.
_food_page.load_sites()

# The intervals as shipped, for the few tests that assert them (the fixture below zeroes every limiter).
SHIPPED_INTERVALS = {id(limiter): limiter._min_interval for limiter in ratelimit.all_limiters()}
_SHIPPED_JITTER = {id(limiter): limiter._jitter_max for limiter in ratelimit.all_limiters()}
# What fetch hands a grocery handler at its default 10 s (the rest of the timeout, less 0.5 s).
HANDLER_TIMEOUT = 9.5


def shipped_limiter(limiter: ratelimit.DomainRateLimiter) -> ratelimit.DomainRateLimiter:
    """A new limiter at ``limiter``'s shipped spacing, its jitter fixed at the most it adds: for the tests that
    consecutive reads fit fetch's default timeout (the fixture below zeroes the shipped one itself)."""
    jitter = _SHIPPED_JITTER[id(limiter)]
    return ratelimit.DomainRateLimiter(min_interval=SHIPPED_INTERVALS[id(limiter)], jitter=(jitter, jitter))


@pytest.fixture(autouse=True)
def _zero_rate_limiters():
    """Zero out all domain rate limiters (those built by an earlier test included) so mocked tests don't sleep."""
    limiters = ratelimit.all_limiters()
    saved = []
    for limiter in limiters:
        saved.append((limiter._min_interval, limiter._jitter_min, limiter._jitter_max, limiter._last_time,
                      limiter._backoff_until))
        limiter._min_interval = 0.0
        limiter._jitter_min = 0.0
        limiter._jitter_max = 0.0
        limiter._last_time = 0.0
        limiter._backoff_until = 0.0  # a 429 hold from one test must not delay the next
    yield
    for limiter, (interval, jmin, jmax, last, backoff) in zip(limiters, saved):
        limiter._min_interval = interval
        limiter._jitter_min = jmin
        limiter._jitter_max = jmax
        limiter._last_time = last
        limiter._backoff_until = backoff


@pytest.fixture
async def virtual_clock():
    """Pacing without the wait: ``time.monotonic`` (the event loop's clock too) stands still while any task can
    run and, when every task waits on a timer, jumps straight to the next one. Limiter spacing, deadlines,
    ``asyncio.wait_for`` and lock timeouts behave as they do live in no real time, and a ``time.monotonic()``
    difference read in the test is in these virtual seconds. Not for code that waits on a real thread or socket
    while a timer is pending: the clock would jump past the timer before the answer came."""
    loop = asyncio.get_running_loop()
    selector = loop._selector  # the loop sleeps in select() until its next timer is due
    real_monotonic, real_select = time.monotonic, selector.select
    now = real_monotonic()

    def monotonic():
        return now

    def select(timeout=None):
        nonlocal now
        events = real_select(0)
        if events or timeout == 0:
            return events
        if timeout is None:  # no timer pending: only I/O can wake the loop
            return real_select(None)
        now += timeout
        return events

    time.monotonic, selector.select = monotonic, select
    try:
        yield
    finally:
        time.monotonic = real_monotonic
        del selector.select


@pytest.fixture(autouse=True)
def _no_settings_of_this_machine(monkeypatch):
    """Tests see each shop's own locale and no API key unless they set one themselves: with a key, a read of a saved
    page would ask the real API instead."""
    for name in (
        "SHOPPING_COUNTRY", "SHOPPING_CURRENCY", "SHOPPING_POSTAL_CODE", "MOUSER_API_KEY", "DIGIKEY_CLIENT_ID",
        "DIGIKEY_CLIENT_SECRET", "EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sample_html():
    """Sample HTML for testing."""
    return """
    <!DOCTYPE html>
    <html>
    <head><title>Test Page</title></head>
    <body>
        <nav>Navigation</nav>
        <main>
            <h1>Hello World</h1>
            <p>This is a test paragraph.</p>
        </main>
        <footer>Footer</footer>
        <script>alert('xss')</script>
    </body>
    </html>
    """


@pytest.fixture(autouse=True)
def _no_real_grocery_sessions(monkeypatch):
    """A grocery Transport must be given its (fake) session by the test: building a real wafer session
    here sends a live request, which made a test pass or fail on what the site answered that day."""
    from fetchaller.food.sites import _http

    original = _http.Transport._session

    def guarded(self, solver):
        if self.sessions.get(solver) is None:
            raise AssertionError(
                f"{self.label}: the test installed no session for solver {solver!r}; a real wafer session "
                "would make a live request")
        return original(self, solver)

    monkeypatch.setattr(_http.Transport, "_session", guarded)
