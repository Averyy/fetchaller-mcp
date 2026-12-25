"""Shared grocery plumbing: what a Transport sends as Referer, how it answers holds, challenges and redirects, how
it closes, and store-local dates (offline).

The Transport tests here are every site's: answers are status-only fakes (a status with an empty body, a wafer
exception), never a site's content."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import wafer

from fetchaller import ratelimit
from fetchaller.food._base import SourceError, store_date
from fetchaller.food.sites import _maker
from fetchaller.food.sites._http import Transport
from tests.food_fakes import FakeSession

URL = "https://x.test/p/1"
SOLVER = object()  # the server's browser solver: the transport only keys a session on it


def _transport(*responses, **options):
    transport = Transport("Test", ratelimit.DomainRateLimiter(min_interval=0.0, jitter=(0.0, 0.0)), **options)
    session = SimpleNamespace(request=AsyncMock(side_effect=list(responses)), close=Mock())
    transport.sessions[None] = session
    return transport, session


def _solving(transport, *responses) -> FakeSession:
    """The session ``transport`` sends through the browser solver, answering ``responses``."""
    transport.sessions[SOLVER] = session = FakeSession(*responses)
    return session


def _resp(status=200, location=None):
    return SimpleNamespace(status_code=status, text="", headers={"Location": location} if location else {},
                           challenge_type=None)


def _referers(session):
    return [c.kwargs["headers"].get("Referer") for c in session.request.call_args_list]


async def test_a_request_names_its_page_as_referer_or_sends_none():
    transport, session = _transport(_resp(), _resp(), _resp())
    deadline = time.monotonic() + 30
    await transport.request("GET", "https://x.test/p/1", deadline=deadline)
    await transport.request("POST", "https://x.test/api/q", deadline=deadline, referer="https://x.test/p/1")
    await transport.request("GET", "https://x.test/api/r", deadline=deadline, referer="https://x.test/p/1",
                            headers={"Referer": "https://x.test/"})  # the caller's own header wins
    assert _referers(session) == ["", "https://x.test/p/1", "https://x.test/"]


async def test_every_redirect_hop_carries_the_same_referer():
    transport, session = _transport(_resp(301, "/p/2"), _resp())
    await transport.get("https://x.test/p/1", deadline=time.monotonic() + 30, referer="https://x.test/c")
    transport2, session2 = _transport(_resp(301, "/p/1/"), _resp())
    await _maker.get_same_page(transport2, "https://x.test/p/1", hosts=("x.test",), label="X", where="X",
                               deadline=time.monotonic() + 30, browser_solver=None, referer="https://x.test/c")
    assert _referers(session) == _referers(session2) == ["https://x.test/c", "https://x.test/c"]


async def test_only_a_transport_that_asks_for_it_lets_wafer_change_identity(monkeypatch):
    """Undoing the patches drops the no-real-sessions guard; the session built here is a fake."""
    built = []

    def session(**kwargs):
        built.append(kwargs["max_rotations"])
        return SimpleNamespace(request=AsyncMock(return_value=_resp()))

    monkeypatch.undo()
    monkeypatch.setattr(wafer, "AsyncSession", session)
    for options in ({}, {"max_rotations": 1}):
        transport = Transport("Test", ratelimit.DomainRateLimiter(min_interval=0.0, jitter=(0.0, 0.0)), **options)
        await transport.request("GET", URL, deadline=time.monotonic() + 30)
    assert built == [0, 1]


async def test_closing_a_transport_drops_its_sessions_without_calling_close():
    transport, session = _transport()
    await transport.close()
    assert not transport.sessions and not session.close.called


@pytest.mark.parametrize(
    ("value", "tz", "date"),
    [
        ("2026-12-16T04:59:59Z", "America/Chicago", "2026-12-15"),  # Kroger's end of 15 Dec, US Central
        ("2026-12-16T04:59:59Z", "UTC", "2026-12-16"),
        ("2026-12-17T04:59:00+00:00", "America/Vancouver", "2026-12-16"),
        (1765947540, "America/Toronto", "2025-12-16"),  # epoch seconds
        (1765947540000, "America/Toronto", "2025-12-16"),  # epoch milliseconds
        ("2026-12-09", "America/Toronto", "2026-12-09"),  # already a calendar date
        ("12/3/2026", "America/Vancouver", None),  # not an instant: the caller reads its own format
        ("", "UTC", None), (None, "UTC", None), ("soon", "UTC", None),
        ("2026-12-16T04:59:59Z", "Not/AZone", None),  # a zone the page names that does not exist
    ],
)
def test_an_instant_becomes_the_stores_calendar_date(value, tz, date):
    assert store_date(value, tz) == date


async def test_a_referer_is_sent_as_a_browser_sends_it():
    transport, session = _transport(_resp(), _resp())
    deadline = time.monotonic() + 30
    page = "https://www.x.test/c/cereal?page=2#top"
    await transport.request("POST", "https://api.x.test/q", deadline=deadline, referer=page)  # another origin
    await transport.request("POST", "https://www.x.test/api/q", deadline=deadline, referer=page)  # the page's own
    assert _referers(session) == ["https://www.x.test/", "https://www.x.test/c/cereal?page=2"]


# ------------------------------------------------------------------ holds, challenges, other statuses, redirects


@pytest.mark.parametrize(("answer", "held"), [
    (_resp(429), 60),
    (wafer.RateLimited(URL, retry_after=30), 30),
    # a returned 429 is held as long as its Retry-After asks, as a raised one is
    (wafer.WaferResponse(status_code=429, headers={"retry-after": "600"}, url=URL, text=""), 600),
])
async def test_a_429_holds_the_host_and_never_goes_to_the_solver(virtual_clock, answer, held):
    transport, session = _transport(answer)
    solved = _solving(transport)
    deadline = time.monotonic() + 30
    with pytest.raises(SourceError, match=rf"^Test is rate limited \(HTTP 429\); not asking again for {held}s$"):
        await transport.request("GET", URL, deadline=deadline, browser_solver=SOLVER)
    with pytest.raises(SourceError, match=rf"^Test is on hold after HTTP 429. Retry in {held}s$"):
        await transport.request("GET", URL, deadline=deadline, browser_solver=SOLVER)
    assert session.request.call_count == 1 and not solved.request.called  # a browser would meet the same limit


@pytest.mark.parametrize("challenge", [wafer.ChallengeDetected("akamai", URL, 403),
                                       SimpleNamespace(status_code=403, text="", headers={}, challenge_type="akamai")])
async def test_a_challenge_is_asked_again_through_the_solver_which_then_reads_on_its_own(virtual_clock, challenge):
    # wafer raises a challenge or returns one it flags: either way the request is sent again through the solver
    transport, plain = _transport(challenge)
    solved = _solving(transport, _resp(), _resp())
    deadline = time.monotonic() + 60
    assert (await transport.request("GET", URL, deadline=deadline, browser_solver=SOLVER)).status_code == 200
    await transport.request("GET", "https://x.test/p/2", deadline=deadline, browser_solver=SOLVER)
    assert plain.request.call_count == 1 and solved.urls() == [URL, "https://x.test/p/2"]


async def test_a_challenge_with_no_solver_is_an_error_saying_so(virtual_clock):
    transport, session = _transport(wafer.ChallengeDetected("cloudflare", URL, 403))
    with pytest.raises(SourceError, match="^Test was answered with cloudflare challenge and no browser solver is "
                                          "available to clear it$"):
        await transport.request("GET", URL, deadline=time.monotonic() + 30)
    assert session.request.call_count == 1


async def test_another_status_is_the_callers_to_read(virtual_clock):
    transport, session = _transport(_resp(503))
    solved = _solving(transport)
    resp = await transport.request("GET", URL, deadline=time.monotonic() + 30, browser_solver=SOLVER)
    assert resp.status_code == 503 and session.request.call_count == 1  # returned, never retried or solved
    assert not solved.request.called and transport.limiter.remaining_backoff == 0


async def test_a_redirect_to_another_host_is_not_followed(virtual_clock):
    transport, session = _transport(_resp(302, "https://elsewhere.test/p/1"))
    with pytest.raises(SourceError, match=r"^Test redirected https://x\.test/p/1 to another host "
                                          r"\(https://elsewhere\.test/p/1\); not followed$"):
        await transport.get(URL, deadline=time.monotonic() + 30)
    assert session.request.call_count == 1


async def test_a_status_the_site_challenges_with_goes_to_the_solver(virtual_clock):
    # challenge_statuses: a bare 403 wafer does not flag is a challenge; here the solver's answer is one too, and wafer,
    # not flagging it, reports no browser solve for it
    transport, plain = _transport(_resp(403), _resp(403), challenge_statuses=(403,))
    solved = _solving(transport, _resp(403))
    deadline = time.monotonic() + 60
    with pytest.raises(SourceError, match="^Test was answered with an HTTP 403 challenge that wafer does not "
                                          "flag, so it reports no browser solve for it$"):
        await transport.request("GET", URL, deadline=deadline, browser_solver=SOLVER)
    # a request that names its own statuses (none) reads the 403 itself
    assert (await transport.request("GET", URL, deadline=deadline, challenge_statuses=())).status_code == 403
    assert plain.request.call_count == 2 and solved.request.call_count == 1


async def test_a_challenge_only_the_site_names_is_not_called_a_failed_browser_solve(virtual_clock):
    # Walmart.ca, 2026-12-11 (wafer 0.7.22): PerimeterX's 307 to /blocked, which only the site's check names, came back
    # the same through the solver's session, unflagged, so with no browser solve reported
    transport, plain = _transport(_resp(307, "/blocked"), challenge_check=lambda r: "the site's" if r.status_code == 307 else None)
    solved = _solving(transport, _resp(307, "/blocked"))
    with pytest.raises(SourceError, match="^Test was answered with the site's challenge that wafer does not flag, "
                                          "so it reports no browser solve for it$"):
        await transport.request("GET", URL, deadline=time.monotonic() + 60, browser_solver=SOLVER)
    assert plain.request.call_count == 1 and solved.request.call_count == 1


@pytest.mark.parametrize("challenge", [
    SimpleNamespace(status_code=429, text="", headers={}, challenge_type="akamai"),
    wafer.ChallengeDetected("akamai", URL, 429, response=SimpleNamespace(status_code=429, text="", headers={})),
])
async def test_a_429_wafer_flags_as_a_challenge_is_solved_not_held(virtual_clock, challenge):
    # wafer >= 0.8.0 flags some 429s as challenges (BJ's cpr_chlge as akamai): the solver's, never a rate limit hold
    transport, plain = _transport(challenge)
    solved = _solving(transport, _resp())
    resp = await transport.request("GET", URL, deadline=time.monotonic() + 60, browser_solver=SOLVER)
    assert resp.status_code == 200 and plain.request.call_count == 1 and solved.request.call_count == 1
    assert transport.limiter.remaining_backoff == 0


async def test_a_challenge_the_site_sends_as_a_429_is_solved_not_held(virtual_clock):
    # challenge_check names an answer of the site's own that wafer does not flag; it is asked before the 429 hold
    transport, plain = _transport(_resp(429), challenge_check=lambda r: "the site's" if r.status_code == 429 else None)
    solved = _solving(transport, _resp())
    resp = await transport.request("GET", URL, deadline=time.monotonic() + 60, browser_solver=SOLVER)
    assert resp.status_code == 200 and plain.request.call_count == 1 and solved.request.call_count == 1
    assert transport.limiter.remaining_backoff == 0
